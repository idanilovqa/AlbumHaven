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

