"""Disc-split display rows (migration 0279) and folder siblings on real isolated PostgreSQL.

Each test owns its own library rows (a unique token), in the freshly prepared isolated database.
"""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services.album_disc_split_displays import (
    _SIBLINGS_SQL,
    disc_split_displays,
    folder_sibling_albums,
    write_disc_split_displays,
)
from tests.e2e.support import isolatedPostgres

OTHER_FOLDERS = 400  # production-calibration: many folders around the few the read is asked about


class CountingConnection:
    """Counts the statements the module sends through the wrapped connection, directly or through cursors."""

    def __init__(self, connection):
        self._connection = connection
        self.statements = 0

    def cursor(self, **kwargs):
        return _CountingCursor(self, self._connection.cursor(**kwargs))

    def execute(self, *args, **kwargs):
        self.statements += 1
        return self._connection.execute(*args, **kwargs)


class _CountingCursor:
    def __init__(self, owner: CountingConnection, cursor):
        self._owner, self._cursor = owner, cursor

    def __enter__(self):
        self._cursor.__enter__()
        return self

    def __exit__(self, *exc):
        return self._cursor.__exit__(*exc)

    def execute(self, *args, **kwargs):
        self._owner.statements += 1
        return self._cursor.execute(*args, **kwargs)


@pytest.fixture
def library():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "disc-split-" + uuid4().hex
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

        def album(name: str, *folders: str, stale: str | None = None) -> None:
            row = connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title)
                values(%s,%s,%s,%s) returning id, album_key""",
                (library_id, artist_id, f"{token}-{name}", name)).fetchone()
            albums[name] = dict(row)
            for number, folder in enumerate((*folders, *([stale] if stale else [])), start=1):
                track_id = connection.execute("""insert into library.local_tracks
                    (library_id,album_id,artist_id,track_key,title,disc_number,track_number)
                    values(%s,%s,%s,%s,%s,1,%s) returning id""",
                    (library_id, row["id"], artist_id, f"{token}-{name}-{number}", f"Song {number}",
                     number)).fetchone()["id"]
                connection.execute("""insert into library.local_track_files
                    (track_id,library_root_id,private_path,metadata) values(%s,%s,%s,%s)""",
                    (track_id, root_id, f"/{token}/{folder}/{name}-{number:02d}.flac",
                     Jsonb({"scan_cache": {"stale": number > len(folders)}})))

        album("Hazel Lane (Disc 1)", "Hazel Lane", "Hazel Lane")
        album("Hazel Lane (Disc 2)", "Hazel Lane", "Hazel Lane")
        album("Amber Cry", "Amber Cry")
        album("Elsewhere", "Elsewhere", "Hazel Lane")
        album("Gone", "Gone", stale="Hazel Lane")
        for index in range(OTHER_FOLDERS):
            album(f"Other {index:03d}", f"Other {index:03d}")
    yield setup_url, library_id, albums


def _connect(setup_url):
    return isolatedPostgres._connect(setup_url)


def _shown(albums, *names, item_id=7, title="Hazel Lane", artist="Avlen"):
    target = albums[names[0]]["id"]
    return [{"album_id": albums[name]["id"], "item_id": item_id, "target_album_id": target,
             "disc_number": number, "disc_total": len(names), "album_title": title, "album_artist": artist}
            for number, name in enumerate(names, start=1)]


def test_stale_files_do_not_make_siblings_and_the_physical_folder_index_is_used(library):
    setup_url, library_id, albums = library
    disc_one, disc_two = albums["Hazel Lane (Disc 1)"], albums["Hazel Lane (Disc 2)"]
    with _connect(setup_url) as connection:
        counting = CountingConnection(connection)
        rows = folder_sibling_albums(counting, library_id, [disc_one["id"], albums["Amber Cry"]["id"]])
        assert counting.statements == 1
        # The module's own query, with its own parameters, on analysed rows: with sequential and bitmap
        # scans off, the sibling join must reach files through a folder index, the physical-folder index
        # (0088) or the folder-key index (0448), which proves one serves this query's folder expression. The
        # 400 other folders share the root and the library, so reading by root or from the library's tracks
        # would read every file.
        connection.execute("analyze library.local_track_files, library.local_tracks, library.local_albums")
        connection.execute("set local enable_seqscan = off")
        connection.execute("set local enable_bitmapscan = off")
        plan = "\n".join(str(row["QUERY PLAN"]) for row in connection.execute(
            "explain " + _SIBLINGS_SQL,
            {"library_id": library_id, "album_ids": sorted([disc_one["id"], albums["Amber Cry"]["id"]])},
        ).fetchall())
    sibling_read = next(line for line in plan.splitlines() if "on local_track_files sibling_files" in line)
    assert any(index in sibling_read for index in (
        "local_track_files_active_physical_parent_idx", "local_track_files_folder_key_idx")), plan
    # Amber Cry shares no folder; Gone's only Hazel Lane file is stale.
    assert [(row["album_id"], row["album_key"], row["folder_album_key"]) for row in rows] == sorted([
        (disc_one["id"], disc_one["album_key"], disc_two["album_key"]),
        (disc_one["id"], disc_one["album_key"], albums["Elsewhere"]["album_key"]),
    ], key=lambda row: row[2])


def test_write_is_idempotent_and_drops_what_is_no_longer_shown(library):
    setup_url, library_id, albums = library
    names = ("Hazel Lane (Disc 1)", "Hazel Lane (Disc 2)")
    ids = [albums[name]["id"] for name in names]
    keys = [albums[name]["album_key"] for name in names]
    with _connect(setup_url) as connection:
        counting = CountingConnection(connection)
        assert write_disc_split_displays(counting, library_id, ids, _shown(albums, *names)) == tuple(sorted(keys))
        assert counting.statements == 3
        stored = disc_split_displays(connection, library_id, keys)
        assert [(row["album_key"], row["target_album_key"], row["disc_number"], row["disc_total"],
                 row["display_title"]) for row in stored] == [
            (keys[0], keys[0], 1, 2, "Hazel Lane"), (keys[1], keys[0], 2, 2, "Hazel Lane")]

        assert write_disc_split_displays(connection, library_id, ids, _shown(albums, *names)) == ()
        assert write_disc_split_displays(
            connection, library_id, ids, _shown(albums, *names, title="Hazel Lane (Deluxe)")) == tuple(sorted(keys))
        # Remove: nothing is shown any more, so both rows go and the cards follow their tags again.
        assert write_disc_split_displays(connection, library_id, ids, []) == tuple(sorted(keys))
        assert disc_split_displays(connection, library_id, keys) == []
        assert write_disc_split_displays(connection, library_id, ids, []) == ()


def test_write_touches_only_the_given_albums(library):
    setup_url, library_id, albums = library
    names = ("Hazel Lane (Disc 1)", "Hazel Lane (Disc 2)")
    with _connect(setup_url) as connection:
        write_disc_split_displays(connection, library_id, [albums[name]["id"] for name in names],
                                  _shown(albums, *names))
        other = albums["Amber Cry"]
        assert write_disc_split_displays(connection, library_id, [other["id"]], _shown(albums, *names)) == ()
        assert len(disc_split_displays(connection, library_id, [albums[name]["album_key"] for name in names])) == 2


def test_deleting_the_disc_one_album_drops_the_whole_set(library):
    setup_url, library_id, albums = library
    names = ("Hazel Lane (Disc 1)", "Hazel Lane (Disc 2)")
    keys = [albums[name]["album_key"] for name in names]
    with _connect(setup_url) as connection:
        write_disc_split_displays(connection, library_id, [albums[name]["id"] for name in names],
                                  _shown(albums, *names))
        connection.execute("delete from library.local_albums where id = %s", (albums[names[0]]["id"],))
        assert disc_split_displays(connection, library_id, keys) == []


def test_a_row_whose_target_left_the_library_is_dropped(library):
    setup_url, library_id, albums = library
    names = ("Hazel Lane (Disc 1)", "Hazel Lane (Disc 2)")
    shown = _shown(albums, *names)
    with _connect(setup_url) as connection:
        write_disc_split_displays(connection, library_id, [albums[names[1]]["id"]], shown)
        connection.execute("delete from library.local_albums where id = %s", (albums[names[0]]["id"],))
        assert write_disc_split_displays(connection, library_id, [albums[names[1]]["id"]], shown) == ()
        assert disc_split_displays(connection, library_id, [albums[names[1]]["album_key"]]) == []
