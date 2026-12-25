"""Name a test that runs past ``REPORT_AFTER_SECONDS`` and print the stack of the thread running it, again at
``REPEAT_EVERY_SECONDS`` and every ``REPEAT_EVERY_SECONDS`` after while the same test runs.

This replaces pytest's ``faulthandler_timeout``, whose timed dump walks every thread from a C watchdog
without the GIL: Python documents that dump as unsafe while other threads run, and a dump that met a
thread starting up crashed the test process. Here the watchdog reads the test thread's frame under the
GIL (``sys._current_frames``), reports and lets the test go on, as the timed dump did. faulthandler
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
REPEAT_EVERY_SECONDS = 300.0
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
        _current.update(node_id=node_id, thread=_thread.get_ident(), started=_monotonic(),
                        next_report=REPORT_AFTER_SECONDS)


def end() -> None:
    with _lock:
        _current.clear()


def report_if_overdue(now: float) -> str | None:
    """The running test's report at REPORT_AFTER_SECONDS, then every REPEAT_EVERY_SECONDS: one stack shows where
    a test was, not where it stayed."""
    with _lock:
        if not _current:
            return None
        elapsed = now - float(_current["started"])
        if elapsed < float(_current["next_report"]):
            return None
        _current["next_report"] = (elapsed // REPEAT_EVERY_SECONDS + 1) * REPEAT_EVERY_SECONDS
        node_id, thread, started = _current["node_id"], _current["thread"], float(_current["started"])
    frame = sys._current_frames().get(thread)
    stack = "".join(traceback.format_stack(frame)) if frame is not None else "  (the test thread has ended)\n"
    return (f"\n{node_id} has run for {now - started:.0f} s (reported at {REPORT_AFTER_SECONDS:.0f} s, then every "
            f"{REPEAT_EVERY_SECONDS:.0f} s); "
            f"its stack:\n{stack}")


def is_watchdog_thread() -> bool:
    """True on the watchdog thread, whose work (formatting a stack stats source files) is observation, not the test's."""
    return _watchdog_ident is not None and _thread.get_ident() == _watchdog_ident


def _watch() -> None:
    global _watchdog_ident
    _watchdog_ident = _thread.get_ident()
    while True:
        _sleep(_POLL_SECONDS)
        try:
            report = report_if_overdue(_monotonic())
        except Exception as error:  # A watchdog that raised would end, and every later report of its process with it.
            report = f"\n[slow-test-report] a report failed: {type(error).__name__}: {error}\n"
        if report and _output_fd is not None:
            try:
                os.write(_output_fd, report.encode("utf-8", "replace"))
            except OSError:
                pass
