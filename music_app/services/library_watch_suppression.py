"""Suppress redundant watcher work for app-owned library file mutations."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock
from time import monotonic

from music_app.services.file_lock_keys import local_path_key


class LibraryWatchSuppression:
    def __init__(
        self,
        *,
        grace_seconds: float = 5.0,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._grace_seconds = max(0.0, float(grace_seconds))
        self._clock = clock
        self._entries: dict[str, tuple[int, float]] = {}
        self._lock = Lock()

    @staticmethod
    def _key(path: Path | str) -> str:
        # As the database compares paths, never resolved on disk (design 2026-12-08): a write suppresses each
        # indexed path of the file it writes, so an event under any of them matches without a disk lookup.
        return local_path_key(path)

    @contextmanager
    def suppress(self, paths: Iterable[Path | str]) -> Iterator[None]:
        keys = tuple(dict.fromkeys(self._key(path) for path in paths))
        with self._lock:
            now = self._clock()
            for key in keys:
                active, expires_at = self._entries.get(key, (0, now))
                self._entries[key] = (active + 1, expires_at)
        failed = True
        try:
            yield
            failed = False
        finally:
            with self._lock:
                # A failed write left nothing of the app's to hide: it adds no grace, so the next change to that
                # file (the user putting it back) reaches the watcher (FTC-TAGS-008). An earlier write's grace stays.
                now = self._clock()
                for key in keys:
                    active, previous_expiry = self._entries.get(key, (1, now))
                    active = max(0, active - 1)
                    expires_at = previous_expiry if failed else now + self._grace_seconds
                    if failed and not active and expires_at <= now:
                        self._entries.pop(key, None)
                    else:
                        self._entries[key] = (active, expires_at)

    def contains(self, path: Path | str) -> bool:
        key = self._key(path)
        with self._lock:
            now = self._clock()
            expired = [
                entry_key
                for entry_key, (active, expires_at) in self._entries.items()
                if active <= 0 and expires_at < now
            ]
            for entry_key in expired:
                self._entries.pop(entry_key, None)
            entry = self._entries.get(key)
            if entry is None:
                return False
            active, expires_at = entry
            return active > 0 or expires_at >= now


library_watch_suppression = LibraryWatchSuppression()


def suppress_library_watch_events(paths: Iterable[Path | str]):
    return library_watch_suppression.suppress(paths)


def is_library_watch_event_suppressed(path: Path | str) -> bool:
    return library_watch_suppression.contains(path)
