"""0904 on real isolated PostgreSQL: the update triggers of the file table match a statement's old rows with its new
ones once, also in a session whose first update changed one row. A session keeps the plan of its first call, and the one
made for a single row compared each old row of a later statement with each new one."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from uuid import uuid4

import pytest

from tests.e2e.support import isolatedPostgres

MIGRATION = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
             / "0904_match_changed_files_without_comparing_each_with_each.sql")
ROWS = 1000
FUNCTIONS = ("capture_relation_file_updates", "capture_loose_track_file_updates", "mark_file_identity_alias_albums",
             "sync_track_file_text_correction_updates")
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


def _compared_rows(connection, token, first) -> dict[str, int]:
    """Row pairs each joining step of the triggers compared and dropped, after a first update of the files
    ``first`` names."""
    plans = []
    connection.add_notice_handler(lambda notice: plans.append(notice.message_primary))
    connection.execute("load 'auto_explain'")
    for name, value in {
        "auto_explain.log_min_duration": "0", "auto_explain.log_nested_statements": "on",
        "auto_explain.log_analyze": "on", "auto_explain.log_timing": "off", "auto_explain.log_format": "json",
        "auto_explain.log_level": "notice", "client_min_messages": "notice",
    }.items():
        connection.execute("select set_config(%s, %s, true)", (name, value))
    connection.execute(CHANGED_FILES, (f"/{token}{first}",))
    plans.clear()
    connection.execute(CHANGED_FILES, (f"/{token}%",))
    compared: dict[str, int] = {}
    joins = 0

    def visit(node):
        nonlocal joins
        if node["Node Type"] in {"Nested Loop", "Hash Join", "Merge Join"}:
            sides = re.findall(r'"Tuplestore Name": "(\w+)"', json.dumps(node))
            if len(set(sides)) > 1:
                joins += 1
                label = f'{node["Node Type"]} {" ".join(sorted(set(sides)))}'
                compared[label] = max(compared.get(label, 0), node.get("Rows Removed by Join Filter", 0))
        for child in node.get("Plans", ()):
            visit(child)

    for message in plans:
        if "plan:" in message:
            visit(json.loads(message.split("plan:", 1)[1])["Plan"])
    assert joins >= len(FUNCTIONS), "the plans of the triggers' joins were read"
    return compared


# New files fire the triggers with no row: their upsert updates nothing.
@pytest.mark.parametrize("first", ("1", "none"), ids=("one file", "no file"))
def test_many_changed_files_are_matched_once_whatever_was_updated_first(many_files, first):
    compared = _compared_rows(*many_files, first)

    # Each row against each other is a million pairs.
    assert {name: pairs for name, pairs in compared.items() if pairs > ROWS} == {}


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
