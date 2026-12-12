"""Write-time verification, step 3 (design 2026-12-08, section 4).

The writer compares the identity of the file it opened with the stored one; on a mismatch it re-reads that one
file and writes only when it is still the same track. Otherwise it stops with a readable error and queues a
reconcile of the file, and never writes the edit onto another track.
"""
from __future__ import annotations

import pytest

from music_app.services import media_write_reservations as reservations
from music_app.services import storage_devices
from music_app.services.file_lock_keys import local_path_key


class _Lease:
    def __init__(self):
        self.executed: list[tuple[str, dict]] = []
        self.closed = False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def __exit__(self, *_exc):
        self.closed = True


LOADED = {"album": "Tender Buttons", "album_artist": "Broadcast", "disc_number": 1, "track_number": "3/14",
          "duration_seconds": 181}


@pytest.fixture
def song(tmp_path, monkeypatch):
    path = tmp_path / "song.flac"
    path.write_bytes(b"media")
    identities = {"identity": (7, 100)}
    monkeypatch.setattr(storage_devices, "file_identity", lambda _path, _stat: identities["identity"])
    monkeypatch.setattr(reservations, "file_identity", lambda _path, _stat: identities["identity"])
    return str(path), identities


def _held(path, stored, aliases=()):
    lease = _Lease()
    files = {} if stored is None else {local_path_key(path): reservations.StoredFile(stored, aliases)}
    return reservations.MediaWriteReservation(lease, ["album:x"], files), lease


def test_the_stored_identity_writes_without_a_reread_or_a_statement(song):
    path, _identities = song
    held, lease = _held(path, (7, 100))
    reads: list[object] = []
    with held.verified_media_write(path, LOADED, read_current=reads.append):
        pass
    held.release()
    assert reads == [] and lease.executed == [] and lease.closed


def test_a_replaced_file_that_is_still_the_same_track_is_written_and_its_identity_stored(song):
    path, identities = song
    identities["identity"] = (7, 200)  # saved by another program: new file, same song
    held, lease = _held(path, (7, 100))
    with held.verified_media_write(path, LOADED, read_current=lambda _p: {**LOADED, "duration_seconds": 182}):
        pass
    held.release()
    [(sql, params)] = lease.executed
    assert "update library.local_track_files" in sql
    assert params == {"path_keys": [local_path_key(path)], "volume_ids": [7], "object_ids": ["200"]}


@pytest.mark.parametrize("loaded", [
    {key: value for key, value in LOADED.items() if key != "duration_seconds"},
    {key: value for key, value in LOADED.items() if key != "disc_number"},
    {**LOADED, "album_artist": ""},
], ids=["index-row-without-duration", "index-row-without-disc", "blank-album-artist"])
def test_a_field_one_side_does_not_know_is_no_evidence_of_another_track(song, loaded):
    """A database restored onto copied media stores other identities: every write re-reads, and an index row
    without a duration or disc number is still the same track (FTC-TAGS-026P, 2026-12-08)."""
    path, identities = song
    identities["identity"] = (7, 200)
    held, _lease = _held(path, (7, 100))
    with held.verified_media_write(path, loaded, read_current=lambda _p: dict(LOADED)):
        pass
    held.release()


@pytest.mark.parametrize("current", [
    {**LOADED, "track_number": 4},
    {**LOADED, "track_number": None},
    {**LOADED, "album": "Haha Sound"},
    {**LOADED, "duration_seconds": 240},
])
def test_another_track_at_the_path_stops_with_a_readable_error_and_a_reconcile(song, current):
    path, identities = song
    identities["identity"] = (7, 300)
    held, lease = _held(path, (7, 100))
    reconciled: list[str] = []
    wrote: list[bool] = []
    with pytest.raises(reservations.MediaFileChanged, match="replaced on disk"):
        with held.verified_media_write(path, LOADED, read_current=lambda _p: current,
                                       queue_reconcile=reconciled.append):
            wrote.append(True)
    held.release()
    assert wrote == [] and reconciled == [path] and lease.executed == []


def test_a_file_gone_from_disk_stops_with_a_readable_error(tmp_path):
    path = str(tmp_path / "gone.flac")
    held, _lease = _held(path, (7, 100))
    reconciled: list[str] = []
    with pytest.raises(reservations.MediaFileChanged, match="no longer on disk"):
        with held.verified_media_write(path, LOADED, queue_reconcile=reconciled.append):
            pass
    assert reconciled == [path]


def test_a_file_without_a_stored_identity_is_written_and_its_identity_stored(song):
    path, _identities = song
    held, lease = _held(path, None)
    with held.verified_media_write(path, LOADED, read_current=lambda _p: pytest.fail("no stored identity")):
        pass
    held.release()
    assert lease.executed[0][1]["object_ids"] == ["100"]


def test_release_closes_the_lease_once(song):
    path, _identities = song
    held, lease = _held(path, (7, 100))
    held.release()
    lease.closed = False
    held.release()
    assert lease.closed is False


def test_a_replaced_file_replaced_again_before_the_reread_stops(song):
    path, identities = song
    identities["identity"] = (7, 200)
    held, _lease = _held(path, (7, 100))
    with pytest.raises(reservations.MediaFileChanged, match="replaced on disk"):
        with held.verified_media_write(
            path, LOADED, read_current=lambda _p: {**LOADED, "file_volume_id": 7, "file_object_id": 300},
        ):
            pass


def test_the_files_other_indexed_paths_are_suppressed_while_it_is_written(song, tmp_path):
    from music_app.services.library_watch_suppression import is_library_watch_event_suppressed

    path, _identities = song
    alias = str(tmp_path / "Hoard" / "song.flac")
    held, _lease = _held(path, (7, 100), aliases=(alias,))
    with held.verified_media_write(path, LOADED):
        assert is_library_watch_event_suppressed(alias.upper() if alias[1:2] == ":" else alias)
