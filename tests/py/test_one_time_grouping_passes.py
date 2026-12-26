"""The one-time grouping passes' start (one_time_grouping_passes): a library whose passes are all ready at their
current versions costs one keyed read and queues nothing; a pass of an older version, or not yet run, is pending,
in the order regroup, carry, copy labels; switched off, the start reads nothing."""
from __future__ import annotations

import pytest

from music_app.services import one_time_grouping_passes as passes


class Connection:
    def __init__(self, ready):
        self.ready = ready
        self.statements = []

    def execute(self, sql, params=None):
        self.statements.append(" ".join(sql.split()))
        rows = ([{"library_id": 7}] if "from app.bootstrap_owners" in sql
                else [{"pass": name, "version": version} for name, version in self.ready])
        return type("Rows", (), {"fetchone": lambda _self: rows[0] if rows else None,
                                 "fetchall": lambda _self: list(rows)})()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def _current():
    return [(name, version) for name, version in passes._versions().items()]


def test_all_ready_at_their_versions_is_nothing_pending_and_queues_nothing(monkeypatch):
    connection = Connection(_current())
    assert passes.pending_passes(connection) == []
    assert len(connection.statements) == 2, "the library and its ready passes: two keyed reads"

    import music_app.worker as worker

    monkeypatch.setattr(worker, "enqueue", lambda *_a, **_k: pytest.fail("nothing pending: nothing queued"))
    runner = passes.GroupingPasses({"ALBUM_HAVEN_APP_DATABASE_URL": "x", passes.ENABLED_KEY: "1"},
                                   connect=lambda _url: Connection(_current()))
    runner.start()
    runner._thread.join(5)
    assert not runner._thread.is_alive()


def _held_requests(monkeypatch):
    """A request in flight until the returned event is set; the wait is on record."""
    import threading

    from music_app.services import foreground_requests

    answered, waiting = threading.Event(), threading.Event()

    def wait_between_requests(stop=None):
        waiting.set()
        assert answered.wait(5)

    monkeypatch.setattr(foreground_requests, "wait_between_requests", wait_between_requests)
    return answered, waiting


def test_the_start_reads_nothing_itself_and_pending_passes_run_on_their_thread_once_no_request_is_in_flight(monkeypatch):
    """The start read the passes' state on its caller, an app start's event loop, and ran them beside the first pages."""
    import threading

    answered, waiting = _held_requests(monkeypatch)
    opened, ran = [], threading.Event()

    def connect(_url):
        opened.append(threading.current_thread().name)
        return Connection([])

    runner = passes.GroupingPasses({"ALBUM_HAVEN_APP_DATABASE_URL": "x", passes.ENABLED_KEY: "1"}, connect=connect)
    monkeypatch.setattr(runner, "run", ran.set)
    runner.start()
    assert waiting.wait(5)
    assert opened == [] and not ran.is_set(), "nothing is read or run while a request is in flight"
    answered.set()
    assert ran.wait(5), "the pending passes still run"
    assert opened == ["albumhaven-grouping-passes"]


def test_a_stop_during_the_wait_ends_the_start_and_reads_nothing(monkeypatch):
    runner = passes.GroupingPasses({"ALBUM_HAVEN_APP_DATABASE_URL": "x", passes.ENABLED_KEY: "1"},
                                   connect=lambda _url: pytest.fail("stopped: no connection"))
    runner.start(after_seconds=30)
    runner.stop()
    assert not runner._thread.is_alive()


def test_every_batch_of_a_pass_steps_aside_for_a_request_in_flight(monkeypatch):
    from music_app.services import foreground_requests

    asides = []
    monkeypatch.setattr(foreground_requests, "step_aside", lambda: asides.append(1) or 0.0)
    monkeypatch.setattr(passes, "run_passes", lambda _config, _connection, *, stopped, **_rest: [stopped(), stopped()] == [False, False])
    runner = passes.GroupingPasses({"ALBUM_HAVEN_APP_DATABASE_URL": "x"}, connect=lambda _url: Connection([]))
    assert runner.run() is True
    assert len(asides) == 2


def test_a_pass_of_an_older_version_or_not_yet_run_is_pending_in_order():
    versions = dict(_current())
    connection = Connection([("regroup", versions["regroup"] - 1), ("copy_labels", versions["copy_labels"])])
    assert passes.pending_passes(connection) == ["regroup", "carry"]


def test_switched_off_the_start_reads_nothing():
    runner = passes.GroupingPasses({"ALBUM_HAVEN_APP_DATABASE_URL": "x", passes.ENABLED_KEY: "0"},
                                   connect=lambda _url: pytest.fail("off: no connection"))
    runner.start()


def test_a_pass_that_stops_ends_the_run_and_later_passes_wait(monkeypatch):
    from music_app.services import album_copy_label_pass, album_part_carry_over, album_regroup_backfill

    ran = []

    class Commits(Connection):
        def commit(self):
            pass

    monkeypatch.setattr(album_regroup_backfill, "apply", lambda *_a, **_k: ran.append("regroup") or {"ready": True})
    monkeypatch.setattr(album_part_carry_over, "carry_pass", lambda *_a, **_k: ran.append("carry") or {"ready": False})
    monkeypatch.setattr(album_copy_label_pass, "apply", lambda *_a, **_k: pytest.fail("waits for carry"))
    assert passes.run_passes({}, Commits([]), report=lambda _line: None) is False
    assert ran == ["regroup", "carry"]


def test_each_finished_pass_is_reported_with_its_duration_and_result(monkeypatch):
    """The cost of a pass on a real library is on record: its name, how long it took and what it counted."""
    from music_app.services import album_copy_label_pass, album_part_carry_over, album_regroup_backfill

    class Commits(Connection):
        def commit(self):
            pass

    monkeypatch.setattr(album_regroup_backfill, "apply", lambda *_a, **_k: {"ready": True, "changed": 2})
    monkeypatch.setattr(album_part_carry_over, "carry_pass", lambda *_a, **_k: {"ready": True, "changed": 0})
    monkeypatch.setattr(album_copy_label_pass, "apply", lambda *_a, **_k: {"ready": False, "cleared": 1})
    finished = []

    assert passes.run_passes({}, Commits([]), report=lambda _line: None,
                             finished=lambda name, seconds, result: finished.append((name, seconds, result))) is False

    assert [(name, result) for name, _seconds, result in finished] == [
        ("regroup", {"ready": True, "changed": 2}), ("carry", {"ready": True, "changed": 0})
    ], "a pass that stopped has not finished"
    assert all(seconds >= 0 for _name, seconds, _result in finished)
