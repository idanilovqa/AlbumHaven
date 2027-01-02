"""Catch up on library changes the watcher missed, from each drive's change journal.

Owner decision 2026-12-04 (internal design 2026-12-04-watcher-supervisor-and-change-journal-
catch-up): the catch-up runs at startup, after every watcher restart and every 15 minutes.
It never rescans the library on its own (owner, 2026-12-09): changed album folders go through
the watcher's targeted reconciliation, and a folder holding other folders (an artist folder or a
root) only for the tracks directly in it. Only changes inside the library roots count: the journal
reader drops the rest of the drive before it counts. An uncertain or lost journal, or more changed
library folders than the reader's limit, starts the background folder check for that drive's
roots, which re-reads only folders whose files' sizes or times differ from their stored rows; a
drive without a readable journal (C: without elevation) gets a whole-root reconciliation, but only
at startup and after a watcher restart.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, thread_time

from music_app.services.app_logging import log_app_message
from music_app.services.catch_up_progress import CatchUpProgress
from music_app.services.folders_left_out import FoldersLeftOut
from music_app.services.foreground_requests import counting_steps_aside
from music_app.services.library_watch_supervisor import LibraryCatchUpStopped
from music_app.services.ntfs_change_journal import (
    ChangeJournalUnavailable,
    JournalCursor,
    LibraryScope,
    VolumeChangeJournal,
    volume_key,
)

# Journal problems the folder check repairs; anything else means the drive has no usable journal.
_FOLDER_CHECK_REASONS = frozenset({"journal_reset", "history_lost", "too_many_changes", "read_failed"})
_FOLDERS_PER_RECONCILIATION = 100


@dataclass
class CatchUpReport:
    reconciled_folders: int = 0
    first_reads: list[str] = field(default_factory=list)
    # Drive -> why its journal could not be trusted; its roots go to the folder check.
    folder_check_reasons: dict[str, str] = field(default_factory=dict)
    folder_check_root_ids: list[str] = field(default_factory=list)
    whole_root_ids: list[str] = field(default_factory=list)
    journal_less: dict[str, str] = field(default_factory=dict)
    records_read: int = 0
    library_records: int = 0
    looked_up_folders: int = 0
    journal_ms: float = 0.0
    look_up_ms: float = 0.0

    @property
    def folder_check_needed(self) -> bool:
        return bool(self.folder_check_reasons)


class LibraryChangeCatchUp:
    def __init__(
        self,
        *,
        roots_provider: Callable[[], Iterable[Mapping[str, object]]],
        load_checkpoints: Callable[[], Mapping[str, JournalCursor]],
        save_checkpoint: Callable[[str, JournalCursor], None],
        reconcile: Callable[[str, frozenset[Path], frozenset[Path]], None],
        supported_extensions: Iterable[str],
        reconcile_whole_roots: Callable[[frozenset[str]], None],
        start_folder_check: Callable[[frozenset[str]], bool],
        logger,
        open_journal: Callable[[str], VolumeChangeJournal] = VolumeChangeJournal,
        platform: str = sys.platform,
        progress: Callable[..., CatchUpProgress] = CatchUpProgress,
        # The supervisor's stop. Asked before each unit of work: a drive's journal, a batch of folders, the whole roots.
        stopping: Callable[[], bool] = lambda: False,
    ) -> None:
        self._roots_provider = roots_provider
        self._load_checkpoints = load_checkpoints
        self._save_checkpoint = save_checkpoint
        self._reconcile = reconcile
        self._supported_extensions = {str(ext).casefold() for ext in supported_extensions}
        self._reconcile_whole_roots = reconcile_whole_roots
        self._start_folder_check = start_folder_check
        self._logger = logger
        self._open_journal = open_journal
        self._platform = platform
        self._progress = progress
        self._stopping = stopping

    def run(self, *, include_journal_less_roots: bool) -> CatchUpReport:
        if self._platform != "win32":
            # Other platforms have no change journal and no live watcher to catch up for.
            return CatchUpReport()
        with counting_steps_aside() as stepped_aside, self._progress(
            self._logger, stepped_aside=stepped_aside,
        ) as progress:
            return self._run(progress, include_journal_less_roots=include_journal_less_roots)

    def _end_if_stopping(self) -> None:
        if self._stopping():
            raise LibraryCatchUpStopped()

    def _run(self, progress: CatchUpProgress, *, include_journal_less_roots: bool) -> CatchUpReport:
        report = CatchUpReport()
        progress.phase("journal")
        root_definitions = list(self._roots_provider())
        roots = [
            (str(root.get("id") or ""), Path(str(root.get("path") or "")))
            for root in root_definitions
        ]
        roots = [(root_id, path) for root_id, path in roots if root_id and str(path)]
        # A change inside a folder left out is no library change: it is neither looked up nor reconciled.
        left_out = FoldersLeftOut.of_roots(root_definitions)
        # Every pass logs one INFO line when it ends, with how long it ran (owner, 2026-12-10), so a pass that
        # only read the journal is visible next to the requests it ran beside. A pass runs once at startup,
        # then every 15 minutes and after a watcher restart: one line per pass.
        started, started_cpu = monotonic(), thread_time()
        roots_by_volume: dict[str, list[tuple[str, Path]]] = {}
        for root_id, path in roots:
            roots_by_volume.setdefault(volume_key(path), []).append((root_id, path))
        checkpoints = dict(self._load_checkpoints())
        pending_saves: dict[str, JournalCursor] = {}
        check_root_ids: set[str] = set()

        def fall_back(volume: str, reason: str, cursor: JournalCursor, volume_roots) -> None:
            report.folder_check_reasons[volume] = reason
            check_root_ids.update(root_id for root_id, _ in volume_roots)
            pending_saves[volume] = cursor

        for volume, volume_roots in sorted(roots_by_volume.items()):
            self._end_if_stopping()
            if not volume:
                report.journal_less.update({root_id: "no_volume" for root_id, _ in volume_roots})
                continue
            # The journal names final paths: a root reached through a junction is matched where
            # it really is, as Path.resolve and the scanner see it, and mapped back afterwards.
            resolved_roots = [(root_id, path, path.resolve(strict=False)) for root_id, path in volume_roots]
            journal_started = monotonic()
            try:
                with self._open_journal(volume) as journal:
                    saved = checkpoints.get(volume)
                    if saved is None:
                        # Nothing is known before this point: record it, infer nothing.
                        pending_saves[volume] = journal.cursor()
                        report.first_reads.append(volume)
                        continue
                    try:
                        changed = journal.changed_folders(
                            saved, LibraryScope(resolved for _, _, resolved in resolved_roots),
                        )
                    except ChangeJournalUnavailable as error:
                        if error.reason not in _FOLDER_CHECK_REASONS:
                            raise
                        fall_back(volume, error.reason, journal.cursor(), volume_roots)
                        continue
            except ChangeJournalUnavailable as error:
                report.journal_less.update({root_id: error.reason for root_id, _ in volume_roots})
                continue
            finally:
                report.journal_ms += (monotonic() - journal_started) * 1000
            report.records_read += changed.records_read
            report.library_records += changed.library_records
            if changed.uncertain:
                fall_back(volume, "folder_moved_or_deleted", changed.cursor, volume_roots)
                continue
            removals = {_as_configured(folder, resolved_roots) for folder in changed.folders_with_removals}
            folders = {_as_configured(folder, resolved_roots) for folder in changed.folders}
            if left_out:
                removals = {folder for folder in removals if not left_out.covers(folder)}
                folders = {folder for folder in folders if not left_out.covers(folder)}
            look_up_started = monotonic()
            plans = {
                root_id: [self._plan(folder, folder in removals) for folder in root_folders]
                for root_id, root_folders in _folders_by_root(folders, volume_roots).items()
            }
            report.look_up_ms += (monotonic() - look_up_started) * 1000
            report.looked_up_folders += sum(map(len, plans.values()))
            if any(plan is None for root_plans in plans.values() for plan in root_plans):
                fall_back(volume, "file_left_a_folder_of_folders", changed.cursor, volume_roots)
                continue
            for root_id, root_plans in plans.items():
                albums = sorted(
                    (folder for kind, folder in root_plans if kind == "album"),
                    key=lambda path: str(path).casefold(),
                )
                for start in range(0, len(albums), _FOLDERS_PER_RECONCILIATION):
                    batch = frozenset(albums[start:start + _FOLDERS_PER_RECONCILIATION])
                    self._end_if_stopping()
                    self._reconcile(root_id, batch, batch)
                    report.reconciled_folders += len(batch)
                loose = frozenset(
                    path for kind, files in root_plans if kind == "files" for path in files
                )
                if loose:
                    self._end_if_stopping()
                    self._reconcile(root_id, loose, frozenset())
                    report.reconciled_folders += sum(1 for kind, _ in root_plans if kind == "files")
            pending_saves[volume] = changed.cursor
        # Past this check the pass only requests the folder check, reconciles the whole roots (which ask for the
        # stop themselves) and saves its checkpoints: a stop before it leaves all of that to the next start.
        self._end_if_stopping()
        folder_check_started = None
        if check_root_ids:
            progress.phase("folder check")
            # Requested (and persisted) before the checkpoints move past the changes it covers.
            report.folder_check_root_ids = sorted(check_root_ids)
            folder_check_started = self._start_folder_check(frozenset(check_root_ids))
        if include_journal_less_roots and report.journal_less:
            report.whole_root_ids = sorted(report.journal_less)
            progress.phase("whole roots")
            self._reconcile_whole_roots(frozenset(report.whole_root_ids))
        progress.phase("save checkpoints")
        for volume, cursor in pending_saves.items():
            self._save_checkpoint(volume, cursor)
        log_app_message(
            self._logger, "Library change catch-up finished", level="info",
            elapsed_ms=round((monotonic() - started) * 1000, 1),
            cpu_ms=round((thread_time() - started_cpu) * 1000, 1),
            stepped_aside_ms=round(progress.stepped_aside() * 1000, 1),
            journal_ms=round(report.journal_ms, 1), look_up_ms=round(report.look_up_ms, 1),
            looked_up_folders=report.looked_up_folders,
            records=report.records_read, library_records=report.library_records,
            folders=report.reconciled_folders, fell_back=report.folder_check_needed,
            fallback_reasons=report.folder_check_reasons, folder_check_started=folder_check_started,
            first_reads=report.first_reads, whole_roots=report.whole_root_ids,
            journal_less=report.journal_less,
        )
        return report

    def _plan(self, folder: Path, has_removals: bool):
        """("album", folder) for a folder of tracks (disc folders allowed); for a folder of
        folders, ("files", its own tracks), or None when a file left it (names unknown)."""
        from music_app.services.library import _DISC_FOLDER_RE

        try:
            with os.scandir(folder) as entries:
                children = list(entries)
        except OSError:
            return None
        if not any(
            child.is_dir(follow_symlinks=False) and not _DISC_FOLDER_RE.search(child.name)
            for child in children
        ):
            return ("album", folder)
        if has_removals:
            return None
        return ("files", tuple(
            Path(child.path) for child in children
            if child.is_file(follow_symlinks=False)
            and Path(child.name).suffix.casefold() in self._supported_extensions
        ))


def _as_configured(folder: Path, roots: list[tuple[str, Path, Path]]) -> Path:
    """A journal folder under a root's resolved path, as the same folder under the root's
    configured path (they differ when the root is reached through a junction)."""
    parts = folder.parts
    for _root_id, configured, resolved in roots:
        depth = len(resolved.parts)
        if configured != resolved and [os.path.normcase(part) for part in parts[:depth]] == [
            os.path.normcase(part) for part in resolved.parts
        ]:
            return configured.joinpath(*parts[depth:])
    return folder


def _folders_by_root(
    folders: Iterable[Path], roots: list[tuple[str, Path]],
) -> dict[str, set[Path]]:
    """Each changed folder under its innermost configured root; others are dropped."""
    keyed_roots = sorted(
        ((root_id, os.path.normcase(str(path)).rstrip("\\/")) for root_id, path in roots),
        key=lambda item: len(item[1]),
        reverse=True,
    )
    matched: dict[str, set[Path]] = {}
    for folder in folders:
        key = os.path.normcase(str(folder)).rstrip("\\/")
        for root_id, root_key in keyed_roots:
            if key == root_key or key.startswith(root_key + "\\") or key.startswith(root_key + "/"):
                matched.setdefault(root_id, set()).add(folder)
                break
    return matched
