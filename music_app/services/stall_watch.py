"""Logs a server stall once it is over: where each thread was, and who had the processor (FTC-GALLERY-NAV-032).

A /view-data request on PR Gates waited 3.07 s before its handler, with a silent server log. A request held
before ForegroundRequestMiddleware sees it (event loop blocked) leaves no slow-request steps, so this thread
logs an event loop or threadpool that runs late, and garbage-collector passes long enough to be the cause.
What it sees stays in memory until the stall ends: 700 lines written during one kept a performance case's own
output waiting for half a second while its clock ran.
Off unless ALBUM_HAVEN_STALL_WATCH=1; only the CI performance jobs set it. ALBUM_HAVEN_STALL_WATCH_FROM_MS has it
write shorter stalls too. It looks just as often then: a stall's line and stacks are all that is added.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import gc
import logging
import os
import sys
import threading
import traceback
from itertools import islice
from time import perf_counter, process_time
from typing import NamedTuple

import anyio.to_thread

_LOGGER = logging.getLogger(__name__)
# A late callback is a stall once it waits longer than this; a request then misses its interactive budgets.
_STALL_SECONDS = 0.3
_GC_PASS_SECONDS = 0.1
_INTERVAL_SECONDS = 0.1
_STACK_DEPTH = 14
# Processor time is read once the check is this late, so a server without a stall never pays for the reading.
_LATE_SECONDS = 0.05
_POLL_SECONDS = 0.02
# Above the 15.6 ms steps Windows counts a thread's processor time in.
_COMPUTED_SECONDS = 0.05
# A stall still on after this long is written then: the job may end before the stall does.
_WRITE_AFTER_SECONDS = 10.0
# A stalled loop or threadpool is waited for this long at most, so a closing server never holds the thread.
_RECOVERY_SECONDS = 60.0


class _Usage(NamedTuple):
    threads: dict[int, float]
    machine_busy: float
    machine_total: float


def _usage() -> _Usage:
    """Processor seconds so far of each Python thread and of the machine. Windows only, where the CI jobs run."""
    if sys.platform != "win32":
        return _Usage({}, 0.0, 0.0)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenThread.restype = ctypes.c_void_p
    first, second, third, fourth = (ctypes.c_uint64() for _ in range(4))
    threads = {}
    for thread in threading.enumerate():
        handle = kernel32.OpenThread(0x0800, False, thread.native_id)  # THREAD_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        handle = ctypes.c_void_p(handle)
        if kernel32.GetThreadTimes(handle, *map(ctypes.byref, (first, second, third, fourth))):
            threads[thread.ident] = (third.value + fourth.value) / 1e7
        kernel32.CloseHandle(handle)
    # Idle, kernel (idle included) and user time of all processors together.
    kernel32.GetSystemTimes(*map(ctypes.byref, (first, second, third)))
    total = second.value + third.value
    return _Usage(threads, (total - first.value) / 1e7, total / 1e7)


def _stacks() -> dict[int, tuple[str, list[str]]]:
    """Every thread's name and innermost frames, innermost first, without source lines: reading the source files on a
    cold disk took 7 seconds, and the watch then reported its own delay as the stall's."""
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    return {
        ident: (names.get(ident, "?"), [
            f"{os.path.basename(frame.f_code.co_filename)}:{line} {frame.f_code.co_name}"
            for frame, line in islice(traceback.walk_stack(top), _STACK_DEPTH)
        ])
        for ident, top in sys._current_frames().items() if ident != threading.get_ident()
    }


class _Stall:
    """One late answer of the loop or the threadpool, kept in memory: `wait` polls for it, `text` describes it."""

    def __init__(self, sent: float, app_started: float, answered, stall_seconds: float) -> None:
        self._sent = sent
        self._app_started = app_started
        self._answered = answered
        self._stall_seconds = stall_seconds
        self._last = sent
        self._gap = 0.0
        self._before: _Usage | None = None
        self._stacks: dict[int, tuple[str, list[str]]] = {}

    def wait(self, until: float) -> bool:
        """Whether the answer came by `until` seconds after it was asked for."""
        while not (done := self._answered(_POLL_SECONDS)):
            now = perf_counter()
            self._gap, self._last = max(self._gap, now - self._last), now
            if self._before is None and now - self._sent >= _LATE_SECONDS:
                self._before = _usage()
            if not self._stacks and now - self._sent >= self._stall_seconds:
                # Taken while the stall is on, so they show what blocks it.
                self._stacks = _stacks()
            if now - self._sent >= until:
                break
        now = perf_counter()
        self._gap, self._last = max(self._gap, now - self._last), now
        return done

    @property
    def seconds(self) -> float:
        return self._last - self._sent

    def text(self) -> str:
        # A thread that held the interpreter shows as app processor time. A machine without a free processor shows
        # as a busy machine and gaps in the watch's own clock.
        app = process_time() - self._app_started
        before, after = self._before, _usage()
        if before is None or after.machine_total <= before.machine_total:
            machine = "not read"
        else:
            machine = f"{100 * (after.machine_busy - before.machine_busy) / (after.machine_total - before.machine_total):.0f}%"
        head = (f"{self.seconds * 1000:.0f} ms; app processor {app * 1000:.0f} ms; machine {machine} busy; "
                f"longest gap of the watch {self._gap * 1000:.0f} ms")
        computed, waiting = [], []
        for ident, (name, frames) in self._stacks.items():
            used = after.threads.get(ident, 0.0) - before.threads.get(ident, 0.0) if before else 0.0
            if used >= _COMPUTED_SECONDS:
                computed.append(f"  computed {name} {used * 1000:.0f} ms: {' < '.join(frames)}")
            else:
                waiting.append(f"{name} {frames[0] if frames else '?'}")
        return "\n".join([head, *computed, *(["  waiting: " + "; ".join(waiting)] if waiting else [])])


class StallWatch:
    def __init__(self, loop: asyncio.AbstractEventLoop, stall_seconds: float = _STALL_SECONDS) -> None:
        self._loop = loop
        self._stall_seconds = stall_seconds
        self._stop = threading.Event()
        self._gc_started = 0.0
        self._thread = threading.Thread(target=self._run, daemon=True, name="stall-watch")

    def start(self) -> None:
        gc.callbacks.append(self._on_gc)
        self._thread.start()
        _LOGGER.info("Stall watch on: stall %.0f ms, garbage-collector pass %.0f ms",
                     self._stall_seconds * 1000, _GC_PASS_SECONDS * 1000)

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
        slept_from, app_started = perf_counter(), process_time()
        while not self._stop.wait(_INTERVAL_SECONDS):
            over = perf_counter() - slept_from - _INTERVAL_SECONDS
            if over >= self._stall_seconds:  # the loop was held as long, and is back by the time it is asked
                _LOGGER.warning("Stall watch: the watch itself slept %.0f ms too long; app processor %.0f ms",
                                over * 1000, (process_time() - app_started) * 1000)
            try:
                self._check()
            except (RuntimeError, concurrent.futures.TimeoutError):  # the loop closed or never came back
                return
            slept_from, app_started = perf_counter(), process_time()

    def _check(self) -> None:
        ran = threading.Event()
        sent, app_started = perf_counter(), process_time()
        self._loop.call_soon_threadsafe(ran.set)
        if self._report_if_late(_Stall(sent, app_started, ran.wait, self._stall_seconds), "event loop", "blocked", "ran"):
            return
        sent, app_started = perf_counter(), process_time()
        started = asyncio.run_coroutine_threadsafe(_threadpool_start_lag(), self._loop)

        def answered(seconds: float) -> bool:
            return bool(concurrent.futures.wait([started], seconds).done)

        self._report_if_late(_Stall(sent, app_started, answered, self._stall_seconds), "threadpool start", "waiting", "came")

    def _report_if_late(self, stall: _Stall, what: str, still: str, ended: str) -> bool:
        if not stall.wait(_WRITE_AFTER_SECONDS):
            if self._stop.is_set():
                return True
            _LOGGER.warning("Stall watch: %s still %s after %s", what, still, stall.text())
            if not stall.wait(_RECOVERY_SECONDS):
                ended = f"still {still}"
        if stall.seconds < self._stall_seconds:
            return False
        if not self._stop.is_set():
            _LOGGER.warning("Stall watch: %s %s after %s", what, ended, stall.text())
        return True


async def _threadpool_start_lag() -> float:
    queued = perf_counter()
    return await anyio.to_thread.run_sync(perf_counter) - queued


def start_if_enabled() -> StallWatch | None:
    """Starts the watch on the running loop when ALBUM_HAVEN_STALL_WATCH=1; otherwise does nothing."""
    if os.environ.get("ALBUM_HAVEN_STALL_WATCH", "").strip() != "1":
        return None
    from_ms = float(os.environ.get("ALBUM_HAVEN_STALL_WATCH_FROM_MS", "").strip() or _STALL_SECONDS * 1000)
    watch = StallWatch(asyncio.get_running_loop(), from_ms / 1000)
    watch.start()
    return watch
