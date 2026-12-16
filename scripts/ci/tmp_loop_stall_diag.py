"""TEMP diagnostic (never merged): what else runs while an ASGI test's event loop is overdue.

Wraps tests.py.asgi_testing.EventLoopWatchdog. Once a heartbeat is 60 ms overdue the shared
sampler thread snapshots every thread's CPU time (GetThreadTimes) and stack top, plus the
process's and the machine's CPU times; when the beat finally lands, a stall over 150 ms is
written with the CPU each thread used between the first and the last snapshot. A thread that
used most of the window while the loop thread did not is holding the GIL; a machine with no
idle time means the operating system did not schedule the process.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from ctypes import wintypes

_OUT = os.environ.get("ALBUM_HAVEN_LOOP_DIAG", "")
_RECORD_AFTER = 0.15
_SNAPSHOT_AFTER = 0.06
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.OpenThread.restype = wintypes.HANDLE
_k32.GetCurrentProcess.restype = wintypes.HANDLE
_k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
_k32.GetThreadTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_FT = wintypes.FILETIME
_current_test = ""
_pending: dict[int, dict[float, list[dict]]] = {}
_lock = threading.Lock()


def _ft(ft: _FT) -> float:
    return ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) / 1e7


def _thread_cpu(native_id: int) -> float | None:
    handle = _k32.OpenThread(0x0800, False, native_id)  # THREAD_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        c, e, k, u = _FT(), _FT(), _FT(), _FT()
        if not _k32.GetThreadTimes(handle, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            return None
        return _ft(k) + _ft(u)
    finally:
        _k32.CloseHandle(handle)


def _process_cpu() -> float:
    c, e, k, u = _FT(), _FT(), _FT(), _FT()
    _k32.GetProcessTimes(_k32.GetCurrentProcess(), ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u))
    return _ft(k) + _ft(u)


def _system_times() -> tuple[float, float]:
    idle, kernel, user = _FT(), _FT(), _FT()
    _k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user))
    return _ft(idle), _ft(kernel) + _ft(user)  # kernel time includes idle time


def _top(frame, depth: int = 3) -> str:
    parts = []
    while frame is not None and len(parts) < depth:
        code = frame.f_code
        parts.append(f"{os.path.basename(code.co_filename)}:{frame.f_lineno}:{code.co_name}")
        frame = frame.f_back
    return " < ".join(parts)


def _snapshot() -> dict:
    frames = sys._current_frames()
    threads = {}
    for thread in threading.enumerate():
        native = getattr(thread, "native_id", None)
        if native is None:
            continue
        threads[thread.ident] = (thread.name, _thread_cpu(native), _top(frames.get(thread.ident)))
    idle, total = _system_times()
    return {"t": time.monotonic(), "proc": _process_cpu(), "idle": idle, "total": total, "threads": threads}


def _write(text: str) -> None:
    if not _OUT:
        return
    with _lock, open(_OUT, "a", encoding="utf-8") as handle:
        handle.write(text)


def _install() -> None:
    from tests.py import asgi_testing

    watchdog_type = asgi_testing.EventLoopWatchdog
    original_sample = watchdog_type._sample
    original_observe = watchdog_type._observe

    def _sample(self, stacks):
        original_sample(self, stacks)
        beat = self._last_beat
        if time.monotonic() - beat >= _SNAPSHOT_AFTER:
            snap = _snapshot()
            with _lock:
                _pending.setdefault(id(self), {}).setdefault(beat, []).append(snap)

    def _observe(self):
        beat = self._last_beat
        stall = time.monotonic() - beat - asgi_testing._HEARTBEAT_SECONDS
        with _lock:
            snaps = _pending.get(id(self), {}).pop(beat, [])
        if stall > _RECORD_AFTER:
            lines = [f"\n=== pid={os.getpid()} test={_current_test} raw_stall_ms={stall * 1000:.0f} snapshots={len(snaps)}\n"]
            if len(snaps) >= 2:
                first, last = snaps[0], snaps[-1]
                window = last["t"] - first["t"]
                busy = (last["total"] - first["total"]) - (last["idle"] - first["idle"])
                cpus = os.cpu_count() or 1
                span = (last["total"] - first["total"]) or 1e-9
                lines.append(
                    f"window_ms={window * 1000:.0f} process_cpu_ms={(last['proc'] - first['proc']) * 1000:.0f} "
                    f"machine_busy={busy / span * 100:.0f}% of {cpus} cpus\n")
                used = []
                for ident, (name, cpu, top) in last["threads"].items():
                    before = first["threads"].get(ident)
                    if cpu is None or before is None or before[1] is None:
                        continue
                    used.append((cpu - before[1], name, top, ident == self._loop_thread))
                for delta, name, top, is_loop in sorted(used, reverse=True)[:8]:
                    lines.append(f"  {delta * 1000:6.0f} ms {'LOOP ' if is_loop else ''}{name}: {top}\n")
            elif snaps:
                lines.append("  (one snapshot) " + "; ".join(
                    f"{name}: {top}" for name, _cpu, top in snaps[0]["threads"].values()) + "\n")
            _write("".join(lines))
        original_observe(self)

    watchdog_type._sample = _sample
    watchdog_type._observe = _observe


def pytest_configure(config):
    _install()


def pytest_runtest_logstart(nodeid, location):
    global _current_test
    _current_test = nodeid
