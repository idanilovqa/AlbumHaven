"""0982 on real isolated PostgreSQL: what the triggers of an update cost does not depend on how few rows the session
updated first. A session keeps the plans of its first call, and the one made for a single row compared each old row
of a later statement with each new one."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

MIGRATION = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
             / "0982_match_changed_rows_without_comparing_each_with_each.sql")
# How often each function matches its old and new rows by id.
PLACES = {
    "capture_relation_file_updates": 1, "capture_loose_track_file_updates": 1, "mark_file_identity_alias_albums": 1,
    "mark_broken_file_companions": 1, "capture_relation_album_statement": 3, "capture_album_separation_changes": 6}
ROWS = 3000
UPDATES = {
    "local_track_files": "update library.local_track_files set metadata = metadata || '{\"seen\": true}'",
    "local_tracks": "update library.local_tracks set title = title || '.'",
    "local_albums": "update library.local_albums set title = title || '.'",
}


@pytest.fixture
def many_rows(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    fixture.seed(fixture.entry("Harbour Band/Copper Morning/01.flac", artist="Harbour Band", album="Copper Morning"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("insert into library.local_albums (library_id, artist_id, album_key, title)"
                           " select library_id, artist_id, 'many-' || n, 'Many ' || n from library.local_albums,"
                           " generate_series(1, %s) n", (ROWS,))
        connection.execute("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title,"
                           " disc_number, track_number, duration_seconds) select library_id, id, artist_id, album_key,"
                           " title, 1, 1, 200 from library.local_albums where album_key like 'many-%'")
        connection.execute("insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                           " select tracks.id, seeded.library_root_id, seeded.private_path || tracks.track_key,"
                           " seeded.metadata from library.local_track_files seeded, library.local_tracks tracks"
                           " where tracks.track_key like 'many-%'")
        connection.commit()
        connection.autocommit = True
        connection.execute("analyze")
    return fixture.setup_url


def _trigger_times(url, update, first):
    """Milliseconds each trigger takes for all rows, in a session that updated ``first`` rows before."""
    table = update.split()[1]
    with isolatedPostgres._connect(url) as connection:
        if first:
            connection.execute(f"{update} where id in (select id from {table} order by id desc limit %s)", (first,))
        row = connection.execute(f"explain (analyze, format json) {update}").fetchone()
        connection.rollback()
    return {trigger["Trigger Name"]: trigger["Time"] for trigger in row["QUERY PLAN"][0]["Triggers"]}


@pytest.mark.parametrize("table", UPDATES)
def test_a_large_update_costs_the_same_after_an_update_of_one_row(many_rows, table):
    alone = _trigger_times(many_rows, UPDATES[table], first=0)
    after_one = _trigger_times(many_rows, UPDATES[table], first=1)

    assert len(after_one) >= 5, after_one
    # Comparing each row with each took 300 ms to 10 s for these rows; matched once, no trigger comes near.
    slower = {name: (round(alone.get(name, 0), 1), round(ms, 1)) for name, ms in after_one.items()
              if ms > 5 * alone.get(name, 0) + 100}
    assert slower == {}, "trigger: ms in a new session, ms after an update of one row"


def test_every_plain_join_is_changed_however_its_lines_are_broken(watcher_repair_inventory):  # noqa: F811
    """Each function gets its plain joins back, half of them over two lines, and the migration runs again."""
    by_id = r"full\s+join\s+\w+\s+\w\s+(using \(id\)|on o\.id = n\.id)"
    counted = ("select proname as name, regexp_count(pg_get_functiondef(oid), %(by_id)s) as places from pg_proc"
               " where pronamespace = 'library'::regnamespace and proname = any(%(names)s)")
    names = {"by_id": by_id, "names": list(PLACES)}
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        assert {row["name"]: row["places"] for row in connection.execute(counted, names)} == PLACES
        for number, name in enumerate(PLACES):
            definition = connection.execute("select pg_get_functiondef(%s::regprocedure) as text",
                                            (f"library.{name}()",)).fetchone()["text"]
            for join in ("using (id)", "on o.id = n.id"):
                lines = [line.replace(" full join ", "\n        join " if number % 2 else " join ")
                         if join in line else line for line in definition.split("\n")]
                definition = "\n".join(lines)
            connection.execute(definition)
        assert {row["name"]: row["places"] for row in connection.execute(counted, names)} == dict.fromkeys(PLACES, 0)
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        assert {row["name"]: row["places"] for row in connection.execute(counted, names)} == PLACES
        connection.rollback()
