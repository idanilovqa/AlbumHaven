"""Trial only, never merged: the first scan of test_search_index_waiting_lists_postgres.py with today's end and with the
new one, both with short waiting lists beside the search indexes."""
from __future__ import annotations

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_search_index_waiting_lists_postgres import compare


def test_a_first_scan_with_either_end_and_short_waiting_lists(
    watcher_repair_inventory, capsys, monkeypatch,  # noqa: F811
):
    compare(watcher_repair_inventory, capsys, monkeypatch,
            ["short lists", "both changes", "both changes", "short lists"])
