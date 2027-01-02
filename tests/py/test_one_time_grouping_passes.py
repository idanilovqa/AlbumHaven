"""The one-time grouping passes' start (one_time_grouping_passes): a library whose passes are all ready at their
current versions costs one keyed read and queues nothing; a pass of an older version, or not yet run, is pending,
in the order regroup, carry, copy labels, bonus joins; switched off, the start reads nothing. The bonus joins pass
(album_bonus_join_queue_pass) queues the joins stored before a stored join queued itself, in keyed batches."""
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


def _run_of_batches(monkeypatch, batches, before_batch, scan_running=lambda: False):
    """A run over ``batches`` batches: what it did, in order. ``before_batch(number)`` happens as a pass asks."""
    from music_app.services import foreground_requests

    events, done = [], []

    class Held(Connection):
        def __enter__(self):
            events.append("connected")
            return self

        def __exit__(self, *_exc):
            events.append("released")
            return False

    def run_passes(_config, _connection, *, stopped, **_rest):
        while len(done) < batches:
            before_batch(len(done))
            if stopped():
                return False
            done.append(1)
            events.append("batch")
        return True

    monkeypatch.setattr(passes, "run_passes", run_passes)
    monkeypatch.setattr(foreground_requests, "wait_for_requests_and_scan",
                        lambda _stop, _scan_running: events.append("waited"))
    runner = passes.GroupingPasses({"ALBUM_HAVEN_APP_DATABASE_URL": "x"}, connect=lambda _url: Held([]),
                                   scan_running=scan_running)
    return runner.run(), events


def test_a_pass_ends_its_transaction_before_the_run_waits_for_a_request_in_flight(monkeypatch):
    """It waited for the request with the batch's publication locks taken, which a save's request needs."""
    from music_app.services import foreground_requests

    monkeypatch.setattr(foreground_requests, "busy", lambda: True)
    ready, events = _run_of_batches(monkeypatch, 2, lambda _number: None)
    assert ready is True
    assert events == ["connected", "batch", "waited", "batch", "released"], (
        "one batch after each bounded wait, so steady requests never hold the passes for good")


def test_a_run_makes_way_for_a_library_scan_and_goes_on_after_it(monkeypatch):
    asked = []

    def scan_running():
        asked.append(1)
        return len(asked) == 2  # a scan starts after the first batch and has ended after the wait

    ready, events = _run_of_batches(monkeypatch, 3, lambda _number: None, scan_running)
    assert ready is True
    assert events == ["connected", "batch", "waited", "batch", "batch", "released"], "on one connection"


def test_a_pass_that_ends_not_ready_by_itself_ends_the_run(monkeypatch):
    opened = []
    monkeypatch.setattr(passes, "run_passes", lambda *_a, **_k: False)
    runner = passes.GroupingPasses({"ALBUM_HAVEN_APP_DATABASE_URL": "x"},
                                   connect=lambda _url: opened.append(1) or Connection([]))
    assert runner.run() is False
    assert opened == [1]


def test_a_pass_of_an_older_version_or_not_yet_run_is_pending_in_order():
    versions = dict(_current())
    connection = Connection([("regroup", versions["regroup"] - 1), ("copy_labels", versions["copy_labels"])])
    assert passes.pending_passes(connection) == ["regroup", "carry", "bonus_joins"]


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


@pytest.fixture()
def named(monkeypatch):
    """The id ranges whose joins the pass names the main songs of (name_main_songs, tested on real Postgres)."""
    from music_app.services import album_bonus_join_apply

    ranges = []
    monkeypatch.setattr(album_bonus_join_apply, "name_main_songs",
                        lambda _connection, library_id, after, last: ranges.append((library_id, after, last)) or 0)
    return ranges


class _JoinRows:
    """The pass's statements over stored joins with ids 1..``stored``, every third one joined and not applied."""

    def __init__(self, stored, state=None):
        self.stored, self.state, self.batches, self.commits = stored, state, [], 0

    def execute(self, sql, params=None):
        text = " ".join(sql.split())
        if "from app.bootstrap_owners" in text:
            rows = [{"library_id": 7}]
        elif text.startswith("select * from library.one_time_grouping_passes"):
            rows = [self.state] if self.state else []
        elif text.startswith("insert into library.one_time_grouping_passes"):
            self.state = {"version": params["version"], "status": "building", "resume_after": 0, "done": 0,
                          "changed": 0, "total": params["total"]}
            rows = [self.state]
        elif "count(*) as total from library.album_bonus_joins" in text:
            rows = [{"total": self.stored}]
        elif "joins.reason = 'album_changed'" in text:
            rows = []  # No join the split ended.
        elif "insert into library.album_separation_due" in text:
            rows = []  # No song in two joins.
        elif "library.queue_stored_album_bonus_joins" in text:
            ids = [i for i in range(1, self.stored + 1) if i > params["after"]][:params["limit"]]
            self.batches.append(ids)
            rows = [{"last_id": ids[-1] if ids else None, "seen": len(ids),
                     "queued": sum(i % 3 == 0 for i in ids)}]
        elif text.startswith("update library.one_time_grouping_passes set resume_after"):
            self.state.update(resume_after=params["resume_after"], done=self.state["done"] + params["done"],
                              changed=self.state["changed"] + params["changed"])
            rows = [self.state]
        elif text.startswith("update library.one_time_grouping_passes set status = 'ready'"):
            self.state["status"] = "ready"
            rows = []
        else:
            raise AssertionError(text)
        return type("Rows", (), {"fetchone": lambda _self: rows[0] if rows else None,
                                 "fetchall": lambda _self: list(rows)})()

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


def test_the_bonus_joins_pass_queues_stored_joins_in_keyed_batches_and_wakes_the_separation_pass_once(monkeypatch, named):
    from music_app.services import album_bonus_join_queue_pass as queue_pass
    from music_app.services import album_separation_drain

    woken, lines = [], []
    monkeypatch.setattr(album_separation_drain, "queue_drain", woken.append)
    connection = _JoinRows(stored=7)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "x"}

    result = queue_pass.apply(connection, config, report=lines.append, batch_joins=3)

    assert result == {"ready": True, "done": 7, "total": 7, "queued": 2}
    assert connection.batches == [[1, 2, 3], [4, 5, 6], [7], []], "by id after the last batch, never from the start"
    assert connection.commits == 4, "each batch commits with its resume point"
    assert named == [(7, 0, 3), (7, 3, 6), (7, 6, 7)], "each batch names the main songs of its own joins"
    assert woken == [config], "the separation pass is woken once, when the pass is ready"
    assert lines[0] == "Checked 3 of 7 stored bonus joins (1 queued in this batch)"
    # Ready at this version: one read, nothing queued, nothing woken.
    again = _JoinRows(stored=7, state=connection.state)
    assert queue_pass.apply(again, config, report=lines.append)["ready"] is True
    assert again.batches == [] and woken == [config]


def test_the_bonus_joins_pass_stopped_resumes_after_its_last_committed_batch(monkeypatch, named):
    from music_app.services import album_bonus_join_queue_pass as queue_pass
    from music_app.services import album_separation_drain

    monkeypatch.setattr(album_separation_drain, "queue_drain", lambda _config: None)
    connection = _JoinRows(stored=7)
    stops = iter([False, True])
    assert queue_pass.apply(connection, {}, report=lambda _line: None, batch_joins=3,
                            stopped=lambda: next(stops))["ready"] is False
    assert connection.batches == [[1, 2, 3]]
    assert queue_pass.apply(connection, {}, report=lambda _line: None, batch_joins=3)["ready"] is True
    assert connection.batches == [[1, 2, 3], [4, 5, 6], [7], []]


def test_a_library_without_stored_joins_makes_the_pass_ready_in_one_batch_and_wakes_nothing(monkeypatch):
    from music_app.services import album_bonus_join_queue_pass as queue_pass
    from music_app.services import album_separation_drain

    monkeypatch.setattr(album_separation_drain, "queue_drain", lambda _config: pytest.fail("nothing queued"))
    connection = _JoinRows(stored=0)
    assert queue_pass.apply(connection, {}, report=lambda _line: None) == {
        "ready": True, "done": 0, "total": 0, "queued": 0}
    assert connection.batches == [[]]
