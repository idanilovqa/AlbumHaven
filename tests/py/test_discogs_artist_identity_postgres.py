"""An artist's Discogs identity by its MusicBrainz link or its albums (0420) on real isolated PostgreSQL."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from music_app.services.discogs_artist_identity import DiscogsArtistIdentityProcessor
from music_app.services.discogs_artist_identity_postgres import DiscogsArtistIdentityPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_discogs_lookup_postgres import BAND, NOW, seeded  # noqa: F401
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")


class _Discogs:
    def __init__(self):
        self.asked = []

    def artist(self, artist_id):
        self.asked.append(artist_id)
        return {"classification": "complete", "artist": {"id": artist_id, "name": f"Discogs {artist_id}",
                                                         "real_name": None, "name_variations": [], "aliases": []}}


def _identity(url):
    with isolatedPostgres._connect(url) as connection:
        return {row["local_artist_id"]: (row["discogs_artist_id"], row["source"], row["certainty_tier"],
                                         row["uncertain_evidence"], row["conflicting_discogs_artist_id"])
                for row in connection.execute(
                    "select local_artist_id, discogs_artist_id, source, certainty_tier, uncertain_evidence,"
                    " conflicting_discogs_artist_id from library.local_artist_discogs_identities")}


def _run(url, artist_id, discogs):
    repository = DiscogsArtistIdentityPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": url}, connect=lambda _url: isolatedPostgres._connect(url))
    queued = repository.enqueue(local_artist_id=artist_id, reason="test", observed_at=NOW)
    processor = DiscogsArtistIdentityProcessor(repository=repository, discogs=discogs, now=lambda: NOW)
    while processor.process_next(worker_id="w").get("processed"):
        pass
    return queued


def _album_release(url, album_id, release_id, credited):
    with isolatedPostgres._connect(url) as connection:
        connection.execute("insert into integration.discogs_releases (id, title, artists, refreshed_at)"
                           " values (%s, 'Album', %s::jsonb, %s)",
                           (release_id, json.dumps([{"id": artist, "name": "x"} for artist in credited]), NOW))
        connection.execute(
            "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id, reason,"
            " searched_signature, observed_at) select library_id, album_key, 'found', %s, 'no_title_match', 'x', %s"
            " from library.local_albums where id = %s", (release_id, NOW, album_id))
        connection.commit()


def test_a_matched_artists_musicbrainz_discogs_link_becomes_its_identity_with_its_discogs_record(seeded):  # noqa: F811
    url, _lookups, artists, _albums = seeded
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update integration.musicbrainz_artists set discogs_artist_id = 51 where mbid = %s", (BAND,))
        connection.commit()
    discogs = _Discogs()
    assert _run(url, artists["matched"], discogs) == 1
    assert _identity(url)[artists["matched"]] == (51, "musicbrainz_relationship", None, None, None)
    assert discogs.asked == [51]
    # Unchanged evidence writes nothing and asks Discogs nothing.
    assert _run(url, artists["matched"], discogs) == 1 and discogs.asked == [51]


def test_an_artist_without_a_link_takes_the_one_discogs_artist_its_album_releases_credit_marked(seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    _album_release(url, albums["lacking"], 61, [52])
    _run(url, artists["matched"], _Discogs())
    assert _identity(url)[artists["matched"]] == (52, "album_matches", "cautious", ["derived_from_album_matches"], None)


def test_an_artist_with_no_evidence_is_never_queued(seeded):  # noqa: F811
    url, _lookups, artists, _albums = seeded
    assert _run(url, artists["other"], _Discogs()) == 0
    assert artists["other"] not in _identity(url)


def test_a_fallback_identity_is_kept_and_another_answer_flagged_and_the_fallback_never_replaces_another_path(
        seeded):  # noqa: F811
    url, _lookups, artists, albums = seeded
    with isolatedPostgres._connect(url) as connection:
        connection.execute("insert into integration.discogs_artists (id, name, refreshed_at) values (53, 'Vela', %s)",
                           (NOW,))
        connection.execute(
            "insert into library.local_artist_discogs_identities (library_id, local_artist_id, state, discogs_artist_id,"
            " source, observed_at) select library_id, id, 'found', 53, 'discogs_fallback', %s"
            " from library.local_artists where id = %s", (NOW, artists["unknown"]))
        connection.commit()
    _album_release(url, albums["unknown"], 62, [54])
    _run(url, artists["unknown"], _Discogs())
    assert _identity(url)[artists["unknown"]] == (53, "discogs_fallback", None, None, 54)


def test_the_migration_marks_only_fallback_rows_and_its_backfill_queues_each_artist_with_evidence_once(
        seeded):  # noqa: F811
    from pathlib import Path

    url, _lookups, artists, albums = seeded
    _album_release(url, albums["lacking"], 63, [55])
    migration = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                 / "0420_record_discogs_artist_identity_provenance.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update integration.musicbrainz_artists set discogs_artist_id = 51 where mbid = %s", (BAND,))
        connection.execute("delete from ops.metadata_enrichment_jobs where job_kind = 'discogs_artist_identity'")
        connection.execute(migration)
        connection.execute(migration)
        queued = sorted(row["local_artist_id"] for row in connection.execute(
            "select local_artist_id from ops.metadata_enrichment_jobs where job_kind = 'discogs_artist_identity'"))
    # Every artist matched to BAND (matched, other) has the link; the lacking album is the matched artist's.
    assert queued == sorted([artists["matched"], artists["other"]])
