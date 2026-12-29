"""Evidence only, never merged: a loose track's decision and save on one kept connection, as the app's pool gives
them, after a first one that is not timed. The paired comparison copies this file into the commit it compares with."""

from __future__ import annotations

import time

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _picked, _seed
from tests.py.test_musicbrainz_loose_tracks_live import DUE, _kept, _run, _seeded, _title

COUNT = 40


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
    finally:
        kept.close()
    with capsys.disabled():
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
