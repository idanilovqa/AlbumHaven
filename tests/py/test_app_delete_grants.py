"""Every table the app deletes rows from grants it DELETE: a new table's default privileges leave it out, and a
test database owned by the test's own role never shows the gap."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Cleaned by a maintenance role of its own (auth_audit_cleanup_postgres): the app may only add to it.
_MAINTENANCE_ONLY = {"app.security_audit_events"}
_DELETE = re.compile(r"\bdelete\s+from\s+(?:only\s+)?((?:app|library|integration|ops)\.[a-z_0-9]+)", re.IGNORECASE)
_GRANT = re.compile(r"\bgrant\s+([^;']*?)\s+on\s+(?:table\s+)?([^;']*?)\s+to\s+[^;']*\balbum_haven_app\b", re.IGNORECASE)


def _deleted_tables() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted((ROOT / "music_app").rglob("*.py")):
        for table in _DELETE.findall(path.read_text(encoding="utf-8")):
            found.setdefault(table.lower(), path.name)
    return found


def _tables_granting_delete() -> set[str]:
    granted: set[str] = set()
    for path in sorted((ROOT / "migrations" / "postgres").glob("*.sql")):
        sql = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
        for privileges, tables in _GRANT.findall(sql):
            if re.search(r"\b(delete|all)\b", privileges, re.IGNORECASE):
                granted.update(name.strip().lower() for name in tables.split(","))
    return granted


def test_the_app_may_delete_from_every_table_it_deletes_from() -> None:
    granted = _tables_granting_delete() | _MAINTENANCE_ONLY
    missing = {table: source for table, source in _deleted_tables().items() if table not in granted}
    assert missing == {}
