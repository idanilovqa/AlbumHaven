import _thread
import time

import pytest

from tests.py import slow_test_report


def test_an_overdue_test_is_named_at_60_s_at_300_s_and_every_300_s_after_with_its_own_stack():
    """Python Tests 1/8, run 51353201199: one test ran for over 1,630 s and its only report came at 61 s. A test
    that goes on running is named again at 300 s and every 300 s after, each time with its elapsed time and stack."""
    slow_test_report.begin("tests/py/test_x.py::test_stuck")
    try:
        started = slow_test_report._current["started"]
        first, repeat = slow_test_report.REPORT_AFTER_SECONDS, slow_test_report.REPEAT_EVERY_SECONDS
        assert slow_test_report.report_if_overdue(started + first - 1) is None
        # A quarter second past each threshold: started + 60.0 - started can round to 59.99999999999,
        # below it (18 times in 100,000 monotonic start times).
        report = slow_test_report.report_if_overdue(started + first + 0.25)
        assert "tests/py/test_x.py::test_stuck has run for 60 s" in report
        assert "test_an_overdue_test_is_named_at_60_s_at_300_s_and_every_300_s_after_with_its_own_stack" in report
        assert slow_test_report.report_if_overdue(started + 3 * first) is None
        assert "has run for 300 s" in slow_test_report.report_if_overdue(started + repeat + 0.25)
        assert slow_test_report.report_if_overdue(started + 1.5 * repeat) is None
        assert "has run for 600 s" in slow_test_report.report_if_overdue(started + 2 * repeat + 0.25)
        assert "has run for 900 s" in slow_test_report.report_if_overdue(started + 3 * repeat + 0.25)
    finally:
        slow_test_report.end()


def test_no_report_between_tests():
    slow_test_report.end()
    assert slow_test_report.report_if_overdue(10**9) is None


class _WatchStopped(Exception):
    pass


def test_the_watchdog_poll_never_reaches_a_patched_time_module(monkeypatch):
    """A test that patches the shared ``time`` module saw the watchdog call its fake ``sleep`` from another
    thread (hosted Python Tests 3/8, run 50511889567: ``assert [0.2, 1.0] == [0.2]``). The watchdog's loop runs
    here on the test thread, with the shared module's ``sleep`` and ``monotonic`` replaced by fakes that would
    record it; only the functions it bound at import run. The fakes act on this thread alone, so the process's
    own watchdog thread keeps polling as before."""
    test_thread = _thread.get_ident()
    bound_sleep, bound_monotonic = slow_test_report._sleep, slow_test_report._monotonic
    real_sleep, real_monotonic = time.sleep, time.monotonic
    shared_calls: list[str] = []
    bound_calls: list[tuple[str, float | None]] = []

    def shared_sleep(seconds):
        if _thread.get_ident() == test_thread:
            shared_calls.append("sleep")
        return real_sleep(seconds)

    def shared_monotonic():
        if _thread.get_ident() == test_thread:
            shared_calls.append("monotonic")
        return real_monotonic()

    def watchdog_sleep(seconds):
        if _thread.get_ident() != test_thread:
            return bound_sleep(seconds)
        bound_calls.append(("sleep", seconds))
        if len(bound_calls) == 3:
            raise _WatchStopped

    def watchdog_monotonic():
        now = bound_monotonic()
        if _thread.get_ident() == test_thread:
            bound_calls.append(("monotonic", None))
        return now

    monkeypatch.setattr(time, "sleep", shared_sleep)
    monkeypatch.setattr(time, "monotonic", shared_monotonic)
    monkeypatch.setattr(slow_test_report, "_sleep", watchdog_sleep)
    monkeypatch.setattr(slow_test_report, "_monotonic", watchdog_monotonic)
    monkeypatch.setattr(slow_test_report, "_watchdog_ident", slow_test_report._watchdog_ident)

    with pytest.raises(_WatchStopped):
        slow_test_report._watch()

    assert shared_calls == []
    assert bound_calls == [
        ("sleep", slow_test_report._POLL_SECONDS),
        ("monotonic", None),
        ("sleep", slow_test_report._POLL_SECONDS),
    ]


class _ReportFailed(Exception):
    pass


def test_a_report_that_fails_does_not_end_the_watchdog(monkeypatch):
    """A watchdog thread that raised would end silently, and with it every later report of its process."""
    calls = []

    def failing_report(now):
        calls.append(now)
        if len(calls) == 1:
            raise _ReportFailed("a frame could not be formatted")
        return None

    def watchdog_sleep(seconds):
        if len(calls) == 2:
            raise _WatchStopped

    monkeypatch.setattr(slow_test_report, "report_if_overdue", failing_report)
    monkeypatch.setattr(slow_test_report, "_sleep", watchdog_sleep)
    monkeypatch.setattr(slow_test_report, "_watchdog_ident", slow_test_report._watchdog_ident)
    written = []
    monkeypatch.setattr(slow_test_report, "_output_fd", 2)
    monkeypatch.setattr(slow_test_report, "os", type("_Os", (), {"write": staticmethod(lambda fd, data: written.append(data))}))

    with pytest.raises(_WatchStopped):
        slow_test_report._watch()

    assert len(calls) == 2
    assert written == [b"\n[slow-test-report] a report failed: _ReportFailed: a frame could not be formatted\n"]
