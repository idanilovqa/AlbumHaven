"""Name a test that runs past ``REPORT_AFTER_SECONDS`` and print the stack of the thread running it.

This replaces pytest's ``faulthandler_timeout``, whose timed dump walks every thread from a C watchdog
without the GIL: Python documents that dump as unsafe while other threads run, and a dump that met a
thread starting up crashed the test process. Here the watchdog reads the test thread's frame under the
GIL (``sys._current_frames``), reports once and lets the test go on, as the timed dump did. faulthandler
stays enabled for real crashes.

The watchdog is a ``_thread`` thread, not a ``threading.Thread``: tests that list ``threading.enumerate()``
never see it. It binds ``time.sleep`` and ``time.monotonic`` once at import: a test that patches the shared
``time`` module (``monkeypatch.setattr(module.time, "sleep", fake)``) never reaches the watchdog's poll.
"""
from __future__ import annotations

import _thread
import os
import sys
import traceback
from time import monotonic as _monotonic, sleep as _sleep

REPORT_AFTER_SECONDS = 60.0
_POLL_SECONDS = 1.0

_lock = _thread.allocate_lock()
_current: dict[str, object] = {}
_output_fd: int | None = None
_watchdog_ident: int | None = None


def start(output_fd: int) -> None:
    """Start the watchdog once per process, writing reports to ``output_fd`` (a duplicate of stderr)."""
    global _output_fd
    with _lock:
        if _output_fd is not None:
            return
        _output_fd = output_fd
    _thread.start_new_thread(_watch, ())


def begin(node_id: str) -> None:
    with _lock:
        _current.update(node_id=node_id, thread=_thread.get_ident(), started=_monotonic(), reported=False)


def end() -> None:
    with _lock:
        _current.clear()


def report_if_overdue(now: float) -> str | None:
    """The report for the running test once it is overdue, at most once per test."""
    with _lock:
        if not _current or _current["reported"] or now - float(_current["started"]) < REPORT_AFTER_SECONDS:
            return None
        _current["reported"] = True
        node_id, thread, started = _current["node_id"], _current["thread"], float(_current["started"])
    frame = sys._current_frames().get(thread)
    stack = "".join(traceback.format_stack(frame)) if frame is not None else "  (the test thread has ended)\n"
    return (f"\n{node_id} has run for {now - started:.0f} s (report after {REPORT_AFTER_SECONDS:.0f} s); "
            f"its stack:\n{stack}")


def is_watchdog_thread() -> bool:
    """True on the watchdog thread, whose work (formatting a stack stats source files) is observation, not the test's."""
    return _watchdog_ident is not None and _thread.get_ident() == _watchdog_ident


def _watch() -> None:
    global _watchdog_ident
    _watchdog_ident = _thread.get_ident()
    while True:
        _sleep(_POLL_SECONDS)
        report = report_if_overdue(_monotonic())
        if report and _output_fd is not None:
            try:
                os.write(_output_fd, report.encode("utf-8", "replace"))
            except OSError:
                pass
