"""What became of the files the app replaced (services/replaced_files_postgres) on real isolated PostgreSQL. The
outcomes are given by the tests: no Recycle Bin is asked."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from music_app.services import (
    library_file_changes, musicbrainz_corrections_postgres as corrections, replaced_files_postgres as replaced)
from music_app.services.musicbrainz_file_steps import plan_removal
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import _seed

LIBRARY = 1


@pytest.fixture
def folder(monkeypatch, tmp_path):
    """(connection, the folder the old files are in), with rel-cedar in the library."""
    setup_url, *_rest = _seed(monkeypatch)
    connection = isolatedPostgres._connect(setup_url)
    connection.autocommit = True
    yield connection, tmp_path
    connection.close()


def _told(folder, state, reason=None, *, step=1, name="1.ape", **options):
    """What became of the step's old file, recorded as the step does; whether its album's counts are due."""
    connection, path = folder
    old = path / name
    if not old.exists():
        old.write_bytes(b"the whole album")
        library_file_changes.ignore_original(connection, LIBRARY, step, str(old))
    with connection.transaction():
        return replaced.record(connection, library_id=LIBRARY, album_key="rel-cedar", kind="split", step_id=step,
                               file={**plan_removal(str(old)), "root_id": "main", "root_path": str(path)}, state=state,
                               reason=reason, **options)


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
        kinds = {row["kind"]: (row["albums"], row["rows"]) for row in repository.kinds(sections=("applied",))[0]["applied"]}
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
    row = connection.execute("select state, reason from library.replaced_files where step_id = %s", (step,)).fetchone()
    return row["state"], row["reason"], library_file_changes.ignores_original(connection, LIBRARY, step)


@pytest.mark.parametrize("state,reason,ignored", [
    ("in_bin", None, False), ("gone", None, False), ("kept", None, False), ("unknown", None, False),
    ("not_moved", "too_large", True), ("not_moved", "in_use", True), ("not_moved", "unsupported", True)])
def test_an_outcome_is_kept_and_only_a_file_the_bin_cannot_take_stays_ignored(folder, state, reason, ignored):
    connection, path = folder
    assert _told(folder, state, reason) is False, "with no queue row there is nothing to count"
    assert _state(connection) == (state, reason, ignored)
    assert replaced.is_recorded(connection, LIBRARY, 1, str(path / "1.ape"))
    assert not replaced.is_recorded(connection, LIBRARY, 2, str(path / "1.ape"))


def test_a_later_step_of_the_same_path_replaces_what_was_known(folder):
    connection, _path = folder
    _told(folder, "not_moved", "no_room")
    _told(folder, "in_bin", step=2)
    assert _state(connection, 2)[0] == "in_bin"
    assert connection.execute("select count(*) as files from library.replaced_files").fetchone()["files"] == 1


def test_a_file_an_older_version_recorded_without_its_size_is_kept_too(folder):
    connection, path = folder
    with connection.transaction():
        replaced.record(connection, library_id=LIBRARY, album_key="rel-cedar", kind="broken", step_id=1,
                        file={"source": str(path / "old.flac"), "root_id": "main"}, state="gone")
    assert _state(connection) == ("gone", None, False)


def test_the_table_is_read_by_its_key_alone(folder):
    connection, path = folder
    _told(folder, "in_bin")
    assert [row["indexname"] for row in connection.execute(
        "select indexname from pg_indexes where schemaname = 'library' and tablename = 'replaced_files'").fetchall()] \
        == ["replaced_files_pkey"]
    with connection.transaction():
        connection.execute("set local enable_seqscan = off")
        plan = connection.execute("explain " + replaced._ONE_SQL, {
            "library_id": LIBRARY, "step_id": 1, "path": str(path / "1.ape")}).fetchall()
    assert "replaced_files_pkey" in "\n".join(str(row["QUERY PLAN"]) for row in plan)


WEEK = timedelta(days=7, hours=1)


def test_a_finished_change_leaves_seven_days_after_its_last_file_was_settled(folder, monkeypatch):
    connection, _path = folder
    assert _told(folder, "in_bin", step=1, name="1.ape", queue_row=ROW) is True
    assert _told(folder, "not_moved", "in_use", step=2, name="2.ape", queue_row=ROW) is True
    _recount(connection)
    known = {"1.ape": ("in_bin", None), "2.ape": ("not_moved", "in_use")}
    assert _queue(connection, monkeypatch) == ([("finished", "flac", known)], (1, 1))
    assert _queue(connection, monkeypatch, after=timedelta(days=400))[1] == (1, 1), "one is still tried again"

    assert _told(folder, "in_bin", step=2, name="2.ape", queue_row=ROW) is True
    _recount(connection)
    known["2.ape"] = ("in_bin", None)
    assert _queue(connection, monkeypatch, after=timedelta(days=6, hours=23)) == (
        [("finished", "flac", known)], (1, 1))
    assert _queue(connection, monkeypatch, after=WEEK) == ([], (0, 0))


def _clear(connection):
    return corrections.MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://test"}, connect=lambda _url: _Held(connection),
        on_change=lambda _keys: None).clear_applied(actor_account_id=None, observed_at=datetime.now(timezone.utc))


def test_a_change_whose_old_file_was_not_moved_stays_until_it_is_cleared(folder, monkeypatch):
    connection, _path = folder
    _told(folder, "not_moved", "too_large", queue_row=ROW)
    _recount(connection)
    shown = [("finished", "flac", {"1.ape": ("not_moved", "too_large")})]
    assert _queue(connection, monkeypatch, after=timedelta(days=400)) == (shown, (1, 1))
    assert _clear(connection) >= 1
    assert _queue(connection, monkeypatch) == ([], (0, 0))
    assert _state(connection)[:2] == ("not_moved", "too_large"), "clearing moves and forgets no file"


def test_a_cleared_change_is_shown_again_only_for_a_file_that_fails_for_the_first_time(folder, monkeypatch):
    connection, _path = folder
    _told(folder, "not_moved", "in_use", step=1, name="1.ape", queue_row=ROW)
    _recount(connection)
    _clear(connection)
    assert _told(folder, "not_moved", "in_use", step=1, name="1.ape", queue_row=ROW) is False
    _told(folder, "not_moved", "too_large", step=1, name="1.ape", queue_row=ROW)
    _recount(connection)
    assert _queue(connection, monkeypatch)[1] == (0, 0), "the same file told again: it stays cleared"
    _told(folder, "not_moved", "in_use", step=2, name="2.ape", queue_row=ROW)
    _recount(connection)
    assert _queue(connection, monkeypatch)[1] == (1, 1)


def test_the_same_change_written_again_starts_its_old_files_anew(folder, monkeypatch):
    connection, _path = folder
    _told(folder, "not_moved", "no_room", queue_row=ROW)
    _told(folder, "in_bin", step=3, queue_row={**ROW, "run_id": "00000000-0000-4000-8000-000000000002"})
    _recount(connection)
    assert _queue(connection, monkeypatch) == ([("finished", "flac", {"1.ape": ("in_bin", None)})], (1, 1))


ENTRY = {"action": "Files converted", "event_type": "files_convert", "source": "musicbrainz", "album": "Tide Tables",
         "message": "Tide Tables: 1 file → FLAC", "file_names": ["1.flac"], "level": "info"}


def test_the_log_entry_ends_in_what_became_of_the_old_file_and_a_failure_has_one_entry_of_its_own(folder):
    connection, _path = folder
    _told(folder, "not_moved", "in_use", queue_row=ROW)
    replaced.log_change(connection, library_id=LIBRARY, album_key="rel-cedar", queue_row=ROW, entry=ENTRY)
    failure = "“1.ape” could not be moved to the Recycle Bin yet: the file is in use. The app will try again."
    failed = ("Old file not moved", failure, ["1.ape"])
    made = ("Files converted", f"Tide Tables: 1 file → FLAC. {failure}", ["1.flac"])
    assert sorted(_log(connection)) == sorted([made, failed])
    _told(folder, "not_moved", "in_use", queue_row=ROW)
    assert connection.execute("select count(*) as told from ops.log_history_events"
                              " where payload ->> 'action' = 'Old file not moved'").fetchone()["told"] == 1

    # The writer's next pass moved it.
    _told(folder, "in_bin", queue_row=ROW)
    assert sorted(_log(connection)) == sorted([
        (made[0], "Tide Tables: 1 file → FLAC. “1.ape” was moved to the Recycle Bin.", made[2]), failed])


def test_a_broken_file_and_a_system_without_a_known_bin_are_told_too(folder, monkeypatch):
    connection, _path = folder
    _told(folder, "not_moved", "refused", step=1, name="1.ape")
    _told(folder, "not_moved", "unsupported", step=2, name="2.ape", queue_row=ROW)
    _recount(connection)
    assert {message for action, message, _names in _log(connection) if action == "Old file not moved"} == {
        "“1.ape” could not be moved to the Recycle Bin: Windows refused it. The old file stays in its folder.",
        "“2.ape” could not be moved to the Recycle Bin: this system is not supported yet. "
        "The old file stays in its folder."}
    assert _queue(connection, monkeypatch) == (
        [("finished", "flac", {"2.ape": ("not_moved", "unsupported")})], (1, 1))


def test_an_album_that_left_the_library_takes_its_row_from_the_queue_but_not_its_log_entry(folder, monkeypatch):
    connection, _path = folder
    _told(folder, "not_moved", "in_use", queue_row=ROW)
    replaced.log_change(connection, library_id=LIBRARY, album_key="rel-cedar", queue_row=ROW, entry=ENTRY)
    connection.execute("delete from library.local_albums where library_id = %s and album_key = 'rel-cedar'", (LIBRARY,))
    assert _told(folder, "in_bin", queue_row=ROW) is False
    assert _queue(connection, monkeypatch) == ([], (0, 0))
    assert "Tide Tables: 1 file → FLAC. “1.ape” was moved to the Recycle Bin." in {
        message for _action, message, _names in _log(connection)}


def test_a_finished_change_is_found_by_its_key_and_is_never_written_again(folder):
    connection, _path = folder
    _told(folder, "in_bin", queue_row=ROW)
    written = connection.execute(corrections._ALBUM_WRITE_ROWS_SQL, {
        "album_keys": ["rel-cedar"], "picked": True, "may_write": True}).fetchall()
    assert "convert" not in {row["field"] for row in written}
    with connection.transaction():
        connection.execute("set local enable_seqscan = off")
        for sql, params in (
                ("select * from library.replaced_file_changes where library_id = %(library_id)s and album_key = 'rel-cedar'",
                 {"library_id": LIBRARY}),
                (replaced._CHANGE_TO_LOG_SQL, {**ROW, "library_id": LIBRARY, "album_key": "rel-cedar"}),
                (replaced._SETTLE_CHANGE_SQL, {"change_id": 1, "step": "1", "now": datetime.now(timezone.utc),
                                               "failed": False, "old_file": "{}"})):
            plan = "\n".join(str(row["QUERY PLAN"]) for row in connection.execute("explain " + sql, params).fetchall())
            assert "Seq Scan" not in plan, plan
