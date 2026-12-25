from __future__ import annotations

import logging
from pathlib import Path

import pytest

from music_app.services.library_change_catch_up import LibraryChangeCatchUp
from music_app.services.ntfs_change_journal import (
    ChangedFolders,
    ChangeJournalUnavailable,
    JournalCursor,
    UsnRecord,
    VolumeChangeJournal,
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

    def changed_folders(self, since, scope=None):
        self.asked_since = since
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
            start_folder_check=lambda root_ids: self.calls.append(("folder_check", root_ids)) or True,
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


def test_a_file_leaving_a_folder_of_folders_starts_the_folder_check(tmp_path, volume):
    journal = FakeJournal()
    harness = Harness(tmp_path, journal, checkpoints={volume: JournalCursor(7, 100)})
    harness.folder("Artist", "2001 - Album")
    journal.changed = _changed(harness.root, removals=[harness.root])

    report = harness.catch_up.run(include_journal_less_roots=False)

    assert harness.calls == [("folder_check", frozenset({"main"}))]
    assert report.folder_check_reasons == {volume: "file_left_a_folder_of_folders"}
    assert harness.saved == {volume: NOW}


def test_a_moved_or_deleted_folder_starts_the_folder_check(tmp_path, volume):
    journal = FakeJournal(changed=_changed(uncertain=True))
    harness = Harness(tmp_path, journal, checkpoints={volume: JournalCursor(7, 100)})

    report = harness.catch_up.run(include_journal_less_roots=False)

    assert harness.calls == [("folder_check", frozenset({"main"}))]
    assert report.folder_check_reasons == {volume: "folder_moved_or_deleted"}


@pytest.mark.parametrize("reason", ["journal_reset", "history_lost", "too_many_changes"])
def test_a_lost_journal_starts_the_folder_check_and_restarts_from_now(tmp_path, volume, reason):
    harness = Harness(tmp_path, FakeJournal(error=reason), checkpoints={volume: JournalCursor(7, 100)})

    report = harness.catch_up.run(include_journal_less_roots=False)

    assert harness.calls == [("folder_check", frozenset({"main"}))]
    assert report.folder_check_reasons == {volume: reason}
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


class SyntheticVolumeJournal(VolumeChangeJournal):
    """The real journal reader over synthetic USN records and folder ids (no Windows handles)."""

    CHUNK = 1000

    def __init__(self, folders: dict[int, Path], records: list[UsnRecord], *, gone=()):
        # Skips VolumeChangeJournal.__init__: no kernel32, no volume handle.
        self._volume = "C:"
        self._folders = folders
        self._gone = set(gone)
        self._records = records
        self.path_lookups = 0
        self.chunk_reads = 0

    def __call__(self, _volume):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def _query(self):
        return 7, 0, len(self._records)

    def _read_usn_chunk(self, start, journal_id):
        self.chunk_reads += 1
        end = min(start + self.CHUNK, len(self._records))
        return end, self._records[start:end]

    def _path_of(self, file_id):
        self.path_lookups += 1
        return None if file_id in self._gone else self._folders.get(file_id)


_FILE_ATTRIBUTE = 0x20
_DATA_OVERWRITE = 0x1


def _busy_drive_journal(tmp_path: Path, library_albums: list[Path], other_folders: int):
    elsewhere = tmp_path / "Elsewhere"
    folders = {index + 10: elsewhere / f"temp-{index}" for index in range(other_folders)}
    for offset, album in enumerate(library_albums):
        folders[1_000_000 + offset] = album
    records = [
        UsnRecord(5_000_000 + index, folder_id, _DATA_OVERWRITE, _FILE_ATTRIBUTE)
        for index, folder_id in enumerate(folders)
    ]
    return SyntheticVolumeJournal(folders, records)


def test_a_busy_drive_reconciles_only_its_library_folders(tmp_path, volume):
    """Production 2026-12-08: C: changed far more than 2,000 folders outside the library every
    15 minutes, so each catch-up fell back to a full scan. Only library folders count."""
    harness = Harness(tmp_path, FakeJournal(), checkpoints={volume: JournalCursor(7, 0)})
    albums = [harness.folder("Artist", f"200{index} - Album") for index in range(3)]
    journal = _busy_drive_journal(tmp_path, albums, other_folders=50_000)
    harness.catch_up._open_journal = journal

    report = harness.catch_up.run(include_journal_less_roots=False)

    assert report.folder_check_reasons == {}
    assert not [call for call in harness.calls if call[0] == "folder_check"]
    reconciled = [call for call in harness.calls if call[0] == "reconcile"]
    assert reconciled == [("reconcile", "main", frozenset(albums), frozenset(albums))]
    assert report.reconciled_folders == 3
    assert harness.saved == {volume: JournalCursor(7, 50_003)}


def test_catch_up_contract_does_the_same_library_work_however_busy_the_drive(tmp_path, monkeypatch, volume):
    """The supervisor's catch-up (its startup pass, the same as after a restart and every 15
    minutes) on a drive whose journal names 1,000 or 50,000 changed folders outside the library and
    3 album folders inside it: the same statements, listings and reconciliation, and never a full
    scan or a folder check. Only the id-to-path lookups follow the drive's changes."""
    from music_app.services import state
    from music_app.services.library_watch_supervisor import LibraryWatchSupervisor
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    def no_full_scan(*_args, **_kwargs):
        raise AssertionError("the catch-up started a full library scan")

    monkeypatch.setattr(state, "start_background_refresh_for_state", no_full_scan)

    def run(other_folders: int) -> OperationCounts:
        base = tmp_path / str(other_folders)
        base.mkdir()
        harness = Harness(base, FakeJournal(), checkpoints={volume: JournalCursor(7, 0)})
        albums = [harness.folder("Artist", f"200{index} - Album") for index in range(3)]
        journal = _busy_drive_journal(base, albums, other_folders=other_folders)
        harness.catch_up._open_journal = journal
        statements: list[str] = []
        harness.catch_up._load_checkpoints = lambda: statements.append("load") or harness.checkpoints
        harness.catch_up._save_checkpoint = lambda _volume, _cursor: statements.append("save")
        supervisor = LibraryWatchSupervisor(
            watch_service=None,
            catch_up=lambda include_journal_less_roots: harness.catch_up.run(
                include_journal_less_roots=include_journal_less_roots),
            automatic_recovery=lambda: True,
            report_missed_changes=lambda: None,
            logger=LOGGER,
        )
        supervisor._stop.set()  # one pass of the real loop: its startup catch-up
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts):
            supervisor._run()
        counts.sql_statements = len(statements)
        counts.builder_calls = sum(1 for call in harness.calls if call[0] == "reconcile")
        counts.path_resolves += journal.path_lookups
        assert harness.calls == [("reconcile", "main", frozenset(albums), frozenset(albums))]
        return counts

    measure_scale_pair(
        interaction_id="py:services/library_watch_supervisor.py#LibraryWatchSupervisor._run",
        small=1_000,
        large=50_000,
        run=run,
        budgets=_CATCH_UP_BUDGETS,
        growth=("filesystem_enumerations", 0),
    )


# One checkpoint read and one write, one reconciliation of the 3 album folders, one listing of
# each; the journal's id-to-path lookups (path_resolves) are one per distinct changed folder.
_CATCH_UP_BUDGETS = {
    "sql_statements": 2, "builder_calls": 1, "filesystem_enumerations": 3, "stat_calls": 0,
    "open_calls": 0, "media_parses": 0, "path_resolves": 50_004,
}


def _stopping_after(harness, reconciliations):
    """True once the harness has seen this many reconciliations: the supervisor's stop arriving mid-pass."""
    return lambda: sum(1 for call in harness.calls if call[0] == "reconcile") >= reconciliations


def test_a_stop_between_two_batches_ends_the_pass_and_the_next_pass_reads_the_same_changes_again(tmp_path, volume):
    """A stopped pass is a crashed pass: the folders it reconciled stay reconciled (reading a folder again
    changes nothing), its checkpoint stays where it was, and the next start reads the same journal span."""
    from music_app.services.library_watch_supervisor import LibraryCatchUpStopped

    saved_at = JournalCursor(7, 100)
    harness = Harness(tmp_path, FakeJournal(), checkpoints={volume: saved_at})
    albums = [harness.folder("Artist", f"{index:04d} - Album") for index in range(250)]
    harness.journal.changed = _changed(*albums)
    harness.catch_up._stopping = _stopping_after(harness, 1)

    with pytest.raises(LibraryCatchUpStopped):
        harness.catch_up.run(include_journal_less_roots=True)

    assert [len(call[2]) for call in harness.calls] == [100]
    assert harness.saved == {}

    harness.calls.clear()
    harness.journal.asked_since = None
    harness.catch_up._stopping = lambda: False
    harness.catch_up.run(include_journal_less_roots=True)

    assert harness.journal.asked_since == saved_at
    assert [len(call[2]) for call in harness.calls] == [100, 100, 50]
    assert frozenset().union(*(call[2] for call in harness.calls)) == frozenset(albums)
    assert harness.saved == {volume: NOW}


def test_a_stop_before_the_whole_root_reconciliation_starts_none_and_saves_no_checkpoint(tmp_path):
    from music_app.services.library_watch_supervisor import LibraryCatchUpStopped

    harness = Harness(tmp_path, FakeJournal(open_error="access_denied"))
    harness.catch_up._stopping = lambda: True

    with pytest.raises(LibraryCatchUpStopped):
        harness.catch_up.run(include_journal_less_roots=True)

    assert harness.calls == [] and harness.saved == {}


def test_a_stop_does_not_ask_for_a_folder_check_the_next_pass_will_ask_for_itself(tmp_path, volume):
    from music_app.services.library_watch_supervisor import LibraryCatchUpStopped

    harness = Harness(tmp_path, FakeJournal(error="journal_reset"), checkpoints={volume: JournalCursor(7, 100)})
    stop_at = iter([False, True])
    harness.catch_up._stopping = lambda: next(stop_at, True)

    with pytest.raises(LibraryCatchUpStopped):
        harness.catch_up.run(include_journal_less_roots=False)

    assert harness.calls == [] and harness.saved == {}

    harness.catch_up._stopping = lambda: False
    harness.catch_up.run(include_journal_less_roots=False)

    assert harness.calls == [("folder_check", frozenset({"main"}))]
    assert harness.saved == {volume: NOW}
