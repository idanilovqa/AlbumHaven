"""A long library change catch-up explains itself while it runs (LIBROOTS-027: a pass took 120 s and its only line
said so when it ended): from 60 s on, one line a minute with its phase, the seconds in that phase, the time it
stepped aside for requests and its innermost app frames; the end line adds the time stepped aside."""
from __future__ import annotations

import json
import logging
import threading

from music_app.services import foreground_requests
from music_app.services.catch_up_progress import CatchUpProgress
from music_app.services.library_change_catch_up import LibraryChangeCatchUp
from music_app.services.ntfs_change_journal import ChangeJournalUnavailable

LOGGER = logging.getLogger("test-catch-up-progress")


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _lines(caplog, action):
    return [
        payload for payload in (json.loads(record.getMessage()) for record in caplog.records
                                if record.getMessage().startswith("{"))
        if payload["action"] == action
    ]


def test_a_pass_logs_from_its_first_minute_on_once_a_minute(caplog):
    caplog.set_level(logging.INFO)
    clock = FakeClock()
    progress = CatchUpProgress(LOGGER, clock=clock, stepped_aside=lambda: 12.5, thread_id=threading.get_ident())
    progress.phase("journal")
    clock.now += 59.9
    progress.check()
    assert _lines(caplog, "Library change catch-up still running") == []

    clock.now += 0.1
    progress.phase("whole roots")
    clock.now += 0.5
    progress.check()
    progress.check()
    clock.now += 60.0
    progress.check()
    lines = _lines(caplog, "Library change catch-up still running")
    assert [(line["elapsed_s"], line["phase"], line["phase_s"], line["stepped_aside_s"]) for line in lines] == [
        (60.5, "whole roots", 0.5, 12.5),
        (120.5, "whole roots", 60.5, 12.5),
    ]
    # The innermost app frames of the pass's thread (here, this test), as package paths only.
    assert lines[0]["frames"][-1].startswith("music_app/services/catch_up_progress.py:")
    assert all(frame.startswith("music_app/") for frame in lines[0]["frames"])


def test_a_pass_that_skipped_minutes_logs_once_and_keeps_the_minute_grid(caplog):
    caplog.set_level(logging.INFO)
    clock = FakeClock()
    progress = CatchUpProgress(LOGGER, clock=clock, stepped_aside=lambda: 0.0, thread_id=threading.get_ident())
    clock.now += 150.0
    progress.check()
    clock.now += 29.0
    progress.check()
    clock.now += 1.0
    progress.check()
    assert [line["elapsed_s"] for line in _lines(caplog, "Library change catch-up still running")] == [150.0, 180.0]


def test_the_timer_thread_ends_with_the_pass():
    with CatchUpProgress(LOGGER, stepped_aside=lambda: 0.0) as progress:
        timer = progress._timer
        assert timer.is_alive()
    timer.join(1.0)
    assert not timer.is_alive()


def test_only_a_counting_thread_keeps_its_time_stepped_aside(monkeypatch):
    times = iter([10.0, 10.0, 12.0, 12.0, 20.0, 20.0, 20.5, 20.5])
    monkeypatch.setattr(foreground_requests, "monotonic", lambda: next(times))
    monkeypatch.setattr(foreground_requests, "_in_flight", 1)
    monkeypatch.setattr(foreground_requests._changed, "wait", lambda _timeout: None)
    with foreground_requests.counting_steps_aside() as stepped_aside:
        foreground_requests.wait_until_idle(2.0)
        foreground_requests.wait_until_idle(0.5)
        assert stepped_aside() == 2.5
    assert foreground_requests._aside_seconds == {}


def test_a_long_catch_up_logs_its_phase_and_ends_with_the_time_stepped_aside(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    clock = FakeClock()
    made = []

    def progress(logger, **kwargs):
        made.append(CatchUpProgress(logger, clock=clock, **kwargs))
        return made[-1]

    def whole_roots(_root_ids):
        # The timer thread's minute tick, taken here so the line is deterministic.
        clock.now += 61.0
        made[0].check()

    def journal(_volume):
        raise ChangeJournalUnavailable("journal_inactive")

    root = tmp_path / "Music"
    root.mkdir()
    LibraryChangeCatchUp(
        roots_provider=lambda: [{"id": "main", "path": str(root)}],
        load_checkpoints=dict, save_checkpoint=lambda *_: None, reconcile=lambda *_: None,
        supported_extensions={".mp3"}, reconcile_whole_roots=whole_roots, start_folder_check=lambda _: True,
        logger=LOGGER, open_journal=journal, platform="win32", progress=progress,
    ).run(include_journal_less_roots=True)

    [running] = _lines(caplog, "Library change catch-up still running")
    assert (running["phase"], running["phase_s"]) == ("whole roots", 61.0)
    assert running["frames"][-1].startswith("music_app/services/catch_up_progress.py:")
    assert any(frame.startswith("music_app/services/library_change_catch_up.py:") for frame in running["frames"])
    [finished] = _lines(caplog, "Library change catch-up finished")
    assert finished["stepped_aside_ms"] == 0.0
    assert {"journal_ms", "look_up_ms", "looked_up_folders", "records", "elapsed_ms", "cpu_ms"} <= finished.keys()
    assert not made[0]._timer.is_alive()
