"""Measurement branch only, never for main. The app's own first scan save, the cure candidates for the two functions its
triggers call and a rescan; all at small sizes. Rows first, seconds within the run."""
import pytest

from tests.py.rows_probe_support import plain_failure
from tests.py.test_edits_always_save_postgres import library  # noqa: F401
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_rows_probe_replay import rescan_case, scan_case

LIMIT_MINUTES = 24  # no case starts later
TIMED = [f"{state}:2000:{option}:timed" for state in ("none", "small")
         for option in ("base", "analyze", "analyze-wide", "analyze-function", "discard+keyed", "neither")]
SCANS = [
    *(f"{state}:{albums}:{option}" for option in ("analyze", "analyze-wide", "discard+keyed")
      for state in ("none", "small") for albums in (1000, 2000)),
    *(f"{state}:1000:{option}" for option in ("analyze-function", "discard") for state in ("none", "small")),
    "none:1000:analyze-ungranted", *TIMED, *(f"{case.removesuffix(':timed')}:again:timed" for case in reversed(TIMED)),
]


@pytest.mark.parametrize("case", (
    "unsettled:500:analyze", "unsettled:1000:analyze", "unsettled:500:analyze-wide", "unsettled:1000:analyze-wide",
    "unsettled:1000:analyze-function"))
def test_rescan_reads(library, monkeypatch, capfd, case):  # noqa: F811
    with plain_failure():
        rescan_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)


@pytest.mark.parametrize("case", SCANS)
def test_first_scan_reads(library, monkeypatch, capfd, case):  # noqa: F811
    with plain_failure():
        scan_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)
