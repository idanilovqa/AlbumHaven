from __future__ import annotations

import logging
from pathlib import Path

import pytest

from music_app.services.library_change_catch_up import LibraryChangeCatchUp
from music_app.services.ntfs_change_journal import (
    ChangedFolders,
    ChangeJournalUnavailable,
    JournalCursor,
)

LOGGER = logging.getLogger("test-catch-up")
NOW = JournalCursor(7, 900)


class FakeJournal:
    """A volume journal whose answers each test sets up."""

    def __init__(self, changed=None, error=None, open_error=None):
        self.changed, self.error, self.open_error = changed, error, open_error
        self.asked_since = None

    def __call__(self, volume):
        if self.open_error:
            raise ChangeJournalUnavailable(self.open_error)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def cursor(self):
        return NOW

    def changed_folders(self, since, roots):
        self.asked_since, self.asked_roots = since, list(roots)
        if self.error:
            raise ChangeJournalUnavailable(self.error)
        return self.changed


class Harness:
    def __init__(self, tmp_path: Path, journal: FakeJournal, *, checkpoints=None):
        self.root = tmp_path / "Music"
        self.root.mkdir()
        self.calls: list[tuple] = []
        self.saved: dict[str, JournalCursor] = {}
        self.journal = journal
        self.checkpoints = {"D:": JournalCursor(7, 100)} if checkpoints is None else checkpoints
        self.catch_up = LibraryChangeCatchUp(
            roots_provider=lambda: [{"id": "main", "path": str(self.root)}],
            load_checkpoints=lambda: self.checkpoints,
            save_checkpoint=lambda volume, cursor: self.saved.__setitem__(volume, cursor),
            reconcile=lambda root_id, paths, deleted: self.calls.append(("reconcile", root_id, paths, deleted)),
            supported_extensions={".mp3", ".flac"},
            reconcile_whole_roots=lambda root_ids: self.calls.append(("whole", root_ids)),
            start_quick_scan=lambda: self.calls.append(("quick_scan",)) or True,
            logger=LOGGER,
            open_journal=journal,
            platform="win32",
        )

    def folder(self, *parts, files=("01 - Song.mp3",)) -> Path:
        path = self.root.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        for name in files:
            (path / name).write_bytes(b"audio")
        return path


def _changed(*folders, removals=(), uncertain=False):
    return ChangedFolders(set(folders), set(removals), uncertain, NOW)


@pytest.fixture
def volume(tmp_path):
    # The fake journal answers for whatever drive the temporary folder is on.
    from music_app.services.ntfs_change_journal import volume_key

    return volume_key(tmp_path) or "D:"


def test_first_read_records_the_position_and_reconciles_nothing(tmp_path, volume):
    harness = Harness(tmp_path, FakeJournal(), checkpoints={})

    report = harness.catch_up.run(include_journal_less_roots=False)

    assert report.first_reads == [volume]
    assert harness.calls == []
    assert harness.saved == {volume: NOW}


def test_a_changed_album_folder_is_reconciled_with_its_deletions(tmp_path, volume):
    journal = FakeJournal()
    harness = Harness(tmp_path, journal, checkpoints={volume: JournalCursor(7, 100)})
    album = harness.folder("Artist", "2001 - Album", files=("01.mp3",))
    harness.folder("Artist", "2001 - Album", "CD2", files=("01.mp3",))
    journal.changed = _changed(album, removals=[album])

    report = harness.catch_up.run(include_journal_less_roots=False)

    assert journal.asked_since == JournalCursor(7, 100)
    assert journal.asked_roots == [harness.root]
    assert harness.calls == [("reconcile", "main", frozenset({album}), frozenset({album}))]
    assert report.reconciled_folders == 1
    assert harness.saved == {volume: NOW}


def test_a_folder_of_folders_reconciles_only_its_own_tracks(tmp_path, volume):
    journal = FakeJournal()
    harness = Harness(tmp_path, journal, checkpoints={volume: JournalCursor(7, 100)})
    artist = harness.folder("Artist", files=("Loose.mp3", "artist.jpg"))
    harness.folder("Artist", "2001 - Album")
    journal.changed = _changed(artist)

    harness.catch_up.run(include_journal_less_roots=False)

    assert harness.calls == [("reconcile", "main", frozenset({artist / "Loose.mp3"}), frozenset())]


def test_a_file_leaving_a_folder_of_folders_starts_a_quick_scan(tmp_path, volume):
    journal = FakeJournal()
    harness = Harness(tmp_path, journal, checkpoints={volume: JournalCursor(7, 100)})
    harness.folder("Artist", "2001 - Album")
    journal.changed = _changed(harness.root, removals=[harness.root])

    report = harness.catch_up.run(include_journal_less_roots=False)

    assert harness.calls == [("quick_scan",)]
    assert report.quick_scan_reasons == {volume: "file_left_a_folder_of_folders"}
    assert harness.saved == {volume: NOW}


def test_a_moved_or_deleted_folder_starts_a_quick_scan(tmp_path, volume):
    journal = FakeJournal(changed=_changed(uncertain=True))
    harness = Harness(tmp_path, journal, checkpoints={volume: JournalCursor(7, 100)})

    report = harness.catch_up.run(include_journal_less_roots=False)

    assert harness.calls == [("quick_scan",)]
    assert report.quick_scan_reasons == {volume: "folder_moved_or_deleted"}


@pytest.mark.parametrize("reason", ["journal_reset", "history_lost", "too_many_changes"])
def test_a_lost_journal_starts_one_quick_scan_and_restarts_from_now(tmp_path, volume, reason):
    harness = Harness(tmp_path, FakeJournal(error=reason), checkpoints={volume: JournalCursor(7, 100)})

    report = harness.catch_up.run(include_journal_less_roots=False)

    assert harness.calls == [("quick_scan",)]
    assert report.quick_scan_reasons == {volume: reason}
    assert harness.saved == {volume: NOW}


def test_folders_outside_every_root_are_ignored(tmp_path, volume):
    outside = tmp_path / "Elsewhere"
    outside.mkdir()
    journal = FakeJournal(changed=_changed(outside))
    harness = Harness(tmp_path, journal, checkpoints={volume: JournalCursor(7, 100)})

    harness.catch_up.run(include_journal_less_roots=False)

    assert harness.calls == []


def test_a_drive_without_a_readable_journal_is_reconciled_only_when_asked(tmp_path):
    harness = Harness(tmp_path, FakeJournal(open_error="volume_refused"))

    periodic = harness.catch_up.run(include_journal_less_roots=False)
    assert harness.calls == []
    assert periodic.journal_less == {"main": "volume_refused"}

    harness.catch_up.run(include_journal_less_roots=True)
    assert harness.calls == [("whole", frozenset({"main"}))]
    assert harness.saved == {}


def test_a_failed_reconciliation_keeps_the_old_checkpoint(tmp_path, volume):
    journal = FakeJournal()
    harness = Harness(tmp_path, journal, checkpoints={volume: JournalCursor(7, 100)})
    journal.changed = _changed(harness.folder("Artist", "Album"))

    def failing(*_args):
        raise RuntimeError("reconciliation failed")

    harness.catch_up._reconcile = failing
    with pytest.raises(RuntimeError):
        harness.catch_up.run(include_journal_less_roots=False)
    assert harness.saved == {}


def test_other_platforms_do_nothing(tmp_path):
    harness = Harness(tmp_path, FakeJournal())
    harness.catch_up._platform = "linux"

    report = harness.catch_up.run(include_journal_less_roots=True)

    assert harness.calls == [] and harness.saved == {} and report.first_reads == []
