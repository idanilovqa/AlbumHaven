"""Trial only, never merged: a first scan of 15,000 made-up albums with 40,000 songs, with the end it had (the whole
library published once more) and the one it has now. Measured are the scan, the longest wait of a tag save and of a cover
from the end's lock on, the first searches and opened albums of a new process, and the planner's refresh with a save
beside it. The user's saves and reads run in processes of their own. No media is read."""
from __future__ import annotations

import logging
import multiprocessing
import os
import threading
import time
from collections import defaultdict
from pathlib import Path
from threading import Lock
from time import perf_counter

import pytest

from music_app.services import bulk_save_statistics, scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres
from tests.py.test_first_scan_end_postgres import _start_over
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

ALBUMS, SONGS = 15_000, (1, 2, 5)


def _album(root, album, change=0):
    artist = f"Artist {album // 10:04d}"
    folder = Path(root) / artist / f"Album {album:05d}"
    return {path: {
        "path": path, "mtime": 1_700_000_000.0 + change, "size": 1000, "album": f"Album {album:05d}",
        "album_artist": artist, "artist": artist, "title": f"Song {number}{' changed' * bool(change and number == 1)}",
        "track_number": number, "disc_number": 1, "duration_seconds": 60, "year": 1970 + album % 50, "edition": "",
        "album_rating": 0, "library_root_id": "repair-main", "library_root_category": "main_library",
        "exception_type": None,
    } for number in range(1, SONGS[album % len(SONGS)] + 1) for path in (str(folder / f"{number:02d}.flac"),)}


def _saves(config, root, turns, took, failed):
    """A tag save and a cover half a second later, each turn on albums of its own."""
    adapter = persistence.PostgresScanCacheAdapter(config)

    def timed(name, action):
        begun = perf_counter()
        try:
            action()
        except Exception as error:  # the class only: a message may name the connection
            failed.append(f"{name}: {type(error).__name__}")
        took[name].append(round((perf_counter() - begun) * 1000))

    for turn in turns:
        song, covered = _album(root, ALBUMS - 1 - turn, turn + 1), set(_album(root, ALBUMS - 1000 - turn))
        threads = [threading.Thread(target=timed, args=arguments) for arguments in (
            ("tag save", lambda song=song: adapter.persist_targeted_inventory_mutation(
                root_id="repair-main", active_file_entries=song, caller="tag_edit")),
            ("cover", lambda covered=covered, turn=turn: adapter.persist_cover_selection(
                track_paths=covered, selected_cover_path=None, cover_selection_origin="user", cover_revision=f"r{turn}",
                remote_cover_url=f"https://img.example/{turn}.jpg")),
        )]
        for thread in threads:
            thread.start()
            time.sleep(0.5)
        for thread in threads:
            thread.join()


def _saver(config, root, begin, ended, answers):
    begin.wait()
    took, failed = defaultdict(list), []

    def turns():
        for turn in range(900):
            if ended.is_set():
                return
            yield turn

    _saves(config, root, turns(), took, failed)
    answers.put((dict(took), failed))


def _reader(config, answers):
    """A page opened right after the scan, by a process that has no connection and no plan yet."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    browse, took = PostgresLibraryBrowseRepository(config), defaultdict(list)
    for number in range(20):
        album = (number * 997 + 13) % ALBUMS
        for name, action in (
            ("album search", lambda: browse.build_search_payload(
                query_params={"q": f"Album {album:05d}", "surface": "albums"})),
            ("artist search", lambda: browse.build_search_payload(
                query_params={"q": f"Artist {album // 10:04d}", "surface": "artists"})),
            ("album opened", lambda: browse.build_album_detail_payload(
                f"artist {album // 10:04d}::album {album:05d}")["tracks"][0]),
        ):
            begun = perf_counter()
            action()
            took[name].append(round((perf_counter() - begun) * 1000))
    answers.put(dict(took))


def _analyzed(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = connection.execute(
            "select stats.relname, analyze_count, autoanalyze_count, reltuples from pg_stat_user_tables stats"
            " join pg_class on pg_class.oid = stats.relid where stats.relname = any(%s)",
            (["local_albums", "local_tracks", "local_track_files"],)).fetchall()
    return {row["relname"]: (row["analyze_count"], row["autoanalyze_count"], int(row["reltuples"])) for row in rows}


@pytest.mark.parametrize("order", [("whole", "short"), ("short", "whole")], ids=["whole first", "short first"])
def test_a_first_scan_with_either_end(watcher_repair_inventory, capsys, monkeypatch, order):  # noqa: F811
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Measured on GitHub's runners only.")
    from music_app.services import gallery_projection_postgres, scan_state, state as state_service

    fixture, began = watcher_repair_inventory, perf_counter()
    monkeypatch.setattr(gallery_projection_postgres, "schedule_full_gallery_projection_refresh", lambda *_a, **_k: None)
    config = {**fixture.config, "CACHE_MAX_AGE_SECONDS": 0}
    root, spawn, failures = fixture.roots[0]["path"], multiprocessing.get_context("spawn"), []
    albums = [_album(root, album) for album in range(ALBUMS)]
    entries = {path: entry for album in albums for path, entry in album.items()}

    def say(text):
        with capsys.disabled():
            print(f"[first-scan] {perf_counter() - began:6.0f} s  {text}", flush=True)

    stored, refresh = type(fixture.adapter).stores_any_file, bulk_save_statistics.BulkSaveStatistics.refresh
    lock_sql = persistence._inventory_publication_advisory_lock_sql
    for end in order:
        _start_over(fixture)
        monkeypatch.setattr(type(fixture.adapter), "stores_any_file",
                            stored if end == "short" else lambda _adapter: True)
        begin, ended, answers = spawn.Event(), spawn.Event(), spawn.Queue()
        saver = spawn.Process(target=_saver, args=(fixture.config, root, begin, ended, answers), daemon=True)
        saver.start()
        marks, refreshed = {}, []

        def locking(*args, marks=marks, begin=begin, **kwargs):
            if kwargs.get("caller") in ("snapshot_save", "quick_scan") and "lock" not in marks:
                marks["lock"] = perf_counter()
                threading.Timer(0.2, begin.set).start()
            return lock_sql(*args, **kwargs)

        def refreshing(self, refreshed=refreshed):
            begun = perf_counter()
            refresh(self)
            if self._active:
                refreshed.append(round((perf_counter() - begun) * 1000))

        monkeypatch.setattr(persistence, "_inventory_publication_advisory_lock_sql", locking)
        monkeypatch.setattr(bulk_save_statistics.BulkSaveStatistics, "refresh", refreshing)
        library_state = {
            "file_cache": {}, "albums": [], "last_scan": 0.0, "scan_mode": "background", "scan_in_progress": True,
            "relation_views": {"artists": []}, "relation_projection_ready": True,
            "relation_projection_rebuild_reason": "healthy"}
        ends = []

        def walk(*, publication_state, on_entries_ready, **_options):
            publication_state["observed_library_root_ids"] = {item["id"] for item in fixture.roots}
            for album in albums:
                on_entries_ready("repair-main", {str(Path(next(iter(album))).parent): album}, False, frozenset(album))
            return dict(entries), 3.0

        def ending(name, run, marks=marks, ends=ends, library_state=library_state):
            def finish(**options):
                ends.append(name)
                marks.setdefault("end", perf_counter())
                return run(library_state, config, **options)
            return finish

        begun = perf_counter()
        scan_state.refresh_library_state(
            library_state, config=config, logger=logging.getLogger("first-scan"), force=True, cache_lock=Lock(),
            scan_music_incremental=walk,
            refresh_relation_views=ending("whole", state_service.refresh_relation_views_for_state),
            finish_quick_scan=ending("short", state_service.finish_quick_scan_for_state),
            start_manual_cover_refresh=lambda **_options: {}, start_background_cover_refresh=lambda **_options: None,
            request_relation_catch_up=lambda: None)
        done = perf_counter()
        reader_answers = spawn.Queue()
        analyzed = _analyzed(fixture)
        reader = spawn.Process(target=_reader, args=(fixture.config, reader_answers), daemon=True)
        ended.set()
        saved, failed = answers.get(timeout=600)
        reader.start()
        read = reader_answers.get(timeout=600)
        failures.extend(failed)
        say(f"{end} end, ran {ends}, {library_state['scan_outcome']}: scan {done - begun:.1f} s, of it from the end's start"
            f" {done - marks['end']:.1f} s, from its lock {done - marks['lock']:.1f} s;"
            f" batches {library_state.get('scan_progressive_publication')}")
        say(f"{end} end, saves from its lock on, ms: " + "; ".join(
            f"{name} longest {max(times)}, all {times[:40]}" for name, times in saved.items()) + f"; failed {failed}")
        say(f"{end} end, first reads, ms: {read}")
        say(f"{end} end, planner refreshes ms {refreshed}; analyzed by hand, by the server, rows known: {analyzed}")
        assert set(ends) == {end} and library_state["scan_outcome"] == "completed"

        took = defaultdict(list)
        _saves(fixture.config, root, [950], took, failures)
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            begun = perf_counter()
            connection.execute("select library.analyze_bulk_scan_save_tables()")
            refresh_ms = round((perf_counter() - begun) * 1000)
            _saves(fixture.config, root, [951], took, failures)  # beside the refresh's open transaction
        say(f"{end} end, a refresh {refresh_ms} ms; saves before and beside it: {dict(took)}")
        saver.join(30)
        reader.join(30)
    assert failures == []
