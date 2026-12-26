"""Background work that finishes after the app began to stop queues nothing and logs no error.

A cover run still in flight at the stop ends by queueing the journal drain for the albums it committed, and a
failed watcher cover refresh resubmits itself. Both executors are shut down by then. The albums stay journaled
(the next start replays the journal), so the queue call returns quietly instead of logging a stack per call.
"""
from __future__ import annotations

import logging

import pytest

from music_app.services import cache, gallery_projection_postgres as gallery, runtime_shutdown, state


CONFIG = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://quiet-queue-at-stop.invalid/app"}


class RecordingExecutor:
    """Stands in for a module executor: records what is submitted and runs nothing."""

    def __init__(self):
        self.submitted = []

    def submit(self, action):
        from concurrent.futures import Future

        self.submitted.append(action)
        return Future()


class RecordingLogger:
    def __init__(self):
        self.calls = []

    def __getattr__(self, level):
        return lambda message, *args, **kwargs: self.calls.append((level, message % args if args else message))

    def levels(self):
        return [level for level, _message in self.calls]


@pytest.fixture
def executors(monkeypatch):
    projection, cover = RecordingExecutor(), RecordingExecutor()
    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", projection)
    monkeypatch.setattr(state, "_COVER_EXECUTOR", cover)
    monkeypatch.setattr(gallery, "_PENDING", {})
    return projection, cover


def _stopping(monkeypatch, stopping=True):
    monkeypatch.setattr(runtime_shutdown, "_RUNTIME_SHUTDOWN_REQUESTED", stopping)


def _run_must_not_start():
    raise AssertionError("A queue call at the stop must not run its work.")


def test_a_projection_queued_while_the_app_stops_is_left_to_the_journal(monkeypatch, executors, caplog):
    projection, _cover = executors
    _stopping(monkeypatch)

    with caplog.at_level(logging.DEBUG, logger=gallery._LOGGER.name):
        queued = gallery._queue(CONFIG, "drain", _run_must_not_start, trailing=True, allow_shared=True)

    assert queued is None
    assert projection.submitted == []
    # No slot is taken: a call after the stop is undone queues again instead of becoming a follow-up to nothing.
    assert gallery._PENDING == {}
    assert [record.levelname for record in caplog.records] == ["INFO"]
    assert "journal" in caplog.records[0].getMessage()


def test_the_journal_drain_a_cover_run_queues_at_its_end_is_quiet_while_the_app_stops(monkeypatch, executors, caplog):
    projection, _cover = executors
    monkeypatch.setattr("music_app.services.tag_edit_catch_up.retry_waiting_catch_ups", lambda: None)
    _stopping(monkeypatch)

    with caplog.at_level(logging.DEBUG, logger=gallery._LOGGER.name):
        assert gallery.queue_journaled_relation_drain(CONFIG) is None

    assert projection.submitted == []
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_a_projection_queued_before_the_stop_is_submitted_and_holds_its_slot(monkeypatch, executors, caplog):
    projection, _cover = executors
    _stopping(monkeypatch, False)
    first, second = (lambda: "first"), (lambda: "second")

    with caplog.at_level(logging.DEBUG, logger=gallery._LOGGER.name):
        future = gallery._queue(CONFIG, "drain", first, trailing=True, allow_shared=True)
        follow_up = gallery._queue(CONFIG, "drain", second, trailing=True, allow_shared=True)

    identity = (CONFIG["ALBUM_HAVEN_APP_DATABASE_URL"], "drain")
    assert future is not None and follow_up is None
    assert projection.submitted == [first]
    assert gallery._PENDING == {identity: second}
    assert caplog.records == []


def _state_with_a_waiting_cover_refresh():
    return {"_watcher_cover_refresh_pending_track_paths": {"album/track.mp3"}}


def test_a_watcher_cover_refresh_submitted_while_the_app_stops_is_dropped_without_an_error(monkeypatch, executors):
    _projection, cover = executors
    _stopping(monkeypatch)
    library_state, logger = _state_with_a_waiting_cover_refresh(), RecordingLogger()

    state._submit_watcher_cover_refresh(library_state, dict(CONFIG), logger)

    assert cover.submitted == []
    assert logger.levels() == ["info"]
    # Its retry state is untouched: nothing is marked scheduled and no attempt is spent.
    assert library_state == _state_with_a_waiting_cover_refresh()


def test_a_watcher_cover_refresh_submitted_before_the_stop_is_scheduled(monkeypatch, executors):
    _projection, cover = executors
    _stopping(monkeypatch, False)
    library_state, logger = _state_with_a_waiting_cover_refresh(), RecordingLogger()

    state._submit_watcher_cover_refresh(library_state, dict(CONFIG), logger)

    assert len(cover.submitted) == 1
    assert library_state["_watcher_cover_refresh_scheduled"] is True
    assert logger.calls == []
