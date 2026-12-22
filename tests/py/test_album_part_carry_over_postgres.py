"""Carry-over on a split, on real isolated PostgreSQL: when an album separates, each new part takes the album's
ratings, artist identity (with its source), Rules entries and web cover with its recorded origin; a disc rating
goes only to the part holding that disc; the key's album keeps everything. It happens once: a later pass never
copies again over what the user changed or removed on a part. The one-time repair of albums separated before
carry-over copies only what a part lacks and the album held unchanged since the split, and lists the rest."""
from __future__ import annotations

from uuid import uuid4

from psycopg.types.json import Jsonb

from music_app.services.album_part_carry_over import UNPROVEN_SQL, carry_to_parts
from music_app.services.album_separation_postgres import refresh_album_separation_parts
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_postgres import _family, library  # noqa: F401 - fixture

OFF = {"MUSICBRAINZ_ENRICHMENT_ENABLED": False}
WEB_COVER = {"remote_cover_url": "https://covers.example/solenium.jpg", "remote_cover_source": "web",
             "cover_selection_origin": "inherited"}


def _account(connection):
    row = connection.execute("select id from app.accounts order by id limit 1").fetchone()
    return row["id"] if row else connection.execute(
        "insert into app.accounts (display_name) values ('Carry-over Test') returning id").fetchone()["id"]


def _choices(connection, library_id, key, account):
    connection.execute("""insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
        values (%s, %s, %s, 7, 'user')""", (account, library_id, key))
    for disc, rating in (("1", 9), ("3", 4)):  # every track is on disc 1; no part holds a disc 3
        connection.execute("""insert into app.album_disc_ratings
            (account_id, library_id, album_key, disc_key, rating, provenance) values (%s, %s, %s, %s, %s, 'user')""",
                           (account, library_id, key, disc, rating))
    mbid = uuid4()
    connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                       " values (%s, 'Avlen', now())", (mbid,))
    connection.execute("""insert into library.local_album_artist_identities
        (library_id, album_key, artist_mbid, decision_source, matcher_version) values (%s, %s, %s, 'manual', 4)""",
                       (library_id, key, mbid))
    connection.execute("insert into library.ignored_versions (library_id, version_key) values (%s, %s)",
                       (library_id, key))
    connection.execute("insert into library.manual_versions (library_id, child_key, parent_key) values (%s, %s, %s)",
                       (library_id, key, key + "-parent"))
    connection.execute("insert into library.ignored_repairs (library_id, repair_key, metadata) values (%s, %s, %s)",
                       (library_id, key + "::problem-album::missing-year", Jsonb({"album_key": key})))
    connection.execute("update library.local_albums set metadata = metadata || %s where library_id = %s"
                       " and album_key = %s", (Jsonb(WEB_COVER), library_id, key))
    return mbid


def _held(connection, library_id, key):
    one = lambda sql: [tuple(row.values()) for row in connection.execute(sql, (library_id, key)).fetchall()]
    return {
        "rating": one("select rating from app.album_ratings where library_id = %s and album_key = %s"),
        "discs": one("select disc_key, rating from app.album_disc_ratings where library_id = %s and album_key = %s"
                     " order by disc_key"),
        "identity": one("select decision_source from library.local_album_artist_identities"
                        " where library_id = %s and album_key = %s"),
        "ignored_version": one("select 1 from library.ignored_versions where library_id = %s and version_key = %s"),
        "manual_parent": one("select parent_key from library.manual_versions where library_id = %s and child_key = %s"),
        "ignored_repairs": one("select repair_key from library.ignored_repairs where library_id = %s"
                               " and metadata ->> 'album_key' = %s"),
        "cover": one("select metadata ->> 'remote_cover_url', metadata ->> 'cover_selection_origin'"
                     " from library.local_albums where library_id = %s and album_key = %s"),
    }


def _split(connection, library_id, solenium):
    refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
    family = _family(connection, library_id, solenium["album_key"])
    assert sorted(family.values()) == [9, 10]
    (part_key,) = set(family) - {solenium["album_key"]}
    return part_key


def test_every_new_part_takes_the_albums_choices_once_and_the_key_keeps_them(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        account = _account(connection)
        _choices(connection, library_id, key, account)
        before = _held(connection, library_id, key)
        part_key = _split(connection, library_id, solenium)
        assert _held(connection, library_id, key) == before, "the key's album keeps everything"
        assert _held(connection, library_id, part_key) == {
            "rating": [(7,)], "discs": [("1", 9)], "identity": [("manual",)], "ignored_version": [(1,)],
            "manual_parent": [(key + "-parent",)],
            "ignored_repairs": [(part_key + "::problem-album::missing-year",)],
            "cover": [(WEB_COVER["remote_cover_url"], "inherited")],
        }, "every part: rating, the disc it holds, the identity as manual, Rules entries, the cover with its origin"

        # The user changes the part's rating and removes its disc rating and identity: no later pass copies again.
        connection.execute("update app.album_ratings set rating = 3 where library_id = %s and album_key = %s",
                           (library_id, part_key))
        connection.execute("delete from app.album_disc_ratings where library_id = %s and album_key = %s",
                           (library_id, part_key))
        connection.execute("delete from library.local_album_artist_identities where library_id = %s"
                           " and album_key = %s", (library_id, part_key))
        changed = _held(connection, library_id, part_key)
        for _ in range(2):
            refresh_album_separation_parts(connection, library_id, [solenium["id"]], OFF)
        assert _held(connection, library_id, part_key) == changed
        assert changed["rating"] == [(3,)] and changed["discs"] == [] and changed["identity"] == []
        connection.rollback()


def test_the_repair_of_an_earlier_split_copies_only_what_is_proven_and_lists_the_rest(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    key = solenium["album_key"]
    with isolatedPostgres._connect(setup_url) as connection:
        account = _account(connection)
        _choices(connection, library_id, key, account)
        part_key = _split(connection, library_id, solenium)
        # As before carry-over: the part holds nothing of the album's, and the album's rating changed later.
        for table, column in (("app.album_ratings", "album_key"), ("app.album_disc_ratings", "album_key"),
                              ("library.local_album_artist_identities", "album_key"),
                              ("library.ignored_versions", "version_key"), ("library.manual_versions", "child_key")):
            connection.execute(f"delete from {table} where library_id = %s and {column} = %s", (library_id, part_key))
        connection.execute("update library.local_albums set first_seen_at = now() - interval '1 day'"
                           " where library_id = %s and album_key = %s", (library_id, part_key))
        connection.execute("update app.album_disc_ratings set updated_at = now() - interval '2 days'"
                           " where library_id = %s and album_key = %s", (library_id, key))
        for table in ("library.local_album_artist_identities",):
            connection.execute(f"update {table} set updated_at = now() - interval '2 days'"
                               " where library_id = %s and album_key = %s", (library_id, key))
        params = {"library_id": library_id, "base_keys": [key], "part_keys": [part_key]}
        listed = [(row["part_key"], row["kind"]) for row in connection.execute(UNPROVEN_SQL, params).fetchall()]
        assert (part_key, "album rating") in listed and (part_key, "artist identity") not in listed
        carry_to_parts(connection, library_id, [(key, part_key)], proven_only=True)
        held = _held(connection, library_id, part_key)
        assert held["rating"] == [], "the album's rating changed after the split: not copied, listed"
        assert held["discs"] == [("1", 9)] and held["identity"] == [("manual",)], "unchanged since the split: copied"
        connection.rollback()
