"""New entries of a GIN index wait in a list beside it, which every search reads whole. A scan brings many at once, so
its own transactions keep those lists at 64 kB, and a search beside or after a first scan does not wait for the
server's cleaner. A user's save keeps the server's limit, and no connection keeps the scan's."""
from __future__ import annotations

import psycopg
import pytest

from music_app.services import postgres_connections
from music_app.services import relation_projection_postgres as relations
from tests.e2e.support import isolatedPostgres
from tests.py import test_bulk_save_statistics_postgres as planner
from tests.py import test_cue_edit_during_a_scan_postgres as cue
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory,
)
from tests.py.test_scan_batch_writes_postgres import _entries

_SEARCH_INDEXES = """
    select indexrelid::regclass::text as name, classes.reloptions
    from pg_index join pg_class classes on classes.oid = indexrelid
    where indrelid = any(array['library.local_artists', 'library.local_albums', 'library.local_tracks',
                               'library.local_track_files']::regclass[])
      and pg_get_indexdef(indexrelid) like '%gin_trgm_ops%' order by 1"""
_LIMIT = "select current_setting('gin_pending_list_limit') as value"


def _waiting_pages(fixture):
    """The pages that waited beside each search index; counting them sorts them in."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["name"]: connection.execute(
            "select gin_clean_pending_list(%s::regclass) as pages", (row["name"],)).fetchone()["pages"]
            for row in connection.execute(_SEARCH_INDEXES).fetchall()}


def _store(fixture, entries, caller):
    for start in range(0, len(entries), 200):
        brought = dict(list(entries.items())[start:start + 200])
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries=brought, rebase_under_lock=lambda _latest, one=brought: one,
            caller=caller)


def test_live_a_scans_batches_leave_short_lists_and_a_users_save_keeps_the_servers_limit(
    watcher_repair_inventory,  # noqa: F811
):
    fixture = watcher_repair_inventory
    entries = _entries(fixture, 100)
    planner._on_tables(fixture, "set (autovacuum_enabled = false)")  # or the server's cleaner empties them first
    try:
        _waiting_pages(fixture)
        _store(fixture, entries, "scan_batch")
        _finish_live_reconciliation(fixture.config)
        after_a_scan = _waiting_pages(fixture)
        _store(fixture, {path: {**entry, "title": f"{entry['title']} again", "mtime": entry["mtime"] + 10}
                         for path, entry in entries.items()}, "tag_edit")
        _finish_live_reconciliation(fixture.config)
        after_saves = _waiting_pages(fixture)
    finally:
        planner._on_tables(fixture, "reset (autovacuum_enabled)")

    assert max(after_a_scan.values()) <= 8, after_a_scan  # 64 kB
    assert max(after_saves.values()) > 8, "a user's save sorted its entries in, which it need not wait for"


def test_live_a_scans_cue_sheets_are_stored_with_short_lists_too(watcher_repair_inventory, monkeypatch):  # noqa: F811
    """A scan stores its sheets after its batches, each in a transaction of its own. Outside a scan they keep the
    server's limit."""
    fixture, seen = watcher_repair_inventory, []
    image = cue._library_with_a_sheet(fixture)
    write = type(fixture.adapter)._write_cue_program_revision

    def writing(adapter, connection, prepared):
        seen.append(connection.execute(_LIMIT).fetchone()["value"])  # in the transaction that stores the sheet
        return write(adapter, connection, prepared)

    monkeypatch.setattr(type(fixture.adapter), "_write_cue_program_revision", writing)
    for known in ({}, None):
        fixture.adapter.reconcile_cue_sources(
            root_id="repair-main", candidates=cue._discover(fixture, image), known_sheets=known)
    assert seen == ["64kB", "4MB"]


@pytest.mark.parametrize("ending", ["commit", "rollback", "an error of the app", "an error of the server"])
def test_live_the_apps_role_may_set_the_limit_and_no_connection_keeps_it(watcher_repair_inventory, ending):  # noqa: F811
    url = watcher_repair_inventory.runtime_url

    def lease():
        return postgres_connections.pooled_connection(url, workload="waiting-list-limit")

    with lease() as connection:
        servers = connection.execute(_LIMIT).fetchone()["value"]
        session = connection.execute("select pg_backend_pid() as pid").fetchone()["pid"]
    assert servers == "4MB"

    def scan():
        with lease() as connection:
            connection.execute(relations.inventory_publication_advisory_lock_sql(caller="scan_batch"))
            assert connection.execute(_LIMIT).fetchone()["value"] == "64kB"
            if ending == "rollback":
                connection.rollback()
            elif ending == "an error of the app":
                raise LookupError("made up")
            elif ending == "an error of the server":
                connection.execute("select 1 / 0")

    if ending.startswith("an error"):
        with pytest.raises((LookupError, psycopg.errors.DivisionByZero)):
            scan()
    else:
        scan()
    with lease() as connection:
        assert connection.execute("select pg_backend_pid() as pid").fetchone()["pid"] == session, "another connection"
        assert connection.execute(_LIMIT).fetchone()["value"] == servers


def test_live_any_role_may_set_the_limit_and_no_search_index_has_its_own(watcher_repair_inventory):  # noqa: F811
    """An index's own limit would win over the transaction's; without a list (fastupdate off) there is none to limit."""
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        setting = connection.execute("select context from pg_settings where name = 'gin_pending_list_limit'").fetchone()
        indexes = connection.execute(_SEARCH_INDEXES).fetchall()
    assert setting["context"] == "user"
    assert len(indexes) == 13
    assert {row["name"]: row["reloptions"] for row in indexes if row["reloptions"]} == {}
