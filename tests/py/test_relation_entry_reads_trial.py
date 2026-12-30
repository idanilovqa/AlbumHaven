"""Trial, never merged: which statement reads a whole section of the relation entries, and on which plan.

Runs two tests that count those reads as they are, and after each statement asks the transaction's own statistics how
many entries it read, its triggers' reads included.
"""
from __future__ import annotations

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

from tests.py import test_edits_always_save_postgres as saves
from tests.py import test_isolated_postgres_live as live
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

TABLES = ("local_relation_projection_entries", "local_relation_compatibility_entries")
MANY, SHOWN = 240, 40
_execute = psycopg.Cursor.execute


def _ask(connection, query, params=None):
    with connection.cursor(row_factory=tuple_row) as cursor:
        _execute(cursor, query, params, prepare=False)
        return cursor.fetchall()


def _entries_read(connection):
    return dict(_ask(connection, """select relname, seq_tup_read + coalesce(idx_tup_fetch, 0)
        from pg_stat_xact_user_tables where schemaname = 'library' and relname = any(%s)""", (list(TABLES),)))


def _plan(connection, query, params):
    try:
        with connection.transaction():
            return [line for line, in _ask(connection, "explain " + query, params)]
    except psycopg.Error as error:
        return [f"no plan: {error}"]


@pytest.mark.parametrize("name", ["save", "replay"])
def test_name_the_statements_that_read_a_section_of_the_relation_entries(
        name, watcher_repair_inventory, monkeypatch, capsys):  # noqa: F811
    lines = []

    def execute(cursor, query, params=None, **options):
        connection, text = cursor.connection, query if isinstance(query, str) else None
        in_transaction = lambda: connection.info.transaction_status == TransactionStatus.INTRANS
        # Nothing is asked before a transaction's first statement: it may set the transaction's own kind.
        before = _entries_read(connection) if in_transaction() else {}
        result = _execute(cursor, query, params, **options)
        if text is None or not in_transaction() or len(lines) >= SHOWN:
            return result
        after = _entries_read(connection)
        read = {table: rows - before.get(table, 0) for table, rows in after.items() if rows - before.get(table, 0) >= MANY}
        if read:
            kept = _ask(connection, """select generic_plans, custom_plans from pg_prepared_statements
                order by prepare_time desc limit 3""")
            sizes = {key: len(value) for key, value in params.items() if isinstance(value, (list, str))} \
                if isinstance(params, dict) else [len(value) if isinstance(value, (list, str)) else value for value in params or ()]
            lines.append("\n".join([f"{read} by {' '.join(text.split())[:420]}", f"  parameters' sizes: {sizes}",
                                    f"  newest prepared statements (generic, custom plans): {kept}",
                                    *(f"    {line}" for line in _plan(connection, text, params))]))
        return result

    monkeypatch.setattr(psycopg.Cursor, "execute", execute)
    try:
        if name == "save":
            saves.test_live_a_joint_artist_save_reads_and_runs_the_same_at_three_library_sizes(
                watcher_repair_inventory, False, monkeypatch)
        else:
            live.test_live_journal_replay_of_fifteen_thousand_albums_runs_in_short_keyed_batches(
                watcher_repair_inventory, lambda *_: None)
    except AssertionError as error:
        lines.append(f"The test itself: {str(error)[:300]}")
    finally:
        monkeypatch.setattr(psycopg.Cursor, "execute", _execute)
    with capsys.disabled():
        print(f"\n{name}:\n" + "\n".join(lines).encode("ascii", "backslashreplace").decode())
    assert lines
