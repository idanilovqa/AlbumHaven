"""Asking again about loose tracks on real isolated PostgreSQL (0939): the ones asked longest ago are queued, once, and
the same change found again keeps its decision and its time in the Edits Queue. Names invented."""
from __future__ import annotations

from datetime import timedelta

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _edits, _picked, _seed

DUE = NOW + timedelta(days=31)


def _jobs(fixture):
    from music_app.services.musicbrainz_loose_tracks_postgres import LooseTrackJobs

    return LooseTrackJobs(fixture.config, connect=isolatedPostgres._connect)


def _run(fixture, sql, params=()):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        cursor = connection.execute(sql, params)
        rows = cursor.fetchall() if cursor.description else []
        connection.commit()
    return rows


def _queued(fixture):
    return [int(row["track_id"]) for row in _run(
        fixture, "select files.track_id from ops.metadata_enrichment_jobs jobs"
                 " join library.local_track_files files on files.id = jobs.local_track_file_id"
                 " where jobs.job_kind = 'musicbrainz_loose_track' and jobs.state = 'queued' order by 1")]


def _seeded(fixture, *states):
    tracks = _seed(fixture, *states)
    _run(fixture, "delete from ops.metadata_enrichment_jobs where job_kind = 'musicbrainz_loose_track'")
    return tracks


def _found_again(fixture, track, title, *, observed_at=DUE):
    (library,) = _run(fixture, "select library_id from library.local_tracks where id = %s", (track,))
    _jobs(fixture).store(
        {"library_id": library["library_id"], "track_id": track, "title": f"Harbuor Glass {track}",
         "artist": "Copper Tide", "album": "", "duration_seconds": 200},
        {"state": "certain", "title": title, "album": None}, reason="matched", observed_at=observed_at)


def test_live_a_match_is_asked_again_after_its_days_once_and_a_settled_one_never(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    waiting, undone, written = _seeded(fixture, "review", "certain", "certain")
    _run(fixture, "update library.local_track_musicbrainz_matches set decision = 'undone' where track_id = %s", (undone,))
    _run(fixture, "update library.local_track_musicbrainz_matches set written_at = %s where track_id = %s", (NOW, written))
    jobs = _jobs(fixture)

    assert jobs.queue_due(observed_at=NOW + timedelta(days=29)) == 0
    assert jobs.queue_due(observed_at=DUE) == 1 and _queued(fixture) == [waiting]
    assert jobs.queue_due(observed_at=DUE) == 0, "its job already waits"

    _run(fixture, "delete from ops.metadata_enrichment_jobs where job_kind = 'musicbrainz_loose_track'")
    (stored,) = _run(fixture, "select library_id, track_id from library.local_track_musicbrainz_matches"
                              " where track_id = %s", (waiting,))
    jobs.asked(stored, observed_at=DUE)
    assert jobs.queue_due(observed_at=DUE) == 0


def test_live_a_track_whose_artist_had_no_match_is_asked_again_after_a_week(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    unmatched, _other = _seeded(fixture, "review", "review")
    _run(fixture, "update library.local_track_musicbrainz_matches set state = 'none', reason = 'artist_not_matched',"
                  " proposed_title = null where track_id = %s", (unmatched,))
    assert _jobs(fixture).queue_due(observed_at=NOW + timedelta(days=8)) == 1 and _queued(fixture) == [unmatched]


def test_live_a_track_with_no_live_file_is_not_queued_and_leaves_the_front(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    (gone,) = _seeded(fixture, "review")
    _run(fixture, "update library.local_track_files set scan_cache_stale = true where track_id = %s", (gone,))
    assert _jobs(fixture).queue_due(observed_at=DUE) == 0
    (stored,) = _run(fixture, "select observed_at from library.local_track_musicbrainz_matches where track_id = %s", (gone,))
    assert stored["observed_at"] == DUE


def test_live_the_same_change_found_again_stays_cleared_or_approved_and_another_is_listed(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    cleared, approved = _seeded(fixture, "certain", "certain")
    edits = _edits(fixture)
    edits.clear_applied(now=NOW)
    _run(fixture, "update library.local_track_musicbrainz_matches set decision = 'approved' where track_id = %s", (approved,))

    for track in (cleared, approved):
        _found_again(fixture, track, _picked(track)["proposed_value"])
    assert edits.counts(now=DUE)[0] == {}, "what was cleared does not come back"
    (kept,) = _run(fixture, "select decision from library.local_track_musicbrainz_matches where track_id = %s", (approved,))
    assert kept["decision"] == "approved"

    _found_again(fixture, cleared, "Harbour Glass, Part One")
    assert [row["track_id"] for row in edits.page(section="applied", after=None, limit=5, now=DUE)[0]] == [cleared]
