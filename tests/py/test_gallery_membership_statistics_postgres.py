"""Gallery membership statistics (U6.3d, migration 0349), on real Postgres.

A keyed membership patch (a save, a journal drain, a watcher pass) reads only its affected albums' entries, by
``gallery_membership_album_idx``, when the membership tables have statistics. Without them every keyed lookup is
estimated at one row and the planner took the scope-wide ``gallery_membership_order_idx`` with album_key as a filter:
each patch read every entry of every scope. A full seed (``affected_album_keys`` null) therefore analyzes the three
membership tables, and a keyed patch never does.

- `test_a_full_seed_analyzes_membership_and_no_keyed_call_does` counts the analyses (``analyze_count``) around a
  real structural save and its drain, keyed patches of every kind, and one full seed.
- `test_a_keyed_patch_after_a_full_seed_reads_by_album_key_at_any_library_size` explains the function's own keyed
  statements after a full seed and counts the buffers of the whole keyed patch, flat from 2,000 to 14,673 albums
  (the production-calibration library's album count).

#242's write-footprint contract runs no ANALYZE of its own; these cases cover the plan once a full seed has given
the tables statistics, so a plan regression turns them red.
"""
from __future__ import annotations

import re
import time
from uuid import uuid4

from psycopg.types.json import Jsonb

from music_app.services import gallery_projection_postgres as gallery
from tests.e2e.support import isolatedPostgres
from tests.py.test_gallery_projection_mutations_live import gallery_inventory  # noqa: F401 (fixture)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (fixture)

MEMBERSHIP_TABLES = ("gallery_membership_headers", "gallery_membership_entries", "gallery_membership_artists")
LIBRARY_SIZES = (2_000, 14_673)
# Measured after a full seed (0349): each keyed lookup of one album read 3-8 buffers at 2,000 and 14,673 albums;
# on main, whose full seed leaves the tables unanalyzed, the widest read 66 at 2,000 and 5,638 at 14,673.
KEYED_STATEMENT_BUFFERS = 16
# Measured after a full seed (0349): the whole one-album keyed patch, on a warm session, read 62 buffers at 2,000
# albums and 70 at 14,673 (main: 159 and 4,315).
KEYED_PATCH_BUFFERS = 128
KEYED_PATCH_GROWTH = 16
_PATCH = "library.patch_gallery_membership(bigint,text,bigint,bigint,text,text,jsonb,text[],jsonb)"
_SETTLE_SECONDS = 1.2
_SETTLE_DEADLINE_SECONDS = 15.0


def _rows(count):
    """``count`` synthetic albums of four per artist, plus the patched album of its own artist."""
    from music_app.services.utils import artist_collation_key

    payloads = [{
        "artist_id": f"artist-{index // 4:05d}", "artist_name": f"Artist {index // 4:05d}",
        "album_id": 1_000_000 + index, "album_key": f"statistics album {index:05d}",
        "album_title": f"Album {index:05d}", "album_release_year": 2000,
    } for index in range(count)]
    payloads.append({"artist_id": "statistics-owner", "artist_name": "Statistics Owner", "album_id": 999_999,
                     "album_key": "statistics owner::patched album", "album_title": "Patched Album",
                     "album_release_year": 2001})
    return [{
        "artist_id": payload["artist_id"], "album_key": payload["album_key"],
        "artist_sort": [*artist_collation_key(payload["artist_name"]), *artist_collation_key(payload["artist_name"])],
        "artist_display": payload["artist_name"], "album_year": payload["album_release_year"],
        "album_sort": payload["album_title"].casefold(), "payload": payload,
    } for payload in payloads]


def _state(fixture):
    return {key: fixture.view_state.get(key) for key in ("gallery_scope", "visible_library_categories")}


def _context(fixture):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return gallery.gallery_projection_context(connection)


def _full_seed(fixture, rows):
    """Publishes the fixture's root scope from nothing (null keys), as startup or a full preparation does."""
    context = _context(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert connection.execute(
            "select library.patch_gallery_membership(%s,%s,%s,%s,%s,%s,%s,null,%s) as published",
            (context["library_id"], gallery.gallery_projection_scope_key(fixture.view_state), context["generation"],
             context["generation"], gallery.BUILDER_VERSION, uuid4().hex * 2, Jsonb(_state(fixture)), Jsonb(rows)),
        ).fetchone()["published"]


def _keyed_patch_arguments(fixture, album_key, rows):
    context = _context(fixture)
    scope_key = gallery.gallery_projection_scope_key(fixture.view_state)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        expected = connection.execute(
            "select source_generation from library.gallery_membership_headers where library_id=%s and scope_key=%s",
            (context["library_id"], scope_key)).fetchone()["source_generation"]
    return {
        "library_id": context["library_id"], "scope_key": scope_key, "expected": expected,
        "generation": context["generation"], "builder": gallery.BUILDER_VERSION, "revision": uuid4().hex * 2,
        "state": Jsonb(_state(fixture)), "keys": [album_key], "rows": Jsonb(rows),
    }


_KEYED_PATCH_SQL = """select library.patch_gallery_membership(%(library_id)s,%(scope_key)s,%(expected)s,
    %(generation)s,%(builder)s,%(revision)s,%(state)s,%(keys)s,%(rows)s) as published"""


def _keyed_patch(fixture, album_key, rows):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return connection.execute(_KEYED_PATCH_SQL, _keyed_patch_arguments(fixture, album_key, rows)
                                  ).fetchone()["published"]


def _analyses(fixture):
    """Manual analyses so far of each membership table. A backend reports its statistics when it exits or goes
    idle, so this waits until two reads a reporting interval apart agree."""
    from music_app.services.postgres_connections import close_pools

    close_pools()
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.autocommit = True

        def read():
            connection.execute("select pg_stat_clear_snapshot()")
            return {row["relname"]: int(row["analyze_count"]) for row in connection.execute(
                """select relname, analyze_count from pg_stat_user_tables
                   where schemaname = 'library' and relname = any(%s)""", (list(MEMBERSHIP_TABLES),)).fetchall()}

        deadline = time.monotonic() + _SETTLE_DEADLINE_SECONDS
        current = read()
        while True:
            time.sleep(_SETTLE_SECONDS)
            settled, current = current, read()
            if settled == current:
                return current
            assert time.monotonic() < deadline, "table statistics did not settle"


def test_a_full_seed_analyzes_membership_and_no_keyed_call_does(gallery_inventory, monkeypatch):
    from music_app.services.gallery_projection_postgres import drain_journaled_relations

    fixture = gallery_inventory
    # The drain runs below on this thread, not queued behind the save.
    monkeypatch.setattr(gallery, "_queue", lambda *_a, **_k: None)
    before = _analyses(fixture)
    assert set(before) == set(MEMBERSHIP_TABLES)

    # A structural save and the journal drain it queues: the save path a user's edit takes.
    previous = {fixture.first["path"]: fixture.first}
    renamed = {fixture.first["path"]: {**fixture.first, "album": "First Renamed"}}
    fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(previous), previous_file_entries=previous, updated_file_entries=renamed,
        changed_field_names={"album"})
    drained = drain_journaled_relations(fixture.config, connect=isolatedPostgres._connect)
    assert drained.get("updated") and not drained.get("gallery_rebuild_required"), drained
    # Keyed patches of every kind: a change, the same change again (no-op), a removal.
    rows = _rows(3)
    patched = [row for row in rows if row["album_key"] == "statistics owner::patched album"]
    for album_rows in (patched, patched, []):
        assert _keyed_patch(fixture, "statistics owner::patched album", album_rows) is True

    assert _analyses(fixture) == before, "a keyed save, drain or patch analyzed the membership tables"

    _full_seed(fixture, rows)
    seeded = _analyses(fixture)
    assert {table: seeded[table] - before[table] for table in MEMBERSHIP_TABLES} == dict.fromkeys(
        MEMBERSHIP_TABLES, 1), "a full seed analyzes each membership table once"


def _checkpoint_if_allowed(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.autocommit = True
        if connection.execute("select pg_has_role(current_user, 'pg_checkpoint', 'usage') as allowed"
                              ).fetchone()["allowed"]:
            connection.execute("checkpoint")


def _keyed_statements(connection):
    """The function's own keyed lookup of the affected albums' entries (one since 0985, which compares them with the
    patch's rows in a single statement), read from its installed definition, with
    its variables as parameters and its INTO targets dropped."""
    source = connection.execute("select prosrc from pg_proc where oid = %s::regprocedure", (_PATCH,)
                                ).fetchone()["prosrc"]
    statements = []
    for chunk in source.split(";"):
        if "album_key=any(affected_album_keys)" not in chunk:
            continue
        statement = chunk[re.search(r"\b(with \w+ as|select|delete)\b", chunk).start():]
        statement = re.sub(r"\binto\s+\w+(\s*,\s*\w+)*\s*(?=\bfrom\b|$)", " ", statement)
        for name, parameter in (("target_library_id", "%(library_id)s"), ("target_scope_key", "%(scope_key)s"),
                                ("affected_album_keys", "%(keys)s::text[]"), ("membership_rows", "%(rows)s")):
            statement = re.sub(rf"\b{name}\b", parameter, statement)
        statements.append(statement)
    return statements


def _entry_scans(node):
    found = [node] if (node.get("Relation Name") == "gallery_membership_entries"
                       and node["Node Type"].endswith("Scan")) else []
    return found + [scan for child in node.get("Plans", ()) for scan in _entry_scans(child)]


def _buffers(plan):
    return plan["Shared Hit Blocks"] + plan["Shared Read Blocks"]


def test_a_keyed_patch_after_a_full_seed_reads_by_album_key_at_any_library_size(gallery_inventory):
    fixture = gallery_inventory
    measured = {}
    for size in LIBRARY_SIZES:
        rows = _rows(size)
        _full_seed(fixture, rows)
        # A real change, so the patch deletes, inserts and recounts the album's artist, not only compares.
        patched = [{**row, "album_sort": "patched album renamed",
                    "payload": {**row["payload"], "album_title": "Patched Album Renamed"}}
                   for row in rows if row["album_key"] == "statistics owner::patched album"]
        arguments = _keyed_patch_arguments(fixture, "statistics owner::patched album", patched)
        # As the function's owner, whose rights its statements run with; every explained statement runs and is
        # rolled back, under the function's own settings.
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            statements = _keyed_statements(connection)
            assert len(statements) == 1, statements
            lookups = []
            for statement in statements:
                connection.execute("set local enable_seqscan = off")
                plan = connection.execute("explain (analyze, buffers, format json) " + statement, arguments)
                lookups.append((statement, plan.fetchone()["QUERY PLAN"][0]["Plan"]))
                connection.rollback()
            # Once unmeasured: the session's first call reads the catalogs and plans every statement.
            connection.execute(_KEYED_PATCH_SQL, arguments)
            connection.rollback()
            _checkpoint_if_allowed(fixture)
            started = time.perf_counter()
            patch = connection.execute("explain (analyze, buffers, wal, format json) " + _KEYED_PATCH_SQL,
                                       arguments).fetchone()["QUERY PLAN"][0]["Plan"]
            elapsed_ms = (time.perf_counter() - started) * 1000
            connection.rollback()
        measured[size] = _buffers(patch)
        # Full-page images after a checkpoint, on a checksummed cluster, are the pages the patch touched first,
        # hint bits included; reported, not budgeted (the buffers are).
        print(f"keyed patch after a full seed at {size} albums: buffers={measured[size]} "
              f"max_lookup_buffers={max(_buffers(plan) for _statement, plan in lookups)} "
              f"wal_fpi={patch.get('WAL FPI')} ms={elapsed_ms:.1f}")
        for statement, plan in lookups:
            scans = _entry_scans(plan)
            assert scans, f"no entry scan in {statement}"
            for scan in scans:
                assert scan.get("Index Name") == "gallery_membership_album_idx" and "album_key" in scan.get(
                    "Index Cond", ""), f"at {size} albums a keyed lookup did not read by album key: {statement}\n{scan}"
            assert _buffers(plan) <= KEYED_STATEMENT_BUFFERS, (
                f"at {size} albums a keyed lookup read {_buffers(plan)} buffers: {statement}")

    small, large = (measured[size] for size in LIBRARY_SIZES)
    assert large <= KEYED_PATCH_BUFFERS, f"a one-album keyed patch read {large} buffers at {LIBRARY_SIZES[1]} albums"
    assert large - small <= KEYED_PATCH_GROWTH, (
        f"a one-album keyed patch read {small} buffers at {LIBRARY_SIZES[0]} albums and {large} at {LIBRARY_SIZES[1]}")
