"""Every album's Discogs edition and every artist's relationships (0530, 0531) on real isolated PostgreSQL."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from music_app.services.discogs_album_editions import DiscogsAlbumEditionsProcessor
from music_app.services.discogs_album_editions_postgres import (
    _ALBUMS,
    JOB_KIND,
    DiscogsAlbumEditionsPostgresRepository,
)
from music_app.services.discogs_artist_relationships import load_discogs_artist_relationships, read_artist_panel
from music_app.services.library_browse_postgres import _album_release_pages
from music_app.services.musicbrainz_album_info_postgres import MusicBrainzAlbumInfoPostgresRepository
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_discogs_album_editions import Discogs, MusicBrainz, edition
from tests.py.test_discogs_artist_identity_postgres import _identity, _run
from tests.py.test_discogs_edition_scoring import SONGS
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_album_discogs_lookup_postgres import (  # noqa: F401
    GROUP,
    NOW,
    RELEASE,
    seeded as asked_albums,
)
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")

SONG = [("Opening", 200)]


@pytest.fixture
def seeded(asked_albums):  # noqa: F811
    """The seeded library with every album evaluated for copies, as the app's own pass leaves it."""
    told_apart(asked_albums[0])
    return asked_albums


def told_apart(url):
    from music_app.services.problematic_index import DUPLICATE_RESULTS_VERSION

    rows(url, "delete from library.problematic_index_dirty_albums")
    rows(url, "insert into library.album_duplicate_results_state (library_id, version, status)"
              " select id, %s, 'ready' from library.libraries"
              " on conflict (library_id) do update set version = excluded.version, status = 'ready'",
         (DUPLICATE_RESULTS_VERSION,))


def rows(url, sql, params=()):
    with isolatedPostgres._connect(url) as connection:
        found = connection.execute(sql, params)
        answer = [dict(row) for row in found.fetchall()] if found.description else []
        connection.commit()
    return answer


def repository(url):
    return DiscogsAlbumEditionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": url}, connect=lambda _url: isolatedPostgres._connect(url))


def compare(url, artist_id, discogs, now=NOW):
    """Queue the artist and run its jobs; how many were queued at first."""
    told_apart(url)
    store = repository(url)
    queued = store.enqueue(local_artist_id=artist_id, reason="test", observed_at=now)
    # An answer marked outdated marks its album for the index, whose pass the job waits for.
    told_apart(url)
    processor = DiscogsAlbumEditionsProcessor(repository=store, discogs=discogs, musicbrainz=MusicBrainz(),
                                              now=lambda: now)
    while processor.process_next(worker_id="w").get("processed"):
        pass
    return queued


def unknown_album(release_id=600, **extra):
    """The one album of the artist MusicBrainz lacks, on Discogs."""
    release = {**edition(release_id, SONG, master=None, artists=[{"id": 52, "name": "Vela unknown"}],
                         labels=[{"id": 31, "name": "Quiet Label", "catno": "QL-001"}], country="UK",
                         extraartists=[{"id": 5, "name": "Ada North", "role": "Written-By"}], **extra),
               "title": "Album unknown"}
    return Discogs({release_id: release}, found=[{"id": release_id, "title": "Vela unknown - Album unknown"}])


def test_an_album_musicbrainz_lacks_gets_its_edition_once_and_again_when_its_tags_change(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    discogs = unknown_album()
    assert compare(url, artists["unknown"], discogs) == 1
    [stored] = rows(url, "select state, discogs_release_id, fit, score, reasons from"
                         " library.local_album_discogs_editions")
    assert (stored["state"], stored["discogs_release_id"], stored["fit"]) == ("matched", 600, "exact")
    assert {reason["key"] for reason in stored["reasons"]} >= {"tracks", "lengths"}
    asked = len(discogs.calls)
    assert compare(url, artists["unknown"], discogs) == 0 and len(discogs.calls) == asked, "answered is answered"
    assert rows(url, EDITION_JOBS) == []
    rows(url, "update library.local_tracks set title = 'Another Song' where album_id = %s", (albums["unknown"],))
    assert compare(url, artists["unknown"], discogs) == 1
    assert compare(url, artists["unknown"], discogs, NOW + timedelta(days=200)) == 1, "an old answer is made again"


def test_an_album_held_twice_is_compared_by_the_tracks_of_one_copy(watcher_repair_inventory, monkeypatch):  # noqa: F811
    """Two folders of one album, FLAC with disc numbers and MP3 without: eight files, an album of four tracks. The
    scan stores them and the app's own evaluation finds the copies."""
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setenv("ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED", "1")
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    fixture, url, entries = watcher_repair_inventory, watcher_repair_inventory.runtime_url, []
    for folder, suffix, disc in (("Tidewater (FLAC)", "flac", 1), ("Tidewater (MP3)", "mp3", None)):
        for number, (title, seconds) in enumerate(SONGS, start=1):
            entry = fixture.entry(f"Vela Coast/{folder}/{number:02d}.{suffix}", artist="Vela Coast", album="Tidewater")
            entries.append({**entry, "album_artist": "Vela Coast", "title": title, "track_number": number,
                            "disc_number": disc, "duration_seconds": seconds, "year": 1998})
    fixture.seed(*entries)
    problematic_index.prepare_for_serving(PostgresLibraryBrowseRepository(fixture.config))
    [local] = rows(url, "select albums.artist_id, count(*) as tracks,"
                        " (select (result ->> 'has_duplicate_files')::boolean"
                        "  from library.album_duplicate_results where album_id = albums.id) as copies"
                        " from library.local_albums albums"
                        " join library.local_tracks tracks on tracks.album_id = albums.id group by albums.id")
    assert (local["tracks"], local["copies"]) == (8, True)
    release = edition(600, labels=[{"id": 31, "name": "Quiet Label", "catno": "QL-001"}])
    compare(url, local["artist_id"], Discogs({600: release}, found=[{"id": 600, "title": "Vela Coast - Tidewater"}]))
    [stored] = rows(url, "select state, discogs_release_id, fit, reasons from library.local_album_discogs_editions")
    assert (stored["state"], stored["discogs_release_id"], stored["fit"]) == ("matched", 600, "exact")
    assert "All 4 tracks agree" in [reason["text"] for reason in stored["reasons"]]


def test_an_edited_album_no_longer_counts_as_missing_until_it_is_asked_again(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    answer = ("select state, searched, search_left, discogs_lacks, search_outdated"
              " from library.local_album_discogs_editions")
    compare(url, artists["unknown"], Discogs())
    [stored] = rows(url, answer)
    assert (stored["state"], stored["discogs_lacks"], stored["search_outdated"]) == ("not_found", "album", False)
    assert stored["searched"]["asked"] and stored["searched"]["seen"] == []
    store = repository(url)
    store.enqueue(local_artist_id=artists["unknown"], reason="test", observed_at=NOW + timedelta(days=200))
    assert not rows(url, answer)[0]["search_outdated"], "an old answer that is asked again still stands"
    # A newer scorer asks again as well, and takes nothing back until the album is compared.
    rows(url, "update library.local_album_discogs_editions set scorer_version = scorer_version - 1")
    store.enqueue(local_artist_id=artists["unknown"], reason="test", observed_at=NOW)
    assert not rows(url, answer)[0]["search_outdated"], "an older scorer's answer stands until it is replaced"
    rows(url, "update library.local_tracks set title = 'Another Song' where album_id = %s", (albums["unknown"],))
    told_apart(url)
    store.enqueue(local_artist_id=artists["unknown"], reason="test", observed_at=NOW)
    assert rows(url, answer)[0]["search_outdated"], "even with a job queued already"
    # That job is due from the day it was asked for.
    later = NOW + timedelta(days=200)
    compare(url, artists["unknown"], Discogs(), now=later)
    assert not rows(url, answer)[0]["search_outdated"]
    rows(url, "update library.local_tracks set title = 'Opening' where album_id = %s", (albums["unknown"],))
    compare(url, artists["unknown"], unknown_album(), now=later)
    [stored] = rows(url, answer)
    assert (stored["state"], stored["searched"], stored["discogs_lacks"]) == ("matched", None, None)


def correct(url, album_key, *changes, proven=True):
    """Store the album's corrections as the Edits Queue holds them, waiting for approval, and show those that show
    before it: on an album without a certain match the ones the comparison marked ``proven``."""
    with isolatedPostgres._connect(url) as connection:
        connection.execute(
            "delete from library.local_album_musicbrainz_correction_rows where album_key = %s", (album_key,))
        for field, track, current, proposed in changes:
            connection.execute(
                "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field,"
                " disc_number, track_number, current_value, proposed_value, kind, mode, pair_proven)"
                " select library_id, album_key, %s, %s, %s, %s, %s, 'small_edit', 'review', %s from library.local_albums"
                " where album_key = %s", (field, 1 if track else 0, track, current, proposed, proven, album_key))
        changed = MusicBrainzCorrectionsPostgresRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": url})._store_derived(connection, [album_key])
        connection.commit()
    return changed


def decide(url, album_key, signals):
    rows(url, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
              " release_mbid, signals, decision_source, matcher_version, observed_at)"
              " select library_id, album_key, 'release', %s, %s, %s, 'automatic', 5, %s from library.local_albums"
              " where album_key = %s"
              " on conflict (library_id, album_key) do update set state = excluded.state, signals = excluded.signals,"
              " release_group_mbid = excluded.release_group_mbid, release_mbid = excluded.release_mbid,"
              " diagnostic = null",
         (GROUP, RELEASE, signals, NOW, album_key))


EDITION_JOBS = ("select local_artist_id, local_album_id, state, reason from ops.metadata_enrichment_jobs"
                f" where job_kind = '{JOB_KIND}' and state in ('queued', 'leased')")


def run_jobs(url, discogs):
    """Run the jobs waiting, also one a correction queued by the database's own clock."""
    told_apart(url)
    processor = DiscogsAlbumEditionsProcessor(repository=repository(url), discogs=discogs, musicbrainz=MusicBrainz(),
                                              now=lambda: datetime.now(timezone.utc) + timedelta(days=1))
    while processor.process_next(worker_id="w").get("processed"):
        pass


def test_a_waiting_correction_that_shows_is_compared_at_once_and_its_undo_brings_the_files_values_back(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    answer = ("select state, discogs_release_id, discogs_lacks, search_outdated"
              " from library.local_album_discogs_editions")
    rows(url, "update library.local_tracks set title = 'Track 1' where album_id = %s", (albums["unknown"],))
    rows(url, "update library.local_albums set title = 'Untitled 3' where id = %s", (albums["unknown"],))
    compare(url, artists["unknown"], unknown_album())
    assert rows(url, answer)[0]["discogs_lacks"] == "album"

    changes = ("album", 0, "Untitled 3", "Album unknown"), ("title", 1, "Track 1", "Opening")
    assert correct(url, "dl-unknown", *changes, proven=False) == () and rows(url, EDITION_JOBS) == [], \
        "one that does not show before its approval changes nothing"
    assert correct(url, "dl-unknown", *changes) == ("dl-unknown",)
    [job] = rows(url, EDITION_JOBS)
    assert (job["local_artist_id"], job["reason"]) == (artists["unknown"], "album_corrected")
    assert correct(url, "dl-unknown", *changes) == () and len(rows(url, EDITION_JOBS)) == 1
    run_jobs(url, unknown_album())
    [stored] = rows(url, answer)
    assert (stored["state"], stored["discogs_release_id"], stored["discogs_lacks"]) == ("matched", 600, None)

    assert correct(url, "dl-unknown") == ("dl-unknown",), "undone"
    run_jobs(url, unknown_album())
    [stored] = rows(url, answer)
    assert (stored["state"], stored["discogs_lacks"], stored["search_outdated"]) == ("not_found", "album", False)
    assert rows(url, EDITION_JOBS) == []


def test_a_correction_shown_while_the_albums_job_runs_is_compared_after_it(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    rows(url, "update library.local_albums set title = 'Untitled 3' where id = %s", (albums["unknown"],))
    discogs = unknown_album()
    search = discogs.search_releases

    def corrected_meanwhile(**fields):
        if not rows(url, "select 1 from library.local_albums where corrected_title is not null"):
            correct(url, "dl-unknown", ("album", 0, "Untitled 3", "Album unknown"))
            told_apart(url)
        return search(**fields)

    discogs.search_releases = corrected_meanwhile
    compare(url, artists["unknown"], discogs)
    assert [job["reason"] for job in rows(url, EDITION_JOBS)] == ["discogs_editions_continue"]
    run_jobs(url, discogs)
    [stored] = rows(url, "select state, discogs_release_id from library.local_album_discogs_editions")
    assert (stored["state"], stored["discogs_release_id"]) == ("matched", 600)
    assert rows(url, EDITION_JOBS) == []


def test_a_shown_correction_tells_a_running_job_and_queues_one_only_where_none_is_active(seeded):  # noqa: F811
    """One statement does both, and its parts do not see each other's changes."""
    url, _lookups, artists, _albums = seeded
    compare(url, artists["unknown"], unknown_album())
    assert rows(url, EDITION_JOBS) == []

    def show(title):
        assert correct(url, "dl-unknown", ("album", 0, "Album unknown", title)) == ("dl-unknown",)
        return [(job["local_artist_id"], job["state"], job["reason"]) for job in rows(url, EDITION_JOBS)]

    artist = artists["unknown"]
    assert show("First") == [(artist, "queued", "album_corrected")]
    assert show("Second") == [(artist, "queued", "album_corrected")], "a job that waits reads the new values itself"
    rows(url, "update ops.metadata_enrichment_jobs set state = 'leased', lease_owner = 'w',"
              f" lease_expires_at = now() + interval '1 hour' where job_kind = '{JOB_KIND}' and state = 'queued'")
    assert show("Third") == [(artist, "leased", "album_corrected_meanwhile")], "told, and no second job beside it"


def test_a_correction_shown_while_the_albums_job_ends_gets_a_job_of_its_own(seeded):  # noqa: F811
    """The job's end is not saved yet when the correction meets its row: the correction waits for it."""
    url, _lookups, artists, _albums = seeded
    compare(url, artists["unknown"], unknown_album())
    correct(url, "dl-unknown", ("album", 0, "Album unknown", "First"))
    rows(url, "update ops.metadata_enrichment_jobs set state = 'leased', lease_owner = 'w',"
              f" lease_expires_at = now() + interval '1 hour' where job_kind = '{JOB_KIND}' and state = 'queued'")
    with isolatedPostgres._connect(url) as ending, ThreadPoolExecutor(1) as thread:
        ended = ending.execute("update ops.metadata_enrichment_jobs set state = 'succeeded', lease_owner = null,"
                               f" lease_expires_at = null where job_kind = '{JOB_KIND}' and state = 'leased'"
                               " returning id").fetchone()["id"]
        shown = thread.submit(correct, url, "dl-unknown", ("album", 0, "Album unknown", "Second"))
        try:
            until = time.monotonic() + 20
            while not rows(url, "select 1 from pg_stat_activity where datname = current_database()"
                                " and wait_event_type = 'Lock' and query like '%%asked as materialized%%'"):
                assert not shown.done() and time.monotonic() < until, "the correction waits for the ending job's row"
                time.sleep(0.05)
        finally:
            ending.commit()
        assert shown.result(timeout=20) == ("dl-unknown",)
    [after] = rows(url, EDITION_JOBS)
    assert (after["local_artist_id"], after["state"], after["reason"]) == (artists["unknown"], "queued", "album_corrected")
    [job] = rows(url, "select state, reason from ops.metadata_enrichment_jobs where id = %s", (ended,))
    assert job["state"] == "succeeded" and job["reason"] != "album_corrected_meanwhile"


def test_a_correction_is_no_proof_for_an_album_with_a_certain_discogs_release(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    store = repository(url)

    def loaded():
        told_apart(url)
        with isolatedPostgres._connect(url) as connection:
            found = [dict(row) for row in connection.execute(
                "with scope as (select library_id, artist_id as local_artist_id, null::bigint as local_album_id"
                f" from library.local_albums where id = {albums['unknown']}) " + _ALBUMS,
                {"scorer_version": 1, "observed_at": NOW}).fetchall()]
            return list(store._with_songs(connection, found, observed_at=NOW))[0]

    correct(url, "dl-unknown", ("album", 0, "Album unknown", "Other Name"), ("album_artist", 0, "Vela unknown", "Vela"),
            ("title", 1, "Opening", "Overture"), ("track_number", 1, "1", "4"))
    album = loaded()
    assert (album["title"], album["local_name"], album["search_title"], album["search_artist"]) == (
        "Other Name", "Vela", "Other Name", "Vela")
    assert [(track["title"], track["track_number"]) for track in album["tracks"]] == [("Overture", 4)]
    rows(url, "insert into integration.discogs_releases (id, title, tracks, artists, refreshed_at)"
              " values (600, 'Other Name', '[]'::jsonb, '[]'::jsonb, %s)", (NOW,))
    rows(url, "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
              " searched_signature, observed_at) select library_id, album_key, 'found', 600, 'x', %s"
              " from library.local_albums where id = %s",
         (NOW, albums["unknown"]))
    # Corrected from its MusicBrainz release: compared, though a Discogs release is certain too.
    decide(url, "dl-unknown", ["track_list"])
    assert loaded()["title"] == "Other Name"
    rows(url, "delete from library.local_album_musicbrainz_releases where album_key = 'dl-unknown'")
    album = loaded()
    assert (album["title"], album["local_name"], album["search_title"], album["search_artist"]) == (
        "Album unknown", "Vela unknown", "Other Name", "Vela")
    assert [(track["title"], track["track_number"]) for track in album["tracks"]] == [("Opening", 1)]


@pytest.mark.parametrize("source", ["musicbrainz", "discogs"])
def test_an_album_in_one_file_is_compared_by_the_songs_of_the_release_it_holds(seeded, source):  # noqa: F811
    url, _lookups, artists, albums = seeded
    signals, matched = ["durations", "whole_release_in_one_file"], edition(700)["tracks"]
    rows(url, "update library.local_tracks set title = 'Album unknown', duration_seconds = 930 where album_id = %s",
         (albums["unknown"],))
    if source == "musicbrainz":
        media = [{"position": 1, "tracks": [{"position": number, "title": title, "length": seconds * 1000}
                                            for number, (title, seconds) in enumerate(SONGS, start=1)]}]
        rows(url, "update integration.musicbrainz_releases set media = %s::jsonb", (json.dumps(media),))
        decide(url, "dl-unknown", signals)
    else:
        rows(url, "insert into integration.discogs_releases (id, title, tracks, artists, refreshed_at)"
                  " values (700, 'Album unknown', %s::jsonb, '[]'::jsonb, %s)", (json.dumps(matched), NOW))
        rows(url, "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
                  " signals, searched_signature, observed_at) select library_id, album_key, 'found', 700, %s, 'x', %s"
                  " from library.local_albums where id = %s", (signals, NOW, albums["unknown"]))
    whole = {**edition(600, master=None), "title": "Album unknown", "artists": [{"id": 52, "name": "Vela unknown"}]}
    compare(url, artists["unknown"], Discogs({600: whole, 700: {**whole, "id": 700}},
                                            found=[{"id": 600, "title": "Vela unknown - Album unknown"}]))
    [answer] = rows(url, "select state, reasons from library.local_album_discogs_editions"
                         " where album_key = 'dl-unknown'")
    assert answer["state"] == "matched"
    assert "All 4 tracks agree" in [reason["text"] for reason in answer["reasons"]]


def test_an_album_with_many_editions_is_compared_over_several_jobs_until_all_were(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    others = {**edition(0, [("Something Else", 999)]), "title": "Album unknown", "master_id": 9}
    ids = range(601, 641)
    discogs = Discogs({release_id: {**others, "id": release_id} for release_id in ids},
                      found=[{"id": 601, "title": "Vela unknown - Album unknown", "master_id": 9}],
                      versions={9: [{"id": release_id, "format": "CD"} for release_id in ids]})
    answer = "select searched, search_left, discogs_lacks from library.local_album_discogs_editions"
    store, steps = repository(url), 0
    processor = DiscogsAlbumEditionsProcessor(repository=store, discogs=discogs, musicbrainz=MusicBrainz(),
                                              now=lambda: NOW)
    store.enqueue(local_artist_id=artists["unknown"], reason="test", observed_at=NOW)
    # Each job queues the next one itself.
    while processor.process_next(worker_id="w").get("processed"):
        steps += 1
        [stored] = rows(url, answer)
        assert steps < 10 and bool(stored["search_left"]) == (stored["discogs_lacks"] is None)
    assert steps >= 3 and (stored["discogs_lacks"], stored["searched"]["compared"]) == ("edition", len(ids))
    # An edit between two steps starts over: what was read was compared with other tags.
    rows(url, "delete from library.local_album_discogs_editions")
    told_apart(url)
    store.enqueue(local_artist_id=artists["unknown"], reason="test", observed_at=NOW)
    processor.process_next(worker_id="w")
    assert rows(url, answer)[0]["search_left"]
    rows(url, "update library.local_tracks set title = 'Another Song' where album_id = %s", (albums["unknown"],))
    told_apart(url)
    before = len(discogs.calls)
    processor.process_next(worker_id="w")
    assert any(call[0] == "search" for call in discogs.calls[before:])


@pytest.mark.parametrize("ends", ["the same", "found", "edited"])
def test_an_old_answer_made_again_over_several_jobs_keeps_what_it_said_until_the_last_one(seeded, ends):  # noqa: F811
    url, _lookups, artists, albums = seeded
    others = {**edition(0, [("Something Else", 999)]), "title": "Album unknown", "master_id": 9}
    ids = range(601, 641)
    releases = {release_id: {**others, "id": release_id} for release_id in ids}
    discogs = Discogs(releases, found=[{"id": 601, "title": "Vela unknown - Album unknown", "master_id": 9}],
                      versions={9: [{"id": release_id, "format": "CD"} for release_id in ids]})
    answer = ("select state, searched, discogs_lacks, search_outdated, observed_at, not_on_discogs"
              " from library.local_album_discogs_editions")
    compare(url, artists["unknown"], discogs)
    [first] = rows(url, answer)
    assert first["discogs_lacks"] == "edition"
    later = NOW + timedelta(days=200)
    if ends == "found":
        releases[640] = {**others, "id": 640, "tracks": edition(640, SONG)["tracks"]}
    store = repository(url)
    told_apart(url)
    store.enqueue(local_artist_id=artists["unknown"], reason="test", observed_at=later)
    processor = DiscogsAlbumEditionsProcessor(repository=store, discogs=discogs, musicbrainz=MusicBrainz(),
                                              now=lambda: later)
    left = "select search_left from library.local_album_discogs_editions"
    processor.process_next(worker_id="w")
    assert rows(url, left)[0]["search_left"] and rows(url, answer) == [first], "the first step says nothing yet"
    if ends == "edited":
        rows(url, "update library.local_tracks set title = 'Another' where album_id = %s", (albums["unknown"],))
        told_apart(url)
        processor.process_next(worker_id="w")
        [stored] = rows(url, answer)
        assert (stored["discogs_lacks"], stored["search_outdated"]) == (None, False), "a first check of other tags"
        return
    steps = 1
    while processor.process_next(worker_id="w").get("processed"):
        steps += 1
        assert steps < 10 and (not rows(url, left)[0]["search_left"] or rows(url, answer) == [first])
    [stored] = rows(url, answer)
    assert steps >= 3 and stored["observed_at"] == later
    assert (stored["state"], stored["discogs_lacks"]) == (
        ("matched", None) if ends == "found" else (first["state"], "edition"))


def test_an_album_whose_copies_are_not_told_apart_yet_waits_a_day_at_most(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    store, discogs = repository(url), unknown_album()
    rows(url, "select library.mark_problematic_album_dirty(library_id, id) from library.local_albums where id = %s",
         (albums["unknown"],))
    assert store.enqueue(local_artist_id=artists["unknown"], reason="test", observed_at=NOW) == 1
    answers = "select state from library.local_album_discogs_editions"
    job = ("select state, attempt_count, copies_waiting_since, next_attempt_at from ops.metadata_enrichment_jobs"
           f" where job_kind = '{JOB_KIND}' and local_artist_id = %s")
    for after in (timedelta(), timedelta(hours=1), timedelta(hours=23)):
        processor = DiscogsAlbumEditionsProcessor(repository=store, discogs=discogs, musicbrainz=MusicBrainz(),
                                                  now=lambda after=after: NOW + after)
        assert processor.process_next(worker_id="w")["state"] == "waiting"
        assert not processor.process_next(worker_id="w")["processed"], "not again at once"
        [waiting] = rows(url, job, (artists["unknown"],))
        assert (waiting["state"], waiting["attempt_count"], waiting["copies_waiting_since"]) == ("queued", 0, NOW)
        assert waiting["next_attempt_at"] > NOW + after and not rows(url, answers) and not discogs.calls
    processor = DiscogsAlbumEditionsProcessor(repository=store, discogs=discogs, musicbrainz=MusicBrainz(),
                                              now=lambda: NOW + timedelta(days=1))
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    assert rows(url, answers) == [{"state": "matched"}]


def test_the_edition_leaves_the_musicbrainz_decision_and_the_tag_proposals_release_alone(seeded):  # noqa: F811
    url, _lookups, artists, _albums = seeded
    decisions = "select * from library.local_album_musicbrainz_releases order by album_key"
    before = rows(url, decisions)
    compare(url, artists["unknown"], unknown_album())
    assert rows(url, decisions) == before
    for table in ("local_album_discogs_lookups", "local_album_discogs_releases"):
        assert rows(url, f"select 1 from library.{table}") == []


def test_a_large_discography_is_compared_job_after_job(seeded):  # noqa: F811
    url, _lookups, artists, _albums = seeded
    assert compare(url, artists["matched"], Discogs()) == 1
    waiting = rows(url, "select count(*) as albums from library.local_albums where artist_id = %s",
                   (artists["matched"],))[0]["albums"]
    assert waiting > 5
    assert rows(url, "select count(*) as answers from library.local_album_discogs_editions"
                     " where state = 'not_found'")[0]["answers"] == waiting


def test_the_edition_shows_in_musicbrainz_info_and_album_details(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    account = rows(url, "select account_id from app.bootstrap_owners")[0]["account_id"]
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": url, "DISCOGS_CONSUMER_KEY": "test", "DISCOGS_CONSUMER_SECRET": "test"}

    def read(settings=config):
        info = MusicBrainzAlbumInfoPostgresRepository(settings, connect=lambda _url: isolatedPostgres._connect(url))
        return info.read(album_key="dl-unknown", actor_account_id=account)

    revision = read()["revision"]
    assert read()["discogs_edition"] is None
    repository(url).enqueue(local_artist_id=artists["unknown"], reason="test", observed_at=NOW)
    assert read()["discogs_edition"] == {"state": "waiting"}
    assert read({"ALBUM_HAVEN_APP_DATABASE_URL": url})["discogs_edition"] is None, "nothing asks without a key"
    compare(url, artists["unknown"], unknown_album())
    shown = read()["discogs_edition"]
    assert (shown["note"], shown["release"]["labels"], shown["credits"]) == (
        "discogs_only", [{"id": 31, "name": "Quiet Label", "catno": "QL-001"}],
        [{"role": "Written-By", "names": ["Ada North"], "more": 0}])
    assert read()["revision"] == revision, "a background answer never refuses a save"
    with isolatedPostgres._connect(url) as connection:
        assert _album_release_pages(connection, albums["unknown"])[1] == [
            {"provider": "discogs", "url": "https://www.discogs.com/release/600"}]


def test_files_only_another_edition_holds_are_stored_and_shown_as_its_bonus_tracks(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    bonus = [("Night Ferry", 210), ("Breakwater", 190)]
    with isolatedPostgres._connect(url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["unknown"],)).fetchone()["library_id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, '/music-root/', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        for number, (title, seconds) in enumerate(bonus, start=2):
            track_id = connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, duration_seconds) values (%s, %s, %s, %s, %s, 1, %s, %s) returning id",
                (library_id, albums["unknown"], artists["unknown"], f"dl-unknown-{number}", title, number,
                 seconds)).fetchone()["id"]
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path) values (%s, %s, %s)",
                (track_id, root_id, f"/music-root/{number}.flac"))
    credit = {"master": None, "artists": [{"id": 52, "name": "Vela unknown"}]}
    releases = {600: {**edition(600, SONG + bonus[:1], **credit), "title": "Album unknown"},
                601: {**edition(601, SONG + bonus[1:], **credit), "title": "Album unknown"}}
    compare(url, artists["unknown"], Discogs(releases, found=[
        {"id": release_id, "title": "Vela unknown - Album unknown"} for release_id in releases]))
    [stored] = rows(url, "select state, discogs_release_id, discogs_lacks, bonus"
                         " from library.local_album_discogs_editions")
    assert (stored["state"], stored["discogs_release_id"], stored["discogs_lacks"]) == ("matched", 600, None)
    [held] = stored["bonus"]
    assert (held["id"], [track["title"] for track in held["tracks"]]) == (601, ["Breakwater"])
    with isolatedPostgres._connect(url) as connection:
        sections = _album_release_pages(connection, albums["unknown"])[0]
    assert sections == [{"path": "/music-root/3.flac", "section": "BONUS FROM ANOTHER EDITION", "release_set": True,
                         "edition_discogs_release_id": 601}]
    # Made again when old, over several jobs: the edition and its bonus tracks stand until the last one.
    answer = "select state, discogs_release_id, discogs_lacks, bonus from library.local_album_discogs_editions"
    more = {release_id: {**edition(release_id, [("Something Else", 999)]), "title": "Album unknown", "master_id": 9}
            for release_id in range(610, 650)}
    releases[600] = {**releases[600], "master_id": 9}
    discogs = Discogs({**releases, **more}, found=[
        {"id": release_id, "title": "Vela unknown - Album unknown"} for release_id in releases],
        versions={9: [{"id": release_id, "format": "CD"} for release_id in more]})
    later, store = NOW + timedelta(days=200), repository(url)
    told_apart(url)
    store.enqueue(local_artist_id=artists["unknown"], reason="test", observed_at=later)
    processor = DiscogsAlbumEditionsProcessor(repository=store, discogs=discogs, musicbrainz=MusicBrainz(),
                                              now=lambda: later)
    processor.process_next(worker_id="w")
    assert rows(url, "select search_left from library.local_album_discogs_editions")[0]["search_left"]
    assert rows(url, answer) == [stored]
    while processor.process_next(worker_id="w").get("processed"):
        pass
    assert rows(url, answer) == [stored]
    assert rows(url, "select search_left, observed_at from library.local_album_discogs_editions") == [
        {"search_left": None, "observed_at": later}]


class Artists:
    """Discogs artists by id: (name, members, groups)."""

    def __init__(self, artists):
        self.artists, self.asked = artists, []

    def artist(self, artist_id):
        self.asked.append(artist_id)
        name, members, groups = self.artists[artist_id]
        return {"classification": "complete", "artist": {
            "id": artist_id, "name": name, "real_name": None, "name_variations": ["V. Unknown"],
            "aliases": [{"id": 90, "name": "Old Name"}], "members": members, "groups": groups}}


def test_a_matched_edition_names_the_artist_whose_relationships_read_from_both_sides(seeded):  # noqa: F811
    url, _lookups, artists, _albums = seeded
    band, singer = artists["unknown"], artists["other"]
    compare(url, band, unknown_album())
    rows(url, "update library.local_artist_musicbrainz_matches set state = 'not_found', artist_mbid = null,"
              " confidence = 0 where local_artist_id = %s", (singer,))
    pages = Artists({52: ("Vela unknown", [{"id": 53, "name": "Vela other", "active": False},
                                           {"id": 54, "name": "Bo Lind", "active": True}], []),
                     53: ("Vela other", [], [{"id": 52, "name": "Vela unknown", "active": None},
                                             {"id": 60, "name": "The Tides", "active": True}])})
    _run(url, band, pages)
    assert _identity(url)[band][:2] == (52, "album_matches")
    rows(url, "insert into integration.discogs_artists (id, name, refreshed_at) values (53, 'Vela other', %s)", (NOW,))
    rows(url, "insert into library.local_artist_discogs_identities (library_id, local_artist_id, state,"
              " discogs_artist_id, observed_at) select library_id, id, 'found', 53, %s from library.local_artists"
              " where id = %s", (NOW, singer))
    library_id = rows(url, "select library_id from library.local_artists where id = %s", (band,))[0]["library_id"]

    def load():
        with isolatedPostgres._connect(url) as connection:
            return load_discogs_artist_relationships(connection, library_id=library_id, local_artist_ids=[band, singer])

    found = load()
    assert found[band]["members"] == [
        {"discogs_artist_id": 53, "name": "Vela other", "active": False, "local_artist_ids": [singer]},
        {"discogs_artist_id": 54, "name": "Bo Lind", "active": True, "local_artist_ids": []}]
    assert (found[band]["certain"], found[band]["complete"]) == (False, True)
    # The singer's own page is not read yet: what the band's page says of it is known meanwhile.
    assert found[singer]["complete"] is False
    assert found[singer]["groups"] == [
        {"discogs_artist_id": 52, "name": "Vela unknown", "active": False, "local_artist_ids": [band]}]
    from music_app.services.musicbrainz_discogs_fallback_postgres import upsert_discogs_artist
    with isolatedPostgres._connect(url) as connection:
        upsert_discogs_artist(connection, pages.artist(53)["artist"], NOW)
        connection.commit()
    assert [(item["name"], item["active"]) for item in load()[singer]["groups"]] == [
        ("Vela unknown", None), ("The Tides", True)], "its own page wins"
    pages.artists[53] = ("Vela other", [], [{"id": 60, "name": "The Tides", "active": False}])
    with isolatedPostgres._connect(url) as connection:
        upsert_discogs_artist(connection, pages.artist(53)["artist"], NOW)
        connection.commit()
    assert [(item["name"], item["active"]) for item in load()[singer]["groups"]] == [
        ("The Tides", False), ("Vela unknown", False)], "what its page no longer lists is gone"
    assert [item["name"] for item in load()[singer]["aliases"]] == ["Old Name"]


def test_the_panel_finds_the_artist_by_its_gallery_name(seeded):  # noqa: F811
    from music_app.services.library_inventory_postgres import local_inventory_identity_key

    url, _lookups, artists, _albums = seeded
    rows(url, "update library.local_artists set artist_key = %s where id = %s",
         (local_inventory_identity_key("Vela unknown"), artists["unknown"]))
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": url}

    def panel():
        return read_artist_panel(config, "Vela unknown", connect=lambda _url: isolatedPostgres._connect(url))

    assert panel() is None
    compare(url, artists["unknown"], unknown_album())
    _run(url, artists["unknown"], Artists({52: ("Vela unknown", [{"id": 54, "name": "Bo Lind", "active": True}], [])}))
    assert panel()["discogs_url"] == "https://www.discogs.com/artist/52"
    assert {"kind": "members", "names": ["Bo Lind"], "more": 0} in panel()["lists"]


def test_the_backfill_queues_each_artist_once_and_never_marks_one_pending(seeded):  # noqa: F811
    url, _lookups, artists, _albums = seeded
    backfill = Path("migrations/postgres/0531_queue_every_album_for_discogs.sql").read_text(encoding="utf-8")
    jobs = f"select count(*) as jobs from ops.metadata_enrichment_jobs where job_kind = '{JOB_KIND}'"
    matches = MusicBrainzEnrichmentPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": url}, connect=lambda _url: isolatedPostgres._connect(url))
    attention, review = matches.list_artist_attention(), matches.list_present_artist_review()
    for _again in range(2):
        with isolatedPostgres._connect(url) as connection:
            connection.execute(backfill)
            connection.commit()
        assert rows(url, jobs)[0]["jobs"] == len(artists)
    assert matches.list_artist_attention() == attention
    assert matches.list_present_artist_review() == review


def test_0544_queues_the_albums_an_older_scorer_answered_and_takes_their_label_back(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    compare(url, artists["unknown"], Discogs())
    answer = "select scorer_version, discogs_lacks, search_outdated from library.local_album_discogs_editions"

    def again():
        with isolatedPostgres._connect(url) as connection:
            connection.execute(Path("migrations/postgres/0544_compare_albums_again_by_discogs_scorer_4.sql").read_text(
                encoding="utf-8"))
            connection.commit()

    jobs = f"select local_artist_id, reason, state from ops.metadata_enrichment_jobs where job_kind = '{JOB_KIND}'" \
           " and state = 'queued'"
    again()
    assert rows(url, jobs) == [] and not rows(url, answer)[0]["search_outdated"], "this scorer's answer stands"
    rows(url, "update library.local_album_discogs_editions set scorer_version = 3")
    rows(url, "delete from library.problematic_index_dirty_albums")
    for _again in range(2):
        again()
        assert rows(url, jobs) == [
            {"local_artist_id": artists["unknown"], "reason": "discogs_scorer_4", "state": "queued"}]
    assert rows(url, answer) == [{"scorer_version": 3, "discogs_lacks": "album", "search_outdated": True}]
    assert rows(url, "select album_id from library.problematic_index_dirty_albums") == [{"album_id": albums["unknown"]}]


def test_0547_looks_again_for_the_albums_an_older_check_did_not_match_and_for_no_other(seeded):  # noqa: F811
    url, _lookups, artists, _albums = seeded
    compare(url, artists["unknown"], Discogs())
    jobs = f"select local_artist_id, reason from ops.metadata_enrichment_jobs where job_kind = '{JOB_KIND}'" \
           " and state = 'queued'"

    def again():
        with isolatedPostgres._connect(url) as connection:
            connection.execute(Path("migrations/postgres/0547_look_again_for_albums_discogs_did_not_match.sql").read_text(
                encoding="utf-8"))
            connection.commit()

    again()
    assert rows(url, jobs) == [], "this check's answer stands"
    rows(url, "update library.local_album_discogs_editions set scorer_version = 5")
    for _again in range(2):
        again()
        assert rows(url, jobs) == [{"local_artist_id": artists["unknown"], "reason": "discogs_scorer_6"}]
    answer = "select discogs_lacks, search_outdated from library.local_album_discogs_editions"
    assert rows(url, answer) == [{"discogs_lacks": "album", "search_outdated": False}], "its label stands until replaced"
    # The migration queued the job by the database's own clock.
    run_jobs(url, unknown_album())
    assert rows(url, jobs) == []
    assert rows(url, "select state, discogs_lacks from library.local_album_discogs_editions") == [
        {"state": "matched", "discogs_lacks": None}]
    rows(url, "update library.local_album_discogs_editions set scorer_version = 5")
    again()
    assert rows(url, jobs) == [], "a matched album is not looked for again"


def test_no_background_discogs_job_makes_an_artist_pending_when_it_is_counted_again(seeded):  # noqa: F811
    url = seeded[0]
    [artist] = rows(url, "insert into library.local_artists (library_id, artist_key, name)"
                         " select id, 'only-discogs', 'Rowan Vale' from library.libraries order by id limit 1"
                         " returning library_id, id")

    def pending_with(kind):
        rows(url, "insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, target_kind, job_kind,"
                  " reason, state, next_attempt_at, created_at, updated_at)"
                  " values (%s, %s, 'artist', %s, 'test', 'queued', now(), now(), now())",
             (artist["library_id"], artist["id"], kind))
        rows(url, "select library.refresh_musicbrainz_artist_attention(%s, %s)", (artist["library_id"], artist["id"]))
        [stored] = rows(url, "select pending from library.musicbrainz_artist_attention where local_artist_id = %s",
                        (artist["id"],))
        return stored["pending"]

    assert [pending_with(kind) for kind in (JOB_KIND, "discogs_artist_identity", "musicbrainz_artist_enrichment")] == [
        False, False, True]


def test_discogs_answers_tell_lacking_from_unclear_failed_and_never_asked(seeded):  # noqa: F811
    from music_app.services.discogs_answers import load_album_discogs_answers, load_artist_discogs_answers

    url, _lookups, artists, _albums = seeded
    artist = artists["unknown"]
    library_id = rows(url, "select library_id from library.local_artists where id = %s", (artist,))[0]["library_id"]

    def answers():
        with isolatedPostgres._connect(url) as connection:
            by_album = load_album_discogs_answers(connection, library_id=library_id, album_keys=["dl-unknown", "none"])
            by_artist = load_artist_discogs_answers(connection, library_id=library_id, local_artist_ids=[artist])
        assert set(by_album) == {"dl-unknown"}
        return by_album["dl-unknown"], by_artist[artist]

    rows(url, "delete from ops.metadata_enrichment_jobs")
    rows(url, "delete from library.local_artist_discogs_identities")
    never = {"state": "not_asked", "observed_at": None, "asking": False}
    assert answers() == (never, never)
    compare(url, artist, Discogs(down="invalid_response"))
    assert answers()[0] == {"state": "failed", "observed_at": None, "asking": True}
    rows(url, "update ops.metadata_enrichment_jobs set state = 'exhausted'")
    assert answers()[0] == {"state": "failed", "observed_at": None, "asking": False}
    rows(url, "delete from ops.metadata_enrichment_jobs")
    compare(url, artist, Discogs())
    assert answers()[0] == {"state": "absent", "observed_at": NOW, "asking": False}
    others = {**edition(601, [("Something Else", 999)]), "title": "Album unknown"}
    rows(url, "delete from library.local_album_discogs_editions")
    compare(url, artist, Discogs({601: others}, found=[{"id": 601, "title": "Vela unknown - Album unknown"}]))
    assert answers()[0]["state"] == "unclear"
    rows(url, "delete from library.local_album_discogs_editions")
    compare(url, artist, unknown_album())
    assert answers()[0]["state"] == "has"

    for name_on_discogs, state in ((None, "unclear"), (True, "unclear"), (False, "absent")):
        rows(url, "delete from library.local_artist_discogs_identities")
        rows(url, "insert into library.local_artist_discogs_identities (library_id, local_artist_id, state,"
                  " name_on_discogs, observed_at) values (%s, %s, 'not_found', %s, %s)",
             (library_id, artist, name_on_discogs, NOW))
        assert answers()[1] == {"state": state, "observed_at": NOW, "asking": False}


def test_a_stored_release_keeps_its_images_and_renews_the_names_its_card_shows(seeded):  # noqa: F811
    from music_app.services.musicbrainz_discogs_fallback_postgres import upsert_discogs_release

    url = seeded[0]
    images = [{"type": "primary", "url": "https://img.example/a.jpg", "thumb_url": None, "width": 9, "height": 9}]
    stored = "select images, genre_pill_names from integration.discogs_releases where id = 600"
    # A record without images leaves the stored ones; the card's names (0966) always follow the record's own genres.
    for given, kept, style in ((None, None, "First Style"), (images, images, "Second Style"),
                               (None, images, "Third Style"), ([], [], "Fourth Style")):
        with isolatedPostgres._connect(url) as connection:
            upsert_discogs_release(connection, {"discogs_release_id": 600, "discogs_title": "T", "images": given,
                                                "genres": ["Broad Genre"], "styles": [style]}, NOW)
            connection.commit()
        release = rows(url, stored)[0]
        assert (release["images"], release["genre_pill_names"]) == (kept, [style.lower(), "broad genre"])


@pytest.mark.parametrize("years_first", [True, False])
def test_the_masters_years_and_main_releases_have_a_table_each_whichever_was_made_first(seeded, years_first):  # noqa: F811
    """0541 and 0777 both make integration.discogs_masters: 0540 and 0546 part what the two keep in it."""
    url, *_seeded = seeded
    masters = "select id, main_release_id from integration.discogs_masters order by id"
    years = "select id, original_year from integration.discogs_master_years order by id"

    def run(number):
        [path] = Path("migrations/postgres").glob(f"{number}_*.sql")
        with isolatedPostgres._connect(url) as connection:
            connection.execute(path.read_text(encoding="utf-8"))
            connection.commit()

    rows(url, "drop table integration.discogs_master_years")
    if years_first:
        rows(url, "drop table integration.discogs_masters")
        run("0541")
        rows(url, "insert into integration.discogs_masters (id, original_year, read_at)"
                  " values (77, 1998, %(now)s), (78, null, %(now)s)", {"now": NOW})
    else:
        rows(url, "insert into integration.discogs_masters (id, refreshed_at) values (79, %s)", (NOW,))
        run("0540")
        run("0541")
    rows(url, "delete from library.musicbrainz_correction_refresh_marks")
    for _again in range(2):
        run("0546")
        assert rows(url, years) == ([{"id": 77, "original_year": 1998}, {"id": 78, "original_year": None}]
                                    if years_first else [])
        assert rows(url, masters) == ([] if years_first else [{"id": 79, "main_release_id": None}])
    assert rows(url, "select 1 from library.musicbrainz_correction_refresh_marks") == [], "the move compares nothing again"
    assert {row["column_name"] for row in rows(
        url, "select column_name from information_schema.columns where table_schema = 'integration'"
             " and table_name = 'discogs_masters'")} == {"id", "main_release_id", "refreshed_at"}


def test_the_masters_original_year_is_read_once_and_proposed_for_the_tags(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded

    class Masters(Discogs):
        def master_year(self, master_id):
            return self._answer(("master", master_id), year=1998)

    known = {**edition(600, SONG, master=77, artists=[{"id": 52, "name": "Vela unknown"}]), "title": "Album unknown"}
    discogs = Masters({600: known}, found=[{"id": 600, "title": "Vela unknown - Album unknown"}])
    compare(url, artists["unknown"], discogs)
    assert rows(url, "select id from integration.discogs_master_years") == [], "no certain release yet"
    rows(url, "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
              " searched_signature, observed_at) select library_id, album_key, 'found', 600, 'x', %s"
              " from library.local_albums where id = %s", (NOW, albums["unknown"]))
    rows(url, "update library.local_albums set release_year = 2015 where id = %s", (albums["unknown"],))
    corrections = MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": url}, connect=lambda _url: isolatedPostgres._connect(url))

    def refreshed():
        while corrections.refresh():
            pass
        return rows(url, "select current_value, proposed_value, mode from"
                         " library.local_album_musicbrainz_correction_rows where field = 'year'")

    assert refreshed() == []
    asked = len(discogs.calls)
    compare(url, artists["unknown"], discogs)
    compare(url, artists["unknown"], discogs)
    assert discogs.calls[asked:] == [("master", 77)], "the year alone is asked for: the edition's answer stands"
    assert rows(url, "select id, original_year from integration.discogs_master_years") == [{"id": 77, "original_year": 1998}]
    assert refreshed() == [{"current_value": "2015", "proposed_value": "1998", "mode": "auto"}]
    rows(url, "update library.local_albums set release_year = 1998 where id = %s", (albums["unknown"],))
    assert refreshed() == [], "the tags' year is followed"
    # A release group MusicBrainz has for the album has the word on its year, also when it proposes none.
    rows(url, "update library.local_albums set release_year = 2015 where id = %s", (albums["unknown"],))
    assert refreshed() == [{"current_value": "2015", "proposed_value": "1998", "mode": "auto"}]
    [key] = rows(url, "select album_key from library.local_albums where id = %s", (albums["unknown"],))
    decide(url, key["album_key"], [])
    rows(url, "update library.local_album_musicbrainz_releases set state = 'release_group', release_mbid = null"
              " where album_key = %s", (key["album_key"],))
    assert refreshed() == []
