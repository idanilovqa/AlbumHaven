import os
import time

from tests.py.bounded_interactions import OperationCounts
from tests.py.filesystem_operation_counting import count_filesystem_and_media


def test_cache_write_work_queued_before_counting_is_drained_not_counted(monkeypatch, tmp_path):
    """A gallery projection refresh an earlier test queued on the cache executor
    stat'ed files during a later contract and grew its count (CI run 46214890532)."""
    from music_app.services.cache import _CACHE_WRITE_EXECUTOR

    path = tmp_path / "earlier-test-file"
    path.write_bytes(b"x")

    def earlier_test_work():
        time.sleep(0.2)
        for _ in range(5):
            os.stat(path)

    _CACHE_WRITE_EXECUTOR.submit(earlier_test_work)
    counts = OperationCounts()
    with count_filesystem_and_media(monkeypatch, counts):
        time.sleep(0.5)

    assert counts.stat_calls == 0

def test_a_slow_test_report_inside_the_counting_window_is_not_counted(monkeypatch):
    """The slow-test watchdog formats an overdue test's stack, and linecache stats every source file in
    it: a 99 s contract reported at 60 s counted stat_calls=22, 16 of them on the watchdog ("Dummy-1")."""
    from tests.py import slow_test_report

    counts = OperationCounts()
    with count_filesystem_and_media(monkeypatch, counts):
        # Make the running test overdue now, and wait for the real watchdog to report it.
        monkeypatch.setitem(slow_test_report._current, "started", time.monotonic() - slow_test_report.REPORT_AFTER_SECONDS - 1)
        deadline = time.monotonic() + 10 * slow_test_report._POLL_SECONDS
        first_report = slow_test_report.REPORT_AFTER_SECONDS
        while slow_test_report._current["next_report"] == first_report and time.monotonic() < deadline:
            time.sleep(0.05)

    assert slow_test_report._current["next_report"] == slow_test_report.REPEAT_EVERY_SECONDS
    assert counts.stat_calls == 0, counts.__dict__.get("by_thread")


def test_a_descriptor_given_a_file_object_is_one_open(monkeypatch, tmp_path):
    path = tmp_path / "track.flac"
    path.write_bytes(b"audio")
    counts = OperationCounts()
    with count_filesystem_and_media(monkeypatch, counts):
        with open(os.open(path, os.O_RDONLY), "rb") as file:
            assert file.read() == b"audio"
    assert counts.open_calls == 1
