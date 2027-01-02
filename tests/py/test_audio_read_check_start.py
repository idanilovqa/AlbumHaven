"""The audio read check's start and its pauses (audio_read_check_backfill): offline, its batches replaced."""
from __future__ import annotations

from contextlib import nullcontext
import threading

from music_app.services import audio_read_check_backfill as backfill
from music_app.services import foreground_requests

_BEGUN = {"completed_at": None, "walked": False, "checked": 0, "damaged": 0, "unreached_file_ids": []}


class _Connection:
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def transaction(self):
        return nullcontext()

    def execute(self, _sql, _params=None):
        return type("Rows", (), {"fetchone": lambda _self: dict(_BEGUN)})()


def _pass_beside(monkeypatch, *, scanning, batches, on_batch=lambda _number: None):
    ran = []

    def batch(_self, _identity, _state):
        assert not scanning.is_set(), "a batch never begins while a scan is starting or running"
        ran.append(1)
        on_batch(len(ran))
        done = len(ran) == batches
        return {**_BEGUN, "walked": done, "completed_at": "now" if done else None}

    monkeypatch.setattr(foreground_requests, "SCAN_POLL_SECONDS", 0.01)
    monkeypatch.setattr(backfill.AudioReadCheckBackfill, "_batch", batch)
    return ran, backfill.AudioReadCheckBackfill(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "x", backfill.ENABLED_KEY: "1"}, connect=lambda _url: _Connection(),
        scan_running=scanning.is_set)


def test_the_answer_to_the_click_that_starts_a_scan_does_not_let_the_check_go(monkeypatch):
    """The check waited for the scan click's request and began as it was answered, on the disk the scan reads."""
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
    assert ran == [] and runner._thread.is_alive(), "the check waits for the scan the click started"

    scanning.clear()
    runner._thread.join(5)
    assert ran == [1], "the check runs once the scan has ended"


def test_a_scan_that_starts_during_a_batch_holds_the_next_one(monkeypatch):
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
    assert ran == [1, 1, 1], "the check goes on from its last batch"


def test_a_stop_while_the_check_waits_for_a_scan_ends_it_at_once(monkeypatch):
    scanning = threading.Event()
    scanning.set()
    ran, runner = _pass_beside(monkeypatch, scanning=scanning, batches=1)
    runner.start()
    runner.stop()
    assert not runner._thread.is_alive() and ran == []
