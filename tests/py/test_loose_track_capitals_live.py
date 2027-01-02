"""The one-time run that applies the loose tracks' waiting changes of capitals alone, on real isolated PostgreSQL.
Names invented."""
from __future__ import annotations

from datetime import timedelta

import pytest

from music_app.services import loose_track_capitals as capitals
from music_app.services.edits_queue_states import QUEUE_KEEPS_FINISHED_HOURS
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_loose_state_totals_live import _agree
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _also, _edits
from tests.py.test_musicbrainz_loose_tracks_live import _run, _seeded

_CHANGES = "library.local_track_musicbrainz_corrections"
_RUN = f"select total_albums, checked_albums, completed_at from library.musicbrainz_correction_refresh_runs where reason = '{capitals.REASON}'"


def _refresh(fixture):
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    MusicBrainzCorrectionsPostgresRepository(fixture.config, connect=isolatedPostgres._connect).refresh(observed_at=NOW)


def _stored(fixture):
    """The changes as stored; one that does not leave the queue ('infinity', which no datetime holds) leaves at None."""
    return {(row["track_id"], row["field"]): dict(row) for row in _run(
        fixture, "select track_id, field, state, current_value, proposed_value, decision, after_undo, queue_section,"
                 f" nullif(leaves_at, 'infinity') as leaves_at from {_CHANGES}")}


def _library(fixture):
    """Six loose tracks: the album of the first waits in other capitals, those of three more were decided on, the fifth
    changes in more than its capitals, the sixth names no album. Every title waits as another title."""
    tracks = _seeded(fixture, *["review"] * 6)
    waiting, approved, undone, before, other, empty = tracks
    for track in (waiting, approved, undone, before):
        _also(fixture, track, "album", "review", "salt roads", "Salt Roads")
    _also(fixture, other, "album", "review", "salt road", "Salt Roads")
    _also(fixture, empty, "album", "review", "", "Salt Roads")
    for track, decided in ((approved, "decision = 'approved', decided_at = now()"),
                           (undone, "decision = 'undone', decided_at = now()"), (before, "after_undo = true")):
        _run(fixture, f"update {_CHANGES} set {decided} where track_id = %s and field = 'album'", (track,))
    _run(fixture, f"delete from library.musicbrainz_correction_refresh_runs where reason = '{capitals.REASON}'")
    return tracks


@pytest.mark.parametrize("batch", [1, 200])
def test_live_only_an_undecided_change_of_capitals_is_applied_once(
        watcher_repair_inventory, monkeypatch, batch):  # noqa: F811
    fixture = watcher_repair_inventory
    monkeypatch.setattr(capitals, "BATCH_TRACKS", batch)
    waiting, *_others = _library(fixture)
    before = _stored(fixture)
    _agree(fixture, "the changes stored")

    _refresh(fixture)

    after = _stored(fixture)
    applied = after.pop((waiting, "album"))
    old = before.pop((waiting, "album"))
    assert after == before, "what was decided on, and every other kind of change, stays"
    assert (old["state"], old["queue_section"]) == ("review", "review")
    assert (applied["state"], applied["queue_section"], applied["decision"]) == ("certain", "applied", None)
    [now] = _run(fixture, "select now() as at")
    kept = timedelta(hours=QUEUE_KEEPS_FINISHED_HOURS)
    assert now["at"] + kept - timedelta(minutes=5) < applied["leaves_at"] <= now["at"] + kept + timedelta(hours=1)
    _agree(fixture, "the change applied")
    rows, _more = _edits(fixture).page(section="applied", after=None, limit=10, now=now["at"])
    assert (waiting, "album", "applied") in {
        (row["track_id"], change["field"], change["state"]) for row in rows for change in row["changes"]}
    [run] = _run(fixture, _RUN)
    # Six titles and four albums waited; the approved and the undone one do not.
    assert (run["total_albums"], run["checked_albums"]) == (10, 10) and run["completed_at"] is not None

    stored = _stored(fixture)
    _refresh(fixture)
    assert _stored(fixture) == stored and _run(fixture, _RUN) == [run], "a second run changes nothing"


def test_live_a_run_that_was_stopped_goes_on_after_its_last_batch(watcher_repair_inventory, monkeypatch):  # noqa: F811
    fixture = watcher_repair_inventory
    monkeypatch.setattr(capitals, "BATCH_TRACKS", 1)
    first, _second, *_others, last = _library(fixture)
    _run(fixture, f"update {_CHANGES} set current_value = 'salt roads' where track_id = %s and field = 'album'", (last,))
    # The refresh takes what left the queue by today's clock, not by a date given to it: a fixed date here
    # passes one day, and the refresh then rightly marks the change as left.
    [now] = _run(fixture, "select now() as at")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        capitals.open_runs(connection)
        assert capitals.apply_batch(connection, now=now["at"] - timedelta(days=3))["written"] == 1
        connection.commit()
    assert [_stored(fixture)[(track, "album")]["state"] for track in (first, last)] == ["certain", "review"]
    [run] = _run(fixture, _RUN)
    assert run["checked_albums"] == 2 and run["completed_at"] is None
    # Undone since: the run is past this track and never meets it again.
    assert _edits(fixture).decide(decision="undone", from_states=("applied",), actor_account_id=None, now=now["at"], picked=[
        {"track_id": first, "field": "album", "current_value": "salt roads", "proposed_value": "Salt Roads"}]) == 1

    _refresh(fixture)

    after = _stored(fixture)
    assert after[(first, "album")]["decision"] == "undone"
    kept = timedelta(hours=QUEUE_KEEPS_FINISHED_HOURS)
    assert now["at"] + kept - timedelta(minutes=5) < after[(first, "album")]["leaves_at"], \
        "its time in the queue starts at the Undo, not when it was applied"
    assert after[(last, "album")]["state"] == "certain"
    [run] = _run(fixture, _RUN)
    assert run["completed_at"] is not None


def test_live_a_library_with_nothing_waiting_is_complete_at_once(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    _seeded(fixture, "certain")
    _run(fixture, f"delete from library.musicbrainz_correction_refresh_runs where reason = '{capitals.REASON}'")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        capitals.open_runs(connection)
        assert capitals.apply_batch(connection, now=NOW) is None
        connection.commit()
    [run] = _run(fixture, _RUN)
    assert run["total_albums"] == 0 and run["completed_at"] is not None
