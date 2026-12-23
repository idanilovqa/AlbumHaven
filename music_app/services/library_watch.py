"""Filesystem event intake for configured music-library roots."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
import logging
import os
from pathlib import Path
import sys
from threading import Event, Lock
from typing import Protocol

from music_app.services.generated_preview_storage import is_managed_preview_path
from music_app.services.library_trash import in_trash
from music_app.services.library_watch_suppression import (
    is_library_watch_event_suppressed,
)


class LibraryEventKind(str, Enum):
    CREATED = "created"
    MODIFIED = "modified"
    DELETED = "deleted"
    MOVED = "moved"
    ROOT_UNAVAILABLE = "root_unavailable"
    OVERFLOW = "overflow"


@dataclass(frozen=True, slots=True)
class LibraryEvent:
    kind: LibraryEventKind
    root_id: str
    path: Path
    destination: Path | None = None
    observed_at: float = 0.0
    destination_root_id: str | None = None
    is_directory: bool = False


class LibraryEventSource(Protocol):
    @property
    def is_alive(self) -> bool: ...

    def start(self, publish: Callable[[LibraryEvent], None]) -> None: ...

    def stop(self, *, timeout: float) -> None: ...

    def replace_roots(self, roots: Iterable[Mapping[str, object]]) -> None: ...


def _resolved_roots(
    roots: Iterable[Mapping[str, object]],
) -> tuple[tuple[str, Path], ...]:
    """Configured root definitions hold paths resolved when the settings were
    saved, so attributing an event to its root never asks the filesystem."""
    resolved = []
    for root in roots:
        root_id = str(root.get("id") or "").strip()
        root_path = str(root.get("path") or "").strip()
        if root_id and root_path:
            resolved.append((root_id, Path(root_path)))
    return tuple(resolved)


def _lexical_path(path: Path | str) -> Path:
    """An event path made absolute and normalized without asking the disk (design 2026-12-08): the watcher
    reports paths under the configured roots, which hold resolved paths."""
    return Path(os.path.abspath(str(path)))


def _root_for_path(
    path: Path,
    roots: tuple[tuple[str, Path], ...],
) -> tuple[str, Path] | None:
    matches = [
        item
        for item in roots
        if path == item[1] or path.is_relative_to(item[1])
    ]
    return max(matches, key=lambda item: len(item[1].parts), default=None)


def normalize_library_event(
    kind: LibraryEventKind | str,
    path: Path | str,
    *,
    roots: Iterable[Mapping[str, object]],
    destination: Path | str | None = None,
    observed_at: float = 0.0,
    is_directory: bool = False,
) -> LibraryEvent | None:
    if isinstance(kind, LibraryEventKind):
        normalized_kind = kind
    else:
        try:
            normalized_kind = LibraryEventKind(str(kind))
        except ValueError:
            return None
    source_path = _lexical_path(path)
    root_definitions = _resolved_roots(roots)
    source_root = _root_for_path(source_path, root_definitions)
    destination_path = (
        _lexical_path(destination)
        if destination is not None
        else None
    )
    if normalized_kind is LibraryEventKind.MOVED:
        if destination_path is None:
            return None
        destination_root = _root_for_path(destination_path, root_definitions)
        if source_root is None and destination_root is None:
            return None
        if source_root is None:
            normalized_kind = LibraryEventKind.CREATED
            source_path, source_root = destination_path, destination_root
            destination_path = destination_root = None
        elif destination_root is None:
            normalized_kind = LibraryEventKind.DELETED
            destination_path = None
    else:
        destination_root = None
    if source_root is None:
        return None
    return LibraryEvent(
        normalized_kind,
        source_root[0],
        source_path,
        destination_path,
        float(observed_at or 0.0),
        destination_root[0] if destination_root is not None else None,
        bool(is_directory),
    )


def _ignore_access_time_changes() -> None:
    """Stop Windows reporting a file as modified because it was read.

    Watchdog's notify filter includes last-access changes, so with access-time
    updates on, a library scan reading every file floods the watcher, which then
    catches up whole roots and supersedes the scan's own save.
    """
    from watchdog.observers import winapi

    winapi.WATCHDOG_FILE_NOTIFY_FLAGS &= ~winapi.FILE_NOTIFY_CHANGE_LAST_ACCESS


def watchdog_event_kind(event_type: object) -> LibraryEventKind | None:
    return {
        "created": LibraryEventKind.CREATED,
        "modified": LibraryEventKind.MODIFIED,
        "deleted": LibraryEventKind.DELETED,
        "moved": LibraryEventKind.MOVED,
    }.get(str(event_type or "").strip().casefold())


def _ignore_last_access_notifications() -> None:
    """Stop reads from flooding the change buffer.

    Watchdog subscribes to FILE_NOTIFY_CHANGE_LAST_ACCESS. With NTFS last-access
    updates enabled, every file a scan or catch-up reads raised a notification,
    overflowed the buffer and restarted the catch-up that caused it. Access
    times never change library contents; ReadDirectoryChangesW reads this flag
    at call time.
    """
    from watchdog.observers import winapi

    winapi.WATCHDOG_FILE_NOTIFY_FLAGS &= ~winapi.FILE_NOTIFY_CHANGE_LAST_ACCESS


def publish_watchdog_event(
    event: object,
    *,
    roots: Iterable[Mapping[str, object]],
    publish: Callable[[LibraryEvent], None],
    clock: Callable[[], float],
) -> None:
    kind = watchdog_event_kind(getattr(event, "event_type", ""))
    if kind is None:
        return
    root_definitions = tuple(dict(root) for root in roots)
    observed_at = clock()
    source_path = _lexical_path(getattr(event, "src_path", ""))
    destination_value = getattr(event, "dest_path", None)
    destination_path = _lexical_path(destination_value) if destination_value else None
    if is_library_watch_event_suppressed(source_path) or (
        destination_path is not None
        and is_library_watch_event_suppressed(destination_path)
    ):
        return

    def is_cover_transaction_artifact(path: Path | None) -> bool:
        if path is None:
            return False
        name = path.name.casefold()
        return name.startswith(".cover.jpg.") and name.endswith(".tmp")

    # The trash is not library content: a file moved into it left the library; one moved out entered it.
    if in_trash(source_path):
        if destination_path is None or in_trash(destination_path):
            return
        source_path, kind, destination_path = destination_path, LibraryEventKind.CREATED, None
    elif destination_path is not None and in_trash(destination_path):
        kind, destination_path = LibraryEventKind.DELETED, None

    if is_cover_transaction_artifact(source_path):
        if kind is not LibraryEventKind.MOVED or destination_path is None:
            return
        source_path = destination_path
        kind = LibraryEventKind.CREATED
        destination_path = None
    if kind in {
        LibraryEventKind.DELETED,
        LibraryEventKind.MOVED,
    }:
        configured_root = next(
            (
                (root_id, root_path)
                for root_id, root_path in _resolved_roots(root_definitions)
                if source_path == root_path
            ),
            None,
        )
        if configured_root is not None:
            publish(
                LibraryEvent(
                    LibraryEventKind.ROOT_UNAVAILABLE,
                    configured_root[0],
                    configured_root[1],
                    observed_at=observed_at,
                    is_directory=True,
                )
            )
            return
    if getattr(event, "is_directory", False) and kind not in {
        LibraryEventKind.DELETED,
        LibraryEventKind.MOVED,
    }:
        return
    normalized = normalize_library_event(
        kind,
        source_path,
        destination=destination_path,
        roots=root_definitions,
        observed_at=observed_at,
        is_directory=bool(getattr(event, "is_directory", False)),
    )
    if normalized is not None:
        def is_derived_cover(path: Path) -> bool:
            return is_managed_preview_path(path)

        source_derived = is_derived_cover(normalized.path)
        if normalized.kind is LibraryEventKind.MOVED and normalized.destination is not None:
            destination_derived = is_derived_cover(normalized.destination)
            if source_derived and destination_derived:
                return
            if source_derived or destination_derived:
                # Crossing the derived-storage boundary still changes user media.
                normalized = normalize_library_event(
                    LibraryEventKind.CREATED if source_derived else LibraryEventKind.DELETED,
                    normalized.destination if source_derived else normalized.path,
                    roots=root_definitions, observed_at=observed_at,
                    is_directory=normalized.is_directory,
                )
        elif source_derived:
            return
        if normalized is not None:
            publish(normalized)


class WatchdogLibraryEventSource:
    def __init__(
        self,
        roots: Iterable[Mapping[str, object]],
        *,
        observer_factory: Callable[[], object] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._roots = tuple(dict(root) for root in roots)
        self._observer_factory = observer_factory
        self._clock = clock
        self._observer: object | None = None
        self._emitters: tuple[object, ...] = ()
        self._stopping = Event()
        # Roots that could not be read at start, probed again by `attach_recovered_roots` (owner Q57, 2026-12-21).
        self._skipped_roots: dict[str, Path] = {}
        self._attach: Callable[[str, Path], None] | None = None

    @property
    def supports_live_events(self) -> bool:
        """False where automatic library updates are deliberately off (Linux)."""
        return not (sys.platform.startswith("linux") and self._observer_factory is None)

    @property
    def is_alive(self) -> bool:
        return bool(
            self._observer is not None
            and self._observer.is_alive()
            and all(emitter.is_alive() for emitter in self._emitters)
        )

    @property
    def skipped_root_ids(self) -> frozenset[str]:
        return frozenset(self._skipped_roots)

    def attach_recovered_roots(self) -> frozenset[str]:
        """Adds each skipped root that can be read again to the running observer; returns their ids. One
        directory check per skipped root, never a walk."""
        attach = self._attach
        if attach is None or self._observer is None or self._stopping.is_set():
            return frozenset()
        recovered = set()
        for root_id, root_path in tuple(self._skipped_roots.items()):
            try:
                readable = root_path.is_dir()
            except OSError:
                readable = False
            if not readable:
                continue
            try:
                attach(root_id, root_path)
            except Exception:
                logging.getLogger(__name__).warning(
                    "A library root that is readable again could not be watched yet.", exc_info=True,
                )
                continue
            self._skipped_roots.pop(root_id, None)
            recovered.add(root_id)
        return frozenset(recovered)

    def _instrument_emitter(self, emitter, *, publish, clock) -> None:
        """Bridge failures before Watchdog discards their native evidence."""
        import os

        # The watch was scheduled at the root's configured path: matching it never asks the filesystem,
        # which a failing disk answers with an error (WinError 1117, sandbox1 2026-12-07).
        watch_path = Path(emitter.watch.path)
        watched_roots = tuple(
            (root_id, root_path)
            for root_id, root_path in _resolved_roots(self._roots)
            if root_path == watch_path
        )

        def report(kind):
            if self._stopping.is_set():
                return
            observed_at = clock()
            for root_id, root_path in watched_roots:
                publish(LibraryEvent(
                    kind, root_id, root_path,
                    observed_at=observed_at, is_directory=True,
                ))

        run = emitter.run

        def run_with_health():
            try:
                run()
            finally:
                # The dispatcher can outlive a failed or self-stopped producer.
                report(LibraryEventKind.ROOT_UNAVAILABLE)

        emitter.run = run_with_health
        if os.name == "nt":
            from watchdog.observers.read_directory_changes import WindowsApiEmitter

            _ignore_last_access_notifications()

            if isinstance(emitter, WindowsApiEmitter):
                read_events = emitter._read_events

                def read_events_with_health():
                    try:
                        events = read_events()
                    except OSError as exc:
                        if getattr(exc, "winerror", None) != 1022:  # ERROR_NOTIFY_ENUM_DIR
                            raise
                        events = []
                    if not events:
                        # Watchdog 4–6 converts the native zero-byte overflow
                        # indication to []. Source shutdown also returns [],
                        # but report() excludes that intentional cancellation.
                        report(LibraryEventKind.OVERFLOW)
                    return events

                emitter._read_events = read_events_with_health

    def start(self, publish: Callable[[LibraryEvent], None]) -> None:
        if self._observer is not None:
            raise RuntimeError("Library event source is already started")
        if sys.platform.startswith("linux") and self._observer_factory is None:
            logging.getLogger(__name__).info(
                "Automatic library updates are disabled on Linux for this release. "
                "Run Full Rescan after library changes."
            )
            return
        from time import monotonic
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        if sys.platform == "win32":
            _ignore_access_time_changes()

        observer = self._observer_factory() if self._observer_factory else Observer()
        clock = self._clock or monotonic
        roots = self._roots
        self._stopping.clear()
        stopping = self._stopping
        resolved_roots = ()

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event) -> None:
                if stopping.is_set():
                    return
                try:
                    publish_watchdog_event(
                        event, roots=roots, publish=publish, clock=clock,
                    )
                except Exception:
                    # Normalization can fail before a root can be attributed.
                    # Use the validated startup identities, not the failed path,
                    # and keep the dispatcher alive for subsequent events.
                    for root_id, root_path in resolved_roots:
                        try:
                            publish(LibraryEvent(
                                LibraryEventKind.ROOT_UNAVAILABLE,
                                root_id, root_path, observed_at=clock(), is_directory=True,
                            ))
                        except Exception:
                            # Failed health writes are retained by the health
                            # service; do not leave another root unprotected.
                            continue

        handler = Handler()
        self._observer = observer
        self._skipped_roots = {}

        def attach(root_id: str, root_path: Path) -> None:
            known = set(getattr(observer, "emitters", ()))
            observer.schedule(handler, str(root_path), recursive=True)
            added = tuple(emitter for emitter in getattr(observer, "emitters", ()) if emitter not in known)
            for emitter in added:
                # Watchdog starts an emitter scheduled on a running observer at once, so its run() cannot be
                # wrapped any more; its overflow bridge still is, and its death still fails `is_alive`.
                self._instrument_emitter(emitter, publish=publish, clock=clock)
            self._emitters = (*self._emitters, *added)

        try:
            resolved_roots = _resolved_roots(roots)
            for root_id, root_path in resolved_roots:
                try:
                    readable = root_path.is_dir()
                except OSError:
                    # A device error (a failing disk) makes only this root unavailable.
                    readable = False
                if not readable:
                    self._skipped_roots[root_id] = root_path
                    publish(
                        LibraryEvent(
                            LibraryEventKind.ROOT_UNAVAILABLE,
                            root_id,
                            root_path,
                            observed_at=clock(),
                        )
                    )
                    continue
                observer.schedule(handler, str(root_path), recursive=True)
            self._emitters = tuple(getattr(observer, "emitters", ()))
            for emitter in self._emitters:
                self._instrument_emitter(emitter, publish=publish, clock=clock)
            observer.start()
            self._attach = attach
        except Exception:
            # on_thread_start runs before run(), so its failures cannot reach
            # the producer's finally bridge. The whole aborted source is lost.
            self._stopping.set()
            try:
                for root_id, root_path in _resolved_roots(roots):
                    try:
                        publish(LibraryEvent(
                            LibraryEventKind.ROOT_UNAVAILABLE,
                            root_id, root_path, observed_at=clock(), is_directory=True,
                        ))
                    except Exception:
                        # The health service retains failed writes in memory;
                        # continue blocking the remaining affected roots too.
                        continue
            finally:
                self.stop(timeout=5.0)
            raise

    def stop(self, *, timeout: float) -> None:
        observer = self._observer
        if observer is None:
            return
        from queue import Full
        from time import monotonic
        from watchdog.observers.api import BaseObserver, EventDispatcher

        deadline = monotonic() + max(0.0, timeout)
        self._stopping.set()
        if isinstance(observer, BaseObserver):
            # BaseObserver.stop() synchronously takes its dispatch lock and
            # joins every producer without a timeout. Signal the same public
            # stop events directly, preserving native emitter cancellation,
            # then account for every owned thread under one deadline.
            self._emitters = tuple(dict.fromkeys((*self._emitters, *observer.emitters)))
            observer.stopped_event.set()
            try:
                observer.event_queue.put_nowait(EventDispatcher.stop_event)
            except Full:
                pass  # A queued event also wakes the stopped dispatcher.
            for emitter in self._emitters:
                if not emitter.stopped_event.is_set():
                    emitter.stop()
            for thread in (observer, *self._emitters):
                if thread.ident is not None:
                    thread.join(max(0.0, deadline - monotonic()))
        else:
            # Explicitly injected sources retain their stop/join interface.
            observer.stop()
            if getattr(observer, "ident", None) is not None or observer.is_alive():
                observer.join(max(0.0, deadline - monotonic()))
        if observer.is_alive() or any(emitter.is_alive() for emitter in self._emitters):
            raise RuntimeError("Library event source did not stop before the deadline")
        self._attach = None
        self._observer = None
        self._emitters = ()

    def replace_roots(self, roots: Iterable[Mapping[str, object]]) -> None:
        if self._observer is not None:
            raise RuntimeError("Stop the library event source before replacing roots")
        self._roots = tuple(dict(root) for root in roots)


class LibraryWatchService:
    def __init__(
        self,
        event_source: LibraryEventSource,
        on_event: Callable[[LibraryEvent], None],
        *,
        stop_timeout: float = 5.0,
    ) -> None:
        self._event_source = event_source
        self._on_event = on_event
        self._stop_timeout = float(stop_timeout)
        self._lock = Lock()
        self._started = False
        self._start_requested = False

    @property
    def is_alive(self) -> bool:
        return bool(self._started and self._event_source.is_alive)

    @property
    def wants_running(self) -> bool:
        return self._start_requested

    @property
    def supports_live_events(self) -> bool:
        return bool(getattr(self._event_source, "supports_live_events", True))

    @property
    def skipped_root_ids(self) -> frozenset[str]:
        return frozenset(getattr(self._event_source, "skipped_root_ids", ()))

    def attach_recovered_roots(self) -> frozenset[str]:
        """Watch the roots that could not be read at start and can be now; their ids (empty while stopped)."""
        attach = getattr(self._event_source, "attach_recovered_roots", None)
        with self._lock:
            if not self._started or not callable(attach):
                return frozenset()
            return frozenset(attach())

    def restart(self) -> bool:
        """Stop a dead or stalled source and start it again; False when stopped on purpose."""
        with self._lock:
            if not self._start_requested:
                return False
            if self._started:
                self._started = False
                self._event_source.stop(timeout=self._stop_timeout)
            self._event_source.start(self._on_event)
            self._started = True
            return True

    def start(self) -> bool:
        """False when already running or when the source failed to start: the app still serves, and the
        supervisor restarts a requested watcher that is not alive (sandbox1, 2026-12-07)."""
        with self._lock:
            self._start_requested = True
            if self._started:
                return False
            try:
                self._event_source.start(self._on_event)
            except Exception:
                logging.getLogger(__name__).exception(
                    "Library watcher could not start; the supervisor will retry."
                )
                return False
            self._started = True
            return True

    def stop(self) -> bool:
        with self._lock:
            self._start_requested = False
            if not self._started:
                return False
            self._event_source.stop(timeout=self._stop_timeout)
            self._started = False
        return True

    def replace_roots(self, roots: Iterable[Mapping[str, object]]) -> bool:
        with self._lock:
            if self._started:
                self._event_source.stop(timeout=self._stop_timeout)
                self._started = False
            replace_roots = getattr(self._event_source, "replace_roots", None)
            if callable(replace_roots):
                replace_roots(roots)
            # Failed attachment must not cancel recovery intent. Only an
            # explicit stop cancels it; subsequent root recovery retries start.
            if self._start_requested:
                self._event_source.start(self._on_event)
                self._started = True
            return callable(replace_roots)
