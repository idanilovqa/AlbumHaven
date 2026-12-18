"""Stored album separation parts (migration 0422) on real isolated PostgreSQL.

Each test owns its own library rows (a unique token), in the freshly prepared isolated database.
"""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services.album_separation_postgres import refresh_album_separation_parts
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

        album("Millenium", {"Millenium (Tampa)": [(n, f"Tampa {n}") for n in range(1, 10)],
                            "Millenium (Polish)": [(n, f"Polish {n}") for n in range(1, 11)]})
        album("Interleaved", {"Interleaved a": [(1, "One"), (3, "Three")], "Interleaved b": [(2, "Two"), (4, "Four")]})
        for index in range(OTHER_ALBUMS):
            album(f"Other {index:03d}", {f"Other {index:03d}": [(1, "Song")]})
    yield setup_url, library_id, root_id, albums


def _rows(connection, library_id, album_key):
    return [(row["folder"].rsplit("/", 1)[-1], row["part_index"], row["part_count"], row["decided_by"])
            for row in connection.execute("""select folder, part_index, part_count, decided_by
                from library.album_separation_parts where library_id = %s and album_key = %s order by folder""",
                (library_id, album_key)).fetchall()]


def test_only_a_separating_album_gets_rows_and_the_refresh_is_keyed_and_idempotent(library):
    setup_url, library_id, _root_id, albums = library
    millenium, interleaved = albums["Millenium"], albums["Interleaved"]
    with isolatedPostgres._connect(setup_url) as connection:
        counting = CountingConnection(connection)
        changed = refresh_album_separation_parts(counting, library_id, [millenium["id"], interleaved["id"]])
        assert counting.statements == 2  # tracks, then one write: however many albums the library holds
        assert changed == (millenium["album_key"],)
        # Parts in path order: "(Polish)" sorts before "(Tampa)"; a POSIX-style folder key keeps its case.
        assert _rows(connection, library_id, millenium["album_key"]) == [
            ("Millenium (Polish)", 0, 2, "folder_rule"), ("Millenium (Tampa)", 1, 2, "folder_rule")]
        assert _rows(connection, library_id, interleaved["album_key"]) == []
        assert refresh_album_separation_parts(connection, library_id, [millenium["id"], interleaved["id"]]) == ()
        # A batch whose albums neither separate nor had parts is one read and no write.
        idle = CountingConnection(connection)
        assert refresh_album_separation_parts(idle, library_id, [interleaved["id"]]) == ()
        assert idle.statements == 1
        assert connection.execute("select count(*) as n from library.album_separation_parts where library_id = %s",
                                  (library_id,)).fetchone()["n"] == 2


def test_an_album_that_stops_separating_loses_its_rows(library):
    setup_url, library_id, _root_id, albums = library
    millenium = albums["Millenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        refresh_album_separation_parts(connection, library_id, [millenium["id"]])
        # The Polish folder's songs are retagged to the Tampa titles: the same songs twice, one album.
        connection.execute("""update library.local_tracks set title = 'Tampa ' || track_number
            where album_id = %s and track_key like '%%Polish%%'""", (millenium["id"],))
        assert refresh_album_separation_parts(connection, library_id, [millenium["id"]]) == (millenium["album_key"],)
        assert _rows(connection, library_id, millenium["album_key"]) == []


def test_the_track_read_uses_the_album_index_not_the_library(library):
    setup_url, library_id, _root_id, albums = library
    from music_app.services.album_separation_postgres import _TRACKS_SQL
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("analyze library.local_track_files, library.local_tracks, library.local_albums")
        connection.execute("set local enable_seqscan = off")
        plan = "\n".join(str(row["QUERY PLAN"]) for row in connection.execute(
            "explain " + _TRACKS_SQL, {"library_id": library_id, "album_ids": [albums["Millenium"]["id"]]}).fetchall())
    assert "Seq Scan" not in plan, plan
