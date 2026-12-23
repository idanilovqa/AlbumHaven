"""Measurement branch only, never for main. Every kind of case of both rows-read probes once, at the smallest sizes: it
shows that each runs, prints its counts and lands in the uploaded results before the long runs start."""
import pytest

from tests.py.test_edits_always_save_postgres import library  # noqa: F401
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_library_route_scanned_rows_postgres import published_library  # noqa: F401
from tests.py.test_rows_probe_publication import publication_case
from tests.py.test_rows_probe_replay import replay_case

LIMIT_MINUTES = 14  # no case starts later


@pytest.mark.parametrize("case", ("none:1600", "analyzed:1600", "untouched:1600"))
def test_publication_kinds(published_library, monkeypatch, capfd, case):  # noqa: F811
    publication_case(published_library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)


# 500 albums are two replay batches.
@pytest.mark.parametrize("case", (
    "none:500:before", "none:500:now", "untouched:500:now:steps", "as-test:500:now:notrigger", "stale:500:before",
    "stale-all:500:before", "fresh:500:before"))
def test_replay_kinds(library, monkeypatch, capfd, case):  # noqa: F811
    replay_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)
