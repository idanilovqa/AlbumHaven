"""Trial only, never merged: what a user's save of one song costs right after a new library's first scan, statement by
statement: the app as it is today, with short waiting lists beside the search indexes, and with the new end as well.
Each twice, the second time in the opposite order. In the first round the saves are measured again after the waiting
lists were sorted in, after the tables were tidied and after the planner's figures were refreshed, one after another;
in the second after three minutes of ordinary use. 15,000 made-up albums with 40,000 songs. No media is read."""
from __future__ import annotations

import logging
import os
from collections import defaultdict
from pathlib import Path
from threading import Lock
from time import perf_counter, sleep

import psycopg
import pytest

from music_app.services import relation_projection_postgres as relations
from music_app.services import scan_cache_persistence as persistence
from tests.py import test_first_scan_times_postgres as times
from tests.py.test_first_scan_end_postgres import _start_over
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_search_index_waiting_lists_postgres import _spread

SAVES = 30
# Short waiting lists, and the scan's end.
_ARMS = {"today": (False, "whole"), "short lists": (True, "whole"), "short lists and new end": (True, "short")}


def _steps(fixture, root, monkeypatch, turns):
    """Saves of one song: each one's time, and the time per save of every statement sent."""
    adapter, took, steps = persistence.PostgresScanCacheAdapter(fixture.config), [], defaultdict(float)
    execute, commit = psycopg.Cursor.execute, psycopg.Connection.commit

    def timed(cursor, query, *args, **kwargs):
        begun = perf_counter()
        try:
            return execute(cursor, query, *args, **kwargs)
        finally:
            text = " ".join(str(query).split())
            steps[f"{text[:110]} #{len(text)}"] += perf_counter() - begun

    def committed(connection):
        begun = perf_counter()
        try:
            return commit(connection)
        finally:
            steps["commit"] += perf_counter() - begun

    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Cursor, "execute", timed)
        patch.setattr(psycopg.Connection, "commit", committed)
        for turn in turns:
            song = times._album(root, 9000 - turn, turn + 1)
            begun = perf_counter()
            adapter.persist_targeted_inventory_mutation(
                root_id="repair-main", active_file_entries=song, caller="tag_edit")
            took.append(round((perf_counter() - begun) * 1000))
    return took, {text: round(seconds * 1000 / len(took), 1) for text, seconds in steps.items()}


def _tables(fixture):
    with psycopg.connect(fixture.setup_url) as connection:
        return connection.execute(
            "select relname, pg_total_relation_size(relid) / 1048576 as mb, n_live_tup, n_dead_tup, n_mod_since_analyze,"
            " autovacuum_count, autoanalyze_count, analyze_count from pg_stat_user_tables where schemaname = 'library'"
            " and (pg_total_relation_size(relid) > 4194304 or n_dead_tup > 1000) order by 2 desc").fetchall()


def _tidied(fixture, statement):
    with psycopg.connect(fixture.setup_url, autocommit=True) as connection:
        connection.execute(statement)


def _used_for_three_minutes(fixture, root):
    """A save of one song every five seconds, on albums no measured save touches."""
    adapter = persistence.PostgresScanCacheAdapter(fixture.config)
    for turn in range(36):
        adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries=times._album(root, 5000 - turn, turn + 1), caller="tag_edit")
        sleep(5)


def test_what_a_save_right_after_a_first_scan_costs(watcher_repair_inventory, capsys, monkeypatch):  # noqa: F811
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Measured on GitHub's runners only.")
    from music_app.services import gallery_projection_postgres, scan_state, state as state_service

    fixture, began = watcher_repair_inventory, perf_counter()
    monkeypatch.setattr(gallery_projection_postgres, "schedule_full_gallery_projection_refresh", lambda *_a, **_k: None)
    config = {**fixture.config, "CACHE_MAX_AGE_SECONDS": 0}
    root, adapter_type = fixture.roots[0]["path"], type(fixture.adapter)
    albums = [times._album(root, album) for album in range(times.ALBUMS)]
    entries = {path: entry for album in albums for path, entry in album.items()}
    stored, kept_short = adapter_type.stores_any_file, relations._KEEP_SEARCH_LISTS_SHORT
    first_round = (("the lists were sorted in", lambda: times._sort_in_waiting_entries(fixture)),
                   ("tidying", lambda: _tidied(fixture, "vacuum")),
                   ("new figures", lambda: _tidied(fixture, "analyze")))
    second_round = (("three minutes of use", lambda: _used_for_three_minutes(fixture, root)),)
    for name, stages in [*((name, first_round) for name in _ARMS), *((name, second_round) for name in reversed(_ARMS))]:
        _start_over(fixture)
        lists_short, expected_end = _ARMS[name]
        monkeypatch.setattr(relations, "_KEEP_SEARCH_LISTS_SHORT", kept_short if lists_short else frozenset())
        monkeypatch.setattr(
            adapter_type, "stores_any_file", stored if expected_end == "short" else lambda _adapter: True)

        def say(text, name=name):
            with capsys.disabled():
                print(f"[save-steps] {perf_counter() - began:6.0f} s  {name}: {text}", flush=True)

        library_state = {
            "file_cache": {}, "albums": [], "last_scan": 0.0, "scan_mode": "background", "scan_in_progress": True,
            "relation_views": {"artists": []}, "relation_projection_ready": True,
            "relation_projection_rebuild_reason": "healthy"}

        def walk(*, publication_state, on_entries_ready, **_options):
            publication_state["observed_library_root_ids"] = {item["id"] for item in fixture.roots}
            for album in albums:
                on_entries_ready("repair-main", {str(Path(next(iter(album))).parent): album}, False, frozenset(album))
            return dict(entries), 3.0

        ends = []

        def ending(end, run, ends=ends, library_state=library_state):
            return lambda **options: (ends.append(end), run(library_state, config, **options))[1]

        begun = perf_counter()
        scan_state.refresh_library_state(
            library_state, config=config, logger=logging.getLogger("save-steps"), force=True, cache_lock=Lock(),
            scan_music_incremental=walk,
            refresh_relation_views=ending("whole", state_service.refresh_relation_views_for_state),
            finish_quick_scan=ending("short", state_service.finish_quick_scan_for_state),
            start_manual_cover_refresh=lambda **_options: {}, start_background_cover_refresh=lambda **_options: None,
            request_relation_catch_up=lambda: None)
        assert (ends, library_state["scan_outcome"]) == ([expected_end], "completed")
        say(f"scan {perf_counter() - begun:.1f} s; tables (MB, rows, dead, changed since analyze, cleaned, analyzed by"
            f" itself, analyzed): {_tables(fixture)}")
        for number, (after, prepare) in enumerate((("the scan", None), *stages)):
            if prepare is not None:
                prepare()
                say(f"after {after}: tables {_tables(fixture)}")
            took, steps = _steps(fixture, root, monkeypatch, range(number * SAVES, (number + 1) * SAVES))
            say(f"after {after}: one song, ms: {_spread(took)}; statements {sum(steps.values()):.1f} ms a save")
            for text, ms in sorted(steps.items(), key=lambda item: -item[1])[:16]:
                say(f"after {after}:   {ms} ms  {text}")
