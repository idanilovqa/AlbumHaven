"""The empty-album retirement's start (empty_album_retirement_backfill): offline, on a connection of its own."""
from __future__ import annotations

import threading

from music_app.services import empty_album_retirement_backfill as backfill
from music_app.services import foreground_requests


class _Connection:
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, _sql, _params=None):
        return type("Rows", (), {"fetchone": lambda _self: {"completed_at": None}})()


def _batch(completed):
    return {"completed": completed, "retired_cue_tracks": 0, "checked": 1, "retired": 0, "checked_artists": 0,
            "retired_artists": 0, "kept_artists": 0, "retired_cover_outcomes": 0}


def test_the_pass_starts_once_no_request_is_in_flight_and_every_batch_steps_aside(monkeypatch):
    """An app start ran the pass at once, beside its first pages, batch after batch."""
    answered, waiting, events = threading.Event(), threading.Event(), []

    def wait_between_requests(stop=None):
        waiting.set()
        assert answered.wait(5)

    batches = iter([_batch(False), _batch(False), _batch(True)])
    monkeypatch.setattr(foreground_requests, "wait_between_requests", wait_between_requests)
    monkeypatch.setattr(foreground_requests, "step_aside", lambda: events.append("aside") or 0.0)
    monkeypatch.setattr(backfill, "retire_batch", lambda _connection: events.append("batch") or next(batches))
    runner = backfill.EmptyAlbumRetirementBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "x", backfill.ENABLED_KEY: "1"},
        connect=lambda _url: events.append("connected") or _Connection())

    runner.start()
    assert waiting.wait(5)
    assert events == [], "nothing is read while a request is in flight"
    answered.set()
    runner._thread.join(5)

    assert events == ["connected", "batch", "aside", "batch", "aside", "batch", "aside"], "the pass still finishes"


def test_a_stop_during_the_wait_ends_the_start_and_reads_nothing():
    runner = backfill.EmptyAlbumRetirementBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "x", backfill.ENABLED_KEY: "1"},
        connect=lambda _url: (_ for _ in ()).throw(AssertionError("stopped: no connection")))
    runner.start(after_seconds=30)
    runner.stop()
    assert not runner._thread.is_alive()
