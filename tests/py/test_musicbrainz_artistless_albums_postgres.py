"""Albums with no local artist on real isolated PostgreSQL: album jobs in the shared queue (0403).

Each test owns a freshly migrated isolated database (schemas dropped and re-applied).
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import psycopg
import pytest

from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401
from tests.py.test_musicbrainz_release_identity_postgres import NOW, FakeResolverClient, _seed

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")

GROUP = "00000000-0000-4000-8000-0000000000b7"
RELEASE = "00000000-0000-4000-8000-0000000000c7"
BACKFILL = next(Path(__file__).resolve().parents[2].glob("migrations/postgres/0403_*.sql"))


def _seed_artistless(monkeypatch):
    url, repository, ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        for key, album_artist, songs, title in (("va", "Various Artists", 2, "Winter Lights"),
                                                 ("split", "Ada North / Ben South", 3, "Shared Shore"),
                                                 ("single", "Various Artists", 1, "One Song"),
                                                 ("chosen", "Various Artists", 2, "Owner Pick")):
            albums[key] = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
                " values (%s, null, %s, %s, jsonb_build_object('album_artist', %s::text)) returning id",
                (library_id, f"rel-{key}", title, album_artist)).fetchone()["id"]
            for number in range(1, songs + 1):
                connection.execute(
                    "insert into library.local_tracks (library_id, album_id, track_key, title, disc_number,"
                    " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, 1, %s, 200, '{}'::jsonb)",
                    (library_id, albums[key], f"rel-{key}-{number}", f"Song {number}", number))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
            " decision_source, matcher_version, observed_at) values (%s, 'rel-chosen', 'unresolved', 'no_title_match',"
            " 'manual', 6, %s)", (library_id, NOW))
        # The one-time backfill, applied again over the seeded albums: twice, as a re-run would.
        for _run in range(2):
            connection.execute(BACKFILL.read_text(encoding="utf-8"))
        # The backfill queues at the database's clock; the tests run on theirs.
        connection.execute("update ops.metadata_enrichment_jobs set next_attempt_at = %s, created_at = %s,"
                           " updated_at = %s where target_kind = 'album'", (NOW, NOW, NOW))
        connection.commit()
    return url, repository, ids, albums


def _jobs(url):
    with isolatedPostgres._connect(url) as connection:
        return connection.execute(
            "select id, target_kind, local_artist_id, local_album_id, state, reason from ops.metadata_enrichment_jobs"
            " order by id").fetchall()


def test_each_album_without_an_artist_gets_one_job_and_artist_jobs_are_unchanged(monkeypatch):
    url, repository, ids, albums = _seed_artistless(monkeypatch)
    album_jobs = [job for job in _jobs(url) if job["target_kind"] == "album"]
    # Two songs or more and no decision of the library owner's: the one-song album and the chosen one wait.
    assert sorted(job["local_album_id"] for job in album_jobs) == sorted([albums["va"], albums["split"]])
    assert {(job["local_artist_id"], job["reason"]) for job in album_jobs} == {(None, "album_without_artist")}
    # The sweep queues artists as before and never a second job for an album already queued.
    assert repository.enqueue(reason="sweep", observed_at=NOW) == 2
    assert repository.enqueue(reason="sweep", observed_at=NOW) == 0
    artist_jobs = [job for job in _jobs(url) if job["target_kind"] == "artist"]
    assert sorted(job["local_artist_id"] for job in artist_jobs) == sorted([ids["amber"], ids["other"]])


def test_a_job_names_exactly_one_artist_or_one_album(monkeypatch):
    url, _repository, ids, albums = _seed_artistless(monkeypatch)
    with isolatedPostgres._connect(url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        for artist, album, kind in ((ids["amber"], albums["va"], "album"), (None, None, "album"),
                                    (None, albums["va"], "artist"), (ids["amber"], None, "album")):
            with pytest.raises(psycopg.errors.CheckViolation):
                with connection.transaction():
                    connection.execute(
                        "insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, local_album_id,"
                        " target_kind, job_kind, reason, state) values (%s, %s, %s, %s, 'k', 'r', 'queued')",
                        (library_id, artist, album, kind))


def test_artist_and_album_jobs_share_claim_lease_expiry_retry_and_completion(monkeypatch):
    url, repository, ids, albums = _seed_artistless(monkeypatch)
    repository.enqueue(reason="sweep", observed_at=NOW)
    claimed = [repository.claim_due_job(worker_id="w1", now=NOW, lease_duration=timedelta(minutes=5))
               for _job in range(4)]
    assert sorted(job["target_kind"] for job in claimed) == ["album", "album", "artist", "artist"]
    assert repository.claim_due_job(worker_id="w1", now=NOW, lease_duration=timedelta(minutes=5)) is None
    artist_job = next(job for job in claimed if job["target_kind"] == "artist")
    album_job = next(job for job in claimed if job["local_album_id"] == albums["va"])
    other_album = next(job for job in claimed if job["local_album_id"] == albums["split"])
    # An album job waits for its retry like an artist job.
    for job in (artist_job, album_job):
        assert repository.finish(job_id=job["id"], worker_id="w1", state="retry_wait", classification="rate_limited",
                                 observed_at=NOW, retry_at=NOW + timedelta(minutes=2))
    # The other album's lease expires and another worker takes it over.
    later = NOW + timedelta(minutes=6)
    taken = [repository.claim_due_job(worker_id="w2", now=later, lease_duration=timedelta(minutes=5))
             for _job in range(4)]
    taken = [job for job in taken if job]
    assert {job["id"] for job in taken} == {job["id"] for job in claimed} and other_album in claimed
    for job in taken:
        assert repository.finish(job_id=job["id"], worker_id="w2", state="succeeded", classification="complete",
                                 observed_at=later)
    assert {job["state"] for job in _jobs(url)} == {"succeeded"}


def test_an_album_without_an_artist_is_decided_only_on_its_track_list_and_pauses_with_the_provider(monkeypatch):
    url, repository, ids, albums = _seed_artistless(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    contexts = []

    def resolve(context, client):
        contexts.append(context)
        album = context["albums"][0]
        if len(contexts) == 1:
            return {"classification": "rate_limited", "retry_after_seconds": 30}
        signals = ["track_count", "track_list"] if album["title"] == "Winter Lights" else ["track_count", "year"]
        state = "release" if album["title"] == "Winter Lights" else "release_group"
        return {"classification": "complete", "albums": [{
            "local_album_id": album["id"], "local_title": album["title"], "state": state,
            "release_group_mbid": GROUP, "release_mbid": RELEASE if state == "release" else None,
            "disc_position": None, "signals": signals, "diagnostic": None}],
            "release_groups": {GROUP: {"id": GROUP, "title": album["title"], "primary_type": "Album",
                                       "secondary_types": ["Compilation"], "first_release_date": "2001"}},
            "releases": {RELEASE: {"id": RELEASE, "title": album["title"], "date": "2001",
                                   "release_group_id": GROUP, "artist_credit": [], "media": []}}
            if state == "release" else {}}

    monkeypatch.setattr(module, "resolve_album_releases", resolve)
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    first = processor.process_next(worker_id="w")
    # MusicBrainz asked the first album job to wait: the album job pauses the chain like an artist job.
    assert (contexts[0]["albums"][0]["title"], first["state"]) == ("Winter Lights", "retry_wait")
    assert first["cooldown_seconds"] > 0
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    named = {context["albums"][0]["title"]: context for context in contexts}
    assert named["Winter Lights"]["local_name"] == "Various Artists"
    assert named["Winter Lights"]["artist_mbid"] is None and named["Winter Lights"]["local_artist_id"] is None
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update ops.metadata_enrichment_jobs set next_attempt_at = %s where state = 'retry_wait'",
                           (NOW,))
        connection.commit()
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    with isolatedPostgres._connect(url) as connection:
        rows = {row["album_key"]: row for row in connection.execute(
            "select album_key, state, release_mbid::text, diagnostic, decision_source"
            " from library.local_album_musicbrainz_releases").fetchall()}
        artistless_artists = connection.execute(
            "select count(*) as n from library.local_albums where artist_id is null").fetchone()["n"]
    assert (rows["rel-va"]["state"], rows["rel-va"]["release_mbid"]) == ("release", RELEASE)
    assert (rows["rel-split"]["state"], rows["rel-split"]["diagnostic"]) == ("unresolved", "title_only")
    assert rows["rel-chosen"]["decision_source"] == "manual" and "rel-single" not in rows
    assert artistless_artists == 4  # no album was given an artist
    assert repository.artistless_progress() == (3, 0)
