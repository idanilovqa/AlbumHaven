"""Trial only, never merged: the same scan batch through the code before the change and after it leaves the same rows in
every library table. Each batch runs in a transaction of its own that is rolled back, so both start from one state."""
from __future__ import annotations

import json
import re

import pytest

from music_app.services import scan_cache_persistence as new
from tests.e2e.support import isolatedPostgres
from tests.py import old_scan_cache_persistence as old
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_scan_batch_writes_postgres import _entries

NOW = re.compile(r"20\d\d-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?(\+00(:?00)?|Z)?")


class _RolledBack:
    def __init__(self, url):
        self.connection = isolatedPostgres._connect(url)
        self.connection.commit = lambda: None

    def __call__(self, *_arguments, **_options):
        return self

    def __enter__(self):
        return self.connection

    def __exit__(self, *_error):
        return None


def _tables(connection):
    return [row["name"] for row in connection.execute(
        "select c.relname as name from pg_class c join pg_namespace n on n.oid = c.relnamespace"
        " where n.nspname = 'library' and c.relkind = 'r' order by 1").fetchall()]


def _dump(connection, tables, known):
    """Every row as text. A time the batch itself wrote reads NOW: one that stood there before keeps its value.

    A new file row gets its number in the order the server's join returns the rows, and that order changes with the
    number of rows sent. So a file's number reads as its path, wherever a table names it."""
    paths = {row["id"]: row["private_path"] for row in connection.execute(
        "select id, private_path from library.local_track_files").fetchall()}

    def named(value, key=""):
        if isinstance(value, dict):
            return {name: named(one, name) for name, one in value.items()}
        if isinstance(value, list):
            return [named(one, key) for one in value]
        return paths.get(value, value) if key.endswith(("file_id", "file_ids")) and isinstance(value, int) else value

    dump = {}
    for table in tables:
        rows = []
        for row in connection.execute(f'select to_jsonb(one) as row from library."{table}" one').fetchall():
            kept = named({key: value for key, value in row["row"].items() if "xid" not in key})
            if table == "local_track_files":
                kept["id"] = paths[kept["id"]]
            text = json.dumps(kept, sort_keys=True)
            rows.append(NOW.sub(lambda found: found[0] if found[0] in known else "NOW", text))
        dump[table] = sorted(rows)
    return dump


def _sequences(url):
    with isolatedPostgres._connect(url) as connection:
        return {row["name"]: row["last"] for row in connection.execute(
            "select quote_ident(schemaname) || '.' || quote_ident(sequencename) as name, last_value as last"
            " from pg_sequences where schemaname in ('library', 'app')").fetchall()}


def _put_back(url, sequences):
    with isolatedPostgres._connect(url) as connection:
        for name, last in sequences.items():
            connection.execute("select setval(%s::regclass, %s, %s)", (name, last or 1, last is not None))
        connection.commit()


def _retitled(entries):
    for entry in entries.values():
        if entry["track_number"] == 1:
            entry.update(title="Changed", mtime=entry["mtime"] + 5)


def _nothing(_entries):
    pass


def _guests(entries):
    for entry in entries.values():
        if entry["track_number"] in (3, 4):
            entry.update(artist=f"{entry['artist']} feat. Guest {entry['track_number']}", mtime=entry["mtime"] + 5)


def _regrouped(entries):
    for entry in entries.values():
        if entry["album"] in ("Album 001", "Album 002"):
            entry.update(album="Album Together", mtime=entry["mtime"] + 5)
        if entry["album"] == "Album 003":
            entry.update(album_artist="Another Artist", mtime=entry["mtime"] + 5)


def _dated(entries):
    for entry in entries.values():
        if entry["album"] in ("Album 004", "Album 005"):
            entry.update(year=1999, genre="Jazz", mtime=entry["mtime"] + 5)


def _one_artist_two_ways(entries):
    """Two albums bring one new artist, written differently: which of them names it must not change."""
    for entry in entries.values():
        if entry["album"] in ("Album 006", "Album 007"):
            name = "New Name" if entry["album"] == "Album 006" else "NEW NAME"
            entry.update(artist=name, album_artist=name, mtime=entry["mtime"] + 5)


CASES = {"one artist written two ways": _one_artist_two_ways, "a title an album": _retitled, "nothing differs": _nothing, "guest artists": _guests,
         "albums joined and moved to an artist": _regrouped, "years": _dated}


@pytest.mark.parametrize("state", ["as seeded", "songs missing", "new albums"])
@pytest.mark.parametrize("name", sorted(CASES))
def test_same_rows(watcher_repair_inventory, name, state):  # noqa: F811
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 24)
    album = lambda entry: int(entry["album"].split()[1])  # noqa: E731
    fixture.seed(*(entry for entry in entries.values() if state != "new albums" or album(entry) >= 3))
    if state == "songs missing":
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries={},
            deleted_paths=tuple(path for path, entry in entries.items() if album(entry) in (2, 5) and entry["track_number"] < 4))
    brought = {path: dict(entry) for path, entry in entries.items() if album(entry) < 12}
    CASES[name](brought)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        tables = _tables(connection)
        known = {found[0] for table in tables for row in connection.execute(
            f'select to_jsonb(one)::text as text from library."{table}" one').fetchall() for found in NOW.finditer(row["text"])}
    sequences = _sequences(fixture.setup_url)
    found = {}
    for which, module in (("old", old), ("new", new), ("old again", old)):
        session = _RolledBack(fixture.runtime_url)
        try:
            result = module.PostgresScanCacheAdapter(fixture.config, connect=session).persist_targeted_inventory_mutation(
                root_id="repair-main", active_file_entries=brought, rebase_under_lock=lambda _latest: brought, caller="scan_batch")
            session.connection.execute("set constraints all immediate")
            found[which] = (json.dumps(result, sort_keys=True, default=str), _dump(session.connection, tables, known))
        finally:
            session.connection.rollback()
            session.connection.close()
            _put_back(fixture.setup_url, sequences)
    assert found["old"] == found["old again"], "the comparison itself must be steady"
    assert found["new"][0] == found["old"][0]
    for table in tables:
        assert found["new"][1][table] == found["old"][1][table], table
    print(f"[old-new] {name}, {state}: {sum(map(len, found['old'][1].values()))} rows in {len(tables)} tables are the same")
