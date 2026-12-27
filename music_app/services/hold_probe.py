"""Measurement only, not for main: which thread held the interpreter when nothing else could run."""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import wintypes

from music_app.services import foreground_requests

_LOGGER = logging.getLogger(__name__)
_TICK_SECONDS = 0.025
_LATE_SECONDS = 0.05
_DEPTH = 9


def _own_stack(frame) -> str:
    names = []
    while frame is not None and len(names) < _DEPTH:
        code = frame.f_code
        names.append(f"{code.co_filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{frame.f_lineno}:{code.co_name}")
        frame = frame.f_back
    return " < ".join(names)


class _Clock:
    def __init__(self) -> None:
        self._kernel = ctypes.WinDLL("kernel32")
        self._kernel.OpenThread.restype = wintypes.HANDLE
        self._kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self._kernel.GetThreadTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        self._handles: dict[int, int] = {}

    def times(self) -> dict[int, tuple[str, float]]:
        found = {}
        for thread in threading.enumerate():
            native = thread.native_id
            if native is None or thread.name.startswith("pool-"):
                continue
            handle = self._handles.get(native) or self._kernel.OpenThread(0x0040, False, native)
            if not handle:
                continue
            self._handles[native] = handle
            parts = [wintypes.FILETIME() for _ in range(4)]
            if self._kernel.GetThreadTimes(handle, *(ctypes.byref(part) for part in parts)):
                ticks = sum((part.dwHighDateTime << 32) + part.dwLowDateTime for part in parts[2:])
                found[thread.ident] = (thread.name, ticks / 10_000)
        return found


def _run() -> None:
    clock = _Clock()
    busy_since = logged = 0.0
    before, stacks, at = clock.times(), {}, time.perf_counter()
    while True:
        slept_from = time.perf_counter()
        time.sleep(_TICK_SECONDS)
        now = time.perf_counter()
        late = now - slept_from - _TICK_SECONDS
        frames = sys._current_frames()
        # A request in flight over 80 ms: what the scan's threads do meanwhile, once per 0.2 s.
        busy_since = (busy_since or now) if foreground_requests.busy() else 0.0
        if busy_since and now - busy_since >= 0.08 and now - logged >= 0.2:
            logged = now
            _LOGGER.warning("BESIDE request_ms=%.0f\n%s", (now - busy_since) * 1000, "\n".join(
                f"  {thread.name} {_own_stack(frames.get(thread.ident))}" for thread in threading.enumerate()
                if thread.name.startswith(("albumhaven", "AnyIO"))))
        if late >= _LATE_SECONDS:
            after = clock.times()
            used = sorted(((after[i][1] - before.get(i, (0, after[i][1]))[1], i) for i in after), reverse=True)
            lines = [
                f"  {after[i][0]} cpu_ms={ms:.0f}\n    before {stacks.get(i, '?')}\n    after  "
                f"{_own_stack(frames.get(i))}"
                for ms, i in used[:4] if ms >= 15
            ]
            _LOGGER.warning("HELD late_ms=%.0f window_ms=%.0f\n%s", late * 1000, (now - at) * 1000, "\n".join(lines))
            before, at = after, now
        elif now - at >= 0.2:
            before, at = clock.times(), now
        stacks = {ident: _own_stack(frames.get(ident)) for ident, (name, _) in before.items()
                  if name.startswith(("albumhaven-scan", "albumhaven-cover_", "Main"))}
        del frames


def start() -> None:
    threading.Thread(target=_run, daemon=True, name="hold-probe").start()
