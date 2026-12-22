"""The release an album's tags come from (``source_release``), on real isolated PostgreSQL: the MusicBrainz release
its automatic or manual decision names, else the release Discogs found for it, with the other provider's id when
the two are known to be one release (0446). Facts only, read per album by key; nothing is stored or backfilled."""
from __future__ import annotations

from datetime import timedelta

import pytest

from music_app.services.musicbrainz_discogs_fallback_postgres import upsert_discogs_release
from music_app.services.musicbrainz_source_release import source_release_sql
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, NOW, RELEASE, _seed

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")

DISCOGS_ID = 4402


def _source(setup_url, album_id):
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute(
            "select " + source_release_sql("albums") + " as source_release from library.local_albums albums"
            " where albums.id = %s", (album_id,)).fetchone()["source_release"]


def _decide(connection, album_key, state, release_mbid=None):
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, diagnostic, signals, decision_source, matcher_version, observed_at)"
        " select library_id, album_key, %s, %s, %s, %s, '{}', 'automatic', 12, %s from library.local_albums"
        " where album_key = %s", (state, GROUP if release_mbid else None, release_mbid,
                                  "no_title_match" if state == "unresolved" else None, NOW, album_key))


def _discogs(connection, album_key):
    upsert_discogs_release(connection, {
        "discogs_release_id": DISCOGS_ID, "discogs_title": "Harbour Lights Collection", "discogs_year": "2004",
        "artists": [{"id": 1, "name": "Various", "anv": None, "join": ""}], "tracks": []}, NOW)
    connection.execute(
        "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id, reason,"
        " searched_signature, observed_at) select library_id, album_key, 'found', %s, 'musicbrainz_unresolved', 'sig',"
        " %s from library.local_albums where album_key = %s", (DISCOGS_ID, NOW + timedelta(hours=1), album_key))


def test_the_decided_musicbrainz_release_is_the_source_with_its_credit_year_and_page(monkeypatch):
    setup_url, _repository, _ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Harbour Lights', %s)", (GROUP, NOW))
        connection.execute(
            "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date,"
            " artist_credit, media, refreshed_at) values (%s, %s, 'Harbour Lights', '1999-04-02', %s::jsonb,"
            " '[]'::jsonb, %s)", (RELEASE, GROUP, '[{"name": "Amberline", "join_phrase": " & "},'
                                                  ' {"name": "Coastal Four", "join_phrase": ""}]', NOW))
        _decide(connection, "rel-cedar", "release", RELEASE)
    assert _source(setup_url, albums["cedar"]) == {
        "title": "Harbour Lights", "year": "1999", "album_artist": "Amberline & Coastal Four",
        "release_mbid": RELEASE, "discogs_release_id": None,
        "musicbrainz_url": f"https://musicbrainz.org/release/{RELEASE}", "discogs_url": None}
    # An album with no decision and no Discogs release has no source.
    assert _source(setup_url, albums["harbor"]) is None

    # Once that Discogs release is known to be this MusicBrainz release, the source names both.
    with isolatedPostgres._connect(setup_url) as connection:
        _discogs(connection, "rel-cedar")
        connection.execute("insert into integration.discogs_release_musicbrainz_releases (discogs_release_id, state,"
                           " release_mbid, how, checked_at) values (%s, 'found', %s, 'url_relation', %s)",
                           (DISCOGS_ID, RELEASE, NOW))
    source = _source(setup_url, albums["cedar"])
    assert (source["title"], source["discogs_release_id"], source["discogs_url"]) == (
        "Harbour Lights", DISCOGS_ID, f"https://www.discogs.com/release/{DISCOGS_ID}")


def test_without_a_musicbrainz_release_the_release_discogs_found_is_the_source(monkeypatch):
    setup_url, _repository, _ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _decide(connection, "rel-harbor", "unresolved")
        _discogs(connection, "rel-harbor")
    assert _source(setup_url, albums["harbor"]) == {
        "title": "Harbour Lights Collection", "year": "2004", "album_artist": "Various", "release_mbid": None,
        "discogs_release_id": DISCOGS_ID, "musicbrainz_url": None,
        "discogs_url": f"https://www.discogs.com/release/{DISCOGS_ID}"}
    # The MusicBrainz release that Discogs release is, when looked up (0446), is named too.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.discogs_release_musicbrainz_releases (discogs_release_id, state,"
                           " release_mbid, how, checked_at) values (%s, 'found', %s, 'tracks', %s)",
                           (DISCOGS_ID, RELEASE, NOW))
    source = _source(setup_url, albums["harbor"])
    assert (source["release_mbid"], source["musicbrainz_url"]) == (RELEASE, f"https://musicbrainz.org/release/{RELEASE}")
