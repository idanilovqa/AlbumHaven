"""What storing the Edits Queue by state costs, on real PostgreSQL at 14,500 albums: one decision, Approve all, storing
500 albums and opening the queue, each by turns with the statement before it. Prints its numbers; asserts correctness,
never a time."""
from __future__ import annotations

import json
from statistics import median
from time import perf_counter

from music_app.services import musicbrainz_corrections_postgres as corrections
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.edits_queue_runs_testing import decide_all
from tests.py.test_musicbrainz_corrections_scale_postgres import _add_albums
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

ALBUMS, WAITING = 14500, 3000
_AFTER = corrections._STORE_GROUPS_SQL
_START, _END = _AFTER.index("      union all\n      -- The same changes by state"), _AFTER.index("    ), held as materialized")
BEFORE = _AFTER[:_START] + _AFTER[_END:]
BEFORE = corrections._listed_sql(named=True) + BEFORE[len(corrections._listed_sql(named=True, states=True)):]
VERSIONS = {"before": BEFORE, "after": _AFTER}


def _turns(monkeypatch, work, runs):
    """``work`` by turns with either statement, in milliseconds: the median and the longest. The first of each turn is
    not counted: it takes the other version's groups away, or stores its own."""
    taken = {name: [] for name in VERSIONS}
    for turn in range(2 * runs):
        name = "before" if turn % 4 in (0, 3) else "after"
        monkeypatch.setattr(corrections, "_STORE_GROUPS_SQL", VERSIONS[name])
        work()
        started = perf_counter()
        work()
        taken[name].append((perf_counter() - started) * 1000)
    return {name: [round(median(times), 2), round(max(times), 2)] for name, times in taken.items()}


def test_what_storing_the_queue_by_state_costs(monkeypatch, capsys):
    report = {}
    try:
        _measure(monkeypatch, report)
    finally:
        with capsys.disabled():
            print("\nQUEUE-STATES " + json.dumps(report))


def _measure(monkeypatch, report):
    assert "state_" not in BEFORE and "stored_state" not in BEFORE
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    repository = corrections.MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url),
        on_change=lambda _keys: None)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    _add_albums(setup_url, 1, ALBUMS, waiting=WAITING)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.autocommit = True
        connection.execute("vacuum (analyze)")
    change = {"album_key": "scale::1", "field": "edition", "disc_number": 0, "track_number": 0, "current_value": "",
              "proposed_value": "Deluxe"}

    def approve_and_back():
        for action in ("approve", "unapprove"):
            assert service.decide_rows(action=action, section="review", rows=[change], actor_account_id=None) == 1

    def approve_all_and_back():
        for action in ("approve", "unapprove"):
            assert decide_all(service, action=action, section="review") == WAITING

    def store():
        with isolatedPostgres._connect(setup_url) as connection:
            corrections.recount_albums(connection, [f"scale::{number}" for number in range(5000, 5500)])

    report["approve and unapprove one change"] = _turns(monkeypatch, approve_and_back, 31)
    report["store 500 albums"] = _turns(monkeypatch, store, 11)
    report[f"approve all and unapprove all, {WAITING} albums"] = _turns(monkeypatch, approve_all_and_back, 3)
    report["open the queue"] = _turns(monkeypatch, lambda: service.edits_queue_sections(), 15)
