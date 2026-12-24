"""Measurement branch only, never for main: what the two rows-read probes share."""
import os
import time
from pathlib import Path

from psycopg.rows import tuple_row

from tests.e2e.support import isolatedPostgres

# A statement that reads whole tables per row may not hold the job: it is cancelled and its case says so.
os.environ["PGOPTIONS"] = (os.environ.get("PGOPTIONS", "") + " -c statement_timeout=900000").strip()

STARTED = time.monotonic()
FOLDER = Path(__file__).resolve().parents[2] / "test-results" / "regression-gates" / "focused"  # the uploaded results


class Report:
    """Every line goes to the job's log at once and to a file in the uploaded results."""

    def __init__(self, name, capfd):
        FOLDER.mkdir(parents=True, exist_ok=True)
        self.path, self.capfd = FOLDER / f"{name}.txt", capfd

    def __call__(self, text):
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(text + "\n")
        with self.capfd.disabled():
            print(text, flush=True)


def uncountable(sql):
    """Statements that open, set up or end a transaction: a counting query beside them would change it. They read no rows."""
    return sql.lstrip().lower().startswith(("set ", "begin", "start transaction", "commit", "rollback"))


def countable(connection):
    """Counters are read also before a transaction's first statement: a backend keeps the counts of its earlier
    transactions for up to a second, and they would be booked to that statement."""
    return not connection.closed and connection.info.transaction_status in (0, 1, 2)


def spent_minutes():
    return (time.monotonic() - STARTED) / 60


def set_autovacuum(connection, enabled):
    """Off: no background analyze changes what the planner believes between two statements. Set in every case,
    because a baseline that is emptied, not replayed, keeps the earlier case's setting."""
    tables = connection.cursor(row_factory=tuple_row).execute(
        """select format('%I.%I', schemaname, tablename) from pg_tables
           where schemaname in ('library', 'app') and pg_has_role(current_user, tableowner, 'usage')""").fetchall()
    for (table,) in tables:
        connection.execute(f"alter table {table} set (autovacuum_enabled = {str(enabled).lower()})")


def believes(setup_url, tables):
    """Per table: the rows the planner assumes (-1: never analyzed), columns with statistics, background analyzes."""
    with isolatedPostgres._connect(setup_url) as connection:
        rows = connection.cursor(row_factory=tuple_row).execute(
            """select c.relname, c.reltuples::bigint,
                      (select count(*) from pg_stats s where s.schemaname = 'library' and s.tablename = c.relname),
                      coalesce(pg_stat_get_autoanalyze_count(c.oid), 0)
               from pg_class c where c.relnamespace = 'library'::regnamespace and c.relname = any(%s) order by 1""",
            ([table.removeprefix("library.") for table in tables],)).fetchall()
        version = connection.info.server_version
    return f"[server {version}] " + ", ".join(
        f"{name} {tuples} ({columns} col stats, {auto} auto)" for name, tuples, columns, auto in rows)
