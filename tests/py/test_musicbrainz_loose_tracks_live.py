"""Asking again about loose tracks on real isolated PostgreSQL (0939): the ones asked longest ago are queued, once, and
the same change found again keeps its decision and its time in the Edits Queue. Names invented."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from music_app.services import musicbrainz_named_songs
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


def _found_again(fixture, track, *changes, observed_at=DUE, title=None):
    (library,) = _run(fixture, "select library_id from library.local_tracks where id = %s", (track,))
    _jobs(fixture).store(
        {"library_id": library["library_id"], "track_id": track, "title": title or f"Harbuor Glass {track}",
         "artist": "Copper Tide", "album": "", "year": "", "duration_seconds": 200},
        {"state": "certain"},
        [dict(zip(("field", "current_value", "proposed_value", "state"), change)) for change in changes],
        reason="matched", observed_at=observed_at)


def _title(track, proposed=None):
    return "title", f"Harbuor Glass {track}", proposed or f"Harbour Glass {track}", "certain"


def _kept(fixture, track):
    return {row["field"]: (row["proposed_value"], row["decision"]) for row in _run(
        fixture, "select field, proposed_value, decision from library.local_track_musicbrainz_corrections"
                 " where track_id = %s", (track,))}


def test_live_a_match_is_asked_again_after_its_days_once(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    (waiting,) = _seeded(fixture, "review")
    jobs = _jobs(fixture)

    assert jobs.queue_due(observed_at=NOW + timedelta(days=29)) == 0
    assert jobs.queue_due(observed_at=DUE) == 1 and _queued(fixture) == [waiting]
    assert jobs.queue_due(observed_at=DUE) == 0, "its job already waits"

    _run(fixture, "delete from ops.metadata_enrichment_jobs where job_kind = 'musicbrainz_loose_track'")
    (stored,) = _run(fixture, "select library_id, track_id from library.local_track_musicbrainz_matches"
                              " where track_id = %s", (waiting,))
    jobs.asked(stored, observed_at=DUE)
    assert jobs.queue_due(observed_at=DUE) == 0


def test_live_a_track_whose_artist_had_no_match_is_asked_once_the_artist_is_matched(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    unmatched, _other = _seeded(fixture, "review", "review")
    (track,) = _run(fixture, "select library_id, artist_id from library.local_tracks where id = %s", (unmatched,))
    _run(fixture, "update library.local_track_musicbrainz_matches set state = 'none', reason = 'artist_not_matched'"
                  " where track_id = %s", (unmatched,))
    assert _jobs(fixture).queue_artist(track["artist_id"], observed_at=NOW) == 0, "still not matched"
    mbid = "11111111-1111-4111-8111-111111111111"
    _run(fixture, "insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at) values (%s, 'Owner', now())"
                  " on conflict do nothing", (mbid,))
    _run(fixture, "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state, artist_mbid,"
                  " decision_source, evidence_summary) values (%s, %s, 'matched', %s, 'automatic', 'x') on conflict (library_id, local_artist_id) do update"
                  " set state = 'matched', artist_mbid = excluded.artist_mbid",
         (track["library_id"], track["artist_id"], mbid))
    assert _jobs(fixture).queue_artist(track["artist_id"], observed_at=NOW) == 1 and _queued(fixture) == [unmatched]


def test_live_a_track_with_no_live_file_is_not_queued_and_leaves_the_front(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    (gone,) = _seeded(fixture, "review")
    _run(fixture, "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true')"
                  " where track_id = %s", (gone,))
    assert _jobs(fixture).queue_due(observed_at=DUE) == 0
    (stored,) = _run(fixture, "select observed_at from library.local_track_musicbrainz_matches where track_id = %s", (gone,))
    assert stored["observed_at"] == DUE


def test_live_a_claimed_track_is_loaded_with_its_tags_and_once_stored_is_not_asked_again(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Copper Tide/Strays/Harbour Glass.flac", album=""))
    jobs = _jobs(fixture)

    def claimed(worker):
        _run(fixture, "insert into ops.metadata_enrichment_jobs (library_id, local_track_file_id, target_kind, job_kind,"
                      " reason, state, priority, next_attempt_at, created_at, updated_at)"
                      " select tracks.library_id, files.id, 'track_file', 'musicbrainz_loose_track', 'test', 'queued', 0,"
                      " %s, now(), now() from library.local_track_files files"
                      " join library.local_tracks tracks on tracks.id = files.track_id"
                      " on conflict (library_id, local_track_file_id, job_kind)"
                      " where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null"
                      " do update set next_attempt_at = excluded.next_attempt_at", (NOW,))
        job = jobs.claim_due_job(worker_id=worker, now=NOW, lease_duration=timedelta(minutes=5))
        return job["id"], jobs.load(job_id=job["id"], worker_id=worker)

    job_id, track = claimed("one")
    shown = ("title", "artist", "album", "year", "duration_seconds", "loose", "known_copy", "set_apart", "compared")
    assert {name: track[name] for name in shown} == {
        "title": "Harbour Glass", "artist": "Owner", "album": "", "year": "2026", "duration_seconds": 60, "loose": True,
        "known_copy": False, "set_apart": False, "compared": False}
    assert musicbrainz_named_songs._folder(track) == "Copper Tide/Strays", "its folder's names are read with its own"
    assert jobs.load(job_id=job_id, worker_id="another") is None, "only the worker that holds the job reads it"

    jobs.store(track, {"state": "none"}, [], reason="no_recording", observed_at=datetime.now(timezone.utc))
    assert jobs.finish(job_id=job_id, worker_id="one", state="succeeded", classification="no_recording",
                       observed_at=NOW)
    assert claimed("two")[1]["compared"], "the same tags, asked a moment ago"


def test_live_the_same_change_found_again_stays_cleared_or_approved_and_another_is_listed(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    cleared, approved = _seeded(fixture, "certain", "certain")
    edits = _edits(fixture)
    edits.clear_applied(now=NOW)
    _run(fixture, "update library.local_track_musicbrainz_corrections set decision = 'approved' where track_id = %s",
         (approved,))

    for track in (cleared, approved):
        _found_again(fixture, track, _title(track))
    assert edits.counts(now=DUE)[0] == {}, "what was cleared does not come back"
    assert _kept(fixture, approved) == {"title": (f"Harbour Glass {approved}", "approved")}

    _found_again(fixture, cleared, _title(cleared, "Harbour Glass, Part One"))
    assert [row["track_id"] for row in edits.page(section="applied", after=None, limit=5, now=DUE)[0]] == [cleared]


def test_live_after_an_undo_another_value_waits_for_approval_and_so_does_every_later_one(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    undone, untouched = _seeded(fixture, "certain", "certain")
    _run(fixture, "update library.local_track_musicbrainz_corrections set decision = 'undone' where track_id = %s",
         (undone,))
    edits = _edits(fixture)

    def listed(section):
        return [row["track_id"] for row in edits.page(section=section, after=None, limit=5, now=DUE)[0]]

    for found in ("Harbour Glass, Part One", "Harbour Glass, Part Two", "Harbour Glass, Part Two"):
        for track in (undone, untouched):
            _found_again(fixture, track, _title(track, found))
        assert (listed("review"), listed("applied")) == ([undone], [untouched]), found

    # The user's tag is another now: the Undo spoke for the old one.
    _found_again(fixture, undone, ("title", "Harbour Gloss", "Harbour Glass", "certain"), title="Harbour Gloss")
    assert (listed("review"), listed("applied")) == ([], [undone, untouched])


def test_live_a_change_no_longer_found_goes_but_a_written_or_undone_one_stays(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    gone, undone, written = _seeded(fixture, "review", "certain", "certain")
    _run(fixture, "update library.local_track_musicbrainz_corrections set decision = 'undone' where track_id = %s",
         (undone,))
    _run(fixture, "update library.local_track_musicbrainz_corrections set written_at = %s where track_id = %s",
         (NOW, written))

    _found_again(fixture, gone, ("year", "", "1998", "certain"))
    _found_again(fixture, undone, _title(undone))
    _found_again(fixture, written, title=f"Harbour Glass {written}")

    assert _kept(fixture, gone) == {"year": ("1998", None)}
    assert _kept(fixture, undone) == {"title": (f"Harbour Glass {undone}", "undone")}
    assert _kept(fixture, written) == {"title": (f"Harbour Glass {written}", None)}


def test_live_an_approval_stands_while_the_tag_is_the_one_it_was_given_for(watcher_repair_inventory):
    """A later look-up may be surer of the same change, find none or find another value: none of them takes the user's approval back. Once the
    tag itself is another, the change is done or void."""
    fixture = watcher_repair_inventory
    surer, unfound, retagged, other = _seeded(fixture, "review", "review", "review", "review")
    _run(fixture, "update library.local_track_musicbrainz_corrections set decision = 'approved'")

    _found_again(fixture, surer, _title(surer))
    _found_again(fixture, unfound, ("year", "", "1998", "certain"))
    _found_again(fixture, retagged, title=f"Harbour Glass {retagged}")
    _found_again(fixture, other, _title(other, "Harbour Glass, Part Two"))

    assert _kept(fixture, surer) == {"title": (f"Harbour Glass {surer}", "approved")}
    assert _kept(fixture, unfound) == {"title": (f"Harbour Glass {unfound}", "approved"), "year": ("1998", None)}
    assert _kept(fixture, retagged) == {}
    assert _kept(fixture, other) == {"title": (f"Harbour Glass {other}", "approved")}
    owed = {row["track_id"]: [change["field"] for change in row["changes"]]
            for row in _edits(fixture).due(limit=5) if row["changes"][0]["field"] == "title"}
    assert set(owed) >= {surer, unfound, other}, "all three are still written"


def test_live_a_track_without_an_album_is_edited_unless_it_lies_beside_an_album_with_ordered_covers(
        watcher_repair_inventory):
    fixture = watcher_repair_inventory
    stray = fixture.entry("Copper Tide/Strays/Harbour Glass.flac", album="")
    beside = fixture.entry("Copper Tide/Paper Lanterns/09 Low Water.flac", album="")
    held = [fixture.entry(f"Copper Tide/Paper Lanterns/CD1/0{number} Lantern.flac", album="Paper Lanterns")
            for number in (1, 2)]
    fixture.seed(stray, beside, *held)
    _run(fixture, "update library.local_albums set metadata = metadata"
                  " || jsonb_build_object('selected_covers', '[]'::jsonb, 'selected_covers_revision', 1)"
                  " where title = 'Paper Lanterns'")

    def edited(track):
        entry = fixture.adapter.load_file_entries({track["path"]})[track["path"]]
        fixture.adapter.validate_structural_tag_edit(
            changed_paths={track["path"]}, previous_file_entries={track["path"]: entry},
            updated_file_entries={track["path"]: {**entry, "artist": "Copper Tides"}}, changed_field_names={"artist"},
            allow_targeted_identity=False)

    edited(stray)
    with pytest.raises(OrderedCoverSelectionConflict):
        edited(beside)


def test_live_a_track_keeps_its_place_as_a_loose_track_once_its_album_is_written(watcher_repair_inventory):
    """Saved, scanned in full, then read again by the watcher from the file alone: the file has its album tag and is
    on no album; a changed tag ends it."""
    fixture = watcher_repair_inventory
    loose = fixture.entry("Copper Tide/Strays/Harbour Glass.flac", album="")
    fixture.seed(loose)
    (file,) = _run(fixture, "select files.id, files.track_id, tracks.library_id from library.local_track_files files"
                             " join library.local_tracks tracks on tracks.id = files.track_id"
                             " where files.private_path = %s", (loose["path"],))
    _edits(fixture).keep_loose({"file_id": file["id"], "track_id": file["track_id"], "library_id": file["library_id"], "changes": [
        {"field": "album", "current_value": "", "proposed_value": "Salt Roads", "put_back": False}]})

    def placed():
        (row,) = _run(fixture, "select tracks.album_id, files.metadata #>> '{scan_cache,file_entry,album}' as album"
                               " from library.local_track_files files join library.local_tracks tracks"
                               " on tracks.id = files.track_id where files.id = %s", (file["id"],))
        return row["album"], row["album_id"] is None

    def saved(before, after):
        entry = fixture.adapter.load_file_entries({loose["path"]})[loose["path"]]
        fixture.adapter.persist_structural_tag_edit(
            changed_paths={loose["path"]}, previous_file_entries={loose["path"]: {**entry, "album": before}},
            updated_file_entries={loose["path"]: {**entry, "album": after}}, changed_field_names={"album"})
        return placed()

    def scanned(album):
        stored = fixture.adapter.load_file_entries({loose["path"]})[loose["path"]]
        fixture.adapter.save_snapshot({loose["path"]: {**stored, "album": album}}, "watcher-repair", 3.0,
                                      observed_library_root_ids={root["id"] for root in fixture.roots})
        return placed()

    def watched(album):
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries={loose["path"]: {**loose, "album": album}})
        return placed()

    assert saved("", "Salt Roads") == ("Salt Roads", True), "the save that writes the album"
    assert _run(fixture, "select count(*) as n from library.local_albums")[0]["n"] == 0
    assert scanned("Salt Roads") == ("Salt Roads", True)
    assert scanned("Salt Roads") == ("Salt Roads", True), "every later scan"
    assert watched("Salt Roads") == ("Salt Roads", True), "no tag of the file says it is loose"
    assert watched("My Harbour Songs") == ("My Harbour Songs", False)


def test_live_the_time_of_a_loose_tracks_stored_match_is_printed(watcher_repair_inventory, capsys):
    """What storing a track's match takes, with a change that moves to another state and with nothing new, for a
    comparison between commits; it asserts their effect only."""
    import time

    tracks = _seeded(watcher_repair_inventory, *["review"] * 40)
    (library,) = _run(watcher_repair_inventory, "select library_id from library.local_tracks where id = %s", (tracks[0],))
    jobs = _jobs(watcher_repair_inventory)
    rounds = []
    for _round in range(2):
        taken = []
        for track in tracks:
            change = dict(zip(("field", "current_value", "proposed_value", "state"), _title(track, f"Harbour Glass {track}!")))
            started = time.perf_counter()
            jobs.store({"library_id": library["library_id"], "track_id": track, "title": f"Harbuor Glass {track}",
                        "artist": "Copper Tide", "album": "", "year": "", "duration_seconds": 200},
                       {"state": "certain"}, [change], reason="matched", observed_at=DUE)
            taken.append(time.perf_counter() - started)
        rounds.append(sorted(taken))
    with capsys.disabled():
        print("\n[loose-save] " + "; ".join(
            f"{name}: median {taken[len(taken) // 2] * 1000:.2f} ms, slowest {taken[-1] * 1000:.2f} ms"
            for name, taken in zip(("a changed match", "the same match again"), rounds)) + f", {len(tracks)} saves each",
            flush=True)
    assert all(_kept(watcher_repair_inventory, track)["title"][0] == f"Harbour Glass {track}!" for track in tracks)
