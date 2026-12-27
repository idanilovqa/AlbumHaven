from __future__ import annotations

import asyncio
import linecache
import logging
import threading
import time
import tokenize

from music_app.services import stall_watch


def _hold_the_loop(check: threading.Thread):
    check.start()
    time.sleep(0.6)


def test_a_blocked_loop_is_reported_with_its_frames_and_without_reading_source(monkeypatch, caplog):
    """The watch itself read source files: on a cold disk that took 7 seconds, which it then reported as the stall."""
    reads = []
    real_open = tokenize.open
    monkeypatch.setattr(tokenize, "open", lambda name: reads.append(name) or real_open(name))
    linecache.clearcache()

    async def run():
        loop = asyncio.get_running_loop()
        check = threading.Thread(target=stall_watch.StallWatch(loop)._check)
        loop.call_soon(_hold_the_loop, check)
        await asyncio.sleep(0)
        await asyncio.to_thread(check.join)

    with caplog.at_level(logging.WARNING, logger=stall_watch.__name__):
        asyncio.run(run())

    assert reads == []
    blocked, recovered = [record.getMessage() for record in caplog.records if record.name == stall_watch.__name__]
    assert blocked.startswith("Stall watch: event loop blocked over 300 ms\n")
    main = blocked.split(f"--- {threading.current_thread().name}\n", 1)[1].split("--- ", 1)[0]
    frames = [line for line in main.splitlines() if line]
    assert frames[-1].endswith(", in _hold_the_loop") and 'test_stall_watch.py", line ' in frames[-1]
    assert 1 < len(frames) <= stall_watch._STACK_DEPTH
    assert all(line.startswith('  File "') for line in frames)
    assert recovered.startswith("Stall watch: event loop ran after ")
