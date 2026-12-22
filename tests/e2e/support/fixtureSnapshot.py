"""Puts a seeded isolated database and its generated files back as they were captured (P9-CI-057).

The Phase 7 harness seeds its fixture once per server and then resets it before every test. Seeding
again empties every application table (a truncation creates new files for each table and index) and
runs the inventory writers over the same rows. A snapshot restore writes only what the last test
changed, and then proves the result: every application table's row count and checksum must equal the
capture. A restore that cannot prove it raises SnapshotMismatch, naming the table, and the caller seeds
from scratch and reports it (ResetReport), so a slow path never goes unnoticed.

The captured rows live in their own schema of the same isolated database, which only the setup role
can read. No app may be running during a capture or a restore.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
from typing import Any

from isolatedPostgres import SETUP_ROLE, _APPLICATION_SCHEMAS, _assert_connected_role, _connect

SNAPSHOT_SCHEMA = "e2e_fixture_snapshot"
# A trigger fired by one table's repair can write another table; a second pass repairs that.
_MAX_PASSES = 3

_TABLES_SQL = """
select c.oid::bigint as oid, n.nspname as schema_name, c.relname as table_name,
       coalesce(array_agg(distinct a.attname) filter (where k.indrelid is not null), '{}') as key_columns,
       coalesce((select array_agg(distinct fk.confrelid::bigint) from pg_catalog.pg_constraint fk
                 where fk.conrelid = c.oid and fk.contype = 'f' and fk.confrelid <> c.oid), '{}') as parents
from pg_catalog.pg_class c
join pg_catalog.pg_namespace n on n.oid = c.relnamespace
left join pg_catalog.pg_index k on k.indrelid = c.oid and k.indisprimary
left join pg_catalog.pg_attribute a on a.attrelid = c.oid and a.attnum = any(k.indkey)
where c.relkind = 'r' and n.nspname = any(%s)
group by c.oid, n.nspname, c.relname
order by n.nspname, c.relname
"""

_SEQUENCES_SQL = """
select c.oid::regclass::text as name, pg_catalog.pg_sequence_last_value(c.oid) as last_value, q.seqstart as start
from pg_catalog.pg_class c
join pg_catalog.pg_namespace n on n.oid = c.relnamespace
join pg_catalog.pg_sequence q on q.seqrelid = c.oid
where n.nspname = any(%s)
order by 1
"""


class SnapshotMismatch(RuntimeError):
    """The restored fixture is not provably the captured one."""


class ResetReport:
    """Counts the resets that had to seed from scratch. Each one is reported when it happens, in the log and
    in the CI job summary: Playwright kills the harness when its suite ends, so nothing can be written then."""

    def __init__(self) -> None:
        self.resets = 0
        self.reseeds = 0

    def restored(self) -> None:
        self.resets += 1

    def reseeded(self, reason: str) -> None:
        self.resets += 1
        self.reseeds += 1
        line = f"Fixture reset fallback {self.reseeds} (reset {self.resets}): seeded from scratch because {reason}"
        print(line, flush=True)
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as summary:
                summary.write(f"- {line}\n")


class DatabaseSnapshot:
    def __init__(self, setup_database_url: str) -> None:
        self._url = setup_database_url
        self._tables: list[dict[str, Any]] = []
        self._checksums: dict[int, str] = {}
        self._sequences: dict[str, int | None] = {}
        self._step = ""  # what a restore is working on, for the reason a failed one gives

    def capture(self) -> None:
        from psycopg import sql

        with _connect(self._url) as connection:
            _prepare(connection)
            connection.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(SNAPSHOT_SCHEMA)))
            connection.execute(sql.SQL("create schema {}").format(sql.Identifier(SNAPSHOT_SCHEMA)))
            self._tables = _parents_first(connection.execute(_TABLES_SQL, (list(_APPLICATION_SCHEMAS),)).fetchall())
            for table in self._tables:
                connection.execute(
                    sql.SQL("create unlogged table {} as table {}").format(_saved(table), _live(table))
                )
            self._checksums = _checksums(connection, self._tables)
            self._sequences = _sequences(connection)

    def restore(self) -> int:
        """Returns how many tables the last test had changed."""
        import psycopg

        self._step = "the database connection"
        try:
            return self._restore()
        except psycopg.Error as error:
            raise SnapshotMismatch(f"{self._step} failed with {type(error).__name__}") from error

    def _restore(self) -> int:
        with _connect(self._url) as connection:
            _prepare(connection)
            touched: set[int] = set()
            for _ in range(_MAX_PASSES):
                self._step = "the table checksums"
                current = _checksums(connection, self._tables)
                changed = [table for table in self._tables if current[table["oid"]] != self._checksums[table["oid"]]]
                if not changed:
                    break
                touched.update(table["oid"] for table in changed)
                for table in reversed(changed):
                    self._step = _name(table)
                    _delete_extra_rows(connection, table)
                for table in changed:
                    self._step = _name(table)
                    _insert_missing_rows(connection, table)
                    _revert_changed_rows(connection, table)
            else:
                current = _checksums(connection, self._tables)
                left = [_name(table) for table in self._tables
                        if current[table["oid"]] != self._checksums[table["oid"]]]
                if left:
                    raise SnapshotMismatch(f"{', '.join(left)} still differed after {_MAX_PASSES} passes")
            self._step = "the sequences"
            self._restore_sequences(connection)
            self._step = "the commit"
        self._step = "the vacuum"
        self._vacuum(touched)
        return len(touched)

    def _restore_sequences(self, connection: Any) -> None:
        current = connection.execute(_SEQUENCES_SQL, (list(_APPLICATION_SCHEMAS),)).fetchall()
        other = {row["name"] for row in current} ^ set(self._sequences)
        if other:
            raise SnapshotMismatch(f"sequences were added or removed: {', '.join(sorted(other))}")
        for row in current:
            captured = self._sequences[row["name"]]
            if row["last_value"] != captured:
                connection.execute(
                    "select pg_catalog.setval(%s::regclass, %s, %s)",
                    (row["name"], row["start"] if captured is None else captured, captured is not None),
                )

    def _vacuum(self, touched: set[int]) -> None:
        """Removes the rows the restore replaced, so a table never grows from test to test."""
        import psycopg
        from psycopg import sql

        tables = [_live(table) for table in self._tables if table["oid"] in touched]
        if tables:
            with psycopg.connect(self._url, autocommit=True) as connection:
                connection.execute(sql.SQL("vacuum {}").format(sql.SQL(", ").join(tables)))


def _prepare(connection: Any) -> None:
    _assert_connected_role(connection, SETUP_ROLE)
    # The checksum covers a row's text, which these settings shape.
    connection.execute("set local time zone 'UTC'")
    connection.execute("set local extra_float_digits = 3")
    # A reset is not a library change (isolatedPostgres._empty_owned_tables_to_baseline).
    connection.execute("select set_config('album_haven.suppress_change_events', 'on', true)")


def _name(table: dict[str, Any]) -> str:
    return f"{table['schema_name']}.{table['table_name']}"


def _live(table: dict[str, Any]) -> Any:
    from psycopg import sql

    return sql.Identifier(table["schema_name"], table["table_name"])


def _saved(table: dict[str, Any]) -> Any:
    from psycopg import sql

    return sql.Identifier(SNAPSHOT_SCHEMA, str(table["oid"]))


def _parents_first(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Foreign-key order. Tables in a cycle come last: only a proven checksum accepts their repair."""
    pending = {table["oid"]: table for table in tables}
    ordered: list[dict[str, Any]] = []
    while pending:
        ready = [table for table in pending.values() if not pending.keys() & set(table["parents"])]
        for table in ready or list(pending.values()):
            ordered.append(pending.pop(table["oid"]))
    return ordered


def _checksums(connection: Any, tables: list[dict[str, Any]]) -> dict[int, str]:
    from psycopg import sql

    parts = [
        sql.SQL("select {}::bigint as oid, count(*) || ':' || "
                "coalesce(sum(pg_catalog.hashtextextended(t::text, 0)), 0) as checksum from {} t").format(
            sql.Literal(table["oid"]), _live(table))
        for table in tables
    ]
    return {row["oid"]: row["checksum"] for row in connection.execute(sql.SQL(" union all ").join(parts)).fetchall()}


def _sequences(connection: Any) -> dict[str, int | None]:
    return {row["name"]: row["last_value"]
            for row in connection.execute(_SEQUENCES_SQL, (list(_APPLICATION_SCHEMAS),)).fetchall()}


def _same_row(table: dict[str, Any]) -> Any:
    """How a live row finds its captured one: by primary key, or by its whole text without one."""
    from psycopg import sql

    if not table["key_columns"]:
        return sql.SQL("live::text = saved::text")
    return sql.SQL(" and ").join(
        sql.SQL("live.{0} = saved.{0}").format(sql.Identifier(column)) for column in table["key_columns"]
    )


def _delete_extra_rows(connection: Any, table: dict[str, Any]) -> None:
    from psycopg import sql

    connection.execute(
        sql.SQL("delete from {} live where not exists (select 1 from {} saved where {})").format(
            _live(table), _saved(table), _same_row(table))
    )


def _writable_columns(connection: Any, table: dict[str, Any]) -> list[str]:
    return [row["attname"] for row in connection.execute(
        "select attname from pg_catalog.pg_attribute where attrelid = %s::oid and attnum > 0 "
        "and not attisdropped and attgenerated = '' order by attnum", (table["oid"],)).fetchall()]


def _insert_missing_rows(connection: Any, table: dict[str, Any]) -> None:
    from psycopg import sql

    columns = [sql.Identifier(column) for column in _writable_columns(connection, table)]
    connection.execute(
        sql.SQL("insert into {} ({}) overriding system value select {} from {} saved "
                "where not exists (select 1 from {} live where {})").format(
            _live(table), sql.SQL(", ").join(columns), sql.SQL(", ").join(columns),
            _saved(table), _live(table), _same_row(table))
    )


def _revert_changed_rows(connection: Any, table: dict[str, Any]) -> None:
    from psycopg import sql

    columns = [column for column in _writable_columns(connection, table) if column not in table["key_columns"]]
    if not table["key_columns"] or not columns:
        return
    connection.execute(
        sql.SQL("update {} live set {} from {} saved where {} and live::text <> saved::text").format(
            _live(table),
            sql.SQL(", ").join(sql.SQL("{0} = saved.{0}").format(sql.Identifier(column)) for column in columns),
            _saved(table), _same_row(table))
    )


class FileSnapshot:
    """The fixture's generated files under one directory: a changed or missing one is copied back and a
    file the capture does not hold is removed, so the disk matches the restored rows."""

    def __init__(self, directory: Path, copy: Path) -> None:
        self._directory = directory
        self._copy = copy
        self._stamps: dict[Path, tuple[int, int]] = {}

    def capture(self) -> None:
        shutil.rmtree(self._copy, ignore_errors=True)
        shutil.copytree(self._directory, self._copy)
        self._stamps = _stamps(self._directory)

    def restore(self) -> int:
        """Returns how many files the last test had added, changed or removed."""
        current = _stamps(self._directory)
        extra = current.keys() - self._stamps.keys()
        changed = [name for name, stamp in self._stamps.items() if current.get(name) != stamp]
        for name in extra:
            (self._directory / name).unlink()
        for name in changed:
            (self._directory / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(self._copy / name, self._directory / name)
        if _stamps(self._directory) != self._stamps:
            raise SnapshotMismatch(f"the files under {self._directory.name} still differ from the capture")
        return len(extra) + len(changed)


def _stamps(directory: Path) -> dict[Path, tuple[int, int]]:
    return {path.relative_to(directory): (path.stat().st_size, path.stat().st_mtime_ns)
            for path in directory.rglob("*") if path.is_file()}
