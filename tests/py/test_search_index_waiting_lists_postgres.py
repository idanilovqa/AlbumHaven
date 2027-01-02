"""Trial only, never merged: new entries of a GIN index wait in a list beside it, which every search reads whole. How
long may that list grow on the indexes that searches read? A first scan of 15,000 made-up albums with 40,000 songs for
each limit, twice and in opposite orders; measured are its batches of 50 albums, searches beside them and right after
the scan, and saves of one song and of 30 songs. No media is read."""
from __future__ import annotations

import logging
import multiprocessing
import os
from pathlib import Path
from threading import Lock
from time import perf_counter

import pytest

from music_app.services import scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres
from tests.py import test_first_scan_times_postgres as times
from tests.py.test_first_scan_end_postgres import _start_over
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_SETTINGS = {
    "as today, 4 MB": "reset (fastupdate, gin_pending_list_limit)",
    "64 kB": "set (gin_pending_list_limit = 64)",
    "64 kB, songs and files 4 MB": "set (gin_pending_list_limit = 64)",
}
_SONG_INDEXES = ("library.local_track_files_", "library.local_tracks_")


def _limit(fixture, setting, names=None):
    """The trigram indexes of the four tables a search reads, or the named ones."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        names = names or [row["name"] for row in connection.execute(
            "select indexrelid::regclass::text as name from pg_index where indrelid = any(array["
            "'library.local_artists', 'library.local_albums', 'library.local_tracks', 'library.local_track_files'"
            "]::regclass[]) and pg_get_indexdef(indexrelid) like '%gin_trgm_ops%' order by 1").fetchall()]
        for name in names:
            connection.execute(f"alter index {name} {setting}")
        connection.commit()
    return names


def _spread(values):
    ordered = sorted(values)
    return f"half under {ordered[len(ordered) // 2]}, longest {ordered[-3:]}" if ordered else "none"


def _thirty_songs(root, turn):
    songs = {}
    for album in range(6000 + 2 + turn * 18, 6000 + 2 + turn * 18 + 18, 3):  # albums of five songs
        for path, entry in times._album(root, album, turn + 1).items():
            songs[path] = {**entry, "title": f"{entry['title']} again"}
    assert len(songs) == 30
    return songs


@pytest.mark.parametrize("order", [list(_SETTINGS) + list(_SETTINGS)[::-1]], ids=["each limit twice"])
def test_how_long_the_waiting_lists_may_grow(watcher_repair_inventory, capsys, monkeypatch, order):  # noqa: F811
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Measured on GitHub's runners only.")
    from music_app.services import gallery_projection_postgres, scan_state, state as state_service

    fixture, began = watcher_repair_inventory, perf_counter()
    monkeypatch.setattr(gallery_projection_postgres, "schedule_full_gallery_projection_refresh", lambda *_a, **_k: None)
    config, spawn = {**fixture.config, "CACHE_MAX_AGE_SECONDS": 0}, multiprocessing.get_context("spawn")
    root, adapter_type = fixture.roots[0]["path"], type(fixture.adapter)
    albums = [times._album(root, album) for album in range(times.ALBUMS)]
    entries = {path: entry for album in albums for path, entry in album.items()}
    store = adapter_type.persist_targeted_inventory_mutation
    names = None
    for name in order:
        _start_over(fixture)
        names = _limit(fixture, _SETTINGS[name], names)
        if "songs and files" in name:
            _limit(fixture, "reset (gin_pending_list_limit)", [one for one in names if one.startswith(_SONG_INDEXES)])

        def say(text, name=name):
            with capsys.disabled():
                print(f"[waiting-list] {perf_counter() - began:6.0f} s  {name}: {text}", flush=True)

        answers, took = spawn.Queue(), []
        # Only albums of the first 200 batches: the others are not stored yet when it starts.
        reader = spawn.Process(target=times._reader, args=(fixture.config, answers, 9_000), daemon=True)

        def storing(adapter, *args, took=took, reader=reader, **kwargs):
            begun = perf_counter()
            result = store(adapter, *args, **kwargs)
            if kwargs.get("caller") == "scan_batch":
                took.append(round((perf_counter() - begun) * 1000))
                if len(took) == 200:
                    reader.start()
            return result

        monkeypatch.setattr(adapter_type, "persist_targeted_inventory_mutation", storing)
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
            library_state, config=config, logger=logging.getLogger("waiting-list"), force=True, cache_lock=Lock(),
            scan_music_incremental=walk,
            refresh_relation_views=ending("whole", state_service.refresh_relation_views_for_state),
            finish_quick_scan=ending("short", state_service.finish_quick_scan_for_state),
            start_manual_cover_refresh=lambda **_options: {}, start_background_cover_refresh=lambda **_options: None,
            request_relation_catch_up=lambda: None)
        scanned = perf_counter() - begun
        beside = answers.get(timeout=600)
        reader.join(60)
        assert (ends, library_state["scan_outcome"], len(took)) == (["short"], "completed", 300)
        say(f"scan {scanned:.1f} s; batches of 50 albums, ms: {_spread(took)}; the last hundred: {_spread(took[200:])}")
        say("searches beside the batches, ms: " + "; ".join(f"{kind} {_spread(ms)}" for kind, ms in beside.items()))

        answers = spawn.Queue()
        reader = spawn.Process(target=times._reader, args=(fixture.config, answers), daemon=True)
        reader.start()
        after = answers.get(timeout=600)
        reader.join(60)
        say("searches after the scan, ms: " + "; ".join(f"{kind} {_spread(ms)}" for kind, ms in after.items()))

        adapter = persistence.PostgresScanCacheAdapter(fixture.config)
        for kind, songs in (
            ("one album's song", [times._album(root, 9000 - turn, turn + 1) for turn in range(30)]),
            ("30 songs", [_thirty_songs(root, turn) for turn in range(15)]),
        ):
            saves = []
            for changed in songs:
                begun = perf_counter()
                adapter.persist_targeted_inventory_mutation(
                    root_id="repair-main", active_file_entries=changed, caller="tag_edit")
                saves.append(round((perf_counter() - begun) * 1000))
            say(f"saves of {kind}, ms: {_spread(saves)}")
        say(f"{len(names)} indexes; pages that still waited: {times._sort_in_waiting_entries(fixture)}")
