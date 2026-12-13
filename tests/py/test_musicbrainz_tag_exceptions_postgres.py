"""The one rule that keeps a confirmed value out of Data Correction and the Edits Queue, on real
isolated PostgreSQL (an exception covers only the confirmed value)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import (
    _apply_pre_delivery_migrations,
    _dedicated_database_urls_or_skip,
    _drop_application_schemas,
    apply_delivery_migrations,
    leave_setup_database_migrated,
)

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")

NOW = datetime(2026, 11, 22, 8, 0, tzinfo=timezone.utc)
RELEASE = "d7e8f9a0-1b2c-4d3e-8f4a-0123456789ab"


@pytest.fixture
def confirmed_album(monkeypatch):
    """One album with a confirmed album artist and a confirmed title of track 5, each also
    still stored as a correction row."""
    setup_url, _runtime = _dedicated_database_urls_or_skip(monkeypatch)
    _drop_application_schemas(setup_url)
    _apply_pre_delivery_migrations(setup_url)
    isolatedPostgres.seed_bootstrap_owner_and_library(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        apply_delivery_migrations(connection)
        library_id = connection.execute(
            "select library.libraries.id from app.bootstrap_owners join library.libraries"
            " on library.libraries.owner_account_id = app.bootstrap_owners.account_id"
            " where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'").fetchone()["id"]
        connection.execute(
            "insert into integration.musicbrainz_releases (mbid, title, refreshed_at) values (%s, 'Resolvance', %s)",
            (RELEASE, NOW))
        artist_id = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name, metadata)"
            " values (%s, 'te-artist', 'The Vela Collective', '{}'::jsonb) returning id",
            (library_id,)).fetchone()["id"]
        album_id = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, %s, 'te-album', 'Resolvance', '{}'::jsonb) returning id",
            (library_id, artist_id)).fetchone()["id"]
        track_id = connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number,"
            " metadata) values (%s, %s, %s, 'te-5', 'My Lanterns', 5, '{}'::jsonb) returning id",
            (library_id, album_id, artist_id)).fetchone()["id"]
        for field, track, number, value, remote in (
            ("album_artist", None, 0, "The Vela Collective", "Vela"),
            ("title", track_id, 5, "My Lanterns", "Harbour Lanterns"),
        ):
            connection.execute(
                "insert into library.local_album_tag_exceptions (library_id, album_key, field, local_track_id,"
                " user_value, musicbrainz_value, release_mbid, created_at)"
                " values (%s, 'te-album', %s, %s, %s, %s, %s, %s)",
                (library_id, field, track, value, remote, RELEASE, NOW))
            connection.execute(
                "insert into library.local_album_musicbrainz_correction_rows (library_id, album_key, field,"
                " disc_number, track_number, current_value, proposed_value, kind, mode)"
                " values (%s, 'te-album', %s, %s, %s, %s, %s, 'track_title', 'review')",
                (library_id, field, 1 if track else 0, number, value, remote))
        connection.commit()
    return setup_url, library_id


def _queueable(url):
    from music_app.services.musicbrainz_tag_exceptions import NOT_EXCEPTED_SQL

    with isolatedPostgres._connect(url) as connection:
        return {row["field"] for row in connection.execute(
            "select correction.field from library.local_album_musicbrainz_correction_rows correction"
            f" where {NOT_EXCEPTED_SQL}").fetchall()}


def _excepted(url, library_id, album_keys=("te-album",)):
    from music_app.services.musicbrainz_tag_exceptions import excepted_fields

    with isolatedPostgres._connect(url) as connection:
        return excepted_fields(connection, library_id, album_keys)


def test_a_confirmed_value_is_never_queueable(confirmed_album):
    url, _library_id = confirmed_album
    assert _queueable(url) == set()


def test_the_writers_last_check_names_each_confirmed_value(confirmed_album):
    url, library_id = confirmed_album
    assert _excepted(url, library_id) == {
        ("te-album", "album_artist", 0, 0, "The Vela Collective"), ("te-album", "title", 1, 5, "My Lanterns")}


def test_another_album_has_no_exception(confirmed_album):
    url, library_id = confirmed_album
    assert _excepted(url, library_id, ("te-elsewhere",)) == set()


def test_a_later_value_is_queueable_again(confirmed_album):
    url, _library_id = confirmed_album
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_album_musicbrainz_correction_rows"
                           " set current_value = 'The Vela Orchestra' where field = 'album_artist'")
        connection.commit()
    assert _queueable(url) == {"album_artist"}


def test_renumbering_keeps_a_track_exception(confirmed_album):
    url, library_id = confirmed_album
    with isolatedPostgres._connect(url) as connection:
        connection.execute("update library.local_tracks set track_number = 6 where track_key = 'te-5'")
        connection.execute("update library.local_album_musicbrainz_correction_rows"
                           " set track_number = 6 where field = 'title'")
        connection.commit()
    assert _queueable(url) == set()
    assert ("te-album", "title", 1, 6, "My Lanterns") in _excepted(url, library_id)
