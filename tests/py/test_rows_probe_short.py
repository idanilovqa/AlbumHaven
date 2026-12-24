"""Measurement branch only, never for main. The app's own first scan save, the cure candidates for the two functions its
triggers call, what those cost, an old connection and a rescan; all at small sizes. Rows first, seconds within the run."""
import pytest

from tests.py.rows_probe_support import plain_failure
from tests.py.test_edits_always_save_postgres import library  # noqa: F401
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_rows_probe_replay import cost_case, old_connection_case, replay_case, rescan_case, scan_case

LIMIT_MINUTES = 18  # no case starts later
CURED = ("setting", "keyed", "keyed+setting", "keyed+noseq")
SCANS = [
    *(f"{state}:{albums}" for state in ("none", "small") for albums in (500, 1000, 2000)),
    *(f"{state}:1000:{group}" for state in ("none", "small") for group in ("noattention", "nojournal")),
    *(f"{state}:{albums}:{cure}" for cure in CURED for state in ("none", "small") for albums in (500, 1000)),
    *(f"{state}:2000:{option}:timed" for state in ("none", "small") for option in ("base", "noattention", "nojournal", *CURED)),
]


def test_cost_per_call(library, monkeypatch, capfd):  # noqa: F811
    with plain_failure():
        cost_case(library, monkeypatch, capfd, LIMIT_MINUTES)


def test_old_connection(library, monkeypatch, capfd):  # noqa: F811
    with plain_failure():
        old_connection_case(library, monkeypatch, capfd, LIMIT_MINUTES)


@pytest.mark.parametrize("case", SCANS)
def test_first_scan_reads(library, monkeypatch, capfd, case):  # noqa: F811
    with plain_failure():
        scan_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)


@pytest.mark.parametrize("case", ("settled:500", "settled:1000", "unsettled:500", "unsettled:1000"))
def test_rescan_reads(library, monkeypatch, capfd, case):  # noqa: F811
    with plain_failure():
        rescan_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)


@pytest.mark.parametrize("case", ("as-test:500:now:notrigger", "none:500:now:notrigger"))
def test_replay_kinds(library, monkeypatch, capfd, case):  # noqa: F811
    with plain_failure():
        replay_case(library, monkeypatch, capfd, tuple(case.split(":")), LIMIT_MINUTES)
