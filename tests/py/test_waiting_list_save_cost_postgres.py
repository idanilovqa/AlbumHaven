"""Trial only, never merged: does a shorter waiting list beside the search indexes cost a save of 30 songs time?

A library of 15,000 made-up albums with 40,000 songs, as the server's cleaner leaves it. Twelve rounds; in each one
every setting gets a block of its own, in an order that moves on by one each round. A block starts with empty lists,
then two saves that are not counted (the lists then hold what some saves left), then eleven that are: 132 a setting.

The rule, written down before the first run. A setting's figure in a round is the mean of its eleven saves, not the
median, so a save that sorts a full list in counts. Each round gives the difference to today's setting. A setting is
SLOWER if it is higher in at least 10 of the 12 rounds, or if the mean difference is more than twice its standard
error above zero. Today's setting runs a second time under another name: if that one is judged slower or faster by the
same rule, the measurement says nothing. What the measurement could have missed is given as twice the standard error."""
from __future__ import annotations

import os
import statistics
from time import perf_counter

import pytest

from music_app.services import scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres
from tests.py import test_first_scan_times_postgres as times
from tests.py.test_first_scan_end_postgres import _scan, _start_over
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

ROUNDS, UNCOUNTED, COUNTED = 12, 2, 11
TABLES = ("local_artists", "local_albums", "local_tracks", "local_track_files")
TODAY = "4 MB"
_SETTINGS = {  # the limit in kB of the artist and album indexes, and of the song and file indexes
    TODAY: (4096, 4096), "4 MB again": (4096, 4096), "64 kB": (64, 64), "128 kB": (128, 128),
    "64 kB, songs and files 4 MB": (64, 4096),
}


def _indexes(connection):
    return [(row["name"], row["relname"]) for row in connection.execute(
        "select indexrelid::regclass::text as name, tables.relname from pg_index"
        " join pg_class tables on tables.oid = indrelid join pg_namespace on pg_namespace.oid = tables.relnamespace"
        " where nspname = 'library' and tables.relname = any(%s)"
        " and pg_get_indexdef(indexrelid) like '%%gin_trgm_ops%%' order by 1", (list(TABLES),)).fetchall()]


def _clean(fixture, parameters=None):
    """As the server's cleaner leaves the tables; `parameters` keep it from coming by itself meanwhile."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.commit()
        connection.autocommit = True
        for table in TABLES:
            if parameters:
                connection.execute(f"alter table library.{table} {parameters}")
            connection.execute(f"vacuum (analyze) library.{table}")


def _begin_block(fixture, limits):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for name, table in _indexes(connection):
            connection.execute("select gin_clean_pending_list(%s::regclass)", (name,))
            limit = limits[table in ("local_tracks", "local_track_files")]
            connection.execute(f"alter index {name} set (gin_pending_list_limit = {limit})")
        connection.commit()


def _thirty_songs(root, turn):
    songs = {path: {**entry, "title": f"{entry['title']} again"}
             for place in range(6) for path, entry in times._album(root, 2 + 3 * (6 * turn + place), 1).items()}
    assert len(songs) == 30
    return songs


def test_what_a_shorter_waiting_list_costs_a_save_of_30_songs(watcher_repair_inventory, capsys):  # noqa: F811
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Measured on GitHub's runners only.")
    fixture = watcher_repair_inventory
    root = fixture.roots[0]["path"]
    _start_over(fixture)
    _state, ends = _scan(fixture, {path: entry for album in range(times.ALBUMS)
                                   for path, entry in times._album(root, album).items()})
    assert ends == ["short"]
    adapter, names, turn = persistence.PostgresScanCacheAdapter(fixture.config), list(_SETTINGS), 0
    means, longest, every = ({name: [] for name in names} for _ in range(3))
    try:
        for number in range(ROUNDS):
            _clean(fixture, "set (autovacuum_enabled = false)")
            for name in names[number % len(names):] + names[:number % len(names)]:
                _begin_block(fixture, _SETTINGS[name])
                took = []
                for _ in range(UNCOUNTED + COUNTED):
                    songs, turn = _thirty_songs(root, turn), turn + 1
                    begun = perf_counter()
                    adapter.persist_targeted_inventory_mutation(
                        root_id="repair-main", active_file_entries=songs, caller="tag_edit")
                    took.append((perf_counter() - begun) * 1000)
                means[name].append(statistics.mean(took[UNCOUNTED:]))
                longest[name].append(max(took[UNCOUNTED:]))
                every[name].extend(took[UNCOUNTED:])
    finally:
        _clean(fixture, "reset (autovacuum_enabled)")
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            for name, _table in _indexes(connection):
                connection.execute(f"alter index {name} reset (gin_pending_list_limit)")
            connection.commit()

    verdicts = {}
    with capsys.disabled():
        for name in names:
            differences = [one - today for one, today in zip(means[name], means[TODAY])]
            mean, error = statistics.mean(differences), statistics.stdev(differences) / ROUNDS ** 0.5
            higher = sum(one > 0 for one in differences)
            verdicts[name] = ("slower" if higher >= 10 or mean > 2 * error > 0 else
                              "faster" if ROUNDS - higher >= 10 and name != TODAY or mean < -2 * error < 0 else "the same")
            print(f"[save-cost] {name}: {len(every[name])} saves, mean {statistics.mean(every[name]):.1f} ms, half under"
                  f" {statistics.median(every[name]):.1f}, longest {max(every[name]):.0f}, a block's longest in the middle"
                  f" {statistics.median(longest[name]):.0f}; against today {mean:+.1f} ms, twice its standard error"
                  f" {2 * error:.1f}, higher in {higher} of {ROUNDS}: {verdicts[name]};"
                  f" rounds {[round(one, 1) for one in differences]}", flush=True)
    assert verdicts["4 MB again"] == "the same", "the same setting differs from itself: this measurement says nothing"
