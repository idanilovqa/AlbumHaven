from __future__ import annotations

import asyncio
import linecache
import logging
import threading
import time
import tokenize

import pytest

from music_app.services import stall_watch


def _hold_the_loop_parked(check: threading.Thread, seconds: float, ended: list[float]):
    check.start()
    time.sleep(seconds)
    ended.append(time.perf_counter())


def _hold_the_loop_computing(check: threading.Thread, seconds: float, ended: list[float]):
    check.start()
    until = time.perf_counter() + seconds
    while time.perf_counter() < until:
        sum(range(200))
    ended.append(time.perf_counter())


@pytest.fixture
def stall():
    """Runs one check of the watch while `hold` keeps the loop; returns (when, line) of each record and the hold's end."""
    records = []

    class Keep(logging.Handler):
        def emit(self, record):
            records.append((time.perf_counter(), record.getMessage()))

    def run(hold, seconds):
        ended = []

        async def main():
            loop = asyncio.get_running_loop()
            check = threading.Thread(target=stall_watch.StallWatch(loop)._check)
            loop.call_soon(hold, check, seconds, ended)
            await asyncio.sleep(0)
            await asyncio.to_thread(check.join)

        asyncio.run(main())
        return records, ended[0]

    handler, logger = Keep(), stall_watch._LOGGER
    logger.addHandler(handler)
    yield run
    logger.removeHandler(handler)


def test_a_stall_is_reported_once_it_is_over_and_nothing_is_written_while_it_lasts(stall):
    """700 lines written during a stall kept the test's own output waiting for half a second on a hosted runner."""
    records, ended = stall(_hold_the_loop_parked, 0.6)

    assert [when > ended for when, _text in records] == [True]
    assert records[0][1].startswith("Stall watch: event loop ran after ")
    assert len(records[0][1].splitlines()) <= 3


@pytest.mark.parametrize(("settings", "written"), [({}, False), ({"stall_seconds": 0.1}, True)])
def test_a_stall_shorter_than_the_usual_one_is_written_only_when_asked_for(monkeypatch, caplog, settings, written):
    clock_ms = [0]

    def answered(seconds):  # the answer comes after 200 ms of this test's own clock
        clock_ms[0] += round(seconds * 1000)
        return clock_ms[0] >= 200

    monkeypatch.setattr(stall_watch, "perf_counter", lambda: clock_ms[0] / 1000)
    watch = stall_watch.StallWatch(None, **settings)
    late = stall_watch._Stall(0.0, time.process_time(), answered, watch._stall_seconds)

    assert watch._report_if_late(late, "event loop", "blocked", "ran") is written
    assert [record.getMessage().startswith("Stall watch: event loop ran after 200 ms; ") for record in caplog.records] == [True] * written
    assert any(frames for _name, frames in late._stacks.values()) is written


@pytest.mark.parametrize(("from_ms", "seconds"), [(None, 0.3), ("", 0.3), ("100", 0.1)])
def test_the_setting_moves_only_the_length_a_stall_is_written_from(monkeypatch, from_ms, seconds):
    started = []
    monkeypatch.setenv("ALBUM_HAVEN_STALL_WATCH", "1")
    monkeypatch.delenv("ALBUM_HAVEN_STALL_WATCH_FROM_MS", raising=False)
    if from_ms is not None:
        monkeypatch.setenv("ALBUM_HAVEN_STALL_WATCH_FROM_MS", from_ms)
    monkeypatch.setattr(stall_watch.StallWatch, "start", lambda watch: started.append(watch._stall_seconds))

    async def start():
        return stall_watch.start_if_enabled()

    assert asyncio.run(start()) is not None
    assert started == [pytest.approx(seconds)]
    assert stall_watch._INTERVAL_SECONDS == 0.1


def test_a_thread_that_computed_is_shown_with_its_frames_and_the_parked_ones_in_one_line(stall, monkeypatch):
    reads = []
    real_open = tokenize.open
    monkeypatch.setattr(tokenize, "open", lambda name: reads.append(name) or real_open(name))
    linecache.clearcache()
    release = threading.Event()
    parked = threading.Thread(target=release.wait, name="parked-thread", daemon=True)
    parked.start()
    try:
        records, _ended = stall(_hold_the_loop_computing, 0.8)
    finally:
        release.set()

    head, *threads = records[0][1].splitlines()
    app_ms = int(head.split("app processor ", 1)[1].split(" ms", 1)[0])
    assert app_ms >= 300, head
    assert "; machine " in head and "; longest gap of the watch " in head
    computed = [line for line in threads if line.startswith("  computed ")]
    assert len(computed) == 1 and computed[0].startswith(f"  computed {threading.current_thread().name} ")
    assert "test_stall_watch.py:" in computed[0] and " _hold_the_loop_computing" in computed[0]
    assert computed[0].count(" < ") < stall_watch._STACK_DEPTH
    waiting = [line for line in threads if line.startswith("  waiting: ")]
    assert len(waiting) == 1 and "parked-thread threading.py:" in waiting[0]
    # Reading the source files on a cold disk took 7 seconds, which the watch then reported as the stall.
    assert reads == []


def test_a_parked_loop_counts_no_processor_time_as_computed(stall):
    records, _ended = stall(_hold_the_loop_parked, 0.6)

    assert "  computed " not in records[0][1]
    assert "_hold_the_loop_parked" in records[0][1]


def test_a_process_that_got_no_processor_while_the_watch_slept_is_reported(monkeypatch, caplog):
    """The loop is late by just as much then, and answers at once when the watch asks."""
    watch = stall_watch.StallWatch(asyncio.new_event_loop())
    monkeypatch.setattr(watch, "_check", watch._stop.set)
    stopped = watch._stop.wait
    monkeypatch.setattr(watch._stop, "wait", lambda seconds: stopped(seconds + 0.4))

    with caplog.at_level(logging.WARNING, logger=stall_watch.__name__):
        watch._run()
    watch._loop.close()

    [line] = [record.getMessage() for record in caplog.records]
    assert line.startswith("Stall watch: the watch itself slept ") and "; app processor " in line


def test_a_stall_that_does_not_end_is_written_while_it_lasts(stall, monkeypatch):
    monkeypatch.setattr(stall_watch, "_WRITE_AFTER_SECONDS", 0.5)

    records, ended = stall(_hold_the_loop_parked, 1.2)

    assert [when > ended for when, _text in records] == [False, True]
    assert records[0][1].startswith("Stall watch: event loop still blocked after ")
    assert "_hold_the_loop_parked" in records[0][1]
    assert records[1][1].startswith("Stall watch: event loop ran after ")


def test_a_stall_the_watch_gives_up_on_is_never_said_to_be_over(stall, monkeypatch):
    monkeypatch.setattr(stall_watch, "_WRITE_AFTER_SECONDS", 0.4)
    monkeypatch.setattr(stall_watch, "_RECOVERY_SECONDS", 0.6)

    records, _ended = stall(_hold_the_loop_parked, 1.2)

    assert [text.split(" after ", 1)[0] for _when, text in records] == ["Stall watch: event loop still blocked"] * 2
