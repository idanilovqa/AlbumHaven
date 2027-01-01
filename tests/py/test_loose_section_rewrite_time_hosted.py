"""Evidence only, never merged: how long 0987's rewrite of the loose changes' stored section holds a large table.

Measured on a copy of the table's shape with all its indexes and checks, filled with ROWS changes: the rewrite reads
and writes every row once and builds each index again, whatever the rows hold."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_loose_tracks_live import _seeded

ROWS = 200_000
TABLE = "library.local_track_musicbrainz_corrections"
COPY = "library.loose_changes_rewrite_copy"
MIGRATION = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
             / "0987_list_undone_waiting_changes_in_the_edits_queue.sql")
OWN = {"track_id": "n", "state": "case when n % 2 = 0 then 'review' else 'certain' end",
       "decision": "(array[null, 'approved', 'undone'])[n % 3 + 1]",
       "decided_at": "case when n % 3 = 0 then null else now() end"}

pytestmark = pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="Runs on a hosted runner only.")


def test_the_rewrite_of_the_loose_changes_section_is_told_with_its_time(watcher_repair_inventory, capsys):
    fixture = watcher_repair_inventory
    _seeded(fixture, "review")
    text = MIGRATION.read_text(encoding="utf-8")
    start = text.index(f"alter table {TABLE}\n  alter column queue_section set expression")
    statement = text[start:text.index(";", start) + 1].replace(TABLE, COPY)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        columns = [row["column_name"] for row in connection.execute(
            "select column_name from information_schema.columns where table_schema = 'library'"
            " and table_name = 'local_track_musicbrainz_corrections' and is_generated = 'NEVER'"
            " order by ordinal_position").fetchall()]
        connection.execute(f"create table {COPY} (like {TABLE} including all)")
        connection.execute(
            f"insert into {COPY} ({', '.join(columns)})"
            f" select {', '.join(OWN.get(column, 'seed.' + column) for column in columns)}"
            f" from (select * from {TABLE} limit 1) seed cross join generate_series(1, %s) n", (ROWS,))
        connection.execute(f"analyze {COPY}")
        connection.commit()
        before = connection.execute(
            f"select count(*) as rows, pg_total_relation_size('{COPY}') as bytes,"
            f" (select count(*) from pg_indexes where schemaname = 'library'"
            f"  and tablename = 'loose_changes_rewrite_copy') as indexes from {COPY}").fetchone()
        started = time.perf_counter()
        connection.execute(statement)
        connection.commit()
        took = time.perf_counter() - started
        waiting = connection.execute(
            f"select count(*) as rows from {COPY} where queue_section = 'review' and decision = 'undone'").fetchone()["rows"]
    with capsys.disabled():
        print(f"\n[loose-section-rewrite] {before['rows']} changes, {before['bytes'] // 1_000_000} MB with"
              f" {before['indexes']} indexes: the rewrite took {took:.2f} s, the table locked for that long;"
              f" {waiting} undone waiting changes now stand under the waiting ones", flush=True)
    assert before["rows"] == ROWS and waiting > 0
