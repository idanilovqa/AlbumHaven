"""Stored album separation on real isolated PostgreSQL, in its order: a stored MusicBrainz release that covers the
family's tracks keeps it one album, then a Discogs release when MusicBrainz names none, and the folder rule
only when neither says anything; the folder rule reads the tracks' lengths."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from psycopg.types.json import Jsonb

from music_app.services.album_separation_postgres import refresh_album_separation_parts
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_postgres import _family, library  # noqa: F401 - fixture


def _musicbrainz_release(connection, library_id, album_key, tracks):
    group, release, now = uuid4(), uuid4(), datetime.now(timezone.utc)
    connection.execute("insert into integration.musicbrainz_release_groups (mbid,title,refreshed_at) values(%s,%s,%s)",
                       (group, "Solenium", now))
    connection.execute("""insert into integration.musicbrainz_releases (mbid,release_group_mbid,title,media,refreshed_at)
        values(%s,%s,%s,%s,%s)""", (release, group, "Solenium", Jsonb([{"position": 1, "tracks": [
            {"position": n, "title": f"Song {n}"} for n in range(1, tracks + 1)]}]), now))
    connection.execute("""insert into library.local_album_musicbrainz_releases
        (library_id,album_key,state,release_group_mbid,release_mbid,matcher_version,observed_at)
        values(%s,%s,'release',%s,%s,1,%s)""", (library_id, album_key, group, release, now))


def _discogs_release(connection, library_id, album_key, tracks):
    release, now = int(uuid4().int % 10**12) + 1, datetime.now(timezone.utc)
    connection.execute("insert into integration.discogs_releases (id,title,tracks,refreshed_at) values(%s,%s,%s,%s)",
                       (release, "Solenium", Jsonb([{"position": f"A{n}", "title": f"Song {n}"}
                                                    for n in range(1, tracks + 1)]), now))
    connection.execute("""insert into library.local_album_discogs_lookups
        (library_id,album_key,state,discogs_release_id,searched_signature,observed_at)
        values(%s,%s,'found',%s,'test',%s)""", (library_id, album_key, release, now))


def test_a_musicbrainz_release_covering_both_folders_keeps_them_one_album(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _musicbrainz_release(connection, library_id, solenium["album_key"], 19)
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"]]) == ()
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}


def test_a_musicbrainz_release_of_fewer_tracks_leaves_it_to_the_folder_rule_even_with_a_covering_discogs_one(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _musicbrainz_release(connection, library_id, solenium["album_key"], 9)
        _discogs_release(connection, library_id, solenium["album_key"], 19)
        refresh_album_separation_parts(connection, library_id, [solenium["id"]])
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]


def test_a_discogs_release_covering_both_folders_keeps_them_one_album_when_musicbrainz_names_none(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _discogs_release(connection, library_id, solenium["album_key"], 19)
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"]]) == ()
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}


def test_equal_lengths_at_every_shared_position_keep_the_folders_one_album(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("""update library.local_tracks set duration_seconds = 180 + track_number
            where album_id = %s""", (solenium["id"],))
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"]]) == ()
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}
