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
    UsnRecord,
    JournalChanges,
    VolumeChangeJournal,
    collect_changes,
    parse_usn_records,
    resolve_changes,
    volume_key,
)

_FILE = 0x20
_FOLDER = 0x10
_DELETE, _OLD_NAME, _NEW_NAME = 0x200, 0x1000, 0x2000
VOLUME = Path("V:/")
MUSIC = VOLUME / "Media" / "Music"
# Folder ids as the volume knows them now; a missing id is a folder that is gone.
NOW = {1: VOLUME, 2: VOLUME / "Media", 3: MUSIC, 4: MUSIC / "Artist", 5: VOLUME / "Temp",
       6: VOLUME / "Temp" / "Build", 7: MUSIC / "Artist" / "2001 - Album"}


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


def test_a_changed_file_names_its_folder_and_a_new_folder_only_its_parent():
    records = [
        UsnRecord(1, 10, 0x2, _FILE),          # data overwrite
        UsnRecord(2, 10, 0x200, _FILE),        # file deleted: its folder still exists
        UsnRecord(3, 30, 0x100, _FOLDER),      # folder created: its files report themselves
        UsnRecord(4, 40, 0x2, _FILE),
    ]

    changes = collect_changes(records)

    assert changes.file_folders == {10: True, 40: False}
    assert changes.folder_parents == {3: {30}}
    assert changes.moved_folders == set()
    assert changes.size == 3


@pytest.mark.parametrize("reason", [_DELETE, _OLD_NAME, _NEW_NAME])
def test_a_renamed_moved_or_deleted_folder_is_recorded_with_its_parent(reason):
    changes = collect_changes([UsnRecord(5, 50, reason, _FOLDER)])

    assert changes.folder_parents == {5: {50}}
    assert changes.moved_folders == {5}


def _resolve(records, roots=(MUSIC,), now=NOW):
    return resolve_changes(collect_changes(records), now.get, roots)


def test_a_folder_moved_outside_every_root_leaves_the_catch_up_certain():
    renamed = 60  # V:/Temp/Build/obj renamed to V:/Temp/Build/obj.old
    changed = _resolve([UsnRecord(renamed, 6, _OLD_NAME, _FOLDER), UsnRecord(renamed, 6, _NEW_NAME, _FOLDER),
                        UsnRecord(61, 7, 0x2, _FILE)])

    assert changed.uncertain is False
    assert changed.folders == {NOW[7]}


def test_a_renamed_ancestor_of_a_root_is_uncertain():
    # V:/Media renamed: its parent is the volume root, which holds the library root.
    changed = _resolve([UsnRecord(2, 1, _OLD_NAME, _FOLDER), UsnRecord(2, 1, _NEW_NAME, _FOLDER)])

    assert changed.uncertain is True


def test_a_renamed_root_is_uncertain():
    changed = _resolve([UsnRecord(3, 2, _OLD_NAME, _FOLDER), UsnRecord(3, 2, _NEW_NAME, _FOLDER)])

    assert changed.uncertain is True


def test_a_folder_moved_into_a_root_is_uncertain():
    moved = 62  # V:/Temp/Build/Album moved to V:/Media/Music/Artist/Album
    changed = _resolve([UsnRecord(moved, 6, _OLD_NAME, _FOLDER), UsnRecord(moved, 4, _NEW_NAME, _FOLDER)])

    assert changed.uncertain is True


def test_a_folder_moved_out_of_a_root_is_uncertain():
    moved = 63  # V:/Media/Music/Artist/Album moved to V:/Temp/Build/Album
    changed = _resolve([UsnRecord(moved, 4, _OLD_NAME, _FOLDER), UsnRecord(moved, 6, _NEW_NAME, _FOLDER)])

    assert changed.uncertain is True


def test_a_folder_deleted_inside_a_root_is_uncertain():
    changed = _resolve([UsnRecord(64, 7, _DELETE, _FOLDER)])

    assert changed.uncertain is True


def test_a_tree_deleted_outside_every_root_is_followed_up_to_the_folder_that_remains():
    # V:/Temp/Build/a/b/song.tmp deleted with a and b: neither a nor b resolves any more.
    records = [
        UsnRecord(70, 72, _DELETE, _FILE),
        UsnRecord(72, 71, _DELETE, _FOLDER),
        UsnRecord(71, 6, _DELETE, _FOLDER),
    ]

    assert _resolve(records).uncertain is False


def test_a_tree_deleted_inside_a_root_is_uncertain_through_the_folder_that_remains():
    records = [
        UsnRecord(70, 72, _DELETE, _FILE),
        UsnRecord(72, 71, 0x100, _FOLDER),  # b was created and its file deleted; b still exists
        UsnRecord(71, 4, _DELETE, _FOLDER),
    ]

    assert _resolve(records, now={**NOW, 72: None}).uncertain is True


def test_a_gone_folder_the_records_cannot_place_is_uncertain():
    assert _resolve([UsnRecord(80, 81, 0x2, _FILE)]).uncertain is True


def test_a_folder_chain_that_loops_or_runs_too_deep_is_uncertain():
    looping = [UsnRecord(80, 81, 0x2, _FILE), UsnRecord(81, 82, _DELETE, _FOLDER), UsnRecord(82, 81, _DELETE, _FOLDER)]
    deep = [UsnRecord(80, 100, 0x2, _FILE)] + [
        UsnRecord(100 + level, 101 + level, _DELETE, _FOLDER) for level in range(100)
    ] + [UsnRecord(200, 6, _DELETE, _FOLDER)]

    assert _resolve(looping).uncertain is True
    assert _resolve(deep).uncertain is True


def test_every_folder_id_is_looked_up_once():
    looked_up: list[int] = []

    def resolve(folder_id):
        looked_up.append(folder_id)
        return NOW.get(folder_id)

    records = [UsnRecord(70, 72, _DELETE, _FILE), UsnRecord(73, 72, _DELETE, _FILE),
               UsnRecord(72, 6, _DELETE, _FOLDER), UsnRecord(74, 6, _OLD_NAME, _FOLDER)]
    resolve_changes(collect_changes(records), resolve, [MUSIC])

    assert sorted(looked_up) == [6, 72]


def test_a_root_is_matched_whatever_its_case_or_trailing_separator():
    changed = _resolve([UsnRecord(64, 7, _DELETE, _FOLDER)], roots=[str(MUSIC).upper() + os.sep])

    assert changed.uncertain is (os.path.normcase("A") == "a")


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
    elsewhere = base.with_name(f"{base.name}-elsewhere")
    (elsewhere / "Build").mkdir(parents=True)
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

            changed = journal.changed_folders(middle, [base])
            assert changed.uncertain is False
            # The journal is the whole volume's: other processes (on CI, Postgres's data folder on C:)
            # change folders too. Within this test's tree, exactly the folders whose files changed.
            assert _within(base, changed.folders) == {edited.resolve(), emptied.resolve()}
            assert _within(base, changed.folders_with_removals) == {emptied.resolve()}

            # A folder renamed outside the root changes nothing the catch-up must rescan.
            (elsewhere / "Build").rename(elsewhere / "Build.old")
            assert journal.changed_folders(changed.cursor, [base]).uncertain is False

            shutil.rmtree(emptied)
            assert journal.changed_folders(changed.cursor, [base]).uncertain is True
            assert journal.changed_folders(before, [base]).cursor.next_usn >= changed.cursor.next_usn
    except ChangeJournalUnavailable as unavailable:
        pytest.skip(f"change journal not readable here ({unavailable.reason}); set ALBUM_HAVEN_JOURNAL_TEST_DIR")
    finally:
        shutil.rmtree(base, ignore_errors=True)
        shutil.rmtree(elsewhere, ignore_errors=True)


@pytest.mark.skipif(sys.platform != "win32", reason="NTFS change journal")
def test_a_different_journal_id_is_a_reset():
    try:
        with VolumeChangeJournal(volume_key(_journal_test_dir())) as journal:
            cursor = journal.cursor()
            with pytest.raises(ChangeJournalUnavailable) as error:
                journal.changed_folders(type(cursor)(cursor.journal_id + 1, cursor.next_usn), [])
            assert error.value.reason == "journal_reset"
    except ChangeJournalUnavailable as unavailable:
        if unavailable.reason == "journal_reset":
            raise
        pytest.skip(f"change journal not readable here ({unavailable.reason})")


def test_the_changed_folder_limit_is_bounded():
    assert 100 <= MAX_CHANGED_FOLDERS <= 10000
