"""Trial only, never merged: a first scan of 15,000 made-up albums with 40,000 songs as the app is today, with short
waiting lists beside the search indexes, and with the new end as well; each twice, in both orders, and each from the
empty gallery a start prepares. Measured are the scan, its
batches of 50 albums, a user's saves of one song and of 30 songs beside them and after the scan, and album and artist
searches beside the batches and right after the scan. Beside each save and search stands a plain arithmetic loop, which
shows how fast the computer was just then. No media is read."""
from __future__ import annotations

import logging
import multiprocessing
import os
from pathlib import Path
from threading import Lock
from time import perf_counter

import pytest

from music_app.services import relation_projection_postgres as relations
from music_app.services import scan_cache_persistence as persistence
from tests.py import test_first_scan_times_postgres as times
from tests.py.test_first_scan_end_postgres import _start_over
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

# Whether the scan's own transactions keep the lists short, and its end: today's publishes everything once more.
_SETTINGS = {"today": (False, "whole"), "short lists": (True, "whole"), "both changes": (True, "short")}


def _spread(values):
    ordered = sorted(values)
    return f"half under {ordered[len(ordered) // 2]}, longest {ordered[-3:]}" if ordered else "none"


def _thirty_songs(root, turn):
    songs = {}
    for album in range(2 + turn * 18, 2 + turn * 18 + 18, 3):  # albums of five songs
        for path, entry in times._album(root, album, turn + 1).items():
            songs[path] = {**entry, "title": f"{entry['title']} again"}
    assert len(songs) == 30
    return songs


def _saves(config, root, albums, turns):
    """Saves of one song and of 30 songs, each after a plain arithmetic loop."""
    adapter, took = persistence.PostgresScanCacheAdapter(config), {"one song": [], "30 songs": [], "loop": []}
    for turn in turns:
        for kind, songs in (("one song", times._album(root, albums - turn, turn + 1)),
                            ("30 songs", _thirty_songs(root, turn) if turn % 2 == 0 else None)):
            if songs is None:
                continue
            begun = perf_counter()
            sum(range(1_000_000))
            looped = perf_counter()
            adapter.persist_targeted_inventory_mutation(
                root_id="repair-main", active_file_entries=songs, caller="tag_edit")
            took["loop"].append(round((looped - begun) * 1000))
            took[kind].append(round((perf_counter() - looped) * 1000))
    return took


def _saver(config, root, answers):
    answers.put(_saves(config, root, 4000, range(20)))


def test_a_first_scan_today_and_with_short_waiting_lists(watcher_repair_inventory, capsys, monkeypatch):  # noqa: F811
    compare(watcher_repair_inventory, capsys, monkeypatch, ["today", "short lists", "short lists", "today"])


def compare(fixture, capsys, monkeypatch, order):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Measured on GitHub's runners only.")
    from music_app.services import gallery_projection_postgres, scan_state, state as state_service

    began = perf_counter()
    monkeypatch.setattr(gallery_projection_postgres, "schedule_full_gallery_projection_refresh", lambda *_a, **_k: None)
    config, spawn = {**fixture.config, "CACHE_MAX_AGE_SECONDS": 0}, multiprocessing.get_context("spawn")
    root, adapter_type = fixture.roots[0]["path"], type(fixture.adapter)
    albums = [times._album(root, album) for album in range(times.ALBUMS)]
    entries = {path: entry for album in albums for path, entry in album.items()}
    store = adapter_type.persist_targeted_inventory_mutation
    stored, kept_short = adapter_type.stores_any_file, relations._KEEP_SEARCH_LISTS_SHORT
    for name in order:
        _start_over(fixture)
        lists_short, expected_end = _SETTINGS[name]
        short = expected_end == "short"
        monkeypatch.setattr(relations, "_KEEP_SEARCH_LISTS_SHORT", kept_short if lists_short else frozenset())
        monkeypatch.setattr(adapter_type, "stores_any_file", stored if short else lambda _adapter: True)

        def say(text, name=name):
            with capsys.disabled():
                print(f"[waiting-list] {perf_counter() - began:6.0f} s  {name}: {text}", flush=True)

        answers, saved, took = spawn.Queue(), spawn.Queue(), []
        saver = spawn.Process(target=_saver, args=(fixture.config, root, saved), daemon=True)
        # Only albums of the first 200 batches: the others are not stored yet when it starts.
        reader = spawn.Process(target=times._reader, args=(fixture.config, answers, 9_000), daemon=True)

        def storing(adapter, *args, took=took, reader=reader, saver=saver, **kwargs):
            begun = perf_counter()
            result = store(adapter, *args, **kwargs)
            if kwargs.get("caller") == "scan_batch":
                took.append(round((perf_counter() - begun) * 1000))
                if len(took) == 110:
                    saver.start()  # 5,500 albums are stored, its own among them
                elif len(took) == 200:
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
        saves = saved.get(timeout=600)
        saver.join(60)
        assert (set(ends), library_state["scan_outcome"], len(took)) == ({expected_end}, "completed", 300)
        say(f"ran {ends}; scan {scanned:.1f} s; batches of 50 albums, ms: {_spread(took)}; the last hundred: {_spread(took[200:])}")
        say("saves beside the batches, ms: " + "; ".join(f"{kind} {_spread(ms)}" for kind, ms in saves.items()))
        say("searches beside the batches, ms: " + "; ".join(f"{kind} {_spread(ms)}" for kind, ms in beside.items()))

        answers = spawn.Queue()
        reader = spawn.Process(target=times._reader, args=(fixture.config, answers), daemon=True)
        reader.start()
        after = answers.get(timeout=600)
        reader.join(60)
        say("searches after the scan, ms: " + "; ".join(f"{kind} {_spread(ms)}" for kind, ms in after.items()))

        saves = _saves(fixture.config, root, 9000, range(20, 50))
        say("saves after the scan, ms: " + "; ".join(f"{kind} {_spread(ms)}" for kind, ms in saves.items()))
        say(f"pages that still waited: {times._sort_in_waiting_entries(fixture)}")
