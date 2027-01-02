"""0904 on real isolated PostgreSQL: the update triggers of the file table match a statement's old rows with its new
ones once, also in a session whose first update changed one row. A session keeps the plan of its first call, and the one
made for a single row compared each old row of a later statement with each new one."""
from __future__ import annotations

import os
import re
from pathlib import Path
from uuid import uuid4

import pytest

from tests.e2e.support import isolatedPostgres

MIGRATION = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
             / "0904_match_changed_files_without_comparing_each_with_each.sql")
ROWS = 1000
BEFORE = {
    "capture_relation_file_updates": "0321_mark_track_file_updates_per_statement.sql",
    "capture_loose_track_file_updates": "0321_mark_track_file_updates_per_statement.sql",
    "mark_file_identity_alias_albums": "0360_create_library_double_index_records.sql",
    "sync_track_file_text_correction_updates": "0321_mark_track_file_updates_per_statement.sql",
}
FUNCTIONS = tuple(BEFORE)
# The old and new rows each of them matches.
ROW_SETS = {frozenset(names) for names in (
    ("relation_old_files", "relation_new_files"), ("loose_old_files", "loose_new_files"),
    ("old_files", "new_files"), ("corrections_old_files", "corrections_new_files"))}
CHANGED_FILES = """update library.local_track_files
    set metadata = jsonb_set(metadata, '{scan_cache,file_entry,text_corrections}', '{"title": "Song"}'),
        file_volume_id = 1, file_object_id = id
    where private_path like %s"""


@pytest.fixture
def many_files():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "matched-once-" + uuid4().hex
    connection = isolatedPostgres._connect(setup_url)
    try:
        with connection.transaction(force_rollback=True):
            names = {"token": token, "rows": ROWS}
            connection.execute("""
                with owned as (
                  select libraries.id as library_id from app.bootstrap_owners owners
                  join library.libraries libraries on libraries.owner_account_id = owners.account_id
                  where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
                    and libraries.library_kind = 'local'
                ), root as (
                  insert into library.library_roots (library_id, root_path, root_kind, is_active)
                  select library_id, '/' || %(token)s, 'main_library', true from owned returning id, library_id
                ), artist as (
                  insert into library.local_artists (library_id, artist_key, name)
                  select library_id, %(token)s, 'Harbour Band' from owned returning id, library_id
                ), album as (
                  insert into library.local_albums (library_id, artist_id, album_key, title)
                  select library_id, id, %(token)s, 'Copper Morning' from artist returning id, library_id, artist_id
                ), songs as (
                  insert into library.local_tracks (library_id, album_id, artist_id, track_key, title)
                  select library_id, id, artist_id, %(token)s || number, 'Song'
                  from album, generate_series(1, %(rows)s) number returning id, track_key
                )
                insert into library.local_track_files (track_id, library_root_id, private_path, metadata)
                select songs.id, root.id, '/' || songs.track_key,
                  '{"scan_cache": {"stale": false, "file_entry": {"album": "Copper Morning", "title": "Song"}}}'
                from songs, root""", names)
            connection.execute("analyze library.local_track_files")
            connection.execute("analyze library.local_tracks")
            yield connection, token
    finally:
        connection.close()


def _joins(plan: str) -> dict[frozenset[str], str]:
    """How the plan (PostgreSQL's own dump of it) joins two of a statement's row sets: their names, the join's node."""
    joins: dict[frozenset[str], str] = {}
    open_nodes: list[tuple[str, list[set[str]]]] = [("", [])]
    for token in re.finditer(r"\\.|\{(\w*)|\}|:enrname (\w+)", plan):
        if token.group(0).startswith("{"):
            open_nodes.append((token.group(1), []))
        elif token.group(2):
            open_nodes[-1][1].append({token.group(2)})
        elif token.group(0) == "}":
            node, sides = open_nodes.pop()
            names = set().union(*sides)
            if node in {"NESTLOOP", "HASHJOIN", "MERGEJOIN"} and len(names) == 2:
                joins[frozenset(names)] = node
            if names:
                open_nodes[-1][1].append(names)
    return joins


def _kept_joins(connection, token, first) -> dict[frozenset[str], str]:
    """The joins of the plans the session keeps for the triggers after a first update of the files ``first`` names."""
    plans = []
    connection.add_notice_handler(lambda notice: plans.append(notice.message_detail or ""))
    connection.execute("set local debug_print_plan = on")
    connection.execute("set local client_min_messages = log")
    connection.execute(CHANGED_FILES, (f"/{token}{first}",))
    connection.execute(CHANGED_FILES, (f"/{token}%",))
    connection.execute("set local debug_print_plan = off")
    joins: dict[frozenset[str], str] = {}
    for plan in plans:
        joins.update(_joins(plan))
    return {names: node for names, node in joins.items() if names in ROW_SETS}


# New files fire the triggers with no row: their upsert updates nothing.
FIRST_UPDATES = pytest.mark.parametrize("first", ("1", "none"), ids=("one file", "no file"))


@FIRST_UPDATES
def test_many_changed_files_are_matched_once_whatever_was_updated_first(many_files, first):
    joins = _kept_joins(*many_files, first)

    assert set(joins) == ROW_SETS, "each trigger's join was read"
    # A nested loop over two sets without an index compares each row with each: a million pairs for a thousand files.
    assert set(joins.values()) <= {"HASHJOIN", "MERGEJOIN"}, joins


@FIRST_UPDATES
def test_the_join_before_0904_compared_each_changed_file_with_each(many_files, first):
    connection, token = many_files
    for name, migration in BEFORE.items():
        connection.execute(re.search(rf"create or replace function library\.{name}\(\).*?\nend \$\$;",
                                     (MIGRATION.parent / migration).read_text(encoding="utf-8"), re.S).group(0))

    assert _kept_joins(connection, token, first) == dict.fromkeys(ROW_SETS, "NESTLOOP")


def _definitions(connection) -> dict[str, str]:
    return {name: connection.execute("select pg_get_functiondef(%s::regprocedure) as text",
                                     (f"library.{name}()",)).fetchone()["text"] for name in FUNCTIONS}


def test_the_migration_changes_only_the_join_and_runs_again_unchanged(many_files):
    connection, _token = many_files
    cured = _definitions(connection)
    assert all(re.search(r"full join \w+ n using|full join old_files o on", text) for text in cured.values()), cured

    connection.execute(MIGRATION.read_text(encoding="utf-8"))
    assert _definitions(connection) == cured

    # A newer body, as another migration may have written it, keeps everything but its join.
    name = "capture_relation_file_updates"
    newer = cured[name].replace(" full join ", "\n join ").replace("begin", "begin\n  -- a newer body", 1)
    connection.execute(newer)
    connection.execute(MIGRATION.read_text(encoding="utf-8"))
    assert _definitions(connection)[name] == newer.replace("\n join ", " full join ")


def test_the_migration_does_not_wait_for_a_running_publication(many_files):
    """A scan's open transaction has changed files, so its triggers have run; an update replaces their functions."""
    connection, token = many_files
    connection.execute(CHANGED_FILES, (f"/{token}%",))
    with isolatedPostgres._connect(os.environ[isolatedPostgres.SETUP_DATABASE_ENV]) as other:
        cured = _definitions(other)["capture_relation_file_updates"]
        other.execute("set local lock_timeout = '1s'")
        other.execute(cured.replace(" full join ", " join "))
        other.execute(MIGRATION.read_text(encoding="utf-8"))
        assert _definitions(other)["capture_relation_file_updates"] == cured
        other.rollback()


@pytest.mark.parametrize("name", FUNCTIONS)
def test_the_migration_stops_at_a_body_it_does_not_know(many_files, name):
    connection, _token = many_files
    unknown = _definitions(connection)[name].replace("full join", "left join")
    connection.execute(unknown)
    with pytest.raises(Exception, match=name), connection.transaction():
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
    assert _definitions(connection)[name] == unknown
