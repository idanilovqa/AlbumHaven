"""Trial, never merged: which statement, and which trigger or function inside it, reads the rows an album save reads.

The save runs as its registered contract runs it (`_measure`, at the production size). While each statement is counted,
Postgres's auto_explain sends the plan of everything that ran inside it, and each plan's rows are listed under the
trigger, function or foreign key that ran it. Needs a throwaway server whose superuser the test may use.
"""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from urllib.parse import unquote, urlparse

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py import bounded_interactions as bounded
from tests.py import test_musicbrainz_route_library_scans_postgres as contract
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_musicbrainz_route_library_scans_postgres import library  # noqa: F401 (live fixture)

SAVE = "py:routes/musicbrainz_album_info_asgi.py#save_album_identity"
SWITCH = "auto_explain.log_min_duration"
SETTINGS = {
    "session_preload_libraries": "auto_explain", SWITCH: "-1", "auto_explain.log_nested_statements": "on",
    "auto_explain.log_analyze": "on", "auto_explain.log_timing": "off", "auto_explain.log_triggers": "off",
    "auto_explain.log_format": "json", "auto_explain.log_level": "notice",
}


@pytest.fixture
def nested_plans():
    """The app's role may switch auto_explain on for its own session; its new sessions have it loaded, switched off."""
    import psycopg
    from psycopg import sql

    _setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    target = urlparse(runtime_url)
    role = sql.Identifier(unquote(target.username))
    admin = psycopg.connect(
        host=target.hostname, port=target.port or 5432, dbname=target.path.lstrip("/"), user="postgres",
        password=os.environ["POSTGRESQL_ADMIN_PASSWORD"], autocommit=True)
    try:
        admin.execute("load 'auto_explain'")
        for name, value in SETTINGS.items():
            admin.execute(sql.SQL("alter role {} set {} = {}").format(role, sql.SQL(name), sql.Literal(value)))
        admin.execute(sql.SQL("grant set on parameter {} to {}").format(sql.SQL(SWITCH), role))
        yield
    finally:
        admin.execute(sql.SQL("revoke set on parameter {} from {}").format(sql.SQL(SWITCH), role))
        for name in SETTINGS:
            admin.execute(sql.SQL("alter role {} reset {}").format(role, sql.SQL(name)))
        admin.close()


def _scans(node):
    if not str(node.get("Relation Name") or "pg_").startswith("pg_"):  # the counter's own catalog reads are left out
        rows = sum(float(node.get(key, 0) or 0) for key in (
            "Actual Rows", "Rows Removed by Filter", "Rows Removed by Index Recheck"))
        read = round(rows * float(node.get("Actual Loops", 0) or 0))
        if read:
            yield read, f"{node['Relation Name']}={read} {node['Node Type']}"
    for child in node.get("Plans", ()):
        yield from _scans(child)


def _reader(query: str, context: str) -> str:
    """The functions the plan ran in, innermost first; a foreign key's own check is named as such."""
    names = [name.replace("library.", "") for name in re.findall(r'function "?([\w.]+)', context)]
    return ("foreign key < " if "FOR KEY SHARE OF x" in query else "") + (" < ".join(names) or "the statement itself")


def test_list_the_rows_of_an_album_save_by_statement_and_trigger(nested_plans, library, monkeypatch, capsys):  # noqa: F811
    lines, by_reader = [], defaultdict(int)
    count = bounded._count_scanned_rows

    def listed(connection, counts, query, params):
        if bounded.scanned_rows_treatment(bounded._query_text(query)) != "measure":
            count(connection, counts, query, params)
            return
        notices = []

        def heard(notice):
            notices.append((notice.message_primary or "", notice.context or ""))

        before = counts.scanned_rows
        connection.add_notice_handler(heard)
        connection.execute(f"set {SWITCH} = 0")
        try:
            count(connection, counts, query, params)
        finally:
            connection.execute(f"set {SWITCH} = -1")
            connection.remove_notice_handler(heard)
        read = counts.scanned_rows - before
        text = " ".join(str(bounded._query_text(query) or "").split())
        lines.append(f"{read:4} rows  {text[:140]}")
        for message, context in notices:
            if "plan:" not in message:
                continue
            document = json.loads(message[message.index("plan:") + len("plan:"):])
            inner = " ".join(document.get("Query Text", "").split())
            scans = list(_scans(document["Plan"]))
            if scans:
                reader = _reader(inner, context)
                rows = sum(row for row, _ in scans)
                by_reader[reader] += rows
                lines.append(f"       {rows:4}  {reader}: {', '.join(name for _, name in scans)}")
                if reader != "the statement itself":
                    lines.append(f"             {inner[:150]}")

    library.grow(contract.PRODUCTION)
    with monkeypatch.context() as patch:
        patch.setattr(bounded, "_count_scanned_rows", listed)
        counts = contract._measure(library, *contract.GROUPS["identity"][SAVE])
    lines += ["", "By reader:", *(f"{rows:4}  {name}" for name, rows in sorted(by_reader.items(), key=lambda item: -item[1]))]
    tables = sorted(counts.scanned_by_table.items(), key=lambda item: -item[1])
    lines += ["", "By table: " + ", ".join(f"{table}={rows}" for table, rows in tables), "",
              f"The save reads {counts.scanned_rows} rows in {counts.sql_statements} statements."]
    with capsys.disabled():
        print("\n" + "\n".join(line.encode("ascii", "backslashreplace").decode() for line in lines))
    # Without its nested plans the list says nothing: the settings did not reach the app's sessions.
    assert any(name != "the statement itself" for name in by_reader)
