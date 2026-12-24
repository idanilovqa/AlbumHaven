"""Puts the worker account's rows in a few account-keyed tables back exactly as a test found them
(P9-CI-033 fix d). The functional fixture captures them as a test starts and restores them after its
pages close (tests/e2e/helpers/workerAccountReset.js), for the cases that declare the tables in
tests/ci/test-data-matrix.json (workerAccountReset).

Only tables whose rows the app reads from Postgres on every request belong here: a restore under an
in-process cache would leave the app answering from the test's state. Left out, with their cases still
listed in tests/ci/functional-known-polluters.json:
- integration.lastfm_settings and integration.lastfm_sessions, loaded together: the Last.fm total cache
  (api_wave_b_asgi_routes._LASTFM_TOTAL_CACHE) and the retry worker's per-account queue and submission
  state (lastfm_retry) are cleared only by the app's own settings and submit routes.
- app.playback_claims: the handover hub remembers a released holder per account and library for 15 s
  (playback_handover.PlaybackHandoverHub.remember_release).

A restore writes only the worker account's rows that differ from the capture, matched by primary key:
it deletes the rows the test added, inserts the captured rows it removed, and updates the rows it
changed in place. Listen history is restored only while the account has no Last.fm session (the retry
worker's queue). Rows of any other account are never read or written. The functional write guard
stays the judge: a row the restore does not put back byte for byte, such as the peaks of an image loop
the test deleted, still shows as a write.

CLI (the fixture's child process): ``--mode=capture --table=<name>...`` prints the capture as JSON;
``--mode=restore`` reads that capture, unchanged, on stdin and prints the rows it deleted, inserted
and updated per table; ``--mode=set-layout`` reads {client profile: preferences} on stdin and makes the
worker account's layout rows exactly those (a cut performance piece's starting rows). The database URL comes from ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL and is
never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

import psycopg
from psycopg import sql
from psycopg.rows import tuple_row

TABLES = (
    "app.user_client_layout_preferences",
    "app.user_appearance_preferences",
    "app.playback_last_played",
    "app.saved_loops",
    "app.saved_loop_orders",
    "integration.listen_history",
)
# The Last.fm retry worker keeps a per-account queue of the listens it still has to send, so listen
# history is restored only while the account has no Last.fm session.
SESSIONLESS_TABLES = frozenset({"integration.listen_history"})


def _identifier(table: str) -> sql.Identifier:
    if table not in TABLES:
        raise ValueError(f"{table} is not a worker-account reset table")
    schema, name = table.split(".")
    return sql.Identifier(schema, name)


def _cursor(connection: Any):
    return connection.cursor(row_factory=tuple_row)


def worker_account(connection: Any) -> int:
    """The one bootstrap owner: the account every functional case signs in as."""
    rows = _cursor(connection).execute("select account_id from app.bootstrap_owners").fetchall()
    if len(rows) != 1:
        raise RuntimeError(f"expected one bootstrap owner, found {len(rows)}")
    return int(rows[0][0])


def capture(connection: Any, tables: list[str]) -> str:
    """The worker account's rows of ``tables`` as JSON text, as Postgres wrote it: the capture is never
    decoded and encoded again on its way back, so every value keeps its exact text."""
    identifiers = {table: _identifier(table) for table in tables}
    account_id = worker_account(connection)
    rows = []
    for table, identifier in identifiers.items():
        query = sql.SQL("select coalesce(jsonb_agg(to_jsonb(saved)), '[]'::jsonb)::text from {} saved "
                        "where saved.account_id = %s").format(identifier)
        rows.append(f"{json.dumps(table)}: {_cursor(connection).execute(query, (account_id,)).fetchone()[0]}")
    return f'{{"account_id": {account_id}, "rows": {{{", ".join(rows)}}}}}'


def _columns(connection: Any, table: str) -> tuple[list[str], list[str], list[str]]:
    """The table's writable columns, its primary key and its identity columns, from the catalog."""
    rows = _cursor(connection).execute("""
        select attribute.attname, coalesce(attribute.attnum = any(index.indkey), false), attribute.attidentity <> ''
        from pg_attribute attribute
        left join pg_index index on index.indrelid = attribute.attrelid and index.indisprimary
        where attribute.attrelid = %s::regclass and attribute.attnum > 0 and not attribute.attisdropped
          and attribute.attgenerated = ''
        order by attribute.attnum""", (table,)).fetchall()
    return [row[0] for row in rows], [row[0] for row in rows if row[1]], [row[0] for row in rows if row[2]]


def restore(connection: Any, snapshot: str) -> dict[str, dict[str, int]]:
    """Writes back the worker account's rows that differ from the capture, matched by primary key: rows
    absent from the capture are deleted, captured rows no longer there are inserted with their own
    identity values, and changed rows are updated in place (so rows that reference them, such as a
    loop's peaks, survive). Rows compare by their text, as the write guard fingerprints them. Identity
    sequences are left alone; a capture holding a value above its sequence is refused, so later inserts
    cannot collide with a restored row."""
    document = json.loads(snapshot)
    account_id = int(document["account_id"])
    if worker_account(connection) != account_id:
        raise RuntimeError("the bootstrap owner changed since the capture; refusing the restore")
    counts = {}
    with connection.transaction():
        for table in document["rows"]:
            identifier = _identifier(table)
            if table in SESSIONLESS_TABLES and _cursor(connection).execute(
                    "select exists (select 1 from integration.lastfm_sessions where account_id = %s)",
                    (account_id,)).fetchone()[0]:
                raise RuntimeError(f"{table} cannot be restored under a Last.fm session")
            columns, key, identities = _columns(connection, table)
            cursor = _cursor(connection)
            captured = sql.SQL(
                "jsonb_populate_recordset(null::{}, (%s::jsonb -> 'rows' -> %s)) captured").format(identifier)
            source = (snapshot, table)
            foreign = cursor.execute(sql.SQL("select count(*) from {} where captured.account_id <> %s")
                                     .format(captured), (*source, account_id)).fetchone()[0]
            if foreign:
                raise RuntimeError(f"the capture of {table} holds another account's row")
            for column in identities:
                above = cursor.execute(sql.SQL(
                    "select coalesce(max(captured.{column}) > coalesce("
                    "pg_sequence_last_value(pg_get_serial_sequence(%s, %s)::regclass), 0), false) from {captured}"
                ).format(column=sql.Identifier(column), captured=captured), (table, column, *source)).fetchone()[0]
                if above:
                    raise RuntimeError(f"the capture of {table} holds {column} values its sequence never issued")
            same_key = sql.SQL(" and ").join(
                sql.SQL("saved.{column} = captured.{column}").format(column=sql.Identifier(column)) for column in key)
            deleted = cursor.execute(sql.SQL(
                "delete from {table} saved where saved.account_id = %s "
                "and not exists (select 1 from {captured} where {same_key})"
            ).format(table=identifier, captured=captured, same_key=same_key), (account_id, *source)).rowcount
            names = sql.SQL(", ").join(sql.Identifier(column) for column in columns)
            selected = sql.SQL(", ").join(sql.SQL("captured.{}").format(sql.Identifier(column)) for column in columns)
            # Inserted before the updates, so a changed row can point at a restored one again (a loop cut
            # from a loop the case deleted); one statement inserts a loop and the loop it was cut from
            # together, since foreign keys are checked at the statement's end.
            inserted = cursor.execute(sql.SQL(
                "insert into {table} ({names}) overriding system value select {selected} from {captured} "
                "where not exists (select 1 from {table} saved where {same_key})"
            ).format(table=identifier, names=names, captured=captured, same_key=same_key, selected=selected),
                source).rowcount
            updated = cursor.execute(sql.SQL(
                "update {table} saved set {assignments} from {captured} "
                "where saved.account_id = %s and {same_key} and saved::text <> captured::text"
            ).format(table=identifier, captured=captured, same_key=same_key, assignments=sql.SQL(", ").join(
                sql.SQL("{column} = captured.{column}").format(column=sql.Identifier(column))
                for column in columns if column not in key
            )), (*source, account_id)).rowcount
            counts[table] = {"deleted": deleted, "updated": updated, "inserted": inserted}
    return counts


LAYOUT_TABLE = "app.user_client_layout_preferences"


def set_layout(connection: Any, profiles: dict[str, dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Makes the worker account's layout rows exactly ``profiles`` (client profile -> preferences): a piece
    of a cut performance target starts from the rows its first group finds when the target runs uncut. A
    restore of the current capture with those rows in place of the layout rows, so it writes only what
    differs; a row kept as it is keeps its updated_at."""
    document = json.loads(capture(connection, [LAYOUT_TABLE]))
    account_id = document["account_id"]
    current = {row["client_profile"]: row for row in document["rows"][LAYOUT_TABLE]}
    now = _cursor(connection).execute("select now()::text").fetchone()[0]
    document["rows"][LAYOUT_TABLE] = [
        current[profile] if profile in current and current[profile]["preferences"] == preferences else
        {"account_id": account_id, "client_profile": profile, "preferences": preferences, "updated_at": now}
        for profile, preferences in profiles.items()
    ]
    return restore(connection, json.dumps(document))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("capture", "restore", "set-layout"), required=True)
    parser.add_argument("--table", action="append", default=[])
    args = parser.parse_args(argv)
    url = os.environ.get("ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL", "").strip()
    if not url:
        print("worker-account reset needs ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(url, autocommit=True) as connection:
            # Timestamps print in the session's zone: capture and restore read them in the same one.
            connection.execute("set time zone 'UTC'")
            if args.mode == "capture":
                sys.stdout.write(capture(connection, args.table) + "\n")
                return 0
            stdin = sys.stdin.read()
            result = set_layout(connection, json.loads(stdin)) if args.mode == "set-layout" else restore(connection, stdin)
    except (psycopg.Error, RuntimeError, ValueError) as error:
        # Never the URL: only the error class, and the message of the reset's own refusals.
        detail = "" if isinstance(error, psycopg.Error) else f": {error}"
        print(f"worker-account {args.mode} failed: {type(error).__name__}{detail}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
