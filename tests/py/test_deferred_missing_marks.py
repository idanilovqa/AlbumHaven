from __future__ import annotations

from datetime import datetime, timezone

from music_app.services import deferred_missing_marks


def _job(count):
    return deferred_missing_marks.MissingMarkJob(
        candidates=tuple({"id": file_id, "private_path": f"/m/{file_id}.flac"} for file_id in reversed(range(1, count + 1))),
        unreachable_root_ids=(), unreachable_paths=(), published_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )


class _Connection:
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        self.log.append("begin")
        return self

    def __exit__(self, *exc):
        self.log.append("commit" if exc == (None, None, None) else "rollback")
        return False


def test_a_large_set_is_deferred_and_a_small_one_stays_in_the_publication():
    assert deferred_missing_marks.defer([{}] * (deferred_missing_marks.BATCH_FILES + 1))
    assert not deferred_missing_marks.defer([{}] * deferred_missing_marks.BATCH_FILES)


def test_files_are_marked_in_id_order_one_committed_batch_at_a_time(monkeypatch):
    monkeypatch.setattr(deferred_missing_marks, "BATCH_FILES", 2)
    log, drains = [], []

    done = deferred_missing_marks.run(
        _job(5), connect=lambda: _Connection(log),
        mark_batch=lambda _connection, batch, _job: log.append([row["id"] for row in batch]),
        after_batches=drains.append, stop=lambda: False, step_aside=lambda: None,
    )

    assert log == ["begin", [1, 2], "commit", "begin", [3, 4], "commit", "begin", [5], "commit"]
    assert done == {"batches": 3, "files": 5, "stopped": 0}
    # Once, after the marks; these batches changed nothing.
    assert drains == [deferred_missing_marks.MissingMarks((), ())]


def test_the_job_reports_the_files_and_albums_of_the_batches_that_changed_something(monkeypatch):
    monkeypatch.setattr(deferred_missing_marks, "BATCH_FILES", 2)
    changes = iter([("artist::gone",), None, ()])  # an album marked; nothing new; loose tracks only
    reported = []

    deferred_missing_marks.run(
        _job(5), connect=lambda: _Connection([]), mark_batch=lambda *_args: next(changes),
        after_batches=reported.append, stop=lambda: False, step_aside=lambda: None,
    )

    assert reported == [deferred_missing_marks.MissingMarks(
        ("artist::gone",), ("/m/1.flac", "/m/2.flac", "/m/5.flac"),
    )]


def test_shutdown_stops_at_the_next_batch(monkeypatch):
    monkeypatch.setattr(deferred_missing_marks, "BATCH_FILES", 2)
    marked = []

    done = deferred_missing_marks.run(
        _job(6), connect=lambda: _Connection([]),
        mark_batch=lambda _connection, batch, _job: marked.append([row["id"] for row in batch]),
        stop=lambda: len(marked) == 1, step_aside=lambda: None,
    )

    assert marked == [[1, 2]]
    assert done == {"batches": 1, "files": 2, "stopped": 1}


def test_requests_in_flight_get_their_turn_before_each_batch(monkeypatch):
    monkeypatch.setattr(deferred_missing_marks, "BATCH_FILES", 3)
    events = []

    deferred_missing_marks.run(
        _job(6), connect=lambda: _Connection([]),
        mark_batch=lambda _connection, batch, _job: events.append("batch"),
        stop=lambda: False, step_aside=lambda: events.append("step_aside"),
    )

    assert events == ["step_aside", "batch", "step_aside", "batch"]


def test_the_status_sees_a_queued_job_until_it_has_finished(monkeypatch):
    import threading

    release = threading.Event()
    monkeypatch.setattr(deferred_missing_marks, "run", lambda *_args, **_kwargs: release.wait(10))

    future = deferred_missing_marks.queue({}, _job(1), connect=lambda: _Connection([]))
    assert deferred_missing_marks.in_progress()
    release.set()
    future.result(10)
    deferred_missing_marks._EXECUTOR.submit(lambda: None).result(10)  # the done callback has run
    assert not deferred_missing_marks.in_progress()
