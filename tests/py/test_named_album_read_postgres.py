"""The read of named albums, which every tag save makes, finds each song by key whatever the planner knows."""
import json

import psycopg

from music_app.services import scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import scanned_table_rows
from tests.py.test_edits_always_save_postgres import _set_statistics, no_autovacuum  # noqa: F401
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

# Per song, once to find it and once to read it: its file and track, its album, two artists and at most both roots.
ROWS_PER_SONG = 10


def _songs(fixture, album, count):
    return [{**fixture.entry(f"Owner/{album}/{number:03}.flac", album=album), "title": f"{album} song {number}",
             "track_number": number} for number in range(1, count + 1)]


def test_live_a_named_album_without_statistics_reads_its_own_songs_only(
        no_autovacuum, watcher_repair_inventory):  # noqa: F811
    """The planner, without statistics, read all of the library's tracks again for each of the album's songs."""
    fixture = watcher_repair_inventory
    fixture.seed(*_songs(fixture, "Century", 100), *_songs(fixture, "Neighbour", 100))
    _set_statistics(fixture, analysed=False)
    sql = persistence._load_file_entries_sql(targeted_albums=True)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.row_factory = psycopg.rows.tuple_row
        (key,), = connection.execute("select album_key from library.local_albums where title = 'Century'").fetchall()
        params = {"source": persistence._SOURCE, "album_keys": [key]}
        paths = [row[0] for row in connection.execute(sql, params).fetchall()]
        (plan,), = connection.execute("explain (analyze, format json) " + sql, params).fetchall()

    assert paths == sorted(entry["path"] for entry in _songs(fixture, "Century", 100))
    plan = json.loads(plan)[0]["Plan"] if isinstance(plan, str) else plan[0]["Plan"]
    read = scanned_table_rows(plan)
    assert read <= ROWS_PER_SONG * len(paths), f"{read} rows read for {len(paths)} songs"
