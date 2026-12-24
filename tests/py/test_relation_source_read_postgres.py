"""The relation source read pairs no album with another's locations, however little the planner knows of the tables.

A library's first full scan reads its relation source rows in the transaction that wrote them, so no table has
statistics. The read then compared every album with every location: over 170 s at 15,000 albums.
"""
from __future__ import annotations

import pytest

from music_app.services import relation_projection_postgres as relations
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

SMALL, LARGE = 50, 1_000
FULL = relations.load_relation_source_rows_sql()
SCOPED = relations._relation_source_rows_sql(scoped=True)


@pytest.fixture
def connection(monkeypatch):
    """One transaction that is never committed: what it writes has no statistics, as in a first full scan."""
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    with isolatedPostgres._connect(runtime_url) as connection:
        yield connection
        connection.rollback()


class _Library:
    def __init__(self, connection):
        self._connection = connection
        self.id = self._one("select id from library.libraries where name = 'Local Library' and library_kind = 'local'")

    def _one(self, sql, *parameters):
        return next(iter(self._connection.execute(sql, parameters).fetchone().values()))

    def root(self, path, *, active=True):
        return self._one(
            """insert into library.library_roots (library_id, root_path, root_kind, is_active)
               values (%s, %s, 'main_library', %s) returning id""", self.id, path, active)

    def artist(self, name):
        return self._one(
            """insert into library.local_artists (library_id, artist_key, name, sort_name)
               values (%s, %s, %s, %s) returning id""", self.id, name.lower(), name, name)

    def album(self, title, owner, metadata="{}"):
        return self._one(
            """insert into library.local_albums (library_id, artist_id, album_key, title, metadata)
               values (%s, %s, %s, %s, %s::jsonb) returning id""", self.id, owner, title.lower(), title, metadata)

    def credit(self, album, artist, kind, metadata="{}"):
        self._connection.execute(
            """insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind, metadata)
               values (%s, %s, %s, %s, %s::jsonb)""", (self.id, album, artist, kind, metadata))

    def file(self, album, artist, root, root_path, relative, *, stale=False, known_relative=True):
        path = f"{root_path}\\{relative}"
        track = self._one(
            """insert into library.local_tracks (library_id, album_id, artist_id, track_key, title)
               values (%s, %s, %s, %s, 'Song') returning id""", self.id, album, artist, path)
        return self._one(
            """insert into library.local_track_files (track_id, library_root_id, private_path, relative_path, metadata)
               values (%s, %s, %s, %s, jsonb_build_object('scan_cache', jsonb_build_object('stale', %s::boolean)))
               returning id""", track, root, path, relative if known_relative else None, stale)


def _write_albums(connection, albums: int) -> None:
    """``albums`` albums of one file each, with their owner's credit, ten an artist."""
    library = _Library(connection)
    parameters = {"library_id": library.id, "last": albums - 1, "root_id": library.root("C:\\Music")}
    for statement in (
        """insert into library.local_artists (library_id, artist_key, name, sort_name)
           select %(library_id)s, 'artist ' || n, 'Artist ' || n, 'Artist ' || n from generate_series(0, %(last)s / 10) n""",
        """insert into library.local_albums (library_id, artist_id, album_key, title)
           select %(library_id)s, artists.id, 'album ' || n, 'Album ' || n from generate_series(0, %(last)s) n
           join library.local_artists artists on artists.library_id = %(library_id)s and artists.artist_key = 'artist ' || n / 10""",
        """insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)
           select library_id, id, artist_id, 'owner' from library.local_albums where library_id = %(library_id)s""",
        """insert into library.local_tracks (library_id, album_id, artist_id, track_key, title)
           select library_id, id, artist_id, album_key, 'Song' from library.local_albums where library_id = %(library_id)s""",
        """insert into library.local_track_files (track_id, library_root_id, private_path, relative_path)
           select id, %(root_id)s, 'C:\\Music\\' || track_key || '\\01.flac', track_key || '\\01.flac'
           from library.local_tracks where library_id = %(library_id)s""",
    ):
        connection.execute(statement, parameters)
    analyzed = connection.execute(
        """select relname from pg_class where reltuples >= 0 and oid in ('library.local_artists'::regclass,
             'library.local_albums'::regclass, 'library.local_album_featured_artists'::regclass,
             'library.local_tracks'::regclass, 'library.local_track_files'::regclass)""").fetchall()
    assert analyzed == [], "a table was analyzed: this no longer shows a first scan"


def _nodes(node: dict) -> list[dict]:
    return [node, *(found for child in node.get("Plans", ()) for found in _nodes(child))]


def _read_work(connection, sql: str, albums: int) -> dict[str, int]:
    """The most often the read goes through one of its own results, and the row pairs its joins threw away."""
    _write_albums(connection, albums)
    ids = [row["id"] for row in connection.execute("select id from library.local_albums").fetchall()]
    plan = connection.execute(
        "explain (analyze, timing off, format json) " + sql, {"album_ids": ids}).fetchone()["QUERY PLAN"][0]["Plan"]
    connection.rollback()
    nodes = _nodes(plan)
    assert plan["Actual Rows"] == 2 * albums
    return {"passes": max(node["Actual Loops"] for node in nodes if node["Node Type"] == "CTE Scan"),
            "discarded_pairs": sum(round(node.get("Rows Removed by Join Filter", 0) * node["Actual Loops"]) for node in nodes)}


@pytest.mark.parametrize("sql", [FULL, SCOPED], ids=["library", "all-albums-by-id"])
def test_live_the_relation_source_read_passes_once_over_its_results_without_planner_statistics(connection, sql):
    assert _read_work(connection, sql, SMALL) == {"passes": 1, "discarded_pairs": 0}
    assert _read_work(connection, sql, LARGE) == {"passes": 1, "discarded_pairs": 0}


def _awkward_library(connection) -> dict[str, int]:
    """An album in several folders and roots, and every fact the rows carry in more than one form."""
    library = _Library(connection)
    music, extra, gone = library.root("C:\\Music"), library.root("D:\\Soundtracks\\"), library.root("E:\\Gone", active=False)
    ann, bob, cid = (library.artist(name) for name in ("Ann", "Bob", "Cid"))
    files = {}
    solo = library.album("Solo", ann)  # one artist on every track, in two folders of one root and one of another
    files["solo cd2"] = library.file(solo, ann, music, "C:\\Music", "Ann\\Solo\\CD2\\01.flac")
    library.file(solo, ann, music, "C:\\Music", "Ann\\Solo\\CD2\\02.flac")
    files["solo cd1"] = library.file(solo, ann, music, "C:\\Music", "Ann\\Solo\\CD1\\01.flac")
    files["solo copy"] = library.file(solo, ann, extra, "D:\\Soundtracks", "Solo\\01.flac")
    library.credit(solo, ann, "owner")
    library.credit(solo, bob, "featured_member", '{"relation_evidence_kind": "member_tag"}')
    mixed = library.album("Mixed", bob, '{"album_artist": "Bob & Co", "is_compilation": "YES", "relation_evidence_kind": "album_tag"}')
    files["mixed"] = library.file(mixed, bob, music, "C:\\Music", "Bob\\Mixed\\01.flac")
    library.file(mixed, cid, music, "C:\\Music", "Bob\\Mixed\\02.flac")
    library.credit(mixed, bob, "owner")
    library.credit(mixed, cid, "featured_track_artist")
    partial = library.album("Partial", cid)  # one artist, but not on every track
    files["partial"] = library.file(partial, cid, music, "C:\\Music", "OST\\Partial\\01.flac")
    library.file(partial, None, music, "C:\\Music", "OST\\Partial\\02.flac")
    library.credit(partial, cid, "owner")
    # No relative path: the soundtrack folder shows only in the private one. No owner and no credit.
    unowned = library.album("Unowned", None)
    files["unowned"] = library.file(unowned, ann, music, "C:\\Music", "Soundtrack\\Unowned\\01.flac", known_relative=False)
    hidden = library.album("Hidden", ann)  # neither a missing file nor one of an inactive root is live
    library.file(hidden, ann, music, "C:\\Music", "Ann\\Hidden\\01.flac", stale=True)
    library.file(hidden, ann, gone, "E:\\Gone", "Ann\\Hidden\\02.flac")
    library.credit(hidden, ann, "owner")
    library.file(None, ann, music, "C:\\Music", "Loose\\01.flac")
    return files


def _read(connection, sql: str) -> list[tuple]:
    ids = [row["id"] for row in connection.execute("select id from library.local_albums").fetchall()]
    names = {row["id"]: row["title"] for row in connection.execute("select id, title from library.local_albums").fetchall()}
    return [(names[row["album_id"]], row["track_file_id"], row["owner_artist_name"], row["album_artist"],
             row["album_is_compilation"], row["member_artist_name"], row["featured_kind"],
             row["member_artist_is_album_wide_track_artist"], row["relation_evidence_kind"])
            for row in connection.execute(sql, {"album_ids": ids}).fetchall()]


@pytest.mark.parametrize("sql", [FULL, SCOPED], ids=["library", "all-albums-by-id"])
def test_live_the_relation_source_read_returns_each_album_in_each_folder_and_its_credits(connection, sql):
    file = _awkward_library(connection)

    rows = _read(connection, sql)

    solo = [("solo cd1", ""), ("solo cd2", ""), ("solo copy", "soundtrack_root")]
    # The read promises no order, and the relation views do not depend on one.
    assert sorted(rows, key=repr) == sorted([
        *(("Solo", file[name], "Ann", "Ann", False, None, None, False, evidence) for name, evidence in solo),
        ("Mixed", file["mixed"], "Bob", "Bob & Co", True, None, None, False, "album_tag"),
        ("Partial", file["partial"], "Cid", "Cid", False, None, None, False, "soundtrack_root"),
        ("Unowned", file["unowned"], None, None, False, None, None, False, "soundtrack_root"),
        *(row for name, _evidence in solo for row in (
            ("Solo", file[name], "Ann", "Ann", False, "Ann", "owner", True, ""),
            ("Solo", file[name], "Ann", "Ann", False, "Bob", "featured_member", False, "member_tag"))),
        ("Mixed", file["mixed"], "Bob", "Bob & Co", True, "Bob", "owner", False, "album_tag"),
        ("Mixed", file["mixed"], "Bob", "Bob & Co", True, "Cid", "featured_track_artist", False, "album_tag"),
        ("Partial", file["partial"], "Cid", "Cid", False, "Cid", "owner", False, ""),
    ], key=repr)
