"""Measurement branch only, never for main. The app's own first scan save, the cure candidates for the two functions its
triggers call and a rescan; all at small sizes. Rows first, seconds within the run."""
import pytest

from tests.py.rows_probe_support import plain_failure
from tests.py.test_edits_always_save_postgres import library  # noqa: F401
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_rows_probe_replay import rescan_case, scan_case, small_change_case

LIMIT_MINUTES = 60  # no case starts later
FORMS = ("late", "steps", "wide+attention", "late+keyed", "steps+keyed", "steps+keyed+function")
SCANS = [*(f"{state}:{albums}:{form}" for albums in (1000, 2000) for form in FORMS for state in ("none", "small")),
         "small:1000:analyze-wide", "none:1000:steps+function-missing", "none:1000:steps+function-denied"]
# `whole`: that body is in place for the first scan too. The two without ANALYZE stop at 1,000: twice that is eight times the rows.
RESCANS = [*(f"unsettled:{albums}:{form}" for albums in (1000, 2000) for form in FORMS),
           "unsettled:1000:keyed:whole", "unsettled:1000:discard+keyed:whole"]


@pytest.mark.parametrize("case", SCANS)
def test_first_scan_reads(library, monkeypatch, capfd, case):  # noqa: F811
    with plain_failure():
        scan_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)


@pytest.mark.parametrize("case", [f"{state}:{form}" for state in ("none", "settled")
                                  for form in ("base", "keyed", "steps+keyed", "steps+keyed+function", "late+keyed")])
def test_small_change_reads(library, monkeypatch, capfd, case):  # noqa: F811
    with plain_failure():
        small_change_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)


@pytest.mark.parametrize("case", RESCANS)
def test_rescan_reads(library, monkeypatch, capfd, case):  # noqa: F811
    with plain_failure():
        rescan_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)
