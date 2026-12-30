"""How long migrations 0970 and 0971 take, and which locks they hold, on 15,000 stored rows. A run-only measurement."""
from __future__ import annotations

import json
import statistics
from pathlib import Path
from time import perf_counter

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import AMBER, GROUP, NOW, RELEASE, _seed

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
RELEASES = "library.local_album_musicbrainz_releases"
LEFTOVERS = "library.local_album_musicbrainz_leftovers"
ROWS = 15000


def _albums(connection):
    connection.execute(
        "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
        " select library_id, artist_id, 'meas-' || n, 'Album ' || n, 1994, '{}'::jsonb from library.local_albums"
        " cross join generate_series(1, %s) n where album_key = 'rel-cedar'", (ROWS,))


def _measure(url, capsys, name, table):
    """The migration twelve times on the same stored rows, each time taken back."""
    sql, times = (MIGRATIONS / name).read_text(encoding="utf-8"), []
    for _turn in range(12):
        with isolatedPostgres._connect(url) as connection, connection.transaction(force_rollback=True):
            began = perf_counter()
            connection.execute(sql)
            times.append((perf_counter() - began) * 1000)
            modes = sorted(row["mode"] for row in connection.execute(
                "select mode from pg_locks where relation = %s::regclass and pid = pg_backend_pid()", (table,)))
    with isolatedPostgres._connect(url) as connection:
        stored = connection.execute(f"select count(*) as rows, pg_size_pretty(pg_total_relation_size(%s::regclass)) as size"
                                    f" from {table}", (table,)).fetchone()
    with capsys.disabled():  # A passing test's numbers are read in the run's log.
        print(f"[migration-time] {name[:4]} on {stored['rows']} rows ({stored['size']}): first {times[0]:.1f} ms,"
              f" median {statistics.median(times):.1f} ms, longest {max(times):.1f} ms, locks {modes}")
    assert stored["rows"] >= ROWS


def test_0970_on_stored_decisions(monkeypatch, capsys):
    url, _repository, _ids, _seeded = _seed(monkeypatch)
    pairing = json.dumps([{"disc_number": 1, "track_number": n, "release_disc": 1, "release_position": n,
                           "length_delta_s": 0.5, "joined": False} for n in range(1, 13)])
    with isolatedPostgres._connect(url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'A', %s)", (GROUP, NOW))
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                           " values (%s, %s, 'A', %s)", (RELEASE, GROUP, NOW))
        _albums(connection)
        connection.execute(
            f"insert into {RELEASES} (library_id, album_key, state, artist_mbid, release_group_mbid, release_mbid,"
            " match_quality, track_pairing, track_order_differs, track_order_cause, decision_source, matcher_version,"
            " observed_at)"
            " select library_id, album_key, 'release', %s, %s, %s,"
            " case when id %% 5 = 0 then 'reordered' else 'order_exact' end, %s::jsonb, id %% 5 = 0,"
            " case when id %% 10 = 0 then 'songs_exchanged' end, 'automatic', 19, %s"
            " from library.local_albums where album_key like 'meas-%%'", (AMBER, GROUP, RELEASE, pairing, NOW))
    _measure(url, capsys, "0970_store_crossed_titles_of_an_album_in_order.sql", RELEASES)


def test_0971_on_stored_song_sets(monkeypatch, capsys):
    url, _repository, _ids, _seeded = _seed(monkeypatch)
    with isolatedPostgres._connect(url) as connection:
        # The table as it is before 0971, by the migration's own way back: its first pass makes the column and the key.
        connection.execute(
            f"alter table {LEFTOVERS} drop constraint local_album_musicbrainz_leftovers_pkey, drop column set_number,"
            " add constraint local_album_musicbrainz_leftovers_pkey primary key (library_id, album_key, folder)")
        _albums(connection)
        connection.execute(
            f"insert into {LEFTOVERS} (library_id, album_key, folder, outcome, track_ids, observed_at)"
            " select library_id, album_key, 'Artist/Album ' || id || '/CD2', 'none', array[id, id + 1, id + 2, id + 3], %s"
            " from library.local_albums where album_key like 'meas-%%'", (NOW,))
    _measure(url, capsys, "0971_keep_every_song_set_of_a_folder.sql", LEFTOVERS)
