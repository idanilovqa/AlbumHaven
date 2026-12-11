from __future__ import annotations

import os
import shutil
import struct
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

from music_app.services.ntfs_change_journal import (
    MAX_CHANGED_FOLDERS,
    ChangeJournalUnavailable,
    LibraryScope,
    UsnRecord,
    VolumeChangeJournal,
    _ChangeCollector,
    parse_usn_records,
    volume_key,
)

_FILE = 0x20
_FOLDER = 0x10


def _record(file_id: int, parent_id: int, reason: int, attributes: int, *, version: int = 2) -> bytes:
    body = struct.pack(
        "<IHHQQqqIIII HH",
        64, version, 0, file_id, parent_id, 1000, 0, reason, 0, 0, attributes, 0, 60,
    )
    return body + b"\0" * (64 - len(body))


def test_parse_reads_version_two_records_and_skips_others():
    buffer = struct.pack("<q", 4242) + _record(1, 10, 0x2, _FILE) + _record(2, 20, 0x2, _FILE, version=3)

    next_start, records = parse_usn_records(buffer, len(buffer))

    assert next_start == 4242
    assert records == [UsnRecord(1, 10, 0x2, _FILE)]


def test_parse_stops_at_a_truncated_record():
    buffer = struct.pack("<q", 7) + _record(1, 10, 0x2, _FILE)

    assert parse_usn_records(buffer, len(buffer) - 1) == (7, [])
    assert parse_usn_records(b"", 0) == (0, [])


LIBRARY = Path("C:/Music")
OUTSIDE = Path("C:/Users/someone/AppData/Local/Temp")
FOLDERS = {
    1: Path("C:/"),
    2: LIBRARY,
    10: LIBRARY / "Artist" / "Album",
    40: LIBRARY / "Artist" / "Other Album",
    60: OUTSIDE,
    61: OUTSIDE / "build-1",
}


def _collect(records, *, scope=LibraryScope([LIBRARY]), folders=FOLDERS, roots_exist=True, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setattr(LibraryScope, "every_root_exists", lambda self: roots_exist)
    collector = _ChangeCollector(folders.get, scope, "C:")
    collector.add(records)
    return collector.result(None)


def test_a_changed_file_names_its_folder_and_a_new_folder_adds_nothing():
    changed = _collect([
        UsnRecord(100, 10, 0x2, _FILE),          # data overwrite
        UsnRecord(101, 10, 0x200, _FILE),        # file deleted: its folder still exists
        UsnRecord(102, 30, 0x100, _FOLDER),      # folder created: its files report themselves
        UsnRecord(103, 40, 0x2, _FILE),
    ])

    assert changed.folders == {FOLDERS[10], FOLDERS[40]}
    assert changed.folders_with_removals == {FOLDERS[10]}
    assert changed.uncertain is False
    assert (changed.records_read, changed.library_records) == (4, 3)


def test_files_outside_the_library_are_dropped():
    changed = _collect([UsnRecord(100, 61, 0x2, _FILE), UsnRecord(101, 10, 0x2, _FILE)])

    assert changed.folders == {FOLDERS[10]}
    assert (changed.records_read, changed.library_records) == (2, 1)


@pytest.mark.parametrize("reason", [0x200, 0x1000, 0x2000])
def test_a_renamed_moved_or_deleted_library_folder_is_uncertain(reason):
    changed = _collect([UsnRecord(5, 2, reason, _FOLDER)])

    assert changed.folders == set()
    assert changed.uncertain is True


@pytest.mark.parametrize("reason", [0x200, 0x1000, 0x2000])
def test_a_renamed_moved_or_deleted_folder_outside_the_library_is_ignored(reason):
    assert _collect([UsnRecord(70, 61, reason, _FOLDER)]).uncertain is False


def test_a_deleted_temp_folder_and_its_files_are_ignored():
    """The temp folder 70 (in 61) is gone: its files' folder no longer resolves, but the journal
    recorded where it was, outside the library."""
    changed = _collect([UsnRecord(100, 70, 0x200, _FILE), UsnRecord(70, 61, 0x200, _FOLDER)])

    assert changed.uncertain is False and changed.folders == set()


def test_a_deleted_library_folder_with_its_files_is_uncertain():
    changed = _collect([UsnRecord(100, 71, 0x200, _FILE), UsnRecord(71, 10, 0x200, _FOLDER)])

    assert changed.uncertain is True


def test_a_vanished_folder_with_no_recorded_place_is_uncertain():
    assert _collect([UsnRecord(100, 99, 0x2, _FILE)]).uncertain is True


@pytest.mark.parametrize("roots_exist, uncertain", [(True, False), (False, True)])
def test_a_folder_moved_above_a_root_matters_only_when_a_root_went_with_it(monkeypatch, roots_exist, uncertain):
    changed = _collect([UsnRecord(80, 1, 0x1000, _FOLDER)], roots_exist=roots_exist, monkeypatch=monkeypatch)

    assert changed.uncertain is uncertain


def test_without_a_scope_the_whole_volume_counts():
    changed = _collect([UsnRecord(100, 61, 0x2, _FILE), UsnRecord(70, 60, 0x200, _FOLDER)], scope=None)

    assert changed.folders == {FOLDERS[61]} and changed.uncertain is True


def test_only_library_folders_count_against_the_limit():
    outside = {index: OUTSIDE / str(index) for index in range(1000, 1000 + 3 * MAX_CHANGED_FOLDERS)}
    library = {index: LIBRARY / "Artist" / str(index) for index in range(100_000, 100_000 + MAX_CHANGED_FOLDERS)}
    folders = {**outside, **library}
    records = [UsnRecord(500_000 + index, folder_id, 0x2, _FILE) for index, folder_id in enumerate(folders)]

    changed = _collect(records, folders=folders)

    assert len(changed.folders) == MAX_CHANGED_FOLDERS
    one_more = {**folders, 200_000: LIBRARY / "Artist" / "one more"}
    with pytest.raises(ChangeJournalUnavailable) as error:
        _collect([*records, UsnRecord(999_999, 200_000, 0x2, _FILE)], folders=one_more)
    assert error.value.reason == "too_many_changes"


def test_resolving_past_the_lookup_limit_falls_back(monkeypatch):
    from music_app.services import ntfs_change_journal

    monkeypatch.setattr(ntfs_change_journal, "MAX_RESOLVED_FOLDERS", 5)
    folders = {index: OUTSIDE / str(index) for index in range(1000, 1006)}
    with pytest.raises(ChangeJournalUnavailable) as error:
        _collect([UsnRecord(index, folder_id, 0x2, _FILE) for index, folder_id in enumerate(folders)], folders=folders)
    assert error.value.reason == "too_many_changes"


def test_scope_matching_ignores_case_on_windows():
    scope = LibraryScope([Path("C:/Music")])

    assert scope.contains(Path("c:/MUSIC/artist")) is (os.name == "nt")
    assert scope.contains(Path("C:/Music Videos/x")) is False
    assert scope.is_above_a_root(Path("C:/")) is True


def test_volume_key_names_the_drive():
    assert volume_key("d:\\Music\\Album") == "D:"
    assert volume_key("\\\\server\\share\\Music") == ""
    assert volume_key("/home/music") == ""


@pytest.mark.skipif(sys.platform == "win32", reason="non-Windows behaviour")
def test_other_platforms_report_the_journal_unavailable():
    with pytest.raises(ChangeJournalUnavailable) as error:
        VolumeChangeJournal("D:")
    assert error.value.reason == "unsupported_platform"


def _journal_test_dir() -> Path:
    configured = os.environ.get("ALBUM_HAVEN_JOURNAL_TEST_DIR", "").strip()
    if configured:
        return Path(configured)
    # CI runners keep temp on a drive without a readable journal (D:); the home drive (C:) has one.
    candidates = (Path(tempfile.gettempdir()), Path.home())
    for candidate in candidates:
        try:
            with VolumeChangeJournal(volume_key(candidate)) as journal:
                journal.cursor()
        except ChangeJournalUnavailable:
            continue
        return candidate
    return candidates[0]


def _within(tree: Path, folders) -> set[Path]:
    root = tree.resolve()
    return {path.resolve() for path in folders if path.resolve() == root or root in path.resolve().parents}


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS change journal")
def test_the_journal_reports_exactly_the_folders_whose_files_changed():
    base = _journal_test_dir() / f"album-haven-journal-{uuid.uuid4().hex}"
    try:
        with VolumeChangeJournal(volume_key(base)) as journal:
            before = journal.cursor()
            edited, untouched, emptied = base / "Edited", base / "Untouched", base / "Emptied"
            for folder in (edited, untouched, emptied):
                folder.mkdir(parents=True)
                (folder / "01 - Song.mp3").write_bytes(b"audio")
            middle = journal.cursor()
            (edited / "01 - Song.mp3").write_bytes(b"tagged")
            (emptied / "01 - Song.mp3").unlink()

            changed = journal.changed_folders(middle)
            assert changed.uncertain is False
            # The journal is the whole volume's: other processes (on CI, Postgres's data folder on C:)
            # change folders too. Within this test's tree, exactly the folders whose files changed.
            assert _within(base, changed.folders) == {edited.resolve(), emptied.resolve()}
            assert _within(base, changed.folders_with_removals) == {emptied.resolve()}

            shutil.rmtree(emptied)
            assert journal.changed_folders(changed.cursor).uncertain is True
            assert journal.changed_folders(before).cursor.next_usn >= changed.cursor.next_usn
    except ChangeJournalUnavailable as unavailable:
        pytest.skip(f"change journal not readable here ({unavailable.reason}); set ALBUM_HAVEN_JOURNAL_TEST_DIR")
    finally:
        shutil.rmtree(base, ignore_errors=True)


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS change journal")
def test_a_different_journal_id_is_a_reset():
    try:
        with VolumeChangeJournal(volume_key(_journal_test_dir())) as journal:
            cursor = journal.cursor()
            with pytest.raises(ChangeJournalUnavailable) as error:
                journal.changed_folders(type(cursor)(cursor.journal_id + 1, cursor.next_usn))
            assert error.value.reason == "journal_reset"
    except ChangeJournalUnavailable as unavailable:
        if unavailable.reason == "journal_reset":
            raise
        pytest.skip(f"change journal not readable here ({unavailable.reason})")


def test_the_changed_folder_limit_is_bounded():
    assert 100 <= MAX_CHANGED_FOLDERS <= 10000
