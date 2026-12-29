"""Evidence only, never merged: a loose track's decision and save on one kept connection, as the app's pool gives
them, after a first one that is not timed. The paired comparison copies this file into the commit it compares with."""

from __future__ import annotations

import os
import time

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _picked, _seed
from tests.py.test_musicbrainz_loose_tracks_live import DUE, _kept, _run, _seeded, _title

COUNT = 150


def _without(form):
    """This commit's statements with a part left out, to time the part."""
    if form == "saves":
        from music_app.services import musicbrainz_loose_tracks_postgres as jobs
        from music_app.services.loose_track_states import HELD_SQL, HOLD_TRACK_SQL

        plain = jobs._DROP_CHANGES_SQL.replace(HOLD_TRACK_SQL, "").replace(f"and {HELD_SQL}", "")
        assert "held" not in plain
        jobs._DROP_CHANGES_SQL = plain
    elif form == "many":
        from music_app.services import musicbrainz_loose_track_edits_postgres as edits

        # A change written by another meanwhile would be passed by instead of waited for.
        plain = edits._DECIDE_PICKED_SQL.replace("for no key update of changes", "").replace(
            "and changes.field = held.field\n", "and changes.field = held.field and changes.state_key = held.state_key\n"
            "        and changes.leaves_at = held.leaves_at\n")
        assert plain.count("changes.state_key = held.state_key") == 1 and "for no key" not in plain
        edits._DECIDE_PICKED_SQL = plain


_without(os.environ.get("LOOSE_FORM"))


class _Kept:
    """One connection for every use, committed after each as a leased one is."""

    def __init__(self):
        self._connection = None

    def __call__(self, database_url):
        if self._connection is None:
            self._connection = isolatedPostgres._connect(database_url)
        return self

    def __enter__(self):
        return self._connection

    def __exit__(self, error, *_rest):
        if error is None:
            self._connection.commit()
        else:
            self._connection.rollback()
        return False

    def close(self):
        if self._connection is not None:
            self._connection.close()


def _median(taken):
    return sorted(taken)[len(taken) // 2] * 1000


def test_live_the_time_of_a_loose_tracks_decisions_on_a_kept_connection_is_printed(watcher_repair_inventory, capsys):
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

    tracks = _seed(watcher_repair_inventory, *["review"] * (COUNT + 1))
    kept = _Kept()
    try:
        edits = LooseTrackEdits(watcher_repair_inventory.config, connect=kept)
        taken = []
        for track in tracks:
            started = time.perf_counter()
            assert edits.decide(decision="approved", from_states=("pending",), picked=[_picked(track)],
                                actor_account_id=None, now=NOW) == 1
            taken.append(time.perf_counter() - started)
        undone = []
        for track in tracks:
            started = time.perf_counter()
            assert edits.decide(decision="undone", from_states=("approved",), picked=[_picked(track)],
                                actor_account_id=None, now=NOW) == 1
            undone.append(time.perf_counter() - started)
    finally:
        kept.close()
    with capsys.disabled():
        print(f"\n[loose-undo-warm] median {_median(undone[1:]):.3f} ms", flush=True)
        print(f"\n[loose-decision-warm] median {_median(taken[1:]):.3f} ms, the first {taken[0] * 1000:.2f} ms,"
              f" {COUNT} decisions", flush=True)


def test_live_the_time_of_a_loose_tracks_stored_match_on_a_kept_connection_is_printed(watcher_repair_inventory, capsys):
    from music_app.services.musicbrainz_loose_tracks_postgres import LooseTrackJobs

    tracks = _seeded(watcher_repair_inventory, *["review"] * (COUNT + 1))
    (library,) = _run(watcher_repair_inventory, "select library_id from library.local_tracks where id = %s", (tracks[0],))
    kept = _Kept()
    rounds = []
    try:
        jobs = LooseTrackJobs(watcher_repair_inventory.config, connect=kept)
        for _round in range(2):
            taken = []
            for track in tracks:
                change = dict(zip(("field", "current_value", "proposed_value", "state"),
                                  _title(track, f"Harbour Glass {track}!")))
                started = time.perf_counter()
                jobs.store({"library_id": library["library_id"], "track_id": track, "title": f"Harbuor Glass {track}",
                            "artist": "Copper Tide", "album": "", "year": "", "duration_seconds": 200},
                           {"state": "certain"}, [change], reason="matched", observed_at=DUE)
                taken.append(time.perf_counter() - started)
            rounds.append(taken)
    finally:
        kept.close()
    with capsys.disabled():
        print(f"\n[loose-save-warm] a changed match: median {_median(rounds[0][1:]):.3f} ms, the first"
              f" {rounds[0][0] * 1000:.2f} ms; the same match again: median {_median(rounds[1]):.3f} ms,"
              f" {COUNT} saves each", flush=True)
    assert all(_kept(watcher_repair_inventory, track)["title"][0] == f"Harbour Glass {track}!" for track in tracks)


def test_live_the_time_of_many_loose_decisions_in_one_statement_is_printed(watcher_repair_inventory, capsys):
    """About a thousand changes approved by one statement, as Approve all decides a large rest of the loose tracks."""
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

    changes = "library.local_track_musicbrainz_corrections"
    tracks = _seed(watcher_repair_inventory, *["review"] * 335)
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        connection.execute(
            f"insert into {changes} (library_id, track_id, field, state, current_value, proposed_value, sort_title)"
            f" select library_id, track_id, added.field, 'review', 'old ' || added.field, 'new ' || added.field,"
            f" sort_title from {changes} titles cross join unnest(array['artist', 'year']) as added(field)"
            " where titles.field = 'title' and titles.track_id <> %s", (tracks[0],))
        picked = [dict(row) for row in connection.execute(
            f"select track_id, field, current_value, proposed_value from {changes} where track_id <> %s",
            (tracks[0],)).fetchall()]
        connection.commit()
    kept = _Kept()
    try:
        edits = LooseTrackEdits(watcher_repair_inventory.config, connect=kept)
        decide = dict(decision="approved", from_states=("pending",), actor_account_id=None, now=NOW)
        assert edits.decide(picked=[_picked(tracks[0])], **decide) == 1  # The connection's first use is not timed.
        started = time.perf_counter()
        decided = edits.decide(picked=picked, **decide)
        taken = time.perf_counter() - started
    finally:
        kept.close()
    assert decided == len(picked) == 1002
    with capsys.disabled():
        print(f"\n[loose-approve-many] {decided} changes in one statement: {taken * 1000:.2f} ms", flush=True)
