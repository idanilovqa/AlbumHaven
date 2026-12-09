"""A press is never queued behind background work (Sandbox1, 2026-12-08: claims and stream resolves took
0.5-1.3 s while cover look-ups and a large browse held the shared threads and the shared connection pool)."""

from __future__ import annotations

import asyncio
import threading
import time

from starlette.concurrency import run_in_threadpool

from music_app.services import postgres_connections
from music_app.services.playback_io import run_playback_io, run_playback_media_read

URL = "postgresql://isolated/playback-lane"
# The start's own budget is FTC-PLAYER-026's 1000 ms click to sound; its server steps get a small share.
START_STEP_BUDGET_SECONDS = 0.25


class _Connection:
    autocommit = False

    def rollback(self):
        pass


class _Pool:
    def __init__(self, *, blocked: threading.Event | None = None):
        self._blocked = blocked
        self.checkouts = 0
        self.min_size = self.max_size = 8

    def resize(self, min_size, max_size=None):
        self.min_size = min_size

    def connection(self):
        pool = self

        class Checkout:
            def __enter__(self):
                pool.checkouts += 1
                if pool._blocked is not None:
                    pool._blocked.wait(10)
                return _Connection()

            def __exit__(self, *_exc):
                return None

        return Checkout()

    def get_stats(self):
        return {}

    def close(self):
        pass


def test_claims_and_the_playing_state_answer_while_every_audio_read_is_stalled(monkeypatch):
    """Sandbox1, 2026-12-09: a stuttering stream, and another computer no longer saw "Playing in another
    tab". The audio's reads stall on a slow drive; the heartbeat and the state another computer reads
    still answer in budget, since they never queue behind those reads."""
    stalled = threading.Event()
    own = _Pool()
    monkeypatch.setattr(postgres_connections, "_pools", {(URL, "playback"): own})

    def stalled_read():
        stalled.wait(10)
        return b""

    def playing_state():
        with postgres_connections.pooled_connection(URL):
            return time.perf_counter()

    async def scenario():
        reads = [asyncio.ensure_future(run_playback_media_read(stalled_read)) for _ in range(32)]
        await asyncio.sleep(0.1)
        try:
            started = time.perf_counter()
            answered = await asyncio.wait_for(run_playback_io(playing_state), 5)
            return answered - started, sum(not read.done() for read in reads)
        finally:
            stalled.set()
            await asyncio.gather(*reads)

    elapsed, still_stalled = asyncio.run(scenario())

    assert still_stalled == 32, "every audio read was still stalled when the state answered"
    assert elapsed < START_STEP_BUDGET_SECONDS, f"the state waited {elapsed * 1000:.0f} ms behind stalled reads"
    assert own.checkouts == 1


def test_a_start_step_answers_in_budget_while_background_work_holds_the_shared_threads_and_pool(monkeypatch):
    released = threading.Event()
    shared, own = _Pool(blocked=released), _Pool()
    monkeypatch.setattr(postgres_connections, "_pools", {(URL, "default"): shared, (URL, "playback"): own})

    def background_lease():
        # A cover look-up or a large browse page: a default lease held for as long as its work runs.
        with postgres_connections.pooled_connection(URL):
            pass

    def start_step():
        with postgres_connections.pooled_connection(URL):
            return time.perf_counter()

    async def scenario():
        background = [asyncio.ensure_future(run_in_threadpool(background_lease)) for _ in range(60)]
        await asyncio.sleep(0.1)  # every shared worker thread and the shared pool are now held
        try:
            started = time.perf_counter()
            answered = await asyncio.wait_for(run_playback_io(start_step), 5)
            return answered - started
        finally:
            released.set()
            await asyncio.gather(*background)

    elapsed = asyncio.run(scenario())

    assert elapsed < START_STEP_BUDGET_SECONDS, f"a start step waited {elapsed * 1000:.0f} ms behind background work"
    assert own.checkouts == 1, "the start leased from playback's own pool"
    assert shared.checkouts >= 1
