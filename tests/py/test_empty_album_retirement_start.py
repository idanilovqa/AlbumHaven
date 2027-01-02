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

    def commit(self):
        pass


def _batch(completed):
    return {"completed": completed, "retired_cue_tracks": 0, "checked": 1, "retired": 0, "checked_artists": 0,
            "retired_artists": 0, "kept_artists": 0, "retired_cover_outcomes": 0}


def test_the_pass_starts_once_no_request_is_in_flight_and_every_batch_waits_for_requests(monkeypatch):
    """An app start ran the pass at once, beside its first pages, batch after batch."""
    answered, waiting, events = threading.Event(), threading.Event(), []

    def wait_between_requests(stop=None):
        if waiting.is_set():
            events.append("waited")
        waiting.set()
        assert answered.wait(5)

    batches = iter([_batch(False), _batch(False), _batch(True)])
    monkeypatch.setattr(foreground_requests, "wait_between_requests", wait_between_requests)
    monkeypatch.setattr(backfill, "retire_batch", lambda _connection: events.append("batch") or next(batches))
    runner = backfill.EmptyAlbumRetirementBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "x", backfill.ENABLED_KEY: "1"},
        connect=lambda _url: events.append("connected") or _Connection())

    runner.start()
    assert waiting.wait(5)
    assert events == [], "nothing is read while a request is in flight"
    answered.set()
    runner._thread.join(5)

    assert events == ["connected", "batch", "waited", "batch", "waited", "batch"], (
        "the pass still finishes, on one connection")


def _pass_beside(monkeypatch, *, scanning, batches, on_batch=lambda _ran: None):
    ran = []

    def retire_batch(_connection):
        assert not scanning.is_set(), "a batch never begins while a scan is starting or running"
        ran.append(1)
        on_batch(len(ran))
        return _batch(len(ran) == batches)

    monkeypatch.setattr(foreground_requests, "SCAN_POLL_SECONDS", 0.01)
    monkeypatch.setattr(backfill, "retire_batch", retire_batch)
    return ran, backfill.EmptyAlbumRetirementBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "x", backfill.ENABLED_KEY: "1"}, connect=lambda _url: _Connection(),
        scan_running=scanning.is_set)


def test_the_answer_to_the_click_that_starts_a_scan_does_not_let_the_pass_go(monkeypatch):
    """The pass waited for the scan click's request and began as it was answered, beside the scan's start."""
    scanning, click_waited_for = threading.Event(), threading.Event()
    ran, runner = _pass_beside(monkeypatch, scanning=scanning, batches=1)
    wait_until_idle = foreground_requests.wait_until_idle

    def observed(*args, **kwargs):
        click_waited_for.set()
        return wait_until_idle(*args, **kwargs)

    monkeypatch.setattr(foreground_requests, "wait_until_idle", observed)
    with foreground_requests.foreground_request():
        runner.start()
        assert click_waited_for.wait(5)
        scanning.set()  # the request marks the scan before it is answered
    runner._thread.join(0.3)
    assert ran == [] and runner._thread.is_alive(), "the pass waits for the scan the click started"

    scanning.clear()
    runner._thread.join(5)
    assert ran == [1], "the pass runs once the scan has ended"


def test_a_scan_that_starts_between_two_batches_holds_the_next_one(monkeypatch):
    scanning, first_done = threading.Event(), threading.Event()

    def on_batch(number):
        if number == 1:
            scanning.set()
            first_done.set()

    ran, runner = _pass_beside(monkeypatch, scanning=scanning, batches=3, on_batch=on_batch)
    runner.start()
    assert first_done.wait(5)
    runner._thread.join(0.3)
    assert ran == [1] and runner._thread.is_alive()

    scanning.clear()
    runner._thread.join(5)
    assert ran == [1, 1, 1], "the pass goes on from its last batch"


def test_a_stop_while_the_pass_waits_for_a_scan_ends_it_at_once(monkeypatch):
    scanning = threading.Event()
    scanning.set()
    ran, runner = _pass_beside(monkeypatch, scanning=scanning, batches=1)
    runner.start()
    runner.stop()
    assert not runner._thread.is_alive() and ran == []


def test_a_stop_during_the_wait_ends_the_start_and_reads_nothing():
    runner = backfill.EmptyAlbumRetirementBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "x", backfill.ENABLED_KEY: "1"},
        connect=lambda _url: (_ for _ in ()).throw(AssertionError("stopped: no connection")))
    runner.start(after_seconds=30)
    runner.stop()
    assert not runner._thread.is_alive()
