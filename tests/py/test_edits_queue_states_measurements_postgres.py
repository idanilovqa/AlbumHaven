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
_GROUPS = "library.local_album_musicbrainz_correction_groups"
# The totals' triggers of either version: once per row (0260), or once per statement (0961).
_NO_TRIGGERS = "".join(f"drop trigger if exists {name} on {_GROUPS};" for name in (
    "musicbrainz_correction_group_change", "musicbrainz_correction_groups_insert", "musicbrainz_correction_groups_delete"))
TRIGGERS = {
    "before": _NO_TRIGGERS + f"create trigger musicbrainz_correction_group_change after insert or delete on {_GROUPS}"
                             " for each row execute function library.count_musicbrainz_correction_group();",
    "after": _NO_TRIGGERS + "".join(
        f"create trigger musicbrainz_correction_groups_{when} after {when} on {_GROUPS} referencing {rows}"
        " for each statement execute function library.count_musicbrainz_correction_groups();"
        for when, rows in (("insert", "new table as added"), ("delete", "old table as removed")))}


def _turns(monkeypatch, setup_url, work, runs):
    """``work`` by turns with either statement, in milliseconds: the median and the longest. The first of each turn is
    not counted: it takes the other version's groups away, or stores its own."""
    taken = {name: [] for name in VERSIONS}
    for turn in range(2 * runs):
        name = "before" if turn % 4 in (0, 3) else "after"
        monkeypatch.setattr(corrections, "_STORE_GROUPS_SQL", VERSIONS[name])
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(TRIGGERS[name])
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

    def save(statement, *values):
        """What a save writes of one album, committed, and back."""
        def work():
            for value in values:
                with isolatedPostgres._connect(setup_url) as connection:
                    assert connection.execute(statement, (value,)).rowcount == 1
        return work

    with isolatedPostgres._connect(setup_url) as connection:
        album = connection.execute("select id from library.local_albums where album_key = 'scale::7000'").fetchone()["id"]
    retitle = f"update library.local_tracks set title = %s where album_id = {album}"
    title = save(retitle, "Sung", "Song")
    renamed = save(f"update library.local_albums set album_key = %s where id = {album}", "scale::7000b", "scale::7000")

    def stored_and_renamed():
        # This version's groups first: they are what follows the album's key.
        with isolatedPostgres._connect(setup_url) as connection:
            corrections.recount_albums(connection, ["scale::7000"])
        started = perf_counter()
        renamed()
        renames[-1].append((perf_counter() - started) * 1000)

    def follow_a_save():
        for value in ("Sung", "Song"):
            save(retitle, value)()
            assert repository.refresh(album_ids=[album], observed_at=NOW) == 1

    def turns(work, runs):
        return _turns(monkeypatch, setup_url, work, runs)

    report["save a track title, there and back"] = turns(title, 61)
    report["the same, with the background's comparison after each"] = turns(follow_a_save, 31)
    renames = []
    for name in VERSIONS:
        renames.append([])
        monkeypatch.setattr(corrections, "_STORE_GROUPS_SQL", VERSIONS[name])
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(TRIGGERS[name])
        for _ in range(61):
            stored_and_renamed()
        report[f"save an album under another key, there and back, {name}"] = [
            round(median(renames[-1]), 2), round(max(renames[-1]), 2)]
    report["approve and unapprove one change"] = turns(approve_and_back, 31)
    report["store 500 albums"] = turns(store, 11)
    report[f"approve all and unapprove all, {WAITING} albums"] = turns(approve_all_and_back, 3)
    report["open the queue"] = turns(lambda: service.edits_queue_sections(), 15)
