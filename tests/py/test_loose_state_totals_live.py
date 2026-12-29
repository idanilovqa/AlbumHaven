"""The loose tracks' stored totals (0961) on real isolated PostgreSQL: after every statement that writes a loose
change, and after a cascade from its match or its track, they equal a count of the changes. Names invented."""
from __future__ import annotations

import threading
from datetime import timedelta

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _edits, _picked, _write_tags
from tests.py.test_musicbrainz_loose_tracks_live import _found_again, _run, _seeded, _title

_CHANGES = "library.local_track_musicbrainz_corrections"
_LEDGER = "library.musicbrainz_correction_state_counts"


def _stored(fixture):
    """The totals as stored, by state and leaving hour."""
    return {row["place"]: int(row["changes"]) for row in _run(
        fixture, f"select section || ' ' || leaves_at::text as place, sum(row_count) as changes from {_LEDGER}"
                 " where grouping = 'loose_track' group by 1 having sum(row_count) <> 0")}


def _counted(fixture):
    return {row["place"]: int(row["changes"]) for row in _run(
        fixture, f"select section || ' ' || leaves_at::text as place, count(*) as changes from {_CHANGES}"
                 " cross join lateral library.loose_track_state(state_key) as section"
                 " where section <> 'state_gone' group by 1")}


def _agree(fixture, after):
    counted = _counted(fixture)
    assert _stored(fixture) == counted, after
    return counted


def _ledger_rows(fixture):
    (row,) = _run(fixture, f"select count(*) as told from {_LEDGER} where grouping = 'loose_track'")
    return int(row["told"])


def _states(fixture):
    return sorted(place.split(" ")[0] for place in _counted(fixture))


def test_live_the_totals_equal_a_count_after_every_statement_that_writes_a_loose_change(watcher_repair_inventory):
    from music_app.services import musicbrainz_correction_decision_runs as decision_runs
    from music_app.services import sound_lookups_postgres as sound
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    fixture = watcher_repair_inventory
    certain, review, by_match, by_track, undone = _seeded(fixture, "certain", "review", "review", "review", "certain")
    (library,) = _run(fixture, "select library_id from library.local_tracks where id = %s", (certain,))
    edits = _edits(fixture)
    decide = dict(actor_account_id=None, now=NOW)
    assert sum(_agree(fixture, "the changes stored").values()) == 5

    # 1. A save that finds another value.
    _found_again(fixture, certain, _title(certain, f"Harbour Glass {certain}!"))
    _agree(fixture, "a save with another value")

    # 2. A change found by the song's sound, and its drop.
    named = {"library_id": library["library_id"], "track_id": review, "artist": "Copper Tide",
             "title": f"Harbuor Glass {review}", "album": ""}
    _run(fixture, sound._STORE_SOUND_CHANGES_SQL, {**named, "fields": ["artist"], "current_values": ["Coper Tide"],
                                                   "proposed_values": ["Copper Tide"]})
    assert sum(_agree(fixture, "a change found by sound").values()) == 6
    _run(fixture, sound._DROP_SOUND_CHANGES_SQL, {**named, "fields": []})
    assert sum(_agree(fixture, "the change found by sound dropped").values()) == 5

    # 3. A decision, 4. an Undo and its Redo.
    assert edits.decide(decision="approved", from_states=("pending",), picked=[_picked(review)], **decide) == 1
    assert "state_approved" in _states(fixture)
    _agree(fixture, "an approval")
    assert edits.decide(decision="undone", from_states=("applied",), picked=[_picked(undone)], **decide) == 1
    assert "state_undone" in _states(fixture)
    _agree(fixture, "an Undo")
    assert edits.decide(decision="redo", from_states=("undone",), picked=[_picked(undone)], **decide) == 1
    assert "state_undone" not in _states(fixture)
    _agree(fixture, "a Redo")

    # 5. Approve all, as a run decides it.
    runs = decision_runs.MusicBrainzCorrectionDecisionRuns(fixture.config, connect=isolatedPostgres._connect)
    # A run counts what it decides: the one approved above is not in it.
    assert runs.start(action="approve", sections=["review"], actor_account_id=None,
                      observed_at=NOW + timedelta(minutes=1))["total_changes"] == 2
    left, decided = True, 0
    while left:
        left, now_decided, _account = runs.decide_next(observed_at=NOW + timedelta(minutes=1))
        decided += now_decided
    assert decided == 2
    assert "state_pending" not in _states(fixture)
    _agree(fixture, "a run's decisions")

    # 6. A write that failed, 7. and one that was made.
    _write_tags(fixture)
    owed = edits.due(limit=10)
    assert owed
    edits.failed(owed[0], now=NOW)
    assert any(state.startswith("state_failed") for state in _states(fixture))
    _agree(fixture, "a failed write")
    edits.written(owed[0], now=NOW)
    assert "state_written" in _states(fixture)
    _agree(fixture, "a write")

    # A cascade from a change's match, and one from its track.
    _run(fixture, "delete from library.local_track_musicbrainz_matches where track_id = %s", (by_match,))
    assert not _run(fixture, f"select 1 from {_CHANGES} where track_id = %s", (by_match,))
    _agree(fixture, "a match deleted")
    _run(fixture, "delete from library.local_tracks where id = %s", (by_track,))
    assert not _run(fixture, f"select 1 from {_CHANGES} where track_id = %s", (by_track,))
    _agree(fixture, "a track deleted")

    # 8. Clear applied, 9. and the mark of the changes that have left.
    assert edits.clear_applied(now=NOW) >= 1
    _agree(fixture, "Clear applied")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        MusicBrainzCorrectionsPostgresRepository._mark_left_loose(connection)
        connection.commit()
    _agree(fixture, "the changes that left marked")

    _run(fixture, f"delete from {_CHANGES}")
    assert _stored(fixture) == {}


def test_live_a_change_that_keeps_its_state_and_hour_tells_the_totals_nothing(watcher_repair_inventory):
    """The WHEN of the updates' trigger is the whole gate: the same match saved again and a change of the sort names add
    no row to the totals. Each trigger is a row trigger, the one that tells a decision's folder among them."""
    fixture = watcher_repair_inventory
    (track,) = _seeded(fixture, "certain")
    _found_again(fixture, track, _title(track))
    told = _ledger_rows(fixture)
    _found_again(fixture, track, _title(track))
    _found_again(fixture, track, _title(track), title=f"Harbor Glass {track}")
    (named,) = _run(fixture, f"select sort_title from {_CHANGES} where track_id = %s", (track,))
    assert f"harbor glass {track}" in named["sort_title"], "the sort names did change"
    assert _ledger_rows(fixture) == told
    _agree(fixture, "saved again")
    triggers = _run(fixture, "select tgname, (tgtype & 1) = 1 as each_row, tgqual is not null as gated"
                             " from pg_trigger where tgrelid = %s::regclass and not tgisinternal"
                             " and tgname like 'loose_track_correction_states%%' order by 1",
                    (_CHANGES,))
    assert [(row["tgname"], row["each_row"], row["gated"]) for row in triggers] == [
        ("local_track_musicbrainz_corrections_untagged_folder", True, True),
        ("loose_track_correction_states_delete", True, False), ("loose_track_correction_states_insert", True, False),
        ("loose_track_correction_states_update", True, True)]


def test_live_two_writers_of_one_change_leave_the_totals_right(watcher_repair_inventory):
    """A decision not yet committed and a save of the same change that waits for it: each tells of what it found."""
    fixture = watcher_repair_inventory
    (track,) = _seeded(fixture, "review")
    first = isolatedPostgres._connect(fixture.setup_url)
    try:
        first.execute(f"update {_CHANGES} set decision = 'approved', decided_at = %s where track_id = %s",
                      (NOW, track))
        saved = threading.Thread(target=_found_again, args=(fixture, track, _title(track, f"Harbour Glass {track}!")))
        saved.start()
        saved.join(1.0)
        assert saved.is_alive(), "the save waits for the decision"
        first.commit()
        saved.join(30)
        assert not saved.is_alive()
    finally:
        first.close()
    assert sum(_agree(fixture, "a decision and a save of one change").values()) == 1
