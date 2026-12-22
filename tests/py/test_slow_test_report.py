import _thread
import time

import pytest

from tests.py import slow_test_report


def test_an_overdue_test_is_named_once_with_its_own_stack():
    slow_test_report.begin("tests/py/test_x.py::test_stuck")
    try:
        started = slow_test_report._current["started"]
        assert slow_test_report.report_if_overdue(started + slow_test_report.REPORT_AFTER_SECONDS - 1) is None
        # A quarter second past the threshold: started + 60.0 - started can round to 59.99999999999,
        # below it (18 times in 100,000 monotonic start times).
        report = slow_test_report.report_if_overdue(started + slow_test_report.REPORT_AFTER_SECONDS + 0.25)
        assert "tests/py/test_x.py::test_stuck has run for 60 s" in report
        assert "test_an_overdue_test_is_named_once_with_its_own_stack" in report
        assert slow_test_report.report_if_overdue(started + 3 * slow_test_report.REPORT_AFTER_SECONDS) is None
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
