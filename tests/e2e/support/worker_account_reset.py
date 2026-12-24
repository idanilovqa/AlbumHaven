"""Puts the worker account's rows in a few account-keyed tables back exactly as a test found them
(P9-CI-033 fix d). The functional fixture captures them as a test starts and restores them after its
pages close (tests/e2e/helpers/workerAccountReset.js), for the cases that declare the tables in
tests/ci/test-data-matrix.json (workerAccountReset).

Only tables whose rows the app reads from Postgres on every request belong here: a restore under an
in-process cache would leave the app answering from the test's state. integration.lastfm_settings and
integration.lastfm_sessions are read per request too, but the Last.fm total cache
(api_wave_b_asgi_routes._LASTFM_TOTAL_CACHE) and the retry worker (lastfm_retry) act on a connected
session. So they are restored only after the case has disconnected through the app's own route (which
clears that cache and deactivates the session), and only to a capture holding no active session: the
restore then removes what a disconnect leaves, which nothing caches. A case that only opens Integrations
saves its detected timezone (integration.lastfm_settings, no session) and declares the settings alone: it
never connects, so a session it starts is not owned and fails the write guard. app.playback_claims is
read per request, but the handover hub remembers a released holder per account and library for 15 s
(playback_handover.PlaybackHandoverHub.remember_release); its rows are restored only after the harness's app
has forgotten the account (playback_handover_reset.py), which it refuses while the account has a socket.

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
from typing import Any, Callable
from urllib import error as urllib_error, request as urllib_request

import psycopg
from psycopg import sql
from psycopg.rows import tuple_row

TABLES = (
    "app.user_client_layout_preferences",
    "app.user_appearance_preferences",
    "app.playback_last_played",
    "app.saved_loops",
    "app.saved_loop_orders",
    # Before listen history, which is restored only while the account holds no Last.fm session.
    "integration.lastfm_settings",
    "integration.lastfm_sessions",
    "integration.listen_history",
    "app.playback_claims",
)
# Restored only after the app's handover hub has forgotten the account (playback_handover_reset.py): the hub
# keeps a released holder for seconds, and would answer the next case from the previous one.
HANDOVER_TABLES = frozenset({"app.playback_claims"})
# Restored only while neither the account nor the capture holds an active Last.fm session.
DISCONNECTED_TABLES = frozenset({"integration.lastfm_settings", "integration.lastfm_sessions"})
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


def restore(connection: Any, snapshot: str, *,
            forget_handover: Callable[[int], None] | None = None) -> dict[str, dict[str, int]]:
    """Writes back the worker account's rows that differ from the capture, matched by primary key: rows
    absent from the capture are deleted, captured rows no longer there are inserted with their own
    identity values, and changed rows are updated in place (so rows that reference them, such as a
    loop's peaks, survive). Rows compare by their text, as the write guard fingerprints them. Identity
    sequences are left alone; a capture holding a value above its sequence is refused, so later inserts
    cannot collide with a restored row. Playback claims need [forget_handover], which clears the app's
    handover memory of the account first and raises while the account still has a socket."""
    document = json.loads(snapshot)
    account_id = int(document["account_id"])
    if worker_account(connection) != account_id:
        raise RuntimeError("the bootstrap owner changed since the capture; refusing the restore")
    counts = {}
    with connection.transaction():
        # In TABLES order; a table outside it sorts first, so _identifier refuses it before any write.
        for table in sorted(document["rows"], key=lambda name: TABLES.index(name) if name in TABLES else -1):
            identifier = _identifier(table)
            if table in DISCONNECTED_TABLES and _cursor(connection).execute(
                    "select exists (select 1 from integration.lastfm_sessions where account_id = %s and is_active)",
                    (account_id,)).fetchone()[0]:
                raise RuntimeError(f"{table} cannot be restored while the account is connected to Last.fm; "
                                   "the case disconnects through the app first")
            if table == "integration.lastfm_sessions" and any(
                    row.get("is_active") for row in document["rows"][table]):
                raise RuntimeError(f"the capture of {table} holds an active Last.fm session")
            if table in SESSIONLESS_TABLES and _cursor(connection).execute(
                    "select exists (select 1 from integration.lastfm_sessions where account_id = %s)",
                    (account_id,)).fetchone()[0]:
                raise RuntimeError(f"{table} cannot be restored under a Last.fm session")
            if table in HANDOVER_TABLES:
                if forget_handover is None:
                    raise RuntimeError(f"{table} is restored only after the app's handover hub forgets the account")
                forget_handover(account_id)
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


def forget_handover_through_harness(account_id: int, *, env=os.environ) -> None:
    """Asks the harness's app (isolatedLibraryApp.py, its fixture control port) to forget the account's
    released holders. Refuses without the port, and while the app still has a socket of the account."""
    port = str(env.get("PLAYWRIGHT_PROVIDER_PORT") or "").strip()
    if not port.isdigit():
        raise RuntimeError("playback claims are restored only through the harness app's control port")
    body = json.dumps({"action": "reset-playback-handover", "account_id": account_id}).encode("utf-8")
    ask = urllib_request.Request(f"http://127.0.0.1:{port}/app-fixture/control", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib_request.urlopen(ask, timeout=10) as response:
            response.read()
    except urllib_error.HTTPError as error:
        raise RuntimeError(f"the app refused to forget the account's playback handover ({error.code})") from None
    except OSError as error:
        raise RuntimeError(f"the app's control port did not answer ({type(error).__name__})") from None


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
            result = (set_layout(connection, json.loads(stdin)) if args.mode == "set-layout"
                      else restore(connection, stdin, forget_handover=forget_handover_through_harness))
    except (psycopg.Error, RuntimeError, ValueError) as error:
        # Never the URL: only the error class, and the message of the reset's own refusals.
        detail = "" if isinstance(error, psycopg.Error) else f": {error}"
        print(f"worker-account {args.mode} failed: {type(error).__name__}{detail}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
