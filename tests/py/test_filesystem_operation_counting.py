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
