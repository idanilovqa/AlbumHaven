"""The gallery catch-up's pacing and its /status coverage check, without a database (owner, 12-04; 0344)."""
from __future__ import annotations

from contextlib import contextmanager

import pytest

from music_app.services import gallery_membership_catch_up as catch_up


@pytest.fixture(autouse=True)
def _fresh_module_state(monkeypatch):
    monkeypatch.setattr(catch_up, "_PACING_LOGGED", False)
    monkeypatch.setattr(catch_up, "_LAST_STATUS_CHECK", {})
    monkeypatch.delenv(catch_up.PACING_BATCH_ALBUMS_ENV, raising=False)
    monkeypatch.delenv(catch_up.PACING_PAUSE_MS_ENV, raising=False)


def test_unset_pacing_runs_at_the_production_defaults():
    assert catch_up.pacing() == (250, 0.0)


@pytest.mark.parametrize("batch, pause, expected", [
    ("1", "400", (1, 0.4)),
    ("0", "-5", (1, 0.0)),          # clamped up
    ("999", "99999", (250, 2.0)),   # clamped down
    ("many", "slow", (250, 0.0)),   # not numbers: the defaults
])
def test_test_only_pacing_is_clamped(monkeypatch, batch, pause, expected):
    monkeypatch.setenv(catch_up.PACING_BATCH_ALBUMS_ENV, batch)
    monkeypatch.setenv(catch_up.PACING_PAUSE_MS_ENV, pause)
    assert catch_up.pacing() == expected


def test_set_pacing_is_logged_once(monkeypatch, caplog):
    monkeypatch.setenv(catch_up.PACING_BATCH_ALBUMS_ENV, "1")
    catch_up.pacing()
    catch_up.pacing()
    assert sum("test pacing" in record.getMessage() for record in caplog.records) == 1


class _Executor:
    def __init__(self):
        self.submitted = []

    def submit(self, function, *args):
        self.submitted.append((function, args))


_READY = {"startup_warmup_complete": True, "relation_projection_ready": True}


@pytest.mark.parametrize("library_state", [
    {}, {"startup_warmup_complete": True}, {"relation_projection_ready": True},
], ids=["starting", "relations-not-ready", "warm-up-running"])
def test_status_schedules_no_check_until_start_up_preparation_finishes_with_ready_relations(monkeypatch, library_state):
    """FTC-GALLERY-STARTUP-005Q: a stale projection's start-up rebuilds the headers itself; the poll starting a
    whole-library catch-up beside it filled the selected-artist page's tree and slowed album details."""
    executor = _Executor()
    monkeypatch.setattr(catch_up, "_EXECUTOR", executor)
    monkeypatch.setattr(catch_up, "_LAST_STATUS_CHECK", {})
    assert not catch_up.schedule_status_check(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://starting"}, lambda: None, library_state=library_state)
    assert executor.submitted == []


def test_status_schedules_at_most_one_check_every_interval_and_touches_no_database(monkeypatch):
    """Counted: many polling tabs schedule one check per interval; the request itself opens no connection."""
    executor = _Executor()
    clock = [100.0]
    monkeypatch.setattr(catch_up, "_EXECUTOR", executor)
    monkeypatch.setattr(catch_up.time, "monotonic", lambda: clock[0])
    opened = []
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://status-check"}

    scheduled = [catch_up.schedule_status_check(config, lambda: opened.append(1), library_state=_READY) for _poll in range(20)]
    clock[0] += catch_up.STATUS_CHECK_INTERVAL_SECONDS
    scheduled.append(catch_up.schedule_status_check(config, lambda: opened.append(1), library_state=_READY))

    assert scheduled.count(True) == 2 and len(executor.submitted) == 2
    assert opened == [], "the status request opened a connection"
    assert [function for function, _args in executor.submitted] == [catch_up.check_coverage] * 2


def test_a_browse_only_process_schedules_no_check(monkeypatch):
    executor = _Executor()
    monkeypatch.setattr(catch_up, "_EXECUTOR", executor)
    assert not catch_up.schedule_status_check(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://browse", "SHARED_LIBRARY_BROWSE_ONLY": True}, lambda: None,
        library_state=_READY)
    assert executor.submitted == []


def _connection(row, statements):
    class Connection:
        def execute(self, sql, params=None):
            statements.append(" ".join(str(sql).split())[:60])
            return type("Cursor", (), {"fetchone": lambda _self: row, "fetchall": lambda _self: [row]})()

        def commit(self):
            statements.append("commit")

    @contextmanager
    def connect():
        yield Connection()

    return connect


def test_the_coverage_check_is_one_read_when_every_header_is_covered(monkeypatch):
    """Counted: one statement, no cursor written, nothing started, no build."""
    statements = []
    monkeypatch.setattr(catch_up, "start_queued_catch_up", lambda *_a: pytest.fail("started a catch-up"))
    monkeypatch.setattr(catch_up, "catch_up_lagging_headers", lambda *_a: pytest.fail("built inline"))

    started = catch_up.check_coverage({}, _connection({"library_id": 1, "uncovered": [], "waiting": False}, statements))

    assert started is False
    assert len(statements) == 1


def test_an_uncovered_header_records_the_cursor_and_starts_the_catch_up(monkeypatch):
    statements, started = [], []
    monkeypatch.setattr(catch_up, "start_queued_catch_up", lambda config, connect: started.append(config) or True)

    assert catch_up.check_coverage({"a": 1}, _connection({"library_id": 1, "uncovered": ["s" * 64], "waiting": False},
                                                         statements))

    assert len(statements) == 3, statements  # the read, the cursor upsert, the commit
    assert "gallery_membership_catch_up" in statements[1]
    assert started == [{"a": 1}]
