"""Evidence only, never merged: a batch of Approve all of loose tracks by its size: its time, the planning of its
statement, and how long a save of one of its tracks waits. The paired comparison copies this file into the commit it
compares with."""

from __future__ import annotations

import os
import statistics
import threading
import time

import psycopg
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_loose_times_warm_live import _artist, _Kept, _with_artists
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _picked, _seed
from tests.py.test_musicbrainz_loose_tracks_live import _run

SIZES = [int(size) for size in os.environ.get("LOOSE_SIZES", "125").split()]
# As many batches are timed of every size, so that all are as often planned, on a table of one size.
TIMED, WAITED = 6, 2
TRACKS = 250 * (TIMED + WAITED)


class _Heard(psycopg.Cursor):
    """Keeps the batch's own statement."""

    batch = None

    def execute(self, query, params=None, **options):
        if "changes.track_id > %(after)s" in str(query):
            _Heard.batch = query, dict(params)
        return super().execute(query, params, **options)


@pytest.mark.parametrize("size", SIZES)
def test_live_a_loose_batch_by_its_size(watcher_repair_inventory, monkeypatch, capsys, size):
    from music_app.services import musicbrainz_correction_decision_runs as decision_runs
    from music_app.services.musicbrainz_loose_tracks_postgres import LooseTrackJobs

    fixture = watcher_repair_inventory
    monkeypatch.setattr(decision_runs, "RUN_LOOSE_TRACKS", size)
    tracks = _seed(fixture, *["review"] * TRACKS)
    _with_artists(fixture)
    _run(fixture, "analyze library.local_track_musicbrainz_corrections")
    (owner,) = _run(fixture, "select library_id from library.local_tracks where id = %s", (tracks[0],))
    kept, saves = _Kept(), _Kept()
    try:
        with kept(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
            connection.cursor_factory = _Heard
        runs = decision_runs.MusicBrainzCorrectionDecisionRuns(fixture.config, connect=kept)
        assert runs.start(action="approve", sections=["review"], actor_account_id=None, observed_at=NOW) is not None
        assert runs.decide_next(observed_at=NOW) == (True, 0, None)  # The albums first: there are none.
        batches = []
        for _batch in range(TIMED):
            started = time.perf_counter()
            decided = runs.decide_next(observed_at=NOW)
            batches.append(time.perf_counter() - started)
            assert decided == (True, 2 * size, None)

        jobs = LooseTrackJobs(fixture.config, connect=saves)

        def save(track):
            """The track's same match found again."""
            changes = [{**{name: change[name] for name in ("field", "current_value", "proposed_value")}, "state": "review"}
                       for change in (_picked(track), _artist(track))]
            started = time.perf_counter()
            jobs.store({"library_id": owner["library_id"], "track_id": track, "title": f"Harbuor Glass {track}",
                        "artist": "Copper Tide", "album": "", "year": "", "duration_seconds": 200},
                       {"state": "review"}, changes, reason="matched", observed_at=NOW)
            return time.perf_counter() - started

        alone = statistics.median(save(tracks[-1]) for _time in range(20))
        waits = []
        for number in range(TIMED, TIMED + WAITED):
            # The batch's first track is locked first, and so waits the longest.
            first, done, taken, failed = tracks[number * size], threading.Event(), [], []

            def keep_saving():
                try:
                    while not done.is_set():
                        taken.append(save(first))
                except Exception as error:  # noqa: BLE001 - told by the test below
                    failed.append(error)

            saver = threading.Thread(target=keep_saving)
            saver.start()
            while len(taken) < 3 and not failed:
                time.sleep(0.001)
            more, decided, _account = runs.decide_next(observed_at=NOW)
            done.set()
            saver.join(30)
            assert not failed and not saver.is_alive() and decided, (failed, more, decided)
            waits.append(max(taken) - alone)

        statement, params = _Heard.batch
        planned = []
        with kept("") as connection:
            for _time in range(20):
                (answer,) = connection.execute("explain (summary, format json) " + statement, params).fetchone().values()
                planned.append(answer[0]["Planning Time"])
    finally:
        kept.close()
        saves.close()
    batch = statistics.median(batches) * 1000
    with capsys.disabled():
        print(f"\n[size] {size} batch {batch:.3f} per-1000 {batch * 1000 / size:.3f} planning"
              f" {statistics.median(planned):.3f} wait {max(waits) * 1000:.3f}", flush=True)
