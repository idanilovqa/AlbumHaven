"""Targeted media parsing and Postgres inventory publication."""

from __future__ import annotations

import logging

from collections.abc import Callable, Iterable, Iterator, Mapping, Set as AbstractSet
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from functools import partial
import os
from pathlib import Path
import stat
from time import perf_counter
from threading import Event, Lock
from typing import Any

from music_app.services import foreground_requests
from music_app.services.library_event_coordinator import _stat_signature
from music_app.services.library_indexing import discover_cue_sources, enrich_library_file_entry
from music_app.services.folder_file_counts import FolderReading, utc_now
from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers
from music_app.services.generated_preview_storage import is_in_app_artifact_directory
from music_app.services.library_roots import get_library_roots
from music_app.services.library_trash import is_trash_folder
from music_app.services.metadata import entry_awaits_cue_album_tags, known_cue_sheets, read_metadata_for_file
from music_app.services.save_tasks import structural_tag_edit_resource_keys


_DEFAULT_PUBLICATION_GUARD = object()


@dataclass(frozen=True, slots=True)
class TargetedReconciliationResult:
    revision: int
    affected_album_keys: tuple[str, ...]
    health: str = "healthy"
    active_track_paths: tuple[str, ...] = ()
    new_track_paths: tuple[str, ...] = ()
    # True when active_track_paths names every file the mutation touched
    # (no deletions or moves), so projections may be patched by those paths.
    paths_complete: bool = False
    # Milliseconds per step of this pass (read, persist and its stages, after-commit), for timing logs.
    timings: tuple[tuple[str, float], ...] = field(default=(), compare=False)
    # Counts for the line a whole root's catch-up logs.
    files: tuple[tuple[str, int], ...] = field(default=(), compare=False)


class TargetedLibraryReconciler:
    """Parse only event-selected media and publish one atomic mutation."""

    def __init__(
        self,
        config: dict[str, object],
        *,
        repository: Any,
        root_definitions: Iterable[dict[str, object]] | None = None,
        metadata_reader: Callable[[Path], dict[str, object]] = read_metadata_for_file,
        exception_overrides: dict[str, object] | None = None,
        exception_overrides_provider: (
            Callable[[], dict[str, object]] | None
        ) = None,
        after_commit: Callable[[TargetedReconciliationResult], object] | None = None,
        reservation_acquirer: Callable[[set[str]], object] | None = None,
        publication_guard: Callable | None = None,
        prepare_stable_file: Callable[
            [Path, tuple[int, int], Callable[[], bool]], None
        ] | None = None,
        stat_path: Callable[[Path], object] | None = None,
        wait: Callable[[float], object] | None = None,
        max_stable_attempts: int = 4,
        stable_sample_interval: float = 0.1,
        folder_file_counts: Any = None,
    ) -> None:
        """``folder_file_counts`` (a ``FolderFileCountStore``) keeps the stored folder file counts the Delete
        dialog of a duplicate copy reads, from each request's own file events and the folders it walks anyway."""
        self._config = config
        self._folder_file_counts = folder_file_counts
        self._repository = repository
        self._roots = tuple(root_definitions or get_library_roots(config))
        self._roots_lock = Lock()
        self._metadata_reader = metadata_reader
        self._exception_overrides = dict(exception_overrides or {})
        self._exception_overrides_provider = exception_overrides_provider
        self._after_commit = after_commit
        self._reservation_acquirer = reservation_acquirer
        self._publication_guard = publication_guard
        self._stop_event = Event()
        self._prepare_stable_file = prepare_stable_file
        self._stat_path = stat_path or Path.stat
        self._wait = wait or self._stop_event.wait
        self._max_stable_attempts = max(2, int(max_stable_attempts))
        self._stable_sample_interval = max(0.0, float(stable_sample_interval))

    def stop(self) -> None:
        self._stop_event.set()

    def wait_for_stop(self, timeout: float) -> bool:
        return self._stop_event.wait(timeout)

    def replace_roots(self, roots: Iterable[dict[str, object]]) -> None:
        with self._roots_lock:
            self._roots = tuple(dict(root) for root in roots)

    def reconcile(
        self,
        request: object,
        *,
        root_healthy: bool = True,
        publication_guard: object = _DEFAULT_PUBLICATION_GUARD,
        reuse_unchanged_entries: bool = False,
        publish_unchanged: bool = True,
        publish_only_changes: bool = False,
        interrupted: Callable[[], bool] | None = None,
        require_stable_writes: bool = True,
    ) -> TargetedReconciliationResult:
        """``interrupted`` stops the read and publication with health "deferred".

        ``publish_unchanged=False`` (with ``reuse_unchanged_entries``; the worker's watcher, background-worker
        slice 5): when every file's stored size and mtime already match the disk and nothing was deleted or
        moved, nothing is published (health "unchanged"). The app's own saves publish before they release their
        media-write reservation. A pass that read such a file before that waits for the reservation and then finds
        the stored entry equal, so their watcher events end here.

        Files are listed without a reservation, and a file that has to be opened is read under one of its own album
        folder, so a save waits for the reading of its album at most. Then only what the pass will publish is
        reserved, with ``publish_only_changes`` the album folders that hold a difference, and looked at again: a file
        saved or changed since is read anew, so an older reading is never published.

        ``publish_only_changes=True`` (with ``reuse_unchanged_entries``, without moves; the catch-up of a whole
        root) hands over only the files whose entry differs from the stored one, its folder's cover included, and the
        stored files that are gone. The publication reads the other files of their albums itself, as for one watched
        file. Handing over a whole root rebuilt all of its albums under the inventory lock. An album folder with a file
        that is still being written, or cannot be read, is left out: the rest is published, and the health is
        "stable_write_unavailable", so the root stays due.

        ``require_stable_writes=False`` (a root added in Settings, owner 2026-12-01): no watcher event says
        its files are being written, so the stable-size sampling a watcher event needs is skipped."""
        from music_app.services.library import _track_album_container

        pass_started = perf_counter()
        if self._stop_event.is_set():
            return TargetedReconciliationResult(0, (), "cancelled")
        root_id = str(getattr(request, "root_id", "") or "").strip()
        with self._roots_lock:
            root_definitions = self._roots
        primary_root = self._root_by_id(root_id, root_definitions)
        if primary_root is None:
            return TargetedReconciliationResult(0, (), "invalid_path")
        # Each root is resolved once per pass, not once per path: a whole-root catch-up
        # otherwise made several filesystem calls per file for the root alone.
        resolved_roots: dict[int, Path] = {}

        def root_path(root: dict[str, object]) -> Path:
            if id(root) not in resolved_roots:
                resolved_roots[id(root)] = Path(str(root.get("path") or "")).resolve(strict=False)
            return resolved_roots[id(root)]

        def belongs(path: Path, root: dict[str, object]) -> bool:
            return _is_within(path, root_path(root))

        # A running scan re-reads every root, so preparing paths yields to it as reading does.
        def yields() -> bool:
            return interrupted is not None and interrupted()

        if yields():
            return TargetedReconciliationResult(0, (), "deferred")

        supported_extensions = {
            str(extension).casefold()
            for extension in self._config.get("SUPPORTED_EXTENSIONS", ())
        }
        cue_extensions = {
            str(extension).casefold()
            for extension in self._config.get("CUE_EXTENSIONS", {".cue"})
        }

        def is_supported_media(path: Path) -> bool:
            return not supported_extensions or path.suffix.casefold() in supported_extensions

        normalization_extensions = supported_extensions | {
            str(extension).casefold()
            for extension in self._config.get("IMAGE_EXTENSIONS", ())
        }
        # A root added in Settings (require_stable_writes false) reads its files as a scan does: no watcher
        # event says they are being written, so they are not prepared as incoming files either.
        prepare_stable_file = self._prepare_stable_file if require_stable_writes else None
        active_targets: list[tuple[Path, dict[str, object]]] = []
        cue_paths: dict[str, tuple[Path, dict[str, object]]] = {}
        normalization_paths: dict[str, Path] = {}
        event_directories: set[tuple[str, str]] = set()
        # The folders this pass walks anyway, counted as they are listed; no folder is listed for the counts.
        folder_reading = FolderReading() if self._folder_file_counts is not None else None

        def add_event_file(path: Path, root: dict[str, object]) -> None:
            if is_supported_media(path):
                active_targets.append((path, root))
            elif path.suffix.casefold() in cue_extensions:
                cue_paths[str(_library_path(path, root_path(root)))] = (path, root)
                active_targets.extend(
                    (media_path, root)
                    for media_path in self._supported_album_media(path.parent)
                    if belongs(media_path, root)
                )
            if (
                prepare_stable_file is not None
                and path.suffix.casefold() in normalization_extensions
            ):
                try:
                    key = str(_library_path(path, root_path(root)))
                except OSError:
                    if is_supported_media(path):
                        raise
                    logging.getLogger(__name__).warning(
                        "Unable to resolve an optional library image.", exc_info=True,
                    )
                    return
                normalization_paths.setdefault(key, path)

        def add_event_directory(path: Path, root: dict[str, object]) -> bool:
            """Add the folder's files; False when ``interrupted`` stopped the walk (the pass defers)."""
            # The caller has already placed the folder in the root; re-resolving it here costs a
            # filesystem call per event folder, and the files it adds are deduplicated by library path.
            key = (str(root.get("id") or ""), str(path))
            if key in event_directories:
                return True
            event_directories.add(key)
            extensions = set(
                normalization_extensions
                if prepare_stable_file is not None
                else supported_extensions
            )
            extensions |= cue_extensions
            descendants = self._supported_media_descendants(
                path, yields, extensions=extensions, folder_reading=folder_reading,
            )
            if descendants is None:
                return False
            for candidate in descendants:
                if yields():
                    return False
                if belongs(candidate, root):
                    add_event_file(candidate, root)
            return True

        requested_deleted_paths = tuple(
            Path(value) for value in getattr(request, "deleted_paths", ())
        )
        deleted_paths = tuple(
            path
            for path in requested_deleted_paths
            if is_supported_media(path)
        )
        deleted_cue_paths = tuple(
            path for path in requested_deleted_paths
            if path.suffix.casefold() in cue_extensions
        )
        deleted_subtrees = tuple(
            Path(path) for path in getattr(request, "deleted_subtrees", ())
        )
        preserved_subtrees = tuple(
            Path(path) for path in getattr(request, "preserved_subtrees", ())
        )
        moves = tuple(getattr(request, "moves", ()) or ())
        if not root_healthy and (deleted_paths or deleted_subtrees or moves):
            return TargetedReconciliationResult(0, (), "root_unhealthy")

        for path in getattr(request, "paths", ()) or ():
            candidate = Path(path)
            if not belongs(candidate, primary_root):
                return TargetedReconciliationResult(0, (), "invalid_path")
            if candidate.is_dir():
                if not add_event_directory(candidate, primary_root):
                    return TargetedReconciliationResult(0, (), "deferred")
            else:
                add_event_file(candidate, primary_root)
        if not all(belongs(path, primary_root) for path in deleted_paths):
            return TargetedReconciliationResult(0, (), "invalid_path")
        # A deleted CUE sheet outside the root is ignored, as before; nothing to re-evaluate.
        deleted_cue_paths = tuple(path for path in deleted_cue_paths if belongs(path, primary_root))
        if not all(belongs(path, primary_root) for path in deleted_subtrees):
            return TargetedReconciliationResult(0, (), "invalid_path")
        if not all(belongs(path, primary_root) for path in preserved_subtrees):
            return TargetedReconciliationResult(0, (), "invalid_path")
        for preserved_path in preserved_subtrees:
            # An overlap can be a single file inside a moved directory. Enumerate
            # the actual surviving media so missing children remain deletable.
            if preserved_path.is_file() and is_supported_media(preserved_path):
                active_targets.append((preserved_path, primary_root))
            else:
                descendants = self._supported_media_descendants(preserved_path, yields)
                if descendants is None:
                    return TargetedReconciliationResult(0, (), "deferred")
                for path in descendants:
                    if yields():
                        return TargetedReconciliationResult(0, (), "deferred")
                    if belongs(path, primary_root):
                        active_targets.append((path, primary_root))

        # Paths whose CUE sources a pass re-evaluates, by the root each was validated in.
        cue_changed_paths_by_root: dict[str, set[str]] = {
            root_id: {str(path) for path in (*deleted_cue_paths, *deleted_paths, *deleted_subtrees)},
        }
        normalized_moves: list[dict[str, object]] = []
        source_subtrees = {root_id: {str(path) for path in deleted_subtrees}}
        for move in moves:
            source = Path(getattr(move, "source"))
            destination = Path(getattr(move, "destination"))
            source_root_id = str(getattr(move, "source_root_id", root_id) or root_id)
            destination_root_id = str(
                getattr(move, "destination_root_id", root_id) or root_id
            )
            source_root = self._root_by_id(source_root_id, root_definitions)
            destination_root = self._root_by_id(destination_root_id, root_definitions)
            if (
                source_root is None
                or destination_root is None
                or not belongs(source, source_root)
                or not belongs(destination, destination_root)
            ):
                return TargetedReconciliationResult(0, (), "invalid_path")
            is_directory = bool(getattr(move, "is_directory", False))
            if is_directory:
                deleted_subtrees += (source,)
                source_subtrees.setdefault(source_root_id, set()).add(str(source))
                cue_changed_paths_by_root.setdefault(source_root_id, set()).add(str(source))
                if not add_event_directory(destination, destination_root):
                    return TargetedReconciliationResult(0, (), "deferred")
            else:
                if is_supported_media(source):
                    deleted_paths += (source,)
                    cue_changed_paths_by_root.setdefault(source_root_id, set()).add(str(source))
                add_event_file(destination, destination_root)
                if not is_supported_media(source) and not is_supported_media(destination):
                    continue
            normalized_moves.append(
                {
                    "source_path": str(source),
                    "destination_path": str(destination),
                    "source_root_id": source_root_id,
                    "destination_root_id": destination_root_id,
                    **({"is_directory": True} if is_directory else {}),
                }
            )

        if self._stop_event.is_set():
            return TargetedReconciliationResult(0, (), "cancelled")
        if self._folder_file_counts is not None:
            # Every changed folder, including one where only a cover, CUE sheet or other non-audio file changed.
            self._folder_file_counts.record_request(request, folder_reading)
        has_inventory_work = bool(
            active_targets or cue_paths or deleted_paths or deleted_cue_paths or deleted_subtrees or normalized_moves
        )
        if not has_inventory_work and not normalization_paths:
            return TargetedReconciliationResult(0, ())

        expanded_targets: list[tuple[Path, dict[str, object]]] = list(active_targets)
        album_folder_by_target: dict[str, Path] = {}
        affected_directories: dict[
            tuple[str, Path], tuple[Path, dict[str, object]]
        ] = {}
        for candidate, matched_root in active_targets:
            if yields():
                return TargetedReconciliationResult(0, (), "deferred")
            # Already resolved: the album folder of a resolved path, or the resolved root.
            album_directory = _album_directory(candidate, root_path(matched_root))
            album_folder_by_target[str(candidate)] = album_directory
            affected_directories.setdefault(
                (str(matched_root.get("id") or ""), album_directory),
                (album_directory, matched_root),
            )
        # Each listed folder's CUE sheets, so reading a file's CUE album tags lists no folder again.
        folder_cue_sheets: dict[str, tuple[Path, ...]] = {}
        for album_directory, matched_root in affected_directories.values():
            if yields():
                return TargetedReconciliationResult(0, (), "deferred")
            listed_cue_sheets: dict[str, tuple[Path, ...]] = {}
            for media_path in self._supported_album_media(
                album_directory, cue_extensions=cue_extensions, cue_sheets=listed_cue_sheets,
            ):
                if belongs(media_path, matched_root):
                    expanded_targets.append((media_path, matched_root))
                    album_folder_by_target.setdefault(str(media_path), album_directory)
            folder_cue_sheets.update(listed_cue_sheets)
            for cue_path in listed_cue_sheets.get(str(album_directory), ()):
                if belongs(cue_path, matched_root):
                    cue_paths.setdefault(
                        str(_library_path(cue_path, root_path(matched_root))), (cue_path, matched_root),
                    )
        active_targets = expanded_targets

        active_by_path: dict[str, tuple[Path, dict[str, object]]] = {}
        files_by_album_folder: dict[Path, set[str]] = {}
        album_folder_of_file: dict[str, Path] = {}
        for candidate, matched_root in active_targets:
            resolved = _library_path(candidate, root_path(matched_root))
            active_by_path[str(resolved)] = (resolved, matched_root)
            album_folder_of_file[str(resolved)] = album_folder_by_target[str(candidate)]
            files_by_album_folder.setdefault(album_folder_by_target[str(candidate)], set()).add(str(resolved))
        resolved_primary_root = root_path(primary_root)

        def album_folder(path: str) -> Path:
            """The album folder a file was listed for; for one that is not on disk, the folder it would be listed for."""
            folder = album_folder_of_file.get(path)
            if folder is None:
                folder = Path(_track_album_container(path))
                if not folder.is_relative_to(resolved_primary_root):
                    folder = resolved_primary_root
            return folder

        if yields():
            return TargetedReconciliationResult(0, (), "deferred")
        prepared_ms = (perf_counter() - pass_started) * 1000

        def stopped() -> TargetedReconciliationResult | None:
            if self._stop_event.is_set():
                return TargetedReconciliationResult(0, (), "cancelled")
            return TargetedReconciliationResult(0, (), "deferred") if yields() else None

        def album_files(paths: Iterable[str]) -> set[str]:
            """``paths`` and every file of their album folders: a folder's cover and albums come from all its files."""
            files = set(paths)
            for folder in {album_folder(path) for path in files}:
                files |= files_by_album_folder.get(folder, set())
            return files

        reserving = ExitStack()
        try:
            if require_stable_writes:
                disposition, stable_signatures = self._stable_targets_disposition(
                    {*active_by_path, *cue_paths}, optional_paths=normalization_paths,
                )
            else:
                disposition, stable_signatures = ("cancelled" if self._stop_event.is_set() else "ready"), {}
            left_out: set[str] = set()
            left_out_folders: set[Path] = set()

            def leave_out(unsettled: set[str]) -> None:
                """The albums of these files stay as they are stored, with their files that are gone: one of these can
                be such a file under its new name. What is known of the other albums is published."""
                left_out_folders.update(album_folder(path) for path in unsettled)
                left_out.update(album_files(unsettled) & active_by_path.keys())
                for path in left_out & active_by_path.keys():
                    del active_by_path[path]
                    active_entries.pop(path, None)

            active_entries: dict[str, dict[str, object]] = {}
            if disposition == "stable_write_unavailable" and publish_only_changes:
                unsettled = {
                    path for path in (*active_by_path, *cue_paths) if Path(path) not in stable_signatures}
                for path in unsettled & cue_paths.keys():
                    del cue_paths[path]
                removed = {path for path in unsettled if not os.path.lexists(path)}
                for path in removed & active_by_path.keys():
                    del active_by_path[path]
                leave_out(unsettled - removed)
                disposition = "ready"
            if disposition != "ready":
                return TargetedReconciliationResult(0, (), disposition)

            def prepare(paths: Iterable[str]) -> None:
                for key in sorted(paths, key=str.casefold):
                    signature = stable_signatures.get(Path(key))
                    if signature is None or self._stop_event.is_set():
                        continue
                    try:
                        prepare_stable_file(normalization_paths[key], signature, self._stop_event.is_set)
                    except Exception:
                        logging.getLogger(__name__).warning(
                            "Unable to prepare a stable library file.", exc_info=True,
                        )

            read_only: set[str] = set()
            if self._reservation_acquirer is not None:
                # An audio file changes only under a reservation, so a read-only one is cleared under this pass's.
                read_only = {path for path in normalization_paths if path in active_by_path and _is_read_only(Path(path))}
            prepare(normalization_paths if self._reservation_acquirer is None
                    else normalization_paths.keys() - active_by_path.keys())
            if self._stop_event.is_set():
                return TargetedReconciliationResult(0, (), "cancelled")
            if not has_inventory_work:
                return TargetedReconciliationResult(0, ())
            exception_overrides = (
                dict(self._exception_overrides_provider() or {})
                if self._exception_overrides_provider is not None
                else self._exception_overrides
            )
            gone = {str(path) for path in deleted_paths}
            reserved_paths: set[str] = set()
            if self._reservation_acquirer is not None and not (publish_only_changes or deleted_subtrees or normalized_moves):
                # A watcher event of one album folder reads and publishes the same files: one reservation serves both.
                reserved_paths = {*active_by_path, *gone}
                if len({album_folder(path) for path in reserved_paths}) > 1:
                    reserved_paths = set()
            reserved_from_the_start = bool(reserved_paths)
            if reserved_from_the_start:
                reserving.enter_context(self._reserved(reserved_paths))
            # Before the folders' covers are looked at: a cover saved later than this wins over them.
            load_cover_revision = getattr(self._repository, "load_cover_mutation_revision", None)
            cover_revision = (
                load_cover_revision() if self._reservation_acquirer is not None and callable(load_cover_revision) else None
            )
            # A whole-root catch-up re-reads only files whose size, mtime or
            # reader schema changed, exactly as a full scan does; on a slow
            # disk re-reading every tag kept catch-ups running for hours.
            stored_entries: dict[str, dict[str, object]]
            # A catch-up mostly publishes nothing, so it does not ask for chosen covers here: a publication then looks
            # for those of the few files it changes.
            stored_entries, touches_user_covers = (
                (self._repository.load_file_entries(set(active_by_path)), True) if publish_only_changes else
                self._repository.load_folder_entries(
                    set(active_by_path),
                    gone_paths={*map(str, deleted_paths), *(str(move["source_path"]) for move in normalized_moves)},
                    gone_folders=set().union(*source_subtrees.values()),
                )
                if reuse_unchanged_entries or self._reservation_acquirer is not None else ({}, True)
            )
            looked_at: dict[str, tuple[int, int] | None] = {}
            read_paths: set[str] = set()
            unread: set[str] = set()

            def read_folder(
                paths: set[str], reserve_folder: Callable[[], object], folder_cover_cache: dict, cover_metadata_cache: dict,
                *, reserved: bool,
            ) -> TargetedReconciliationResult | None:
                """The entries of one album folder's files. Windows does not rename a folder while a file in it is open,
                so one is opened only while the folder is reserved: the removal of a duplicate copy waits for it."""
                for key in sorted(paths, key=str.casefold):
                    if (ended := stopped()) is not None:
                        return ended
                    path, matched_root = active_by_path[key]
                    signature = None if reserved else stable_signatures.get(path)
                    entry = None
                    if reuse_unchanged_entries or signature is None:
                        found = _stat_or_none(path)
                        signature = None if found is None else _stat_signature(found)
                        if reuse_unchanged_entries:
                            entry = _unchanged_persisted_entry(stored_entries.get(key), found)
                    looked_at[key] = signature
                    if entry is not None and folder_cue_sheets.get(str(path.parent)) and entry_awaits_cue_album_tags(entry):
                        # An untagged image indexed before its CUE sheet takes the sheet's album and artist (CUE-ARTIST-01).
                        entry = None
                    if entry is None:
                        read_paths.add(key)
                        reserve_folder()
                        try:
                            with known_cue_sheets(folder_cue_sheets):
                                entry = self._metadata_reader(path)
                        except Exception:
                            if self._reservation_acquirer is None or (reserved and not publish_only_changes):
                                raise
                            # Another program may be writing it: read once more before the publication.
                            unread.add(key)
                            continue
                    else:
                        read_paths.discard(key)
                    active_entries[key] = enrich_library_file_entry(
                        entry,
                        path=path,
                        root_definition=matched_root,
                        image_extensions=set(self._config.get("IMAGE_EXTENSIONS") or set()),
                        exception_overrides=exception_overrides,
                        folder_cover_cache=folder_cover_cache,
                        cover_metadata_cache=cover_metadata_cache,
                        before_opening=reserve_folder,
                    )
                return None

            def read(paths: Iterable[str], *, reserved: bool) -> TargetedReconciliationResult | None:
                folder_cover_cache: dict[str, object] = {}
                cover_metadata_cache: dict[
                    str,
                    tuple[int | None, int | None, str | None, int | None, int | None],
                ] = {}
                paths = set(paths)
                for _folder, files in sorted(files_by_album_folder.items()):
                    if wanted := files & paths:
                        with self._reserved_once(() if reserved or reserved_from_the_start else files) as reserve_folder:
                            ended = read_folder(
                                wanted, reserve_folder, folder_cover_cache, cover_metadata_cache, reserved=reserved)
                        if ended is not None:
                            return ended
                clear_ambiguous_folder_covers(active_entries)
                return stopped()

            def only_unchanged_files() -> bool:
                return (
                    not publish_unchanged and reuse_unchanged_entries and not read_paths
                    and not deleted_paths and not deleted_subtrees and not normalized_moves
                )

            if (ended := read(active_by_path, reserved=False)) is not None:
                return ended
            if only_unchanged_files() and not read_only:
                return TargetedReconciliationResult(0, (), "unchanged")
            if publish_only_changes:
                gone.update(self._repository.load_subtree_files_to_mark_missing(
                    source_subtrees, active_by_path.keys() | left_out))
                gone = {path for path in gone if album_folder(path) not in left_out_folders}
                reserved_paths = album_files({
                    *gone, *read_only, *unread,
                    *(path for path, entry in active_entries.items() if entry != stored_entries.get(path)),
                })
            else:
                reserved_paths = {*active_by_path, *gone}
                for move in normalized_moves:
                    reserved_paths.update((str(move["source_path"]), str(move["destination_path"])))
                if self._reservation_acquirer is not None and deleted_subtrees:
                    reserved_paths.update(self._repository.load_targeted_subtree_track_paths(source_subtrees))
            read_ms = (perf_counter() - pass_started) * 1000
            reserved_at = perf_counter()
            if self._reservation_acquirer is not None and reserved_paths:
                if not reserved_from_the_start:
                    reserving.enter_context(self._reserved(reserved_paths))
                reserved_at = perf_counter()
                if (ended := stopped()) is not None:
                    return ended
                prepare(read_only)
                kept = reserved_paths & active_by_path.keys()
                latest = stored_entries if reserved_from_the_start else self._repository.load_file_entries(kept)
                changed_on_disk = {
                    path for path in kept
                    if path in unread or self._signature(Path(path)) != looked_at[path]
                }
                again = changed_on_disk | {path for path in kept if latest.get(path) != stored_entries.get(path)}
                stored_entries.update({path: latest.get(path) for path in kept})
                unread.clear()
                if again:
                    removed = {path for path in changed_on_disk if not os.path.lexists(path)}
                    gone |= removed
                    again = album_files(again) & active_by_path.keys() - removed
                    for path in removed:
                        del active_by_path[path]
                        active_entries.pop(path, None)
                    if require_stable_writes:
                        written = changed_on_disk - removed
                        disposition, stable = self._stable_targets_disposition(written)
                        if disposition == "stable_write_unavailable" and publish_only_changes:
                            leave_out({path for path in written if Path(path) not in stable})
                        elif disposition != "ready":
                            return TargetedReconciliationResult(0, (), disposition)
                    if (ended := read(again - left_out, reserved=True)) is not None:
                        return ended
                    leave_out(unread)
                    if left_out_folders:
                        gone = {path for path in gone if album_folder(path) not in left_out_folders}
                if only_unchanged_files():
                    return TargetedReconciliationResult(0, (), "unchanged")
            effective_publication_guard = (
                self._publication_guard
                if publication_guard is _DEFAULT_PUBLICATION_GUARD
                else publication_guard
            )
            from music_app.services.edit_tag_timings import collect_persistence_stages

            changes: dict[str, object] = {
                "active_file_entries": active_entries,
                "deleted_paths": tuple(sorted(gone)),
                "deleted_subtrees": tuple(dict.fromkeys(str(path) for path in deleted_subtrees)),
            }
            if publish_only_changes:
                spellings = {path.casefold() for path in active_entries}
                changes = {
                    "active_file_entries": {
                        path: active_entries[path] for path in reserved_paths & active_entries.keys()
                        if active_entries[path] != stored_entries.get(path)
                    },
                    "deleted_paths": tuple(sorted(gone)),
                    # A file the pass saw under another spelling was renamed; any other that exists now came back.
                    "still_deleted": lambda path: path.casefold() in spellings or not os.path.lexists(path),
                }
            if cover_revision is not None:
                # Covers, moves and a full scan take no reservation; what they stored since the reading wins.
                changes["expected_cover_mutation_revision"] = cover_revision
                changes["rebase_under_lock"] = partial(
                    _without_later_publications, changes["active_file_entries"], stored_entries)
            nothing_changed = publish_only_changes and not (changes["active_file_entries"] or gone)
            persist_started = perf_counter()
            with collect_persistence_stages() as persistence_stages:
              persisted = {} if nothing_changed else self._repository.persist_targeted_inventory_mutation(
                  root_id=root_id,
                  **changes,
                  moves=tuple(normalized_moves),
                  touches_user_covers=touches_user_covers,
                  caller="reconciliation",
                  **(
                      {"publication_guard": effective_publication_guard}
                      if effective_publication_guard is not None
                      else {}
                  ),
              )
            persist_ms = (perf_counter() - persist_started) * 1000
            identity_conflicts = list(persisted.get("identity_conflicts") or ())
            if identity_conflicts:
                from music_app.services.app_logging import log_app_event

                log_app_event(
                    self._config,
                    logging.getLogger("music_app"),
                    "Album identity conflict withheld from library publication",
                    level="warning",
                    history=True,
                    root_id=root_id,
                    conflicts=identity_conflicts,
                )
            cue_candidates_by_root: dict[str, list[object]] = {}
            discovery_paths_by_root: dict[int, list[Path]] = {}
            for cue_path, matched_root in cue_paths.values():
                discovery_paths_by_root.setdefault(id(matched_root), []).append(cue_path)
                cue_changed_paths_by_root.setdefault(str(matched_root.get("id") or ""), set()).add(str(cue_path))
            for path in active_entries:
                discovery_paths_by_root.setdefault(id(active_by_path[path][1]), []).append(Path(path))
            cue_metadata = active_entries
            if self._reservation_acquirer is not None:
                # A CUE program takes the sheet and the track lengths of files this pass may not hold: as stored now.
                beside_sheets = album_files({
                    *cue_paths, *(path for path, entry in active_entries.items() if entry.get("embedded_cue")),
                }) & active_entries.keys() - reserved_paths
                if beside_sheets:
                    cue_metadata = {**active_entries, **self._repository.load_file_entries(beside_sheets)}
            for candidate_root in root_definitions:
                discovery_paths = discovery_paths_by_root.get(id(candidate_root))
                if not discovery_paths:
                    continue
                candidate_root_id = str(candidate_root.get("id") or "")
                candidates = discover_cue_sources(
                    root_path(candidate_root),
                    discovery_paths,
                    metadata_by_path=cue_metadata,
                    supported_extensions=supported_extensions,
                    max_bytes=int(self._config.get("CUE_MAX_BYTES", 1024 * 1024)),
                    root_id=candidate_root_id,
                    root_is_resolved=True,
                )
                if candidates:
                    cue_candidates_by_root.setdefault(candidate_root_id, []).extend(candidates)
            cue_changed_paths_by_root = {key: paths for key, paths in cue_changed_paths_by_root.items() if paths}
            reconcile_cue_sources = getattr(self._repository, "reconcile_cue_sources", None)
            if callable(reconcile_cue_sources):
                for candidate_root_id in sorted(set(cue_candidates_by_root) | set(cue_changed_paths_by_root)):
                    reconcile_cue_sources(
                        root_id=candidate_root_id,
                        candidates=tuple(cue_candidates_by_root.get(candidate_root_id, ())),
                        changed_paths=tuple(sorted(cue_changed_paths_by_root.get(candidate_root_id, ()))),
                    )
            result = TargetedReconciliationResult(
                int(persisted.get("inventory_mutation_revision") or 0),
                tuple(
                    sorted(
                        {
                            str(key)
                            for key in persisted.get("affected_album_keys", ())
                            if str(key)
                        }
                    )
                ),
                active_track_paths=tuple(sorted(active_entries, key=str.casefold)),
                paths_complete=not (gone or deleted_subtrees or normalized_moves),
                new_track_paths=tuple(
                    sorted(
                        {
                            str(path)
                            for path in persisted.get("new_track_paths", ())
                            if str(path)
                        },
                        key=str.casefold,
                    )
                ),
            )
            after_commit_started = perf_counter()
            if self._after_commit is not None and result.revision:
                self._after_commit(result)
            return replace(result, health="stable_write_unavailable" if left_out else result.health, files=(
                ("listed", len(active_by_path)), ("read", len(read_paths)), ("reserved", len(reserved_paths)),
                ("left_out", len(left_out)),
            ), timings=(
                ("list_ms", round(prepared_ms, 1)), ("read_ms", round(read_ms - prepared_ms, 1)),
                ("reserve_wait_ms", round((reserved_at - pass_started) * 1000 - read_ms, 1)),
                ("reserved_ms", round((perf_counter() - reserved_at) * 1000, 1)),
                ("persist_ms", round(persist_ms, 1)),
                *((f"persist.{name}", round(value, 1)) for name, value in sorted(persistence_stages.items())),
                ("after_commit_ms", round((perf_counter() - after_commit_started) * 1000, 1)),
            ))
        except Exception as exc:
            from music_app.services.library_watch_health import LibraryRootUnhealthyError

            if isinstance(exc, LibraryRootUnhealthyError):
                return TargetedReconciliationResult(0, (), "root_unhealthy")
            raise
        finally:
            reserving.close()

    @contextmanager
    def _reserved_once(self, paths: Iterable[str]) -> Iterator[Callable[[], object]]:
        """A call that reserves ``paths`` (none: nothing), the first time it is made, until the block ends."""
        paths = set(paths) if self._reservation_acquirer is not None else set()
        with ExitStack() as held:
            def reserve() -> None:
                if paths:
                    held.enter_context(self._reserved(paths))
                    paths.clear()

            yield reserve

    @contextmanager
    def _reserved(self, paths: set[str]) -> Iterator[None]:
        """The files' media-write reservation. A save can wait for it, so nothing inside steps aside for requests."""
        reservation = self._reservation_acquirer(structural_tag_edit_resource_keys(None, paths))
        try:
            with foreground_requests.holding_a_lock():
                yield
        finally:
            release = getattr(reservation, "release", None)
            if callable(release):
                release()

    def _signature(self, path: Path) -> tuple[int, int] | None:
        try:
            return _stat_signature(self._stat_path(path))
        except OSError:
            return None

    def _stable_targets_disposition(
        self, paths: Iterable[str], *, optional_paths: Iterable[str] = (),
    ) -> tuple[str, dict[Path, tuple[int, int]]]:
        required = {Path(path) for path in paths}
        targets = tuple(sorted(
            required | {Path(path) for path in optional_paths},
            key=lambda path: str(path).casefold(),
        ))
        if not targets:
            return ("cancelled" if self._stop_event.is_set() else "ready"), {}
        previous: dict[Path, tuple[int, int]] = {}
        stable: dict[Path, tuple[int, int]] = {}
        for attempt in range(self._max_stable_attempts):
            current: dict[Path, tuple[int, int]] = {}
            for path in targets:
                if self._stop_event.is_set():
                    return "cancelled", {}
                try:
                    current[path] = _stat_signature(self._stat_path(path))
                except OSError:
                    # Required audio must remain a complete album snapshot.
                    # Optional images never veto inventory publication.
                    continue
            if self._stop_event.is_set():
                return "cancelled", {}
            stable = {
                path: signature for path, signature in current.items()
                if previous.get(path) == signature
            }
            if (required and required <= stable.keys()) or len(stable) == len(targets):
                return "ready", stable
            previous = current
            if attempt + 1 < self._max_stable_attempts:
                self._wait(self._stable_sample_interval)
        if self._stop_event.is_set():
            return "cancelled", {}
        return ("stable_write_unavailable" if required else "ready"), stable

    def _root_by_id(
        self,
        root_id: str,
        root_definitions: tuple[dict[str, object], ...] | None = None,
    ) -> dict[str, object] | None:
        return next(
            (
                root
                for root in (self._roots if root_definitions is None else root_definitions)
                if str(root.get("id") or "").strip() == root_id
            ),
            None,
        )

    def _supported_album_media(
        self,
        directory: Path,
        *,
        cue_extensions: AbstractSet[str] = frozenset(),
        cue_sheets: dict[str, tuple[Path, ...]] | None = None,
    ) -> tuple[Path, ...]:
        """The album's media, disc folders included. With ``cue_sheets``, the same single listing
        per folder also records each listed folder's CUE sheets there."""
        from music_app.services.library import _DISC_FOLDER_RE

        supported = {
            str(extension).casefold()
            for extension in self._config.get("SUPPORTED_EXTENSIONS", ())
        }
        if not supported or not directory.is_dir():
            return ()
        media_paths: list[Path] = []

        def list_folder(folder: Path, *, disc_folders: bool) -> None:
            sheets: list[Path] = []
            for candidate in folder.iterdir():
                suffix = candidate.suffix.casefold()
                if suffix in supported and candidate.is_file():
                    media_paths.append(candidate)
                elif suffix in cue_extensions and candidate.is_file():
                    sheets.append(candidate)
                elif disc_folders and candidate.is_dir() and _DISC_FOLDER_RE.search(candidate.name):
                    list_folder(candidate, disc_folders=False)
            if cue_sheets is not None:
                cue_sheets[str(folder)] = tuple(sheets)

        list_folder(directory, disc_folders=True)
        return tuple(media_paths)

    def _supported_media_descendants(
        self,
        directory: Path,
        interrupted: Callable[[], bool] | None = None,
        *,
        extensions: set[str] | None = None,
        folder_reading: FolderReading | None = None,
    ) -> tuple[Path, ...] | None:
        """Every supported media file under ``directory`` (or every file with one of ``extensions``);
        None once ``interrupted`` says so, never an empty result a caller could publish as the subtree's
        deletion. ``folder_reading`` receives the audio and other files of each folder listed, and the
        whole subtree once the walk finished."""
        audio_extensions = {
            str(extension).casefold()
            for extension in self._config.get("SUPPORTED_EXTENSIONS", ())
        }
        supported = extensions if extensions is not None else audio_extensions
        optional_extensions = supported - audio_extensions if audio_extensions else set()
        if not supported or not directory.is_dir():
            return ()
        paths: list[Path] = []
        pending = [directory]
        walk_started = utc_now()
        uncounted = False
        while pending:
            if self._stop_event.is_set():
                return ()
            # pathlib.rglob suppresses PermissionError and can make an unreadable
            # subtree appear empty. Publication requires complete enumeration.
            if interrupted is not None and interrupted():
                return None
            folder = pending.pop()
            listed_at = utc_now()
            audio = other = 0
            counted = folder_reading is not None
            try:
                listing = os.scandir(folder)
            except FileNotFoundError:
                # The preview move removes the app's own folders it empties, also while this walk runs. Any
                # other folder that is gone may be media on a drive that went away.
                if not is_in_app_artifact_directory(folder, directory):
                    raise
                continue
            with listing as entries:
                for entry in entries:
                    if self._stop_event.is_set():
                        return ()
                    if entry.is_dir(follow_symlinks=False):
                        if not is_trash_folder(entry.name):
                            pending.append(Path(entry.path))
                        continue
                    suffix = Path(entry.name).suffix.casefold()
                    if counted:
                        try:
                            if entry.is_file(follow_symlinks=False):
                                audio += suffix in audio_extensions
                                other += suffix not in audio_extensions
                        except OSError:
                            # Not counted: the folder keeps its stored counts and its subtree its rows.
                            counted = False
                            uncounted = True
                    if suffix in supported:
                        try:
                            is_file = entry.is_file()
                        except OSError:
                            if suffix not in optional_extensions:
                                raise
                            logging.getLogger(__name__).warning(
                                "Unable to inspect an optional library image.", exc_info=True,
                            )
                            continue
                        if is_file:
                            paths.append(Path(entry.path))
            if counted:
                folder_reading.counts[str(folder)] = (audio, other, listed_at)
        if folder_reading is not None and not uncounted:
            folder_reading.replaced[str(directory)] = walk_started
        return tuple(paths)


def _library_path(path: Path, resolved_root: Path) -> Path:
    """The path's place in the library: resolved, unless it reaches its media through a junction.

    A library folder that is a Windows junction onto another drive is in the library, as a scan
    walks it (FTC-LIBROOTS-021); resolving it would place its files on that drive instead. A
    symbolic link out of the root still resolves outside it and is never read."""
    resolved = path.resolve(strict=False)
    if _relative_to(resolved, resolved_root):
        return resolved
    absolute = Path(os.path.abspath(path))
    if not _relative_to(absolute, resolved_root):
        return resolved
    folders = [absolute, *absolute.parents][: len(absolute.relative_to(resolved_root).parts)]
    return absolute if any(_is_junction(folder) for folder in folders) else resolved


def _is_junction(path: Path) -> bool:
    try:
        reparse_tag = getattr(os.lstat(path), "st_reparse_tag", 0)
    except OSError:
        return False
    return reparse_tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)


def _relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _is_within(path: Path, resolved_root: Path) -> bool:
    try:
        return _relative_to(_library_path(path, resolved_root), resolved_root)
    except OSError:
        return False


def _album_directory(path: Path, resolved_root: Path) -> Path:
    from music_app.services.library import _track_album_container

    album_directory = _library_path(
        Path(_track_album_container(_library_path(path, resolved_root))), resolved_root,
    )
    try:
        album_directory.relative_to(resolved_root)
    except (OSError, ValueError):
        return resolved_root
    return album_directory


def _stat_or_none(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def _is_read_only(path: Path) -> bool:
    found = _stat_or_none(path)
    return found is not None and not found.st_mode & stat.S_IWRITE


def _without_later_publications(
    entries: Mapping[str, dict[str, object]],
    stored: Mapping[str, dict[str, object] | None],
    latest: Mapping[str, dict[str, object]],
) -> dict[str, dict[str, object]]:
    """Under the inventory lock: the entries but those a full scan stored a newer reading of, and those of files
    moved away, since ``stored`` was loaded; at equal file times, a tag saved since then wins. A file put back
    from a copy is older than its unchanged stored entry."""
    from music_app.services.scan_state import _published_entry_is_newer

    return {
        path: entry for path, entry in entries.items()
        if (latest.get(path) == stored.get(path)
            or not _published_entry_is_newer(latest.get(path), entry, stored.get(path)))
        and (path in latest or stored.get(path) is None or os.path.lexists(path))
    }


def _unchanged_persisted_entry(
    persisted: object, found: os.stat_result | None,
) -> dict[str, object] | None:
    from music_app.services.metadata import schema_upgrade_requires_file_read, upgrade_stored_file_entry

    if not isinstance(persisted, dict) or found is None:
        return None
    if (
        persisted.get("mtime") == found.st_mtime
        and persisted.get("size") == found.st_size
        and not schema_upgrade_requires_file_read(persisted)
    ):
        return upgrade_stored_file_entry(persisted)
    return None
