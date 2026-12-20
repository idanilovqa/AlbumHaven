"""Stored album separation parts (migration 0422) on real isolated PostgreSQL.

Each test owns its own library rows (a unique token), in the freshly prepared isolated database.
"""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services.album_separation_postgres import refresh_album_separation_parts
from music_app.services.empty_local_album_retirement import _CARRIED_TABLES
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_disc_split_displays_postgres import CountingConnection

OTHER_ALBUMS = 400  # production-calibration: many albums around the few the refresh is asked about


@pytest.fixture
def library():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "separation-" + uuid4().hex
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()["id"]
        root_id = connection.execute("""insert into library.library_roots
            (library_id,root_path,root_kind,is_active) values(%s,%s,'main_library',true) returning id""",
            (library_id, "/" + token)).fetchone()["id"]
        artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, token, "Avlen")).fetchone()["id"]
        albums: dict[str, dict[str, object]] = {}

        def album(name: str, folders: dict[str, list[tuple[int, str]]]) -> None:
            row = connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title)
                values(%s,%s,%s,%s) returning id, album_key""",
                (library_id, artist_id, f"{token}-{name}", name)).fetchone()
            albums[name] = dict(row)
            for folder, songs in folders.items():
                for number, title in songs:
                    track_id = connection.execute("""insert into library.local_tracks
                        (library_id,album_id,artist_id,track_key,title,disc_number,track_number)
                        values(%s,%s,%s,%s,%s,1,%s) returning id""",
                        (library_id, row["id"], artist_id, f"{token}-{name}-{folder}-{number}", title,
                         number)).fetchone()["id"]
                    connection.execute("""insert into library.local_track_files
                        (track_id,library_root_id,private_path,metadata) values(%s,%s,%s,%s)""",
                        (track_id, root_id, f"/{token}/{folder}/{number:02d}.flac", Jsonb({"scan_cache": {}})))

        album("Solenium", {"Solenium (Tampa)": [(n, f"Tampa {n}") for n in range(1, 10)],
                            "Solenium (Polish)": [(n, f"Polish {n}") for n in range(1, 11)]})
        album("Interleaved", {"Interleaved a": [(1, "One"), (3, "Three")], "Interleaved b": [(2, "Two"), (4, "Four")]})
        for index in range(OTHER_ALBUMS):
            album(f"Other {index:03d}", {f"Other {index:03d}": [(1, "Song")]})
    yield setup_url, library_id, root_id, albums


def _family(connection, library_id, base_key):
    """The base album and its part albums: key -> number of tracks."""
    return {row["album_key"]: row["tracks"] for row in connection.execute(
        """select albums.album_key, count(tracks.id) as tracks from library.local_albums albums
           left join library.local_tracks tracks on tracks.album_id = albums.id
           where albums.library_id = %s and split_part(albums.album_key, '::part::', 1) = %s
           group by albums.album_key""", (library_id, base_key)).fetchall()}


def _rows(connection, library_id, album_key):
    return [(row["folder"].rsplit("/", 1)[-1], row["part_index"], row["part_count"], row["decided_by"])
            for row in connection.execute("""select folder, part_index, part_count, decided_by
                from library.album_separation_parts where library_id = %s and album_key = %s order by folder""",
                (library_id, album_key)).fetchall()]


def test_only_a_separating_album_gets_rows_and_the_refresh_is_keyed_and_idempotent(library):
    setup_url, library_id, _root_id, albums = library
    solenium, interleaved = albums["Solenium"], albums["Interleaved"]
    with isolatedPostgres._connect(setup_url) as connection:
        counting = CountingConnection(connection)
        changed = refresh_album_separation_parts(counting, library_id, [solenium["id"], interleaved["id"]])
        # The tracks, one write, one move and the retirement check of the album the Polish tracks left: however
        # many albums the library holds.
        assert counting.statements == 3 + len(_CARRIED_TABLES) + 1
        # Tampa holds the earliest track and keeps the key; the Polish part is its own album.
        family = _family(connection, library_id, solenium["album_key"])
        (part_key,) = set(family) - {solenium["album_key"]}
        assert family == {solenium["album_key"]: 9, part_key: 10}
        assert changed == tuple(sorted((solenium["album_key"], part_key)))
        # Parts in path order: "(Polish)" sorts before "(Tampa)"; a POSIX-style folder key keeps its case.
        assert _rows(connection, library_id, solenium["album_key"]) == [
            ("Solenium (Polish)", 0, 2, "folder_rule"), ("Solenium (Tampa)", 1, 2, "folder_rule")]
        assert _rows(connection, library_id, interleaved["album_key"]) == []
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"], interleaved["id"]]) == ()
        # A batch whose albums neither separate nor had parts is one read and no write.
        idle = CountingConnection(connection)
        assert refresh_album_separation_parts(idle, library_id, [interleaved["id"]]) == ()
        assert idle.statements == 1
        assert connection.execute("select count(*) as n from library.album_separation_parts where library_id = %s",
                                  (library_id,)).fetchone()["n"] == 2


def test_an_album_that_stops_separating_loses_its_rows(library):
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        refresh_album_separation_parts(connection, library_id, [solenium["id"]])
        (part_key,) = set(_family(connection, library_id, solenium["album_key"])) - {solenium["album_key"]}
        # The Polish folder's songs, now on their part album, are retagged to the Tampa titles: the same songs
        # twice, one album. The refresh reads the family through the base album alone.
        connection.execute("""update library.local_tracks set title = 'Tampa ' || track_number
            where track_key like %s""", (f"{solenium['album_key']}-Solenium (Polish)-%",))
        assert refresh_album_separation_parts(connection, library_id, [solenium["id"]]) == tuple(
            sorted((solenium["album_key"], part_key)))
        assert _rows(connection, library_id, solenium["album_key"]) == []
        # Every track is back on the key and the emptied part album is retired.
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}


def test_the_track_read_uses_the_album_index_not_the_library(library):
    setup_url, library_id, _root_id, albums = library
    from music_app.services.album_separation_postgres import _TRACKS_SQL
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("analyze library.local_track_files, library.local_tracks, library.local_albums")
        connection.execute("set local enable_seqscan = off")
        plan = "\n".join(str(row["QUERY PLAN"]) for row in connection.execute(
            "explain " + _TRACKS_SQL, {"library_id": library_id, "album_ids": [albums["Solenium"]["id"]]}).fetchall())
    assert "Seq Scan" not in plan, plan


def _family_track(track_id, folder, current_key, album_id, number, title):
    return {"album_key": "a::solenium", "current_key": current_key, "album_id": album_id, "track_id": track_id,
            "folder": folder, "disc_number": 1, "track_number": number, "title": title, "stored": False}


def test_the_part_with_the_keys_earliest_track_keeps_the_key_and_every_other_part_gets_a_digest_key():
    from music_app.services.album_separation_postgres import _part_moves, part_album_key

    tracks = [
        _family_track(10, "1/tampa", "a::solenium", 5, 1, "Tampa one"),
        *(_family_track(20 + n, "1/polish", "a::solenium", 5, n, f"Polish {n}") for n in (1, 2, 3)),
    ]
    decided = {"album_keys": ["a::solenium"] * 2, "folders": ["1/polish", "1/tampa"], "indexes": [0, 1],
               "counts": [2, 2]}
    part = part_album_key("a::solenium", "1/polish")
    assert part.startswith("a::solenium::part::") and "polish" not in part
    assert _part_moves({"a::solenium": tracks}, decided) == [(21, part, 5, None), (22, part, 5, None), (23, part, 5, None)]


def test_a_family_that_is_one_album_again_moves_its_part_tracks_back_to_the_key():
    from music_app.services.album_separation_postgres import _part_moves, part_album_key

    part = part_album_key("a::solenium", "1/polish")
    tracks = [_family_track(10, "1/tampa", "a::solenium", 5, 1, "Tampa one"),
              _family_track(21, "1/polish", part, 6, 1, "Tampa one")]
    empty = {"album_keys": [], "folders": [], "indexes": [], "counts": []}
    assert _part_moves({"a::solenium": tracks}, empty) == [(21, "a::solenium", 6, 5)]


def test_an_album_whose_parts_are_already_in_place_moves_nothing():
    from music_app.services.album_separation_postgres import _part_moves, part_album_key

    part = part_album_key("a::solenium", "1/polish")
    tracks = [_family_track(10, "1/tampa", "a::solenium", 5, 1, "Tampa one"),
              _family_track(21, "1/polish", part, 6, 1, "Polish one")]
    decided = {"album_keys": ["a::solenium"] * 2, "folders": ["1/polish", "1/tampa"], "indexes": [0, 1],
               "counts": [2, 2]}
    assert _part_moves({"a::solenium": tracks}, decided) == []
    assert _part_moves({"a::solenium": tracks[:1]}, {"album_keys": [], "folders": [], "indexes": [], "counts": []}) == []
