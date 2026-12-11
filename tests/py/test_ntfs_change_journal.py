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
    VolumeChangeJournal,
    collect_changed_folder_ids,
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


def test_a_changed_file_names_its_folder_and_a_new_folder_adds_nothing():
    records = [
        UsnRecord(1, 10, 0x2, _FILE),          # data overwrite
        UsnRecord(2, 10, 0x200, _FILE),        # file deleted: its folder still exists
        UsnRecord(3, 30, 0x100, _FOLDER),      # folder created: its files report themselves
        UsnRecord(4, 40, 0x2, _FILE),
    ]

    assert collect_changed_folder_ids(records) == ({10: True, 40: False}, False)


@pytest.mark.parametrize("reason", [0x200, 0x1000, 0x2000])
def test_a_renamed_moved_or_deleted_folder_is_uncertain(reason):
    folder_ids, uncertain = collect_changed_folder_ids([UsnRecord(5, 50, reason, _FOLDER)])

    assert folder_ids == {}
    assert uncertain is True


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
