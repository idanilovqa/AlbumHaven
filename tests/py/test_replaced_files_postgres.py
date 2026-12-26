"""The files waiting for the Recycle Bin (services/replaced_files_postgres) on real isolated PostgreSQL. The helper's
answers are given by the tests: no Recycle Bin is asked."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from music_app.services import (
    library_file_changes, musicbrainz_corrections_postgres as corrections, replaced_files_postgres as replaced)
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


ROW = {"field": "convert", "kind": "files_convert", "disc_number": 0, "track_number": 0, "current_value": "APE",
       "proposed_value": "2", "made": "flac", "run_id": "00000000-0000-4000-8000-000000000001"}


def _queue(connection, monkeypatch, *, after=timedelta()):
    """The finished changes the Edits Queue lists ``after`` from now, as (state, format, old files), and its counts."""
    now = datetime.now(timezone.utc) + after
    repository = corrections.MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://test"}, connect=lambda _url: _Held(connection))
    with monkeypatch.context() as patched:
        patched.setattr(corrections, "_utc_now", lambda: now)
        listed = repository.kind_pages(section="applied", kinds=["files_convert"], after=None, limit=50, rows=50)
        kinds = {row["kind"]: (row["albums"], row["rows"]) for row in repository.kinds(section="applied")[0]}
    rows = [row for album in listed["files_convert"]["albums"] for row in album["rows"]]
    return [(row["state"], row["made"], {name["name"]: (name["state"], name["reason"])
                                         for name in row["old_files"].values()}) for row in rows], \
        kinds.get("files_convert", (0, 0))


class _Held:
    """The test's own connection, left open after each use."""

    def __init__(self, connection):
        self._connection = connection

    def __enter__(self):
        return self._connection

    def __exit__(self, *_error):
        return False


def _recount(connection):
    with connection.transaction():
        corrections.lock_corrections(connection)
        corrections.recount_albums(connection, ["rel-cedar"])


def _log(connection):
    return [(row["payload"]["action"], row["payload"].get("message"), row["payload"].get("file_names"))
            for row in connection.execute(
                "select distinct on (event_id) event_id, payload, revision from ops.log_history_events"
                " order by event_id, revision desc").fetchall()]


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


WEEK = timedelta(days=7, hours=1)


def test_a_finished_change_waits_in_the_queue_and_leaves_seven_days_after_its_files_were_settled(songs, monkeypatch):
    connection, _folder, _new = songs
    first, second = _old(songs, 1, "1.ape", queue_row=ROW), _old(songs, 2, "2.ape", queue_row=ROW)
    _recount(connection)
    waiting = {"1.ape": ("waiting", None), "2.ape": ("waiting", None)}
    assert _queue(connection, monkeypatch) == ([("finished", "flac", waiting)], (1, 1))
    assert _queue(connection, monkeypatch, after=timedelta(days=400))[1] == (1, 1), "a waiting file has no time"

    os.remove(first)
    _report(connection, 1, "in_bin")
    assert _queue(connection, monkeypatch, after=timedelta(days=400))[1] == (1, 1), "one still waits"
    os.remove(second)
    _report(connection, 2, "in_bin")
    settled = {"1.ape": ("in_bin", None), "2.ape": ("in_bin", None)}
    assert _queue(connection, monkeypatch, after=timedelta(days=6, hours=23)) == (
        [("finished", "flac", settled)], (1, 1))
    assert _queue(connection, monkeypatch, after=WEEK) == ([], (0, 0))


def _clear(connection):
    return corrections.MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://test"}, connect=lambda _url: _Held(connection),
        on_change=lambda _keys: None).clear_applied(actor_account_id=None, observed_at=datetime.now(timezone.utc))


def test_a_change_whose_old_file_was_not_moved_stays_until_it_is_cleared(songs, monkeypatch):
    connection, _folder, _new = songs
    _old(songs, 1, "1.ape", queue_row=ROW)
    _report(connection, 1, "not_moved", "too_large")
    shown = [("finished", "flac", {"1.ape": ("not_moved", "too_large")})]
    assert _queue(connection, monkeypatch, after=timedelta(days=400)) == (shown, (1, 1))
    assert _clear(connection) >= 1
    assert _queue(connection, monkeypatch) == ([], (0, 0))
    assert _state(connection)[:2] == ("not_moved", "too_large"), "clearing moves and forgets no file"


def test_a_failure_first_told_after_the_change_was_cleared_is_shown(songs, monkeypatch):
    connection, _folder, _new = songs
    _old(songs, 1, "1.ape", queue_row=ROW)
    _old(songs, 2, "2.ape", queue_row=ROW)
    _recount(connection)
    _clear(connection)
    assert _queue(connection, monkeypatch) == ([], (0, 0))
    _report(connection, 1, "not_moved", "in_use")
    assert _queue(connection, monkeypatch)[1] == (1, 1)
    _clear(connection)
    _report(connection, 1, "not_moved", "in_use")
    assert _queue(connection, monkeypatch)[1] == (0, 0), "told again, it stays cleared"


def test_the_same_change_written_again_starts_its_old_files_anew(songs, monkeypatch):
    connection, _folder, _new = songs
    _old(songs, 1, "1.ape", queue_row=ROW)
    _report(connection, 1, "not_moved", "no_room")
    _old(songs, 3, "1.ape", queue_row={**ROW, "run_id": "00000000-0000-4000-8000-000000000002"})
    _recount(connection)
    assert _queue(connection, monkeypatch) == ([("finished", "flac", {"1.ape": ("waiting", None)})], (1, 1))


ENTRY = {"action": "Files converted", "event_type": "files_convert", "source": "musicbrainz", "album": "Tide Tables",
         "message": "Tide Tables: 1 file → FLAC", "file_names": ["1.flac"], "level": "info"}


def test_the_log_entry_says_what_became_of_the_old_file_and_a_failure_has_an_entry_of_its_own_once(songs):
    connection, _folder, _new = songs
    path = _old(songs, 1, "1.ape", queue_row=ROW)
    replaced.log_change(connection, library_id=LIBRARY, album_key="rel-cedar", queue_row=ROW, entry=ENTRY)
    made = ("Files converted", "Tide Tables: 1 file → FLAC", ["1.flac"])
    assert _log(connection) == [made]

    failure = "“1.ape” could not be moved to the Recycle Bin: the file is in use. The old file stays in its folder."
    for _again in range(2):
        _report(connection, 1, "not_moved", "in_use")
    failed = ("Old file not moved", failure, ["1.ape"])
    assert sorted(_log(connection)) == sorted([(made[0], f"Tide Tables: 1 file → FLAC. {failure}", made[2]), failed])
    assert connection.execute("select count(*) as told from ops.log_history_events"
                              " where payload ->> 'action' = 'Old file not moved'").fetchone()["told"] == 1

    os.remove(path)
    _report(connection, 1, "in_bin")
    assert sorted(_log(connection)) == sorted([
        (made[0], "Tide Tables: 1 file → FLAC. “1.ape” was moved to the Recycle Bin.", made[2]), failed])


def test_a_broken_file_and_a_system_without_a_helper_are_told_too(songs, monkeypatch):
    connection, _folder, _new = songs
    _old(songs, 1, "1.ape")
    _report(connection, 1, "not_moved", "refused")
    _old(songs, 2, "2.ape", queue_row=ROW, cannot="unsupported")
    _recount(connection)
    assert {message for action, message, _names in _log(connection) if action == "Old file not moved"} == {
        "“1.ape” could not be moved to the Recycle Bin: Windows refused it. The old file stays in its folder.",
        "“2.ape” could not be moved to the Recycle Bin: this system is not supported yet. "
        "The old file stays in its folder."}
    assert _queue(connection, monkeypatch) == (
        [("finished", "flac", {"2.ape": ("not_moved", "unsupported")})], (1, 1))


def test_an_album_that_left_the_library_takes_its_row_from_the_queue_but_not_its_log_entry(songs, monkeypatch):
    connection, _folder, _new = songs
    path = _old(songs, 1, "1.ape", queue_row=ROW)
    replaced.log_change(connection, library_id=LIBRARY, album_key="rel-cedar", queue_row=ROW, entry=ENTRY)
    connection.execute("delete from library.local_albums where library_id = %s and album_key = 'rel-cedar'", (LIBRARY,))
    os.remove(path)
    _report(connection, 1, "in_bin")
    assert _queue(connection, monkeypatch) == ([], (0, 0))
    assert _log(connection)[0][1] == "Tide Tables: 1 file → FLAC. “1.ape” was moved to the Recycle Bin."


def test_open_pages_are_told_of_each_file_settled_and_read_its_change_again_by_its_id(songs):
    connection, _folder, _new = songs
    path = _old(songs, 1, "1.ape", queue_row=ROW)
    repository = corrections.MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://test"}, connect=lambda _url: _Held(connection))
    change = connection.execute("select id from library.replaced_file_changes").fetchone()["id"]
    told = lambda: connection.execute(  # noqa: E731
        "select count(*) as told from library.change_events where library_id = %s and 'edits_queue' = any(kinds)",
        (LIBRARY,)).fetchone()["told"]

    def files():
        [(found, old)] = repository.old_files(change_ids=[change, change + 1000]).items()
        assert found == change
        return [(file["name"], file["state"], file["reason"]) for file in old.values()]

    before = told()
    assert files() == [("1.ape", "waiting", None)]
    for count, (state, reason) in enumerate([("not_moved", "in_use"), ("not_moved", "in_use"), ("in_bin", None)]):
        if state == "in_bin":
            os.remove(path)
        with connection.transaction():
            _report(connection, 1, state, reason)
        assert files() == [("1.ape", state, reason)]
        assert told() - before == (1, 1, 2)[count], "the same answer again tells nobody"


def test_a_finished_change_is_found_by_its_key_and_is_never_written_again(songs):
    connection, _folder, _new = songs
    _old(songs, 1, "1.ape", queue_row=ROW)
    written = connection.execute(corrections._ALBUM_WRITE_ROWS_SQL, {
        "album_keys": ["rel-cedar"], "picked": True, "may_write": True}).fetchall()
    assert "convert" not in {row["field"] for row in written}
    with connection.transaction():
        connection.execute("set local enable_seqscan = off")
        for sql, params in (
                ("select * from library.replaced_file_changes where library_id = %(library_id)s and album_key = 'rel-cedar'",
                 {"library_id": LIBRARY}),
                (corrections._OLD_FILES_SQL, {"change_ids": [1]}),
                (replaced._CHANGE_TO_LOG_SQL, {**ROW, "library_id": LIBRARY, "album_key": "rel-cedar"}),
                (replaced._SETTLE_CHANGE_SQL, {"change_id": 1, "step": "1", "now": datetime.now(timezone.utc),
                                               "failed": False, "old_file": "{}"})):
            plan = "\n".join(str(row["QUERY PLAN"]) for row in connection.execute("explain " + sql, params).fetchall())
            assert "Seq Scan" not in plan, plan
