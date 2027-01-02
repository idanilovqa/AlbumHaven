"""Check library folders against their stored rows when the change journal cannot say what changed.

Owner decision 2026-12-09: the watcher never starts a full library scan on its own. When a drive's
change journal is lost, wrapped or reports more changed library folders than the catch-up handles,
this check runs instead, in the background and at low priority:

1. ``walk``: each root's folders, in a fixed order, a few album folders per batch. A folder whose
   media files' sizes and modification times (read from the folder listing, no file is opened)
   differ from its stored rows, or which has no stored rows, is re-read through the watcher's
   targeted reconciliation; nothing else is read.
2. ``missing``: the root's stored folders, by key, a batch at a time. A folder no longer on disk is
   reconciled as deleted.

Requests, the running roots, the phase, the cursor and the progress are one Postgres row, written
after every batch, so a restart resumes where the check stopped. A request made while a check runs
starts another check of those roots after it. One worker thread runs every check, so only one runs
at a time; it steps aside for requests between batches and waits for a running Full Rescan.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread

from music_app.services import foreground_requests
from music_app.services.app_logging import log_app_message
from music_app.services.folders_left_out import FoldersLeftOut

FOLDERS_PER_BATCH = 50
WALK = "walk"
MISSING = "missing"
_RETRY_SECONDS = 60.0
_SCAN_POLL_SECONDS = 5.0


class FolderCheckDeferred(RuntimeError):
    """The reconciliation yielded to a Full Rescan; the batch runs again after it."""


@dataclass(frozen=True)
class FolderCheckState:
    """The persisted row: requested roots waiting for a check, and the check in progress."""

    requested_root_ids: frozenset[str] = frozenset()
    running_root_ids: tuple[str, ...] = ()
    root_id: str = ""
    phase: str = ""
    # walk: the last checked folder's path relative to its root ("" for the root itself);
    # missing: the last checked stored folder key. None before the phase's first batch.
    cursor: str | None = None
    processed: int = 0
    total: int = 0


@dataclass(frozen=True)
class _DiskFolder:
    path: Path
    key: tuple[str, ...]
    # normcase(path) -> (size, mtime) of the supported media files directly in the folder.
    files: Mapping[str, tuple[int, float]]
    file_paths: Mapping[str, Path]


def _album_folders_after(
    root: Path, after: tuple[str, ...] | None, supported: frozenset[str],
    left_out: FoldersLeftOut = FoldersLeftOut(),
) -> Iterator[_DiskFolder]:
    """Folders holding supported media under ``root``, in pre-order with siblings sorted by their
    case-folded name (so in the order of their keys), after the folder keyed ``after``.

    A subtree wholly before ``after`` is never listed: resuming lists only the folders on the way
    to it. Junctions are walked as the scanner walks them (``is_dir(follow_symlinks=False)``), and a folder
    ``left_out`` is not listed, as the scanner does not list it."""
    pending: list[tuple[tuple[str, ...], Path]] = [((), root)]
    while pending:
        key, path = pending.pop()
        try:
            with os.scandir(path) as listing:
                entries = list(listing)
        except OSError:
            continue  # unreadable now: checked again next time, never reported as deleted
        if after is None or key > after:
            files: dict[str, tuple[int, float]] = {}
            file_paths: dict[str, Path] = {}
            for entry in entries:
                if Path(entry.name).suffix.casefold() in supported and entry.is_file():
                    stat = entry.stat()
                    name = os.path.normcase(entry.path)
                    files[name] = (int(stat.st_size), float(stat.st_mtime))
                    file_paths[name] = Path(entry.path)
            if files:
                yield _DiskFolder(path, key, files, file_paths)
        children = sorted(
            ((*key, os.path.normcase(entry.name)), Path(entry.path))
            for entry in entries
            if entry.is_dir(follow_symlinks=False) and not left_out.covers(entry.path)
        )
        for child_key, child_path in reversed(children):
            if after is None or child_key > after or after[: len(child_key)] == child_key:
                pending.append((child_key, child_path))


def _cursor_key(cursor: str | None) -> tuple[str, ...] | None:
    if cursor is None:
        return None
    return tuple(cursor.split(os.sep)) if cursor else ()


class LibraryFolderCheck:
    def __init__(
        self,
        *,
        repository,
        roots_provider: Callable[[], Iterable[Mapping[str, object]]],
        reconcile: Callable[..., None],
        supported_extensions: Iterable[str],
        progress: dict[str, object],
        logger,
        scan_in_progress: Callable[[], bool] = lambda: False,
        ready: Callable[[], bool] = lambda: True,
        batch_size: int = FOLDERS_PER_BATCH,
    ) -> None:
        self._repository = repository
        self._roots_provider = roots_provider
        self._reconcile = reconcile
        self._supported = frozenset(str(ext).casefold() for ext in supported_extensions)
        self._progress = progress
        self._logger = logger
        self._scan_in_progress = scan_in_progress
        self._ready = ready
        self._batch_size = max(1, int(batch_size))
        self._left_out = FoldersLeftOut()
        self._stop = Event()
        self._wake = Event()
        self._thread: Thread | None = None
        # (root id, walked root, last folder key, the walk) of the walk in progress.
        self._walk: tuple[str, Path, tuple[str, ...] | None, Iterator[_DiskFolder]] | None = None

    # -- the catch-up's entry point -------------------------------------------------------

    def request(self, root_ids: frozenset[str]) -> bool:
        """Persist a check of these roots and wake the worker. Never reads the library."""
        if not root_ids:
            return False
        self._repository.request(sorted(root_ids))
        self._wake.set()
        return True

    # -- the worker -------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = Thread(target=self._run, name="albumhaven-library-folder-check", daemon=True)
        self._thread.start()

    def stop(self, *, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread.ident is not None:
            thread.join(timeout)

    def _run(self) -> None:
        while not self._ready():
            if self._stop.wait(_SCAN_POLL_SECONDS):
                return
        while not self._stop.is_set():
            self._wake.clear()
            try:
                while not self._stop.is_set():
                    # A Full Rescan reads every root anyway; the check resumes after it.
                    while self._scan_in_progress() and not self._stop.wait(_SCAN_POLL_SECONDS):
                        pass
                    if not self.run_batch():
                        break
                    foreground_requests.wait_between_requests(self._stop)
            except FolderCheckDeferred:
                continue
            except Exception:
                self._logger.exception("Library folder check failed; it resumes from its checkpoint.")
                if self._stop.wait(_RETRY_SECONDS):
                    return
                continue
            self._wake.wait()

    def run_batch(self) -> bool:
        """Run one batch of the requested or running check; False when there is nothing to do."""
        state = self._repository.load()
        if not state.running_root_ids:
            if not state.requested_root_ids:
                self._report_progress(None)
                return False
            state = self._begin(state)
        root_definitions = list(self._roots_provider())
        roots = {
            str(root.get("id") or ""): Path(str(root.get("path") or ""))
            for root in root_definitions
        }
        self._left_out = FoldersLeftOut.of_roots(root_definitions)
        root_path = roots.get(state.root_id)
        if root_path is None or not root_path.is_dir():
            # Removed from the settings, or unreadable (a disconnected drive): its stored rows are
            # never treated as deleted here. A later request checks it again.
            self._logger.warning("Library folder check skipped root %s: not readable.", state.root_id)
            state = self._next_root(state)
        elif state.phase == WALK:
            state = self._walk_batch(state, root_path.resolve(strict=False))
        else:
            state = self._missing_batch(state)
        if state.running_root_ids:
            self._repository.save_progress(state)
        else:
            self._repository.finish()
            self._logger.info("Library folder check finished checked=%s", state.processed)
        self._report_progress(state if state.running_root_ids else None)
        return True

    def _begin(self, state: FolderCheckState) -> FolderCheckState:
        root_ids = tuple(sorted(state.requested_root_ids))
        stored_folders = self._repository.count_stored_folders(root_ids)
        # Progress counts each folder twice: once listed on disk (walk), once looked up (missing).
        state = FolderCheckState(
            running_root_ids=root_ids, root_id=root_ids[0], phase=WALK, cursor=None, total=2 * stored_folders,
        )
        self._repository.begin(state)
        log_app_message(
            self._logger, "Library folder check started", roots=list(root_ids), stored_folders=stored_folders,
        )
        return state

    def _next_root(self, state: FolderCheckState) -> FolderCheckState:
        index = state.running_root_ids.index(state.root_id) + 1
        if index >= len(state.running_root_ids):
            return FolderCheckState(processed=state.processed, total=state.total)
        return FolderCheckState(
            running_root_ids=state.running_root_ids, root_id=state.running_root_ids[index],
            phase=WALK, processed=state.processed, total=state.total,
        )

    def _walk_batch(self, state: FolderCheckState, root: Path) -> FolderCheckState:
        # The walk continues across batches; only a new process (or another check) starts one
        # from the stored cursor, listing just the folders on the way to it.
        after = _cursor_key(state.cursor)
        if self._walk is None or self._walk[:3] != (state.root_id, root, after):
            self._walk = (state.root_id, root, after,
                          _album_folders_after(root, after, self._supported, self._left_out))
        walk = self._walk[3]
        folders: list[_DiskFolder] = []
        for folder in walk:
            folders.append(folder)
            if len(folders) >= self._batch_size:
                break
        self._walk = (state.root_id, root, folders[-1].key, walk) if folders else None
        if not folders:
            return FolderCheckState(
                running_root_ids=state.running_root_ids, root_id=state.root_id, phase=MISSING,
                processed=state.processed, total=state.total,
            )
        stored = self._repository.stored_files(state.root_id, [str(folder.path) for folder in folders])
        paths: set[Path] = set()
        deleted: set[Path] = set()
        for folder in folders:
            rows = {
                os.path.normcase(path): signature
                for path, signature in stored.get(str(folder.path), {}).items()
            }
            if rows == folder.files:
                continue
            paths.update(path for name, path in folder.file_paths.items() if rows.get(name) != folder.files[name])
            deleted.update(
                Path(original)
                for original in stored.get(str(folder.path), {})
                if os.path.normcase(original) not in folder.files
            )
        if paths or deleted:
            self._reconcile(state.root_id, paths=frozenset(paths), deleted_paths=frozenset(deleted),
                            deleted_subtrees=frozenset())
        return FolderCheckState(
            running_root_ids=state.running_root_ids, root_id=state.root_id, phase=WALK,
            cursor=os.sep.join(folders[-1].key), processed=state.processed + len(folders), total=state.total,
        )

    def _missing_batch(self, state: FolderCheckState) -> FolderCheckState:
        stored = self._repository.stored_folders_after(state.root_id, state.cursor, self._batch_size)
        if not stored:
            return self._next_root(state)
        gone = frozenset(Path(folder) for _key, folder in stored if not os.path.isdir(folder))
        if gone:
            self._reconcile(state.root_id, paths=frozenset(), deleted_paths=frozenset(), deleted_subtrees=gone)
        return FolderCheckState(
            running_root_ids=state.running_root_ids, root_id=state.root_id, phase=MISSING,
            cursor=stored[-1][0], processed=state.processed + len(stored), total=state.total,
        )

    def _report_progress(self, state: FolderCheckState | None) -> None:
        # One update per batch: in the worker it is announced to web as one message (background-worker slice 5).
        self._progress.update({
            "folder_check_in_progress": state is not None,
            "folder_check_phase": state.phase if state is not None else "",
            "folder_check_processed": min(state.processed, state.total) if state else 0,
            "folder_check_total": state.total if state is not None else 0,
        })
