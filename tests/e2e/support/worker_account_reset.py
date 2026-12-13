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

A restore writes only the worker account's rows that differ from the capture: it deletes the rows the
test added or changed and inserts the captured rows that are no longer there as they were. Rows of any
other account are never read or written. The functional write guard stays the judge: a row the restore
does not put back byte for byte still shows as a write.

CLI (the fixture's child process): ``--mode=capture --table=<name>...`` prints the capture as JSON;
``--mode=restore`` reads that capture, unchanged, on stdin and prints the rows it deleted and inserted
per table. The database URL comes from ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL and is never printed.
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
)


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


def restore(connection: Any, snapshot: str) -> dict[str, dict[str, int]]:
    """Deletes the worker account's rows whose text is not in the capture, then inserts the captured rows
    no longer there. Rows compare by their text, as the write guard fingerprints them."""
    document = json.loads(snapshot)
    account_id = int(document["account_id"])
    if worker_account(connection) != account_id:
        raise RuntimeError("the bootstrap owner changed since the capture; refusing the restore")
    counts = {}
    with connection.transaction():
        for table in document["rows"]:
            identifier = _identifier(table)
            cursor = _cursor(connection)
            captured = sql.SQL(
                "select captured from jsonb_populate_recordset(null::{}, (%s::jsonb -> 'rows' -> %s)) captured"
            ).format(identifier)
            foreign = cursor.execute(sql.SQL("select count(*) from ({}) rows where (rows.captured).account_id <> %s")
                                     .format(captured), (snapshot, table, account_id)).fetchone()[0]
            if foreign:
                raise RuntimeError(f"the capture of {table} holds another account's row")
            deleted = cursor.execute(sql.SQL(
                "delete from {table} saved where saved.account_id = %s "
                "and saved::text <> all(array(select (rows.captured)::text from ({captured}) rows))"
            ).format(table=identifier, captured=captured), (account_id, snapshot, table)).rowcount
            inserted = cursor.execute(sql.SQL(
                "insert into {table} select (rows.captured).* from ({captured}) rows "
                "where not exists (select 1 from {table} saved where saved.account_id = %s "
                "and saved::text = (rows.captured)::text)"
            ).format(table=identifier, captured=captured), (snapshot, table, account_id)).rowcount
            counts[table] = {"deleted": deleted, "inserted": inserted}
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("capture", "restore"), required=True)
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
            result = restore(connection, sys.stdin.read())
    except (psycopg.Error, RuntimeError, ValueError) as error:
        # Never the URL: only the error class, and the message of the reset's own refusals.
        detail = "" if isinstance(error, psycopg.Error) else f": {error}"
        print(f"worker-account {args.mode} failed: {type(error).__name__}{detail}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
