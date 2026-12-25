"""The files waiting for the Recycle Bin (services/replaced_files_postgres) on real isolated PostgreSQL. The helper's
answers are given by the tests: no Recycle Bin is asked."""
from __future__ import annotations

import os

import pytest

from music_app.services import library_file_changes, replaced_files_postgres as replaced
from music_app.services.musicbrainz_file_steps import plan_removal
from music_app.services.replaced_files_postgres import ReportRefused
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import _seed

LIBRARY = 1


@pytest.fixture
def songs(monkeypatch, tmp_path):
    """Two songs of rel-cedar with a new file each, beside the old file they came from."""
    setup_url, *_rest = _seed(monkeypatch)
    folder = tmp_path / "Tide Tables"
    folder.mkdir()
    connection = isolatedPostgres._connect(setup_url)
    connection.autocommit = True
    root = connection.execute(
        "insert into library.library_roots (library_id, root_path, root_kind, is_active, metadata)"
        " values (%s, %s, 'main_library', true, '{\"root_id\": \"main\"}'::jsonb) returning id",
        (LIBRARY, str(tmp_path))).fetchone()["id"]
    tracks = connection.execute(
        "select tracks.id from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
        " where albums.album_key = 'rel-cedar' order by tracks.track_number limit 2").fetchall()
    new = []
    for number, track in enumerate(tracks, start=1):
        path = folder / f"0{number}.flac"
        path.write_bytes(b"song")
        connection.execute("update library.local_tracks set track_key = %s where id = %s", (str(path), track["id"]))
        connection.execute("delete from library.local_track_files where track_id = %s", (track["id"],))
        connection.execute("insert into library.local_track_files (track_id, library_root_id, private_path, relative_path,"
                           " metadata) values (%s, %s, %s, %s, '{}'::jsonb)", (track["id"], root, str(path), path.name))
        new.append(str(path))
    yield connection, folder, new
    connection.close()


ROOTS = lambda folder: [{"id": "main", "path": str(folder.parent)}]  # noqa: E731


def _old(songs, step=1, name="Tide Tables.ape", **options):
    connection, folder, new = songs
    path = folder / name
    path.write_bytes(b"the whole album")
    library_file_changes.ignore_original(connection, LIBRARY, step, str(path))
    replaced.hand_over(connection, library_id=LIBRARY, album_key="rel-cedar", kind="split", step_id=step,
                       file={**plan_removal(str(path)), "root_id": "main"}, new_paths=new, **options)
    return path


def _state(connection, step=1):
    row = connection.execute("select state, reason, reported_at is not null as told from library.replaced_files"
                             " where step_id = %s", (step,)).fetchone()
    ignored = connection.execute("select 1 from library.track_file_handoffs where step_id = %s", (step,)).fetchone()
    return row["state"], row["reason"], row["told"], ignored is not None


def _report(connection, step, state, reason=None):
    path = connection.execute("select path from library.replaced_files where step_id = %s", (step,)).fetchone()["path"]
    return replaced.report(connection, LIBRARY, step, path, state, reason)


def _steps(answer):
    return [file["step_id"] for file in answer["files"]]


def test_a_waiting_file_is_given_with_its_exact_identity_and_settled_once_in_the_bin(songs):
    connection, folder, _new = songs
    path = _old(songs)
    status = path.stat()

    [file] = replaced.waiting(connection, LIBRARY, ROOTS(folder))["files"]
    assert (file["path"], file["root_path"], file["size_bytes"], file["mtime_ns"]) == (
        str(path), str(folder.parent), status.st_size, status.st_mtime_ns)
    assert _state(connection) == ("waiting", None, False, True)

    # While the recorded file is still in its folder nobody can say it is in the bin.
    with pytest.raises(ReportRefused):
        _report(connection, 1, "in_bin")
    os.remove(path)
    assert _report(connection, 1, "in_bin")["first"] is True
    assert _state(connection) == ("in_bin", None, True, False), "its path is read by scans again"
    assert _report(connection, 1, "in_bin")["first"] is False, "the same answer again is harmless"
    with pytest.raises(ReportRefused):
        _report(connection, 1, "not_moved", "refused")
    assert replaced.waiting(connection, LIBRARY, ROOTS(folder))["files"] == []


def test_a_file_the_bin_cannot_take_stays_ignored_and_only_one_in_use_is_tried_again(songs):
    connection, folder, _new = songs
    _old(songs, 1)
    _old(songs, 2, "Second.ape")
    assert _report(connection, 1, "not_moved", "too_large")["first"] is True
    assert _report(connection, 2, "not_moved", "in_use")["first"] is True
    assert _state(connection, 1) == ("not_moved", "too_large", True, True)
    assert _state(connection, 2) == ("not_moved", "in_use", True, True)

    assert _steps(replaced.waiting(connection, LIBRARY, ROOTS(folder))) == []
    assert _steps(replaced.waiting(connection, LIBRARY, ROOTS(folder), again=True)) == [2]
    assert _report(connection, 2, "not_moved", "in_use")["first"] is False, "said once"
    os.remove(folder / "Second.ape")
    assert _report(connection, 2, "in_bin")["first"] is False
    assert _state(connection, 2) == ("in_bin", None, True, False)


def test_a_file_whose_song_lost_its_new_file_is_kept_for_good(songs):
    connection, folder, new = songs
    path = _old(songs)
    os.remove(new[1])
    assert replaced.waiting(connection, LIBRARY, ROOTS(folder))["files"] == []
    assert _state(connection) == ("kept", None, True, False) and path.exists()


def test_a_file_played_now_or_under_no_configured_root_waits(songs, monkeypatch):
    connection, folder, _new = songs
    path = _old(songs)
    assert replaced.waiting(connection, LIBRARY, [])["files"] == []
    monkeypatch.setattr(library_file_changes, "originals_playing", lambda *_args, **_options: {str(path)})
    assert replaced.waiting(connection, LIBRARY, ROOTS(folder))["files"] == []
    assert _state(connection) == ("waiting", None, False, True)


def test_new_files_renamed_since_are_found_by_their_songs(songs):
    connection, folder, new = songs
    _old(songs)
    os.rename(new[0], folder / "renamed.flac")
    connection.execute("update library.local_track_files set private_path = %s where private_path = %s",
                       (str(folder / "renamed.flac"), new[0]))
    assert _steps(replaced.waiting(connection, LIBRARY, ROOTS(folder))) == [1]


def test_where_no_helper_exists_the_file_stays_with_its_reason_from_the_start(songs):
    connection, folder, _new = songs
    _old(songs, cannot="unsupported")
    assert _state(connection) == ("not_moved", "unsupported", True, True)
    assert replaced.waiting(connection, LIBRARY, ROOTS(folder), again=True)["files"] == []


def test_pages_follow_the_steps_and_a_second_hand_over_of_a_step_changes_nothing(songs, monkeypatch):
    connection, folder, _new = songs
    monkeypatch.setattr(replaced, "BATCH", 2)
    for step in (1, 2, 3):
        _old(songs, step, f"{step}.ape")
    first = replaced.waiting(connection, LIBRARY, ROOTS(folder))
    assert (_steps(first), first["next_after"]) == ([1, 2], 2)
    last = replaced.waiting(connection, LIBRARY, ROOTS(folder), after=2)
    assert (_steps(last), last["next_after"]) == ([3], None)
    _report(connection, 1, "not_moved", "no_room")
    _old(songs, 1, "1.ape")
    assert _state(connection, 1)[:2] == ("not_moved", "no_room")


@pytest.mark.parametrize("state,reason", [("in_bin", "refused"), ("not_moved", None), ("not_moved", "unsupported"),
                                          ("waiting", None), ("deleted", None)])
def test_a_report_that_is_no_result_is_refused(songs, state, reason):
    connection, _folder, _new = songs
    _old(songs)
    with pytest.raises(ReportRefused):
        _report(connection, 1, state, reason)
    assert _state(connection) == ("waiting", None, False, True)


def test_the_table_has_its_key_and_one_index_on_the_open_files_and_both_reads_use_them(songs):
    connection, _folder, _new = songs
    path = _old(songs)
    names = [row["indexname"] for row in connection.execute(
        "select indexname from pg_indexes where schemaname = 'library' and tablename = 'replaced_files'"
        " order by indexname").fetchall()]
    assert names == ["replaced_files_open_idx", "replaced_files_pkey"]
    keyed = {"library_id": LIBRARY, "step_id": 1, "path": str(path)}
    with connection.transaction():
        connection.execute("set local enable_seqscan = off")
        for sql, params, index in ((replaced._OPEN_SQL, {**keyed, "after": 0, "again": True, "limit": 10}, names[0]),
                                   (replaced._ONE_SQL, keyed, names[1])):
            plan = "\n".join(str(row["QUERY PLAN"]) for row in connection.execute("explain " + sql, params).fetchall())
            assert index in plan
