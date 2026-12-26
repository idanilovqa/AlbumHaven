"""The stored side of the Edits Queue's Loose Tracks rows on real isolated PostgreSQL: a title is listed in its
section, decided by its track and its change, owed to the writer, and marked written or put back. Names invented."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def _edits(fixture, **config):
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

    return LooseTrackEdits({**fixture.config, **config}, connect=isolatedPostgres._connect)


def _seed(fixture, *states):
    """One stored title per state ("certain" or "review"), each on a track of its own; the track ids in order."""
    fixture.seed(*(fixture.entry(f"Copper Tide/Strays/{number:02d}.flac") for number in range(1, len(states) + 1)))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        tracks = connection.execute("select id, library_id from library.local_tracks order by id").fetchall()
        for track, state in zip(tracks, states, strict=True):
            connection.execute(
                "insert into library.local_track_musicbrainz_matches (library_id, track_id, state, reason,"
                " compared_title, compared_artist, compared_album, compared_seconds, proposed_title, matcher_version,"
                " observed_at) values (%s, %s, %s, 'recording', %s, 'Copper Tide', '', 200, %s, 1, %s)",
                (track["library_id"], track["id"], state, f"Harbuor Glass {track['id']}",
                 f"Harbour Glass {track['id']}", NOW))
        connection.commit()
    return [int(track["id"]) for track in tracks]


def _picked(track_id):
    return {"track_id": track_id, "current_value": f"Harbuor Glass {track_id}",
            "proposed_value": f"Harbour Glass {track_id}"}


def _write_tags(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "insert into library.library_root_settings (library_id, settings_payload)"
            " select id, '{\"metadata_corrections\": \"write_tags\"}'::jsonb from library.libraries"
            " on conflict (library_id) do update set settings_payload = excluded.settings_payload")
        connection.commit()


def test_live_a_certain_title_is_applied_and_one_for_review_waits(watcher_repair_inventory):
    certain, review = _seed(watcher_repair_inventory, "certain", "review")
    edits = _edits(watcher_repair_inventory)

    assert edits.counts(now=NOW) == ({"applied": 1, "review": 1}, 0)
    applied, more = edits.page(section="applied", after=None, limit=5, now=NOW)
    waiting, _more = edits.page(section="review", after=None, limit=5, now=NOW)
    assert [(row["track_id"], row["state"], row["certain"]) for row in applied] == [(certain, "applied", True)]
    assert [(row["track_id"], row["state"], row["certain"]) for row in waiting] == [(review, "pending", False)]
    assert more is False and applied[0]["proposed_title"] == f"Harbour Glass {certain}"


def test_live_a_page_ends_at_its_limit_and_the_next_starts_after_its_last_track(watcher_repair_inventory):
    first, second, third = _seed(watcher_repair_inventory, "certain", "certain", "certain")
    edits = _edits(watcher_repair_inventory)

    page, more = edits.page(section="applied", after=None, limit=2, now=NOW)
    rest, rest_more = edits.page(section="applied", after=(page[-1]["sort_title"], page[-1]["track_id"]), limit=2,
                                 now=NOW)

    assert ([row["track_id"] for row in page], more) == ([first, second], True)
    assert ([row["track_id"] for row in rest], rest_more) == ([third], False)


def test_live_an_approved_title_is_owed_written_and_then_put_back_after_its_undo(watcher_repair_inventory):
    (track,) = _seed(watcher_repair_inventory, "review")
    edits = _edits(watcher_repair_inventory)
    decide = dict(actor_account_id=None, now=NOW)

    assert edits.due(limit=10) == []
    assert edits.decide(decision="approved", from_states=("pending",), section=None, picked=[_picked(track)],
                        **decide) == 1
    assert edits.counts(now=NOW) == ({"review": 1}, 1)
    (due,) = edits.due(limit=10)
    assert (due["track_id"], due["put_back"], due["path"].endswith("01.flac")) == (track, False, True)

    edits.written(due, now=NOW)

    assert edits.due(limit=10) == [] and edits.counts(now=NOW) == ({"applied": 1}, 0)
    assert edits.page(section="applied", after=None, limit=5, now=NOW)[0][0]["state"] == "applied"

    assert edits.decide(decision="undone", from_states=("applied",), section=None, picked=[_picked(track)],
                        **decide) == 1
    (owed,) = edits.due(limit=10, put_backs_only=True)
    assert owed["put_back"] is True
    edits.written(owed, now=NOW)

    assert edits.due(limit=10) == []
    assert edits.page(section="applied", after=None, limit=5, now=NOW)[0][0]["state"] == "undone"


def test_live_a_row_is_decided_only_by_the_change_it_showed(watcher_repair_inventory):
    (track,) = _seed(watcher_repair_inventory, "review")
    edits = _edits(watcher_repair_inventory)
    stale = {**_picked(track), "proposed_value": "Another Title"}

    assert edits.decide(decision="approved", from_states=("pending",), section=None, picked=[stale],
                        actor_account_id=None, now=NOW) == 0
    assert edits.due(limit=10) == []


def test_live_a_certain_title_is_written_only_where_the_library_writes_automatic_changes(watcher_repair_inventory):
    (track,) = _seed(watcher_repair_inventory, "certain")
    edits = _edits(watcher_repair_inventory)

    assert edits.due(limit=10) == [] and edits.counts(now=NOW)[1] == 0

    _write_tags(watcher_repair_inventory)

    assert [row["track_id"] for row in edits.due(limit=10)] == [track] and edits.counts(now=NOW)[1] == 1
    browse_only = _edits(watcher_repair_inventory, SHARED_LIBRARY_BROWSE_ONLY=True)
    assert browse_only.due(limit=10) == []


def test_live_an_undone_title_that_was_never_written_owes_the_file_nothing(watcher_repair_inventory):
    (track,) = _seed(watcher_repair_inventory, "certain")
    edits = _edits(watcher_repair_inventory)

    assert edits.decide(decision="undone", from_states=("applied",), section="applied", picked=None,
                        actor_account_id=None, now=NOW) == 1

    assert edits.due(limit=10, put_backs_only=True) == []
    assert edits.page(section="applied", after=None, limit=5, now=NOW)[0][0]["state"] == "undone"


def test_live_applied_titles_leave_the_queue_when_cleared_and_after_their_days(watcher_repair_inventory):
    certain, review = _seed(watcher_repair_inventory, "certain", "review")
    edits = _edits(watcher_repair_inventory)

    assert edits.clear_applied(now=NOW) == 1

    assert edits.counts(now=NOW + timedelta(seconds=1)) == ({"review": 1}, 0)
    assert edits.counts(now=NOW + timedelta(days=400))[0] == {"review": 1}
