"""scanned_rows on a real database (audit 2026-12-09): what Postgres read, wherever the read hides.

A plan alone misses rows read inside a function; the transaction's own table statistics see them. A measured
statement runs once more in a savepoint that is rolled back, so a write is never applied twice.
"""

from __future__ import annotations

import psycopg
import pytest

from tests.py.bounded_interactions import CountingConnection, OperationCounts
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

ROWS = 2_000


@pytest.fixture
def scratch(monkeypatch):
    setup_url, _runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    with psycopg.connect(setup_url, autocommit=True) as connection:
        connection.execute("drop schema if exists scanned_rows_probe cascade")
        connection.execute("create schema scanned_rows_probe")
        connection.execute("create table scanned_rows_probe.items (id integer primary key, tag text not null)")
        connection.execute("create table scanned_rows_probe.copies (id integer primary key)")
        connection.execute(
            "insert into scanned_rows_probe.items select n, 'tag-' || (n %% 7) from generate_series(1, %s) n", (ROWS,)
        )
        connection.execute(
            "create function scanned_rows_probe.count_items() returns bigint language plpgsql as "
            "$$ begin return (select count(*) from scanned_rows_probe.items where tag <> ''); end $$"
        )
        connection.execute("analyze scanned_rows_probe.items")
        try:
            yield connection
        finally:
            connection.execute("drop schema scanned_rows_probe cascade")


def _measured(connection, statement: str, params=None) -> OperationCounts:
    counts = OperationCounts()
    CountingConnection(connection, counts, scan_rows=True).execute(statement, params)
    return counts


def test_a_keyed_read_counts_the_rows_it_read(scratch):
    counts = _measured(scratch, "select tag from scanned_rows_probe.items where id = %s", (5,))
    assert counts.scanned_rows == 1
    assert counts.unmeasured_reads == 0


def test_a_whole_table_aggregate_counts_every_row_it_read(scratch):
    counts = _measured(scratch, "select count(*) from scanned_rows_probe.items where tag <> ''")
    assert counts.scanned_rows >= ROWS


def test_rows_read_inside_a_function_are_counted(scratch):
    counts = _measured(scratch, "select scanned_rows_probe.count_items()")
    assert counts.scanned_rows >= ROWS


def test_a_write_is_measured_once_and_applied_once(scratch):
    counts = _measured(scratch, "insert into scanned_rows_probe.copies select id from scanned_rows_probe.items")
    assert counts.scanned_rows >= ROWS
    assert scratch.execute("select count(*) from scanned_rows_probe.copies").fetchone()[0] == ROWS


def test_read_by_key_names_a_table_no_index_serves_and_passes_indexed_and_one_page_reads(scratch):
    from tests.py.bounded_interactions import read_by_key

    # The planner reads all of a table this small whole; with sequential scans off it uses the primary key.
    indexed = _measured(scratch, "select tag from scanned_rows_probe.items where id between %s and %s", (5, 1500))
    one_page = _measured(scratch, "select count(*) from scanned_rows_probe.copies")
    unindexed = _measured(scratch, "select count(*) from scanned_rows_probe.items where tag = %s", ("tag-3",))
    in_function = _measured(scratch, "select scanned_rows_probe.count_items()")

    assert read_by_key("probe", 20, indexed) == []
    assert read_by_key("probe", 20, one_page) == []
    [violation] = read_by_key("probe", 20, unindexed)
    assert "a read of scanned_rows_probe.items" in violation and "still scans the table" in violation
    # The named limit: a function's own statements are not planned again; its rows still count.
    assert read_by_key("probe", 20, in_function) == [] and in_function.scanned_rows >= ROWS
