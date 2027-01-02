"""0955 and 0964 add their values to the checks they find, on real isolated PostgreSQL: a value another change added
before them stays allowed and its row stays, only the migration's own values are new, and applying it again changes
nothing."""
from __future__ import annotations

import itertools
import re
from pathlib import Path
from typing import NamedTuple

import psycopg
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"


class Check(NamedTuple):
    migration: str
    table: str
    column: str
    added: str
    foreign: str  # a value another change allows

    @property
    def name(self):
        return f"{self.table}_{self.column}_check"


CHECKS = (
    Check("0955", "local_album_musicbrainz_correction_rows", "kind", "sound_release", "track_identity"),
    Check("0955", "local_album_musicbrainz_correction_rows", "field", "release", "recording_id"),
    Check("0955", "local_album_tag_exceptions", "field", "release", "recording_id"),
    Check("0964", "musicbrainz_contribution_flags", "reason", "musicbrainz_genre_missing", "musicbrainz_lacks_web_facts"),
)
_TRACKS = itertools.count(1)  # Each stored correction is of a song of its own.
# A row of each table, with columns every value may have.
_ROWS = {
    "local_album_musicbrainz_correction_rows": {
        "field": "album", "kind": "case", "current_value": "harbor", "proposed_value": "Harbor", "mode": "review"},
    "local_album_tag_exceptions": {
        "field": "folder", "user_value": "harbor", "musicbrainz_value": "Harbor", "origin": "confirmed_edit",
        "created_at": NOW},
    "musicbrainz_contribution_flags": {"reason": "owner_marked", "target_kind": "album", "source": "automatic"},
}


def _checks(migration):
    return [check for check in CHECKS if check.migration == migration]


def _apply(connection, migration):
    [path] = MIGRATIONS.glob(f"{migration}_*.sql")
    connection.execute(path.read_text(encoding="utf-8"))


def _allowed(connection, check):
    found = connection.execute(
        "select pg_get_constraintdef(oid) as definition from pg_constraint"
        " where conrelid = %s::regclass and conname = %s", (f"library.{check.table}", check.name)).fetchone()
    return set(re.findall(r"'([^']+)'::text", found["definition"]))


def _insert(connection, check, value):
    row = {**connection.execute(
        "select library_id, album_key from library.local_albums where album_key = 'rel-harbor'").fetchone(),
        **_ROWS[check.table], check.column: value}
    if check.table == "local_album_musicbrainz_correction_rows":
        row["track_number"] = next(_TRACKS)
    return connection.execute(
        f"insert into library.{check.table} ({', '.join(row)}) values ({', '.join(['%s'] * len(row))}) returning id",
        tuple(row.values())).fetchone()["id"]


def _before(connection, check):
    """The check as it stands before the migration in a library where another change was applied first."""
    values = sorted((_allowed(connection, check) - {check.added}) | {check.foreign})
    listed = ", ".join(f"'{value}'" for value in values)
    connection.execute(f"alter table library.{check.table} drop constraint {check.name},"
                       f" add constraint {check.name} check ({check.column} in ({listed}))")
    return set(values)


def _schema(connection):
    """Every constraint, trigger and function of the two schemas, as Postgres writes them."""
    return connection.execute("""
        select 'constraint' as kind, conrelid::regclass::text || '.' || conname as name,
               pg_get_constraintdef(oid) as definition
        from pg_constraint where connamespace in ('library'::regnamespace, 'integration'::regnamespace)
        union all
        select 'trigger', tgrelid::regclass::text || '.' || tgname, pg_get_triggerdef(oid)
        from pg_trigger where not tgisinternal
        union all
        select 'function', oid::regprocedure::text, pg_get_functiondef(oid)
        from pg_proc where prokind = 'f' and pronamespace in ('library'::regnamespace, 'integration'::regnamespace)
        order by 1, 2, 3""").fetchall()


@pytest.mark.parametrize("migration", ["0955", "0964"])
def test_a_migration_adds_its_own_values_and_keeps_those_of_another_change(monkeypatch, migration):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    checks = _checks(migration)
    with isolatedPostgres._connect(setup_url) as connection:
        before = {check: _before(connection, check) for check in checks}
        foreign = {check: _insert(connection, check, check.foreign) for check in checks}
        for check in checks:
            with pytest.raises(psycopg.errors.CheckViolation), connection.transaction():
                _insert(connection, check, check.added)

        _apply(connection, migration)

        for check in checks:
            assert _allowed(connection, check) == before[check] | {check.added}
            assert connection.execute(f"select {check.column} as value from library.{check.table} where id = %s",
                                      (foreign[check],)).fetchone() == {"value": check.foreign}
            with connection.transaction(force_rollback=True):
                _insert(connection, check, check.added)
            with pytest.raises(psycopg.errors.CheckViolation) as refused, connection.transaction():
                _insert(connection, check, "not_a_value")
            assert refused.value.diag.constraint_name == check.name

        applied = _schema(connection)
        _apply(connection, migration)
        assert _schema(connection) == applied


@pytest.mark.parametrize("check", CHECKS, ids=lambda check: f"{check.migration}-{check.name}")
def test_a_migration_stops_where_its_check_is_missing(monkeypatch, check):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection, connection.transaction(force_rollback=True):
        connection.execute(f"alter table library.{check.table} drop constraint {check.name}")
        with pytest.raises(psycopg.errors.RaiseException, match=f"{check.name} is missing"):
            with connection.transaction():
                _apply(connection, check.migration)


def test_every_value_the_full_lists_named_is_still_allowed(monkeypatch):
    """The newest full list of each check (0488, 0415) and 0760's edition, beside the values added since."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    texts = [path.read_text(encoding="utf-8") for path in sorted(MIGRATIONS.glob("0*.sql"))]
    with isolatedPostgres._connect(setup_url) as connection:
        for check in CHECKS:
            lists = [found.group(1) for text in texts if (found := re.search(
                rf"add constraint {check.name}\s+check \({check.column} in \(([^)]*)\)", text))]
            wanted = set(re.findall(r"'([a-z_]+)'", lists[-1])) | {check.added}
            assert len(wanted) > 10
            assert wanted | ({"edition"} if check.column == "field" else set()) <= _allowed(connection, check), check.name
