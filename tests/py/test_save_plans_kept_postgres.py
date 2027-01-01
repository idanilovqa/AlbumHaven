"""A tag save's statements keep their plan on the connection that saves, instead of being planned for every save."""
import psycopg
import pytest

from music_app.services import cache, foreground_requests, postgres_connections
from music_app.services import scan_cache_persistence as persistence
from tests.py.test_edits_always_save_postgres import (  # noqa: F401
    _hold_background_owners, _seed_albums, numbered_library,
)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

# Each statement by a part only it has.
STATEMENTS = {"named albums": "targeted_files as materialized", "covers": "with repaired_albums as materialized",
              "album identity": "as blocked_by_ordered_selection"}
# The driver prepares a statement only after five uses, PostgreSQL then plans it for its values five times before it
# may keep a plan, and a save's work is spread over two pooled connections. So of the 30 prepared uses in a round
# about 20 run on a kept plan; new statistics may cost another planning. A list whose length is known never keeps one.
SAVES_PER_ROUND = 40


def _save(fixture, album):
    previous = {entry["path"]: dict(entry) for entry in fixture.tracks[2:]}
    updated = {path: {**entry, "album": album} for path, entry in previous.items()}
    with foreground_requests.foreground_request():
        cache.persist_structural_tag_edit_for_config(
            fixture.config, changed_paths=set(previous), previous_file_entries=previous,
            updated_file_entries=updated, changed_field_names={"album"})
    fixture.tracks = [updated.get(entry["path"], entry) for entry in fixture.tracks]


def test_live_a_tag_save_keeps_its_plans_on_the_app_s_own_connection(numbered_library, monkeypatch):  # noqa: F811
    fixture = numbered_library
    _hold_background_owners(monkeypatch)
    # In a library of a few albums every plan costs the same, and any form of the statements would keep its plan.
    _seed_albums(fixture, 2000)
    seen, execute = {}, psycopg.Connection.execute

    def heard(connection, query, *args, **kwargs):
        if any(part in str(query) for part in STATEMENTS.values()):
            seen[id(connection)] = connection
        return execute(connection, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", heard)
    # The second round begins on newly opened connections.
    for opened in range(2):
        postgres_connections.close_pools()
        seen.clear()
        for number in range(SAVES_PER_ROUND // 2):
            _save(fixture, f"Side {opened} {number}")
            _save(fixture, fixture.tracks[0]["album"])
        plans = {name: [0, 0] for name in STATEMENTS}
        for connection in seen.values():
            for name, part in STATEMENTS.items():
                for kept, made in connection.cursor(row_factory=psycopg.rows.tuple_row).execute(
                        "select generic_plans, custom_plans from pg_prepared_statements"
                        " where position(%s in statement) > 0 and statement not like '%%pg_prepared_statements%%'",
                        (part,)).fetchall():
                    plans[name][0] += kept
                    plans[name][1] += made
            connection.rollback()
        print(f"plans kept and made, round {opened}: {plans}")
        planned_each_time = [name for name, (kept, made) in plans.items() if kept <= made]
        assert not planned_each_time, (planned_each_time, plans)


@pytest.mark.parametrize(("files", "kept"), [(1, True), (100, True), (101, False)])
def test_the_covers_of_many_files_are_still_planned_for_their_number(files, kept):
    """For hundreds of files the plan made for that number reads less, and planning no longer counts."""
    sql = " ".join(persistence._moved_cover_entries_sql(files).split())
    assert sql.count("any(array(select unnest(%(active_paths)s::text[])))") == (2 if kept else 0)
    assert sql.count("any(%(active_paths)s::text[])") == (0 if kept else 2)
