"""Proof only (removed before merge): a template copy equals a migrated database.

Compares two databases on the same CI server, as the admin role: the pytest baseline fingerprint
(tests/e2e/support/isolatedPostgres.py) before hashing, every owner, the per-database grants,
sequence states and the row count of every application table. Each database's own job suffix
is replaced by SUFFIX in both, since the two databases belong to different job roles.
Usage: compare_template_copy.py <copied suffix> <migrated suffix>
"""

from __future__ import annotations

import os
import re
import sys

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from tests.e2e.support import isolatedPostgres as baseline

SCHEMAS = list(baseline._APPLICATION_SCHEMAS)
RAW_CATALOG_SQL = baseline._BASELINE_CATALOG_FINGERPRINT_SQL.replace("select md5(concat_ws(", "select (concat_ws(", 1)
assert RAW_CATALOG_SQL != baseline._BASELINE_CATALOG_FINGERPRINT_SQL

OWNERS_SQL = """
select string_agg(value, E'\\n' order by value) as owners from (
  select 'schema ' || nspname || ' ' || nspowner::regrole::text as value
  from pg_namespace where nspname = any(%(schemas)s)
  union all
  select 'relation ' || c.oid::regclass::text || ' ' || c.relowner::regrole::text
  from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = any(%(schemas)s)
  union all
  select 'routine ' || p.oid::regprocedure::text || ' ' || p.proowner::regrole::text
  from pg_proc p join pg_namespace n on n.oid = p.pronamespace where n.nspname = any(%(schemas)s)
  union all
  select 'type ' || t.oid::regtype::text || ' ' || t.typowner::regrole::text
  from pg_type t join pg_namespace n on n.oid = t.typnamespace where n.nspname = any(%(schemas)s)
  union all
  select 'extension ' || extname || ' ' || extowner::regrole::text from pg_extension
  union all
  select 'reset grant ' || coalesce(proacl::text, '')
  from pg_proc where oid = 'pg_catalog.pg_stat_reset_single_table_counters(oid)'::regprocedure
  union all
  select 'database ' || datdba::regrole::text || ' ' || coalesce(datacl::text, '')
  from pg_database where datname = current_database()
) part
"""

SEQUENCES_SQL = """
select coalesce(string_agg(schemaname || '.' || sequencename || '=' || coalesce(last_value::text, 'unset'),
                           E'\\n' order by schemaname, sequencename), '') as sequences
from pg_sequences where schemaname = any(%(schemas)s)
"""

TABLES_SQL = """
select n.nspname as schema_name, c.relname as table_name from pg_class c
join pg_namespace n on n.oid = c.relnamespace
where n.nspname = any(%(schemas)s) and c.relkind in ('r', 'p') order by 1, 2
"""


def snapshot(suffix: str, suffixes: tuple[str, ...]) -> dict[str, str]:
    password = os.environ.get("POSTGRESQL_ADMIN_PASSWORD") or "root"
    with psycopg.connect(
        host="127.0.0.1", port=5432, user="postgres", password=password,
        dbname=f"album_haven_ci_{suffix}", row_factory=dict_row, autocommit=True,
    ) as connection:
        params = {"schemas": SCHEMAS}
        counts = []
        for row in connection.execute(TABLES_SQL, params).fetchall():
            count = connection.execute(
                sql.SQL("select count(*) as n from {}").format(
                    sql.Identifier(row["schema_name"], row["table_name"])
                )
            ).fetchone()["n"]
            counts.append(f"{row['schema_name']}.{row['table_name']}={count}")
        owned_rows = [
            f"{schema_name}.{table_name} {row['value']}"
            for schema_name, table_name in sorted(baseline._MIGRATION_OWNED_TABLES)
            for row in connection.execute(
                sql.SQL("select (to_jsonb(t) - 'updated_at' - 'applied_at' - 'created_at')::text as value from {} t").format(
                    sql.Identifier(schema_name, table_name)
                )
            ).fetchall()
        ]
        parts = {
            "catalog": connection.execute(RAW_CATALOG_SQL, params).fetchone()["fingerprint"],
            "migration-owned rows": baseline._migration_owned_rows_fingerprint(connection),
            # created_at is when each migration ran: a copy keeps the template's, as two migrations differ.
            "migration-owned rows without created_at": "\n".join(sorted(owned_rows)),
            "owners and grants": connection.execute(OWNERS_SQL, params).fetchone()["owners"],
            "sequences": connection.execute(SEQUENCES_SQL, params).fetchone()["sequences"],
            "row counts": "\n".join(counts),
        }
    for each in suffixes:
        parts = {name: value.replace(f"_{each}", "_SUFFIX") for name, value in parts.items()}
    return parts


def main(copied: str, migrated: str) -> int:
    suffixes = (copied, migrated)
    left, right = snapshot(copied, suffixes), snapshot(migrated, suffixes)
    different = [name for name in left if left[name] != right[name]]
    # The fixtures' hash of these rows includes created_at; the comparison without it decides.
    failed = [name for name in different if name != "migration-owned rows"]
    for name in left:
        print(f"{name}: {'same' if name not in different else 'DIFFERENT'} ({len(left[name])} chars)")
    for name in different:
        separator = r"\n" if name == "migration-owned rows without created_at" else r"[\n,]"
        a, b = re.split(separator, left[name]), re.split(separator, right[name])
        print(f"--- {name}: only in the copy:", *sorted(set(a) - set(b))[:60], sep="\n  ")
        print(f"--- {name}: only in the migrated database:", *sorted(set(b) - set(a))[:60], sep="\n  ")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
