"""Measurement branch only, never for main. The app's own first scan save, the cure candidates for the two functions its
triggers call and a rescan; all at small sizes. Rows first, seconds within the run."""
import pytest

from tests.py.rows_probe_support import plain_failure
from tests.py.test_edits_always_save_postgres import library  # noqa: F401
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_rows_probe_replay import rescan_case, scan_case

LIMIT_MINUTES = 80  # no case starts later
EARLY = ("early", "early+keyed", "early+function")
FORMS = ("late", "steps", "wide+attention", "late+keyed", "steps+keyed", "steps+keyed+function", *EARLY)
TIMED = [f"{state}:{albums}:{form}:timed" for albums in (1000, 2000) for state in ("none", "small")
         for form in ("base", *FORMS, "neither")]
SCANS = [*(f"{state}:{albums}:{form}" for form in EARLY for albums in (1000, 2000) for state in ("none", "small")),
         *TIMED, *(f"{case.removesuffix(':timed')}:again:timed" for case in reversed(TIMED))]  # backwards, against drift
RESCANS = [*(f"unsettled:{albums}:{form}:timed" for albums in (1000, 2000) for form in FORMS), "unsettled:2000:early+function",
           "unsettled:1000:base:timed"]


@pytest.mark.parametrize("case", SCANS)
def test_first_scan_reads(library, monkeypatch, capfd, case):  # noqa: F811
    with plain_failure():
        scan_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)


@pytest.mark.parametrize("case", RESCANS)
def test_rescan_reads(library, monkeypatch, capfd, case):  # noqa: F811
    with plain_failure():
        rescan_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)
