"""Catch up on library changes the watcher missed, from each drive's change journal.

Owner decision 2026-12-04 (internal design 2026-12-04-watcher-supervisor-and-change-journal-
catch-up): the catch-up runs at startup, after every watcher restart and every 15 minutes.
It never rescans the library on its own: changed album folders go through the watcher's
targeted reconciliation, and a folder holding other folders (an artist folder or a root) only
for the tracks directly in it; a folder moved or deleted inside or above a root, or a lost
journal, starts one quick scan, which skips unchanged files; a drive without a readable
journal (C: without elevation) gets a whole-root reconciliation, but only at startup and after
a watcher restart.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from music_app.services.ntfs_change_journal import (
    ChangeJournalUnavailable,
    JournalCursor,
    VolumeChangeJournal,
    volume_key,
)

# Journal problems a quick scan repairs; anything else means the drive has no usable journal.
_QUICK_SCAN_REASONS = frozenset({"journal_reset", "history_lost", "too_many_changes", "read_failed"})
_FOLDERS_PER_RECONCILIATION = 100


@dataclass
class CatchUpReport:
    reconciled_folders: int = 0
    first_reads: list[str] = field(default_factory=list)
    quick_scan_reasons: dict[str, str] = field(default_factory=dict)
    whole_root_ids: list[str] = field(default_factory=list)
    journal_less: dict[str, str] = field(default_factory=dict)

    @property
    def quick_scan_needed(self) -> bool:
        return bool(self.quick_scan_reasons)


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
        start_quick_scan: Callable[[], bool],
        logger,
        open_journal: Callable[[str], VolumeChangeJournal] = VolumeChangeJournal,
        platform: str = sys.platform,
    ) -> None:
        self._roots_provider = roots_provider
        self._load_checkpoints = load_checkpoints
        self._save_checkpoint = save_checkpoint
        self._reconcile = reconcile
        self._supported_extensions = {str(ext).casefold() for ext in supported_extensions}
        self._reconcile_whole_roots = reconcile_whole_roots
        self._start_quick_scan = start_quick_scan
        self._logger = logger
        self._open_journal = open_journal
        self._platform = platform

    def run(self, *, include_journal_less_roots: bool) -> CatchUpReport:
        report = CatchUpReport()
        if self._platform != "win32":
            # Other platforms have no change journal and no live watcher to catch up for.
            return report
        roots = [
            (str(root.get("id") or ""), Path(str(root.get("path") or "")))
            for root in self._roots_provider()
        ]
        roots = [(root_id, path) for root_id, path in roots if root_id and str(path)]
        roots_by_volume: dict[str, list[tuple[str, Path]]] = {}
        for root_id, path in roots:
            roots_by_volume.setdefault(volume_key(path), []).append((root_id, path))
        checkpoints = dict(self._load_checkpoints())
        pending_saves: dict[str, JournalCursor] = {}
        for volume, volume_roots in sorted(roots_by_volume.items()):
            if not volume:
                report.journal_less.update({root_id: "no_volume" for root_id, _ in volume_roots})
                continue
            try:
                with self._open_journal(volume) as journal:
                    saved = checkpoints.get(volume)
                    if saved is None:
                        # Nothing is known before this point: record it, infer nothing.
                        pending_saves[volume] = journal.cursor()
                        report.first_reads.append(volume)
                        continue
                    try:
                        changed = journal.changed_folders(saved, [path for _, path in volume_roots])
                    except ChangeJournalUnavailable as error:
                        if error.reason not in _QUICK_SCAN_REASONS:
                            raise
                        report.quick_scan_reasons[volume] = error.reason
                        pending_saves[volume] = journal.cursor()
                        continue
            except ChangeJournalUnavailable as error:
                report.journal_less.update({root_id: error.reason for root_id, _ in volume_roots})
                continue
            if changed.uncertain:
                report.quick_scan_reasons[volume] = "folder_moved_or_deleted"
                pending_saves[volume] = changed.cursor
                continue
            plans = {
                root_id: [self._plan(folder, folder in changed.folders_with_removals) for folder in folders]
                for root_id, folders in _folders_by_root(changed.folders, volume_roots).items()
            }
            if any(plan is None for root_plans in plans.values() for plan in root_plans):
                report.quick_scan_reasons[volume] = "file_left_a_folder_of_folders"
                pending_saves[volume] = changed.cursor
                continue
            for root_id, root_plans in plans.items():
                albums = sorted(
                    (folder for kind, folder in root_plans if kind == "album"),
                    key=lambda path: str(path).casefold(),
                )
                for start in range(0, len(albums), _FOLDERS_PER_RECONCILIATION):
                    batch = frozenset(albums[start:start + _FOLDERS_PER_RECONCILIATION])
                    self._reconcile(root_id, batch, batch)
                    report.reconciled_folders += len(batch)
                loose = frozenset(
                    path for kind, files in root_plans if kind == "files" for path in files
                )
                if loose:
                    self._reconcile(root_id, loose, frozenset())
                    report.reconciled_folders += sum(1 for kind, _ in root_plans if kind == "files")
            pending_saves[volume] = changed.cursor
        if report.quick_scan_needed:
            started = self._start_quick_scan()
            self._logger.info(
                "Library change catch-up started a quick scan started=%s reasons=%s",
                started, report.quick_scan_reasons,
            )
        if include_journal_less_roots and report.journal_less:
            report.whole_root_ids = sorted(report.journal_less)
            self._reconcile_whole_roots(frozenset(report.whole_root_ids))
        for volume, cursor in pending_saves.items():
            self._save_checkpoint(volume, cursor)
        did_work = bool(
            report.reconciled_folders or report.first_reads or report.quick_scan_needed
            or report.whole_root_ids
        )
        (self._logger.info if did_work else self._logger.debug)(
            "Library change catch-up finished folders=%s first_reads=%s quick_scan=%s "
            "whole_roots=%s journal_less=%s",
            report.reconciled_folders, report.first_reads, report.quick_scan_reasons,
            report.whole_root_ids, report.journal_less,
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
