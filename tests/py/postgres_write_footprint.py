"""Measures what a save, watcher pass or publication writes to Postgres.

Two numbers per measured window, read on the contract's own isolated database:

- the widest row it writes: ``pg_column_size`` of every inserted or updated row
  version, captured by statement-level ``AFTER INSERT`` / ``AFTER UPDATE``
  triggers with transition tables. The triggers are installed only by
  `WriteFootprintProbe.install`, only in the isolated database, and record into
  an unlogged table, so recording adds no WAL. A trigger sees every row
  version a statement writes, including rows a later statement of the same
  window rewrites again, and rows written by other triggers; inspecting the
  tables after the window would miss those and would have to scan whole tables
  to find them. The whole-row datum carries out-of-line (TOAST) values inline,
  still compressed, so a large JSONB value counts at its stored size.
- the WAL bytes: the difference of ``pg_current_wal_insert_lsn()`` taken on the
  probe's own connection just before and just after the window. The insert
  position is used rather than ``pg_current_wal_lsn()`` (the write position),
  which can lag behind records already inserted. The interaction commits its
  own transactions, so the window is the interaction call itself.

WAL is cluster-wide, so a WAL number means something only when nothing else
writes. `WriteFootprintProbe` therefore refuses to measure, with an
`AssertionError` (a failure, never a skip), unless all of these hold:

1. the URLs resolve through `isolatedPostgres.resolve_isolated_database_urls`
   (a loopback, password-free URL naming ``album_haven_fake_e2e`` or a strict
   ``album_haven_ci_<suffix>`` database with the matching migrator and app
   roles), and the live connection reports that same database;
2. the probe schema in that database holds the nonce this process wrote at
   install time, so the triggers and the database are this contract's own;
3. at both window edges, this process's background executors are drained
   (`quiesce_background_executors`: earlier work stays out of the window, work
   the interaction queued counts in it), and no client backend is connected to any other database
   of the cluster, no client backend in this database belongs to a role other
   than the fixture's migrator and app roles, and no autovacuum worker runs
   (the probe turns autovacuum off on the application tables and waits for a
   running worker to finish before a window opens).

A checkpoint makes the next change to each page log a full page image, which
says when the last checkpoint ran rather than what the interaction writes.
Contracts therefore run each interaction once unmeasured and then measure it
twice, keeping the smaller WAL figure; each run makes a real change.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager

from tests.e2e.support import isolatedPostgres
from tests.e2e.support.backgroundWork import quiesce_background_executors
from tests.py.bounded_interactions import WriteFootprint

PROBE_SCHEMA = "bounded_write_probe"
_APPLICATION_SCHEMAS = ("app", "integration", "library", "ops")
_AUTOVACUUM_WAIT_SECONDS = 60.0


def _install_sql() -> str:
    return f"""
        drop schema if exists {PROBE_SCHEMA} cascade;
        create schema {PROBE_SCHEMA};
        create unlogged table {PROBE_SCHEMA}.owner (nonce text primary key);
        create unlogged table {PROBE_SCHEMA}.written (
          table_name text not null,
          rows_written bigint not null,
          max_row_bytes bigint not null
        );
        create function {PROBE_SCHEMA}.record_written_rows() returns trigger
        language plpgsql security definer set search_path = pg_catalog, pg_temp as $probe$
        begin
          insert into {PROBE_SCHEMA}.written (table_name, rows_written, max_row_bytes)
          select tg_table_schema || '.' || tg_table_name, count(*), max(pg_column_size(written_rows))
          from written_rows
          having count(*) > 0;
          return null;
        end
        $probe$;
    """


class WriteFootprintProbe:
    """Owns the probe triggers in one isolated database for one contract run."""

    def __init__(self, setup_url: str, runtime_url: str):
        resolved = isolatedPostgres.resolve_isolated_database_urls(
            {
                isolatedPostgres.SETUP_DATABASE_ENV: setup_url,
                isolatedPostgres.RUNTIME_DATABASE_ENV: runtime_url,
            }
        )
        self.setup_url, self.runtime_url = resolved
        self.database_name = isolatedPostgres._database_name(setup_url)
        self.roles = {isolatedPostgres._database_role(setup_url), isolatedPostgres._database_role(runtime_url)}
        self.nonce = uuid.uuid4().hex

    def install(self) -> None:
        with isolatedPostgres._connect(self.setup_url) as connection:
            isolatedPostgres._assert_connected_role(connection, isolatedPostgres.SETUP_ROLE)
            self._assert_database(connection)
            connection.execute(_install_sql())
            connection.execute(f"insert into {PROBE_SCHEMA}.owner (nonce) values (%s)", (self.nonce,))
            tables = connection.execute(
                """
                select format('%%I.%%I', namespace.nspname, class.relname) as name,
                       class.reltoastrelid <> 0 as has_toast
                from pg_class as class
                join pg_namespace as namespace on namespace.oid = class.relnamespace
                where namespace.nspname = any(%s)
                  and class.relkind in ('r', 'p')
                  and not class.relispartition
                  and class.relpersistence = 'p'
                order by 1
                """,
                (list(_APPLICATION_SCHEMAS),),
            ).fetchall()
            for table in tables:
                name = table["name"]
                for event in ("insert", "update"):
                    connection.execute(
                        f"create trigger zz_bounded_write_probe_{event} after {event} on {name} "
                        f"referencing new table as written_rows for each statement "
                        f"execute function {PROBE_SCHEMA}.record_written_rows()"
                    )
                options = "autovacuum_enabled = false"
                if table["has_toast"]:
                    options += ", toast.autovacuum_enabled = false"
                connection.execute(f"alter table {name} set ({options})")
            connection.commit()

    def uninstall(self) -> None:
        with isolatedPostgres._connect(self.setup_url) as connection:
            connection.execute(f"drop schema if exists {PROBE_SCHEMA} cascade")
            connection.commit()

    def _assert_database(self, connection) -> None:
        current = connection.execute("select current_database() as name").fetchone()["name"]
        if str(current).casefold() != self.database_name:
            raise AssertionError(
                f"write-footprint probe refused: connected to {current!r}, not the isolated {self.database_name!r}"
            )

    def _quiet_violations(self, connection) -> list[str]:
        row = connection.execute(
            """
            select
              count(*) filter (
                where backend_type = 'client backend' and pid <> pg_backend_pid()
                  and datname is distinct from current_database()
              ) as clients_elsewhere,
              count(*) filter (
                where backend_type = 'client backend' and pid <> pg_backend_pid()
                  and datname = current_database() and not (usename = any(%s))
              ) as foreign_clients_here,
              count(*) filter (where backend_type = 'autovacuum worker') as autovacuum_workers
            from pg_stat_activity
            """,
            (sorted(self.roles),),
        ).fetchone()
        violations = []
        if row["clients_elsewhere"]:
            violations.append(f"{row['clients_elsewhere']} client backend(s) connected to another database of the cluster")
        if row["foreign_clients_here"]:
            violations.append(f"{row['foreign_clients_here']} client backend(s) of another role in {self.database_name!r}")
        if row["autovacuum_workers"]:
            violations.append(f"{row['autovacuum_workers']} autovacuum worker(s) running")
        return violations

    def _assert_own_quiet_database(self, connection, *, wait_for_autovacuum: bool) -> None:
        self._assert_database(connection)
        owner = connection.execute(f"select nonce from {PROBE_SCHEMA}.owner").fetchall()
        if [row["nonce"] for row in owner] != [self.nonce]:
            raise AssertionError(
                f"write-footprint probe refused: {self.database_name!r} does not carry this contract's probe marker"
            )
        deadline = time.monotonic() + (_AUTOVACUUM_WAIT_SECONDS if wait_for_autovacuum else 0)
        while True:
            violations = self._quiet_violations(connection)
            only_autovacuum = all("autovacuum" in item for item in violations)
            if not violations or not (only_autovacuum and time.monotonic() < deadline):
                break
            time.sleep(0.5)
        if violations:
            raise AssertionError(
                "write-footprint probe refused: WAL bytes need the contract's own isolated database "
                f"with nothing else writing; found {'; '.join(violations)}"
            )

    @contextmanager
    def _probe_connection(self):
        # Pools a previous test left open would count as other clients.
        from music_app.services.postgres_connections import close_pools

        close_pools()
        with isolatedPostgres._connect(self.setup_url) as connection:
            connection.autocommit = True
            yield connection

    def measure(self, run: Callable[[], object], *, prepare: Callable[[], object] | None = None) -> WriteFootprint:
        """Runs one interaction inside a measured window, after `prepare` (unmeasured)."""
        if prepare is not None:
            prepare()
        # Work queued earlier must not land in this window; work the run queues belongs to it.
        quiesce_background_executors()
        with self._probe_connection() as connection:
            self._assert_own_quiet_database(connection, wait_for_autovacuum=True)
            connection.execute(f"truncate {PROBE_SCHEMA}.written")
            started = connection.execute("select pg_current_wal_insert_lsn() as lsn").fetchone()["lsn"]
            run()
            quiesce_background_executors()
            ended = connection.execute(
                "select pg_wal_lsn_diff(pg_current_wal_insert_lsn(), %s)::bigint as wal_bytes", (started,)
            ).fetchone()["wal_bytes"]
            self._assert_own_quiet_database(connection, wait_for_autovacuum=False)
            widest = connection.execute(
                f"""
                select table_name, max_row_bytes,
                       sum(rows_written) over () as rows_written
                from {PROBE_SCHEMA}.written
                order by max_row_bytes desc, table_name
                limit 1
                """
            ).fetchone()
        return WriteFootprint(
            max_row_bytes=int(widest["max_row_bytes"]) if widest else 0,
            widest_table=str(widest["table_name"]) if widest else "",
            rows_written=int(widest["rows_written"]) if widest else 0,
            wal_bytes=int(ended),
        )

    def measure_settled(
        self, run: Callable[[], object], *, prepare: Callable[[], object] | None = None, repeats: int = 2,
    ) -> WriteFootprint:
        """Runs once unmeasured, then measures `repeats` runs; keeps the widest row
        and the smallest WAL figure (see the module docstring)."""
        if prepare is not None:
            prepare()
        run()
        samples = [self.measure(run, prepare=prepare) for _ in range(repeats)]
        widest = max(samples, key=lambda sample: sample.max_row_bytes)
        return WriteFootprint(
            max_row_bytes=widest.max_row_bytes,
            widest_table=widest.widest_table,
            rows_written=max(sample.rows_written for sample in samples),
            wal_bytes=min(sample.wal_bytes for sample in samples),
        )
