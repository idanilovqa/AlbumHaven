"""Write-time verification, step 3 (design 2026-12-08, section 4).

The writer compares the identity of the file it opened with the one checked before the save's first write, or with
the stored one. Another file stops it with a readable error and a queued reconcile, and is never written.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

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


def test_the_stored_file_is_written_without_a_statement(song):
    path, _identities = song
    held, lease = _held(path, (7, 100))
    with held.verified_media_write(path):
        pass
    held.release()
    assert lease.executed == [] and lease.closed


def test_a_checked_file_is_written_and_its_new_identity_stored(song):
    path, identities = song
    identities["identity"] = (7, 200)  # saved by another program: new file, same song
    held, lease = _held(path, (7, 100))
    held.songs_checked({path: (7, 200)})
    with held.verified_media_write(path):
        pass
    held.release()
    [(sql, params)] = lease.executed
    assert "update library.local_track_files" in sql
    assert params == {"path_keys": [local_path_key(path)], "volume_ids": [7], "object_ids": ["200"]}


@pytest.mark.parametrize("checked", [None, (7, 100)], ids=["nobody-checked-it", "exchanged-after-the-check"])
def test_another_file_at_the_path_stops_with_a_readable_error_and_a_reconcile(song, checked):
    path, identities = song
    identities["identity"] = (7, 300)
    held, lease = _held(path, (7, 100))
    held.queue_reconcile = (reconciled := []).append
    if checked:
        held.songs_checked({path: checked})
    with pytest.raises(reservations.MediaFileChanged, match="another file has taken its place"):
        with held.verified_media_write(path):
            pytest.fail("another file must never be written")
    held.release()
    assert reconciled == [path] and lease.executed == []


def test_a_file_gone_from_disk_stops_with_a_readable_error(tmp_path):
    path = str(tmp_path / "gone.flac")
    held, _lease = _held(path, (7, 100))
    held.queue_reconcile = (reconciled := []).append
    with pytest.raises(reservations.MediaFileChanged, match="no longer on disk"):
        with held.verified_media_write(path):
            pass
    assert reconciled == [path]


def test_a_file_without_a_stored_identity_is_written_and_its_identity_stored(song):
    path, _identities = song
    held, lease = _held(path, None)
    with held.verified_media_write(path):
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


def test_the_files_other_indexed_paths_are_suppressed_while_it_is_written(song, tmp_path):
    from music_app.services.library_watch_suppression import is_library_watch_event_suppressed

    path, _identities = song
    alias = str(tmp_path / "Hoard" / "song.flac")
    held, _lease = _held(path, (7, 100), aliases=(alias,))
    with held.verified_media_write(path):
        assert is_library_watch_event_suppressed(alias.upper() if alias[1:2] == ":" else alias)


class _GrantLease(_Lease):
    """Queues behind another reservation once, then is granted."""

    def execute(self, sql, params=None):
        super().execute(sql, params)
        self.granted = "set holder_pid = activity.pid, holder_started_at = activity.backend_start, granted_at" in sql
        return self

    def fetchone(self):
        return {"ticket": 1, "resource_keys": ["album:x"], "stored_files": [], "present": True, "free": True,
                "granted": self.granted}


@pytest.fixture
def leases(monkeypatch):
    from music_app.services import save_tasks

    taken: list[_GrantLease] = []
    monkeypatch.setattr(reservations, "session_connection", lambda _url: taken.append(_GrantLease()) or taken[-1])
    monkeypatch.setattr(save_tasks, "_media_writes", lambda: reservations.MediaWriteReservations("postgresql://made-up"))
    return taken


@pytest.mark.parametrize("caller", ["unnamed", "tag_edit", "watcher", "duplicate_removal"])
@pytest.mark.parametrize("count, size", [(1024, "up to"), (1025, "over")])
def test_both_grant_statements_name_their_caller_after_the_unchanged_mark(leases, caller, count, size):
    reservations.MediaWriteReservations("postgresql://made-up").acquire(
        (f"album:{index}" for index in range(count)), caller=caller,
    )

    marked = [sql for sql, _params in leases[0].executed if "media-write-grant" in sql]
    assert len(marked) == 2, "the enqueue and the later grant"
    assert {sql.splitlines()[0] for sql in marked} == {f"/* media-write-grant */ /* {caller}, {size} 1024 keys asked */"}
    assert reservations.GRANT_STATEMENT_MARK == "/* media-write-grant */"


def test_an_unknown_caller_is_refused_before_a_connection_is_taken(monkeypatch):
    monkeypatch.setattr(reservations, "session_connection", lambda _url: pytest.fail("a connection was taken"))
    with pytest.raises(ValueError):
        reservations.MediaWriteReservations("postgresql://made-up").acquire({"album:x"}, caller="*/ anything")


def _asked_by(leases):
    return leases[0].executed[0][0].splitlines()[0]


def test_a_reservation_that_gives_no_name_is_logged_as_unnamed(leases):
    from music_app.services import save_tasks

    save_tasks.acquire_structural_tag_edit_reservation({"album:x"})
    assert _asked_by(leases) == "/* media-write-grant */ /* unnamed, up to 1024 keys asked */"


def test_a_tag_edit_requests_name_reaches_the_statement(leases):
    """The route passes it (test_api_wave_a_asgi_routes.py)."""
    from music_app.services import save_tasks

    asyncio.run(save_tasks.acquire_structural_tag_edit_reservation_async({"album:x"}, caller="tag_edit"))
    assert _asked_by(leases) == "/* media-write-grant */ /* tag_edit, up to 1024 keys asked */"


def test_a_duplicate_removals_name_reaches_the_statement(leases):
    from music_app.services.duplicate_copy_removal import DuplicateCopyRemovalService

    config = {"hmac": {"secret": "s" * 32, "key_version": 1}}
    DuplicateCopyRemovalService(config, publisher=object())._reservation_acquirer({"album:x"})
    assert _asked_by(leases) == "/* media-write-grant */ /* duplicate_removal, up to 1024 keys asked */"


def test_the_watchers_name_reaches_the_statement(leases, monkeypatch):
    from music_app.services import library_roots, scan_cache_persistence, targeted_library_reconciliation
    from music_app.services.library_watch_host import LibraryWatchHost

    class Assembled(Exception):
        pass

    def reconciler(_config, *, reservation_acquirer, **_options):
        reservation_acquirer({"album:x"})
        raise Assembled

    monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [])
    monkeypatch.setattr(scan_cache_persistence, "select_scan_cache_adapter", lambda _config: object())
    monkeypatch.setattr(targeted_library_reconciliation, "TargetedLibraryReconciler", reconciler)
    host = LibraryWatchHost(
        SimpleNamespace(config={"SUPPORTED_EXTENSIONS": {".flac"}}, logger=None,
                        library_watch_health_service=SimpleNamespace(publication_guard=None)),
        after_commit=None, invalidate_cover_paths=None,
    )
    with pytest.raises(Assembled):
        host.build()
    host.targeted_executor.shutdown(wait=False)
    assert _asked_by(leases) == "/* media-write-grant */ /* watcher, up to 1024 keys asked */"


def test_a_file_changed_without_its_size_or_time_is_opened_when_it_is_read_again(song):
    path, _identities = song
    held, lease = _held(path, (7, 100))
    held.queue_reconcile = lambda asked: lease.executed.append(("asked", asked))
    held.read_again(path, by_its_tags=True)
    [(sql, params), asked] = lease.executed
    assert "'{scan_cache,file_entry,mtime}', '0'" in sql and params == {"path": path}
    assert asked == ("asked", path), "once its stored time matches no file"
