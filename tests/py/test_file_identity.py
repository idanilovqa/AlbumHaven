"""Stored file identity, step 1 (design 2026-12-08, migration 0358): what the scan's metadata read records."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import metadata, storage_devices
from music_app.services.scan_cache_persistence import _file_identity_columns


@pytest.fixture(autouse=True)
def _fresh_volume_capabilities(monkeypatch):
    monkeypatch.setattr(storage_devices, "_PERSISTENT_FILE_ID_VOLUMES", {})
    monkeypatch.setattr(storage_devices, "_OWN_CLOCK_VOLUMES", {})


def test_identity_is_the_files_volume_and_object_id(tmp_path):
    first = tmp_path / "one.flac"
    second = tmp_path / "two.flac"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    first_identity = storage_devices.file_identity(first, first.stat())
    if first_identity is None:
        pytest.skip("The test volume keeps no persistent file IDs.")
    assert first_identity == storage_devices.file_identity(first, os.stat(str(first)))
    assert first_identity[0] == storage_devices.file_identity(second, second.stat())[0]
    assert first_identity[1] != storage_devices.file_identity(second, second.stat())[1]


@pytest.mark.skipif(not hasattr(os, "link"), reason="hard links are unavailable")
def test_a_hard_link_shares_the_files_identity(tmp_path):
    original = tmp_path / "original.flac"
    original.write_bytes(b"a")
    alias = tmp_path / "alias.flac"
    try:
        os.link(original, alias)
    except OSError:
        pytest.skip("The test volume does not support hard links.")
    identity = storage_devices.file_identity(original, original.stat())
    if identity is None:
        pytest.skip("The test volume keeps no persistent file IDs.")
    assert storage_devices.file_identity(alias, alias.stat()) == identity


def test_a_volume_without_persistent_file_ids_stores_no_identity(tmp_path, monkeypatch):
    path = tmp_path / "track.flac"
    path.write_bytes(b"a")
    calls = []
    monkeypatch.setattr(
        storage_devices, "_windows_volume_supports_file_ids", lambda probe: calls.append(probe) or False,
    )
    monkeypatch.setattr(storage_devices, "_posix_volume_supports_file_ids", lambda device: calls.append(device) or False)
    assert storage_devices.file_identity(path, path.stat()) is None
    assert storage_devices.file_identity(path, path.stat()) is None
    assert len(calls) == 1, "the volume's capability is read once per volume"


def test_zero_ids_store_no_identity(tmp_path):
    # Windows directory listings (DirEntry.stat) report st_ino 0: they are never a source.
    listed = SimpleNamespace(st_dev=7, st_ino=0)
    assert storage_devices.file_identity(tmp_path, listed) is None
    assert storage_devices.file_identity(tmp_path, SimpleNamespace(st_dev=0, st_ino=5)) is None


def test_a_volume_id_above_the_signed_range_folds_into_a_bigint(tmp_path, monkeypatch):
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda path, device: True)
    identity = storage_devices.file_identity(tmp_path, SimpleNamespace(st_dev=(1 << 64) - 2, st_ino=(1 << 100)))
    assert identity == (-2, 1 << 100)


def test_the_metadata_read_records_the_identity_from_its_own_stat(tmp_path, monkeypatch):
    path = tmp_path / "Album" / "01 Song.flac"
    path.parent.mkdir()
    path.write_bytes(b"not audio")
    monkeypatch.setattr(metadata, "read_tags", lambda _path: {})
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda probe, device: True)
    stat = path.stat()
    entry = metadata.read_metadata_for_file(path)
    if stat.st_ino == 0:
        pytest.skip("The test filesystem reports no file index.")
    assert (entry["file_volume_id"], entry["file_object_id"]) == storage_devices.file_identity(path, stat)


def test_the_metadata_read_records_no_identity_on_a_volume_without_file_ids(tmp_path, monkeypatch):
    path = tmp_path / "01 Song.flac"
    path.write_bytes(b"not audio")
    monkeypatch.setattr(metadata, "read_tags", lambda _path: {})
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda probe, device: False)
    entry = metadata.read_metadata_for_file(path)
    assert entry["file_volume_id"] is None and entry["file_object_id"] is None


def test_inventory_rows_carry_the_identity_only_when_it_was_read():
    assert _file_identity_columns({"file_volume_id": -3, "file_object_id": 1 << 70}) == {
        "file_volume_id": -3, "file_object_id": str(1 << 70),
    }
    # An entry hydrated from the index has none: the upsert keeps the stored pair.
    assert _file_identity_columns({"path": "x"}) == {"file_volume_id": None, "file_object_id": None}


def test_the_serialized_scan_cache_entry_does_not_grow_with_the_identity():
    from music_app.services.cache import serialize_file_entry

    entry = {
        "path": str(Path("x.flac")), "mtime": 1.0, "size": 1, "album": "A", "album_artist": "B", "title": "T",
        "track_number": 1, "disc_number": 1, "artist": "B", "duration_seconds": 1,
        "file_volume_id": 1, "file_object_id": 2,
    }
    serialized = serialize_file_entry(entry)
    assert "file_volume_id" not in serialized and "file_object_id" not in serialized


@pytest.mark.skipif(os.name != "nt", reason="Windows drive types")
def test_a_windows_drive_has_this_computers_clock_unless_it_is_a_network_drive(tmp_path, monkeypatch):
    path = tmp_path / "track.flac"
    path.write_bytes(b"a")
    assert storage_devices.volume_has_this_computers_clock(path, path.stat().st_dev) is True

    asked = []
    monkeypatch.setattr(
        storage_devices.os.path, "realpath",
        lambda raw, **_options: asked.append(raw) or r"\\example-server\music\track.flac")
    for _file in range(2):  # a mapped drive, or a folder that links to one
        assert storage_devices.volume_has_this_computers_clock(path, 71) is False
    assert len(asked) == 1, "the kind of drive is read once per volume"


def test_a_drive_that_cannot_be_told_has_another_clock_and_is_asked_again(tmp_path, monkeypatch):
    answers = [OSError("not now"), True]

    def kind(*_args):
        answer = answers.pop(0)
        if isinstance(answer, OSError):
            raise answer
        return answer if os.name == "nt" else "ext4"

    monkeypatch.setattr(storage_devices, "_windows_volume_is_local", kind)
    monkeypatch.setattr(storage_devices, "_posix_filesystem", kind)
    found = [storage_devices.volume_has_this_computers_clock(tmp_path, 71) for _file in range(3)]
    assert found == [False, True, True] and answers == []
    assert storage_devices.volume_has_this_computers_clock(tmp_path, 0) is False


def test_posix_volumes_read_their_filesystem_from_the_mount_table_without_touching_mounts(monkeypatch):
    import io

    mountinfo = (
        "22 1 8:1 / / rw,relatime - ext4 /dev/sda1 rw\n"
        "40 22 8:17 / /media/stick rw,relatime - vfat /dev/sdb1 rw\n"
        "41 22 0:50 / /media/share rw,relatime - cifs //example-server/music rw\n"
    )
    monkeypatch.setattr(storage_devices, "open", lambda *args, **kwargs: io.StringIO(mountinfo), raising=False)
    monkeypatch.setattr(storage_devices.os, "stat", lambda *args, **kwargs: pytest.fail("no mount point is stat'ed"))
    if not hasattr(os, "makedev"):  # Windows: the parser still runs, with a stand-in device encoding
        monkeypatch.setattr(storage_devices.os, "makedev", lambda major, minor: major * 1000 + minor, raising=False)
    assert storage_devices._posix_volume_supports_file_ids(os.makedev(8, 1)) is True
    assert storage_devices._posix_volume_supports_file_ids(os.makedev(8, 17)) is False
    assert storage_devices._posix_volume_supports_file_ids(os.makedev(9, 9)) is True

    monkeypatch.setattr(storage_devices.sys, "platform", "linux")
    own_clock = [
        storage_devices.volume_has_this_computers_clock("x", os.makedev(*device))
        for device in ((8, 1), (8, 17), (0, 50), (9, 9))
    ]
    assert own_clock == [True, True, False, False]
