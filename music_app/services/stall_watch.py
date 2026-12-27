"""Logs a server stall while it is still on, with every thread's stack (FTC-GALLERY-NAV-032).

A /view-data request on PR Gates waited 3.07 s before its handler, with a silent server log. A request held
before ForegroundRequestMiddleware sees it (event loop blocked) leaves no slow-request steps, so this thread
logs an event loop or threadpool that runs late, and garbage-collector passes long enough to be the cause.
Off unless ALBUM_HAVEN_STALL_WATCH=1; only the CI performance jobs set it.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import gc
import logging
import os
import sys
import threading
import traceback
from itertools import islice
from time import perf_counter

import anyio.to_thread

_LOGGER = logging.getLogger(__name__)
# A late callback is a stall once it waits longer than this; a request then misses its interactive budgets.
_STALL_SECONDS = 0.3
_GC_PASS_SECONDS = 0.1
_INTERVAL_SECONDS = 0.1
_STACK_DEPTH = 14
# A stalled loop or threadpool is waited for this long at most, so a closing server never holds the thread.
_RECOVERY_SECONDS = 60.0


def _stacks() -> str:
    """Every thread's innermost frames, without source lines: reading the source files on a cold disk took 7 seconds,
    and the watch then reported its own delay as the stall's."""
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    return "\n".join(
        f"--- {names.get(ident, '?')}\n" + "".join(reversed([
            f'  File "{frame.f_code.co_filename}", line {line}, in {frame.f_code.co_name}\n'
            for frame, line in islice(traceback.walk_stack(top), _STACK_DEPTH)
        ]))
        for ident, top in sys._current_frames().items()
    )


class StallWatch:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._stop = threading.Event()
        self._gc_started = 0.0
        self._thread = threading.Thread(target=self._run, daemon=True, name="stall-watch")

    def start(self) -> None:
        gc.callbacks.append(self._on_gc)
        self._thread.start()
        _LOGGER.info("Stall watch on: stall %.0f ms, garbage-collector pass %.0f ms",
                     _STALL_SECONDS * 1000, _GC_PASS_SECONDS * 1000)

    def stop(self) -> None:
        # No join: stop runs on the event loop, and waiting here would be the stall the thread reports.
        self._stop.set()
        if self._on_gc in gc.callbacks:
            gc.callbacks.remove(self._on_gc)

    def _on_gc(self, phase: str, info: dict) -> None:
        if phase == "start":
            self._gc_started = perf_counter()
            return
        elapsed = perf_counter() - self._gc_started
        if elapsed >= _GC_PASS_SECONDS:
            _LOGGER.warning("Stall watch: garbage-collector pass generation=%s elapsed_ms=%.0f collected=%s",
                            info.get("generation"), elapsed * 1000, info.get("collected"))

    def _run(self) -> None:
        while not self._stop.wait(_INTERVAL_SECONDS):
            try:
                self._check()
            except (RuntimeError, concurrent.futures.TimeoutError):  # the loop closed or never came back
                return

    def _check(self) -> None:
        ran = threading.Event()
        sent = perf_counter()
        self._loop.call_soon_threadsafe(ran.set)
        if not ran.wait(_STALL_SECONDS):
            if self._stop.is_set():
                return
            # The stacks are taken while the loop is still blocked, so they show what blocks it.
            _LOGGER.warning("Stall watch: event loop blocked over %.0f ms\n%s", _STALL_SECONDS * 1000, _stacks())
            ran.wait(_RECOVERY_SECONDS)
            _LOGGER.warning("Stall watch: event loop ran after %.0f ms", (perf_counter() - sent) * 1000)
            return
        started = asyncio.run_coroutine_threadsafe(_threadpool_start_lag(), self._loop)
        try:
            lag = started.result(_STALL_SECONDS)
        except concurrent.futures.TimeoutError:
            if self._stop.is_set():
                return
            _LOGGER.warning("Stall watch: threadpool start waited over %.0f ms\n%s", _STALL_SECONDS * 1000, _stacks())
            lag = started.result(_RECOVERY_SECONDS)
        if lag >= _STALL_SECONDS:
            _LOGGER.warning("Stall watch: threadpool start lag_ms=%.0f", lag * 1000)


async def _threadpool_start_lag() -> float:
    queued = perf_counter()
    return await anyio.to_thread.run_sync(perf_counter) - queued


def start_if_enabled() -> StallWatch | None:
    """Starts the watch on the running loop when ALBUM_HAVEN_STALL_WATCH=1; otherwise does nothing."""
    if os.environ.get("ALBUM_HAVEN_STALL_WATCH", "").strip() != "1":
        return None
    watch = StallWatch(asyncio.get_running_loop())
    watch.start()
    from music_app.services import hold_probe
    hold_probe.start()
    return watch
