"""Trial branch only, never merged. While tags are written on GitHub's machine: what the two disks do, how many pages
the app has to fetch, and how long each call of the tag library on the file takes. Numbers and call names only."""
from __future__ import annotations

import builtins
import ctypes
import threading
import time
from collections import deque

_SLOW_MS = 15.0
_FIELDS = ("read_bytes", "written_bytes", "read_time", "write_time", "idle_time")


class _Disk(ctypes.Structure):
    _fields_ = [(name, ctypes.c_longlong) for name in _FIELDS] + [
        ("reads", ctypes.c_uint32), ("writes", ctypes.c_uint32), ("queue", ctypes.c_uint32), ("split", ctypes.c_uint32),
        ("at", ctypes.c_longlong), ("device", ctypes.c_uint32), ("manager", ctypes.c_wchar * 8)]


class _Memory(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32)] + [
        (name, ctypes.c_size_t) for name in ("peak_ws", "ws", "qpp", "qp", "qpn", "qn", "pagefile", "peak_pagefile")]


_samples: deque = deque(maxlen=6000)
_began = time.perf_counter()


def _now() -> float:
    return (time.perf_counter() - _began) * 1000


def _open_disks(kernel):
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                   ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    kernel.DeviceIoControl.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                                       ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
    disks = {}
    for letter in "CD":
        handle = kernel.CreateFileW(f"\\\\.\\{letter}:", 0, 3, None, 3, 0, None)
        if handle not in (None, ctypes.c_void_p(-1).value):
            disks[letter] = handle
    return disks


def _sample_forever() -> None:
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        disks = _open_disks(kernel)
        print(f"[trial-disk] watching {sorted(disks)}", flush=True)
        told_error = False
        while True:
            at, row = _now(), {}
            for letter, handle in disks.items():
                disk, got = _Disk(), ctypes.c_uint32()
                if kernel.DeviceIoControl(handle, 0x70020, None, 0, ctypes.byref(disk), ctypes.sizeof(disk),
                                          ctypes.byref(got), None):
                    row[letter] = (disk.reads, disk.read_bytes, disk.writes, disk.written_bytes, disk.queue,
                                   disk.read_time, disk.write_time)
                elif not told_error:
                    told_error = True
                    print(f"[trial-disk] {letter}: not readable, error {ctypes.get_last_error()}", flush=True)
            memory = _Memory()
            memory.cb = ctypes.sizeof(memory)
            kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(memory), memory.cb)
            _samples.append((at, row, memory.faults))
            time.sleep(0.01)
    except Exception as exc:
        print(f"[trial-disk] stopped: {type(exc).__name__}", flush=True)


def _window(start: float, end: float) -> str:
    # The samples from the last one before the call to the last one within it.
    rows = list(_samples)
    before = [row for row in rows if row[0] <= start][-1:]
    inside = [row for row in rows if start < row[0] <= end]
    rows = before + inside
    if len(rows) < 2:
        return "no samples"
    parts = [f"faults {rows[-1][2] - rows[0][2]}", f"longest gap {max(b[0] - a[0] for a, b in zip(rows, rows[1:])):.0f} ms"]
    for letter in rows[0][1]:
        both = [row[1][letter] for row in rows if letter in row[1]]
        first, last = both[0], both[-1]
        parts.append(f"{letter}: reads {last[0] - first[0]} ({(last[1] - first[1]) / 1024:.0f} KB, "
                     f"{(last[5] - first[5]) / 10000:.0f} ms), writes {last[2] - first[2]} "
                     f"({(last[3] - first[3]) / 1024:.0f} KB, {(last[6] - first[6]) / 10000:.0f} ms), "
                     f"queue up to {max(item[4] for item in both)}")
    return "; ".join(parts)


def tell_if_slow(what: str, start: float) -> None:
    end = _now()
    if end - start >= _SLOW_MS:
        print(f"[trial-disk] {what} took {end - start:.0f} ms (thread {threading.get_ident() % 1000}, "
              f"at {start:.0f}): {_window(start, end)}", flush=True)


class _TimedFile:
    """Passes every call on unchanged and tells the slow ones."""

    def __init__(self, file):
        self._file = file

    def __getattr__(self, name):
        value = getattr(self._file, name)
        if not callable(value):
            return value

        def timed(*args, **kwargs):
            start = _now()
            try:
                return value(*args, **kwargs)
            finally:
                tell_if_slow(f"file.{name}", start)

        return timed

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        start = _now()
        self._file.close()
        tell_if_slow("file.close", start)

    def __iter__(self):
        return iter(self._file)


def start() -> None:
    import mutagen._util as library

    from music_app.services import metadata
    from music_app.services.edit_tag_timings import persistence_stage

    def timed_open(file, mode="r", *args, **kwargs):
        start_at = _now()
        try:
            if "+" not in mode:
                opened = builtins.open(file, mode, *args, **kwargs)
            else:
                with persistence_stage("save.library.open"):
                    opened = builtins.open(file, mode, *args, **kwargs)
        finally:
            tell_if_slow(f"open {mode}", start_at)
        return _TimedFile(opened)

    library.open = timed_open
    clear_flag = metadata.clear_read_only_flag

    def timed_flag(path):
        start_at = _now()
        try:
            return clear_flag(path)
        finally:
            tell_if_slow("flag", start_at)

    metadata.clear_read_only_flag = timed_flag
    threading.Thread(target=_sample_forever, name="trial-disk", daemon=True).start()
