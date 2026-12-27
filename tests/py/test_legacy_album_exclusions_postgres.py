"""Start-up turns old album exclusions (one ``<path>::album`` rule per track) into one album rule each.

Every start once read all albums, tracks and files for it, also with no old rule stored. It now looks for old
rules first and reads only the files and albums they name.
"""
from __future__ import annotations

import contextlib

import psycopg
import pytest
from psycopg.rows import dict_row

from music_app.services import rule_state_postgres
from music_app.services.ignored_repairs import migrate_legacy_album_exclusions
from tests.py.bounded_interactions import CountingConnection, OperationCounts
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

NOTHING = {"migrated_album_count": 0, "removed_legacy_rule_count": 0, "created_album_rule_count": 0}
# Titles that are text problems: only such an album's old rules have a new form.
COMPLETE, PARTIAL, READABLE = "Complete ??", "Partial ??", "Readable"


@pytest.fixture
def library(watcher_repair_inventory):
    fixture = watcher_repair_inventory

    def seed(unrelated):
        entries = {(album, track): fixture.entry(f"Owner/{folder}/{track:02d}.flac", album=album)
                   for album, folder in ((COMPLETE, "Complete"), (PARTIAL, "Partial"), (READABLE, "Readable"))
                   for track in (1, 2)}
        fixture.seed(*entries.values(), *(fixture.entry(f"Owner/Other {index:04d}/01.flac", album=f"Other {index:04d}")
                                          for index in range(unrelated)))
        return {name: f"{entry['path']}::album" for name, entry in entries.items()}

    fixture.seed_library = seed
    return fixture


def _store(fixture, *keys):
    with psycopg.connect(fixture.setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()[0]
        connection.cursor().executemany(
            "insert into library.ignored_repairs (library_id, repair_key) values (%s, %s)",
            [(library_id, key) for key in keys])


def _stored(fixture):
    with psycopg.connect(fixture.setup_url) as connection:
        return {row[0] for row in connection.execute("select repair_key from library.ignored_repairs").fetchall()}


def _new_rule(fixture, title):
    with psycopg.connect(fixture.setup_url) as connection:
        album_key = connection.execute(
            "select album_key from library.local_albums where title = %s", (title,)).fetchone()[0]
    return f"{album_key}::problem-album::undecoded-characters"


def test_live_only_a_complete_unreadable_album_is_converted(library):
    rules = library.seed_library(0)
    other = "unrelated::problem-file::missing-year"
    kept = {rules[PARTIAL, 1], rules[READABLE, 1], rules[READABLE, 2], "X:/Gone/01.flac::album", other}
    _store(library, rules[COMPLETE, 1], rules[COMPLETE, 2], *kept)

    assert migrate_legacy_album_exclusions(library.config) == {
        "migrated_album_count": 1, "removed_legacy_rule_count": 2, "created_album_rule_count": 1}
    assert _stored(library) == kept | {_new_rule(library, COMPLETE)}


def test_live_a_stale_file_neither_counts_nor_blocks_its_album(library):
    rules = library.seed_library(0)
    with psycopg.connect(library.setup_url) as connection:
        marked = connection.execute(
            "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true') "
            "where private_path = %s returning scan_cache_stale", (rules[PARTIAL, 2].removesuffix("::album"),)).fetchall()
        assert marked == [(True,)]
    _store(library, rules[PARTIAL, 1])

    assert migrate_legacy_album_exclusions(library.config)["migrated_album_count"] == 1
    assert _stored(library) == {_new_rule(library, PARTIAL)}


def test_live_without_an_old_rule_no_album_track_or_file_is_read(library, monkeypatch):
    measured = []
    for unrelated in (2, 40):
        library.seed_library(unrelated)
        with psycopg.connect(library.setup_url) as connection:
            connection.execute("delete from library.ignored_repairs")
        _store(library, "unrelated::problem-file::missing-year")
        counts, statements = OperationCounts(), []

        @contextlib.contextmanager
        def connect(database_url):
            with psycopg.connect(database_url, row_factory=dict_row) as connection:
                yield _Recording(CountingConnection(connection, counts, scan_rows=True), statements)

        monkeypatch.setattr(rule_state_postgres, "_connect", connect)
        assert migrate_legacy_album_exclusions(library.config) == NOTHING
        assert not [sql for sql in statements if "library.local_" in sql]
        measured.append((len(statements), counts.scanned_rows))

    assert measured[0] == measured[1], "the look for old rules grew with the library"
    assert measured[0][0] == 2


class _Recording:
    def __init__(self, connection, statements):
        self._connection, self._statements = connection, statements

    def execute(self, query, params=None):
        self._statements.append(str(query))
        return self._connection.execute(query, params)
