"""Trial only, never merged: what the one publication of the whole library at the end of a first scan does while it holds
the publication lock, and what a user waits for meanwhile. 15,000 made-up albums of ten songs, published in batches first,
as a first scan does (with 40,000 songs: test_final_publication_hold_40000_postgres.py). The user's saves and reads run in
a process of their own, as the app's pages do beside its worker."""
from __future__ import annotations

import logging
import multiprocessing
import os
import re
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path
from time import perf_counter

import psycopg
import pytest

from music_app.services import scan_cache_persistence as persistence
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, _finish_live_startup, watcher_repair_inventory,
)

ALBUMS, BATCH = 15_000, 200
TEN = (10,)  # the songs of an album, in turns
ROUNDS = 3


def _album(root, album, songs, change=0):
    folder, artist = Path(root) / f"Artist {album // 10:04d}" / f"Album {album:05d}", f"Artist {album // 10:04d}"
    return {path: {
        "path": path, "mtime": 1_700_000_000.0 + change, "size": 1000, "album": f"Album {album:05d}",
        "album_artist": artist, "artist": artist, "title": f"Song {number}{' changed' * bool(change and number == 1)}",
        "track_number": number, "disc_number": 1, "duration_seconds": 60, "year": 1970 + album % 50, "edition": "",
        "album_rating": 0, "library_root_id": "repair-main", "library_root_category": "main_library",
        "exception_type": None,
    } for number in range(1, songs[album % len(songs)] + 1) for path in (str(folder / f"{number:02d}.flac"),)}


def _asked_by() -> str:
    """The app's function that sent the statement, past the ones that only pass statements on."""
    frame = sys._getframe(2)
    while frame is not None:
        name, file = frame.f_code.co_name, frame.f_code.co_filename.replace("\\", "/")
        if "/music_app/" in file and not name.startswith(("_execute_", "<")):
            return f"{file.rsplit('/', 1)[1][:-3]}.{name}:{frame.f_lineno}"
        frame = frame.f_back
    return "test"


def _target(query) -> str:
    text = query if isinstance(query, str) else str(query)
    written = re.search(r"\b(insert into|update|delete from)\s+(\w+\.\w+)", text, re.I)
    read = re.search(r"\bfrom\s+(\w+\.\w+)", text, re.I)
    if written:
        return f"{written.group(1).lower()} {written.group(2)}"
    return f"read {read.group(1)}" if read else " ".join(text.split())[:50]


class _Held:
    """One open connection, and the time of each statement and of the app between two of them while the lock is held."""

    def __init__(self, url):
        self.connection, self.spent = isolatedPostgres._connect(url), defaultdict(lambda: [0, 0.0])
        self.locked_at = self.released_at = None
        self.on_lock = lambda: None
        self._last = 0.0
        held = self

        class Cursor(psycopg.Cursor):
            def execute(self, query, *args, **kwargs):
                asked_by, begun = _asked_by(), perf_counter()
                try:
                    return super().execute(query, *args, **kwargs)
                finally:
                    held.note(asked_by, _target(query), begun)
                    if held.locked_at is None and "save_snapshot" in asked_by and "advisory" in str(query):
                        held.locked_at = held._last = perf_counter()
                        held.on_lock()

        self.connection.cursor_factory = Cursor
        opened = self.connection.pipeline

        class Pipeline:
            def __init__(self, asked_by):
                self.pipeline, self.asked_by = opened(), asked_by

            def __enter__(self):
                return self.pipeline.__enter__()

            def __exit__(self, *error):
                begun = perf_counter()
                try:
                    return self.pipeline.__exit__(*error)
                finally:
                    held.note(self.asked_by, "end of a pipeline", begun)

        self.connection.pipeline = lambda: Pipeline(_asked_by())

    def note(self, asked_by, what, begun):
        now = perf_counter()
        if self.locked_at is not None and self.released_at is None:
            for name, seconds in ((f"{asked_by} | {what}", now - begun),
                                  (f"APP before {asked_by} | {what}", begun - self._last)):
                self.spent[name][0] += 1
                self.spent[name][1] += seconds
        self._last = now

    def __call__(self, *_args, **_options):
        return self

    def __enter__(self):
        return self.connection

    def __exit__(self, kind, _error, _trace):
        begun = perf_counter()
        self.connection.rollback() if kind else self.connection.commit()
        self.note("the end", "commit", begun)
        if self.locked_at is not None and self.released_at is None:
            self.released_at = perf_counter()


def _user(config, root, songs, asked, answers):
    """One user beside the scan: a tag save, a cover chosen half a second later, and reads until both are done."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    browse, adapter = PostgresLibraryBrowseRepository(config), persistence.PostgresScanCacheAdapter(config)
    while (turn := asked.get()) is not None:
        took, failed = defaultdict(list), []

        def timed(name, action, took=took, failed=failed):
            begun = perf_counter()
            try:
                action()
            except Exception as error:  # the class only: a message may name the connection
                failed.append(f"{name}: {type(error).__name__}")
            took[name].append(round((perf_counter() - begun) * 1000))

        song = _album(root, ALBUMS - 1 - turn, songs, turn + 1)
        covered = set(_album(root, ALBUMS - 100 - turn, songs))
        saves = [threading.Thread(target=timed, args=arguments) for arguments in (
            ("a tag save", lambda: adapter.persist_targeted_inventory_mutation(
                root_id="repair-main", active_file_entries=song, caller="tag_edit")),
            ("a cover chosen", lambda: adapter.persist_cover_selection(
                track_paths=covered, selected_cover_path=None, cover_selection_origin="user", cover_revision=f"r{turn}",
                remote_cover_url=f"https://img.example/{turn}.jpg")),
        )]
        for save in saves:
            save.start()
            time.sleep(0.5)
        number = 0
        while number == 0 or any(save.is_alive() for save in saves):
            number += 1
            album = (number * 997) % ALBUMS
            timed("a search", lambda: browse.build_search_payload(
                query_params={"q": f"Album {album:05d}", "surface": "albums"}))
            timed("an album opened", lambda: browse.build_album_detail_payload(
                f"artist {album // 10:04d}::album {album:05d}")["tracks"][songs[album % len(songs)] - 1])
            time.sleep(0.2)
        answers.put((dict(took), failed))


def test_what_the_last_publication_holds(watcher_repair_inventory, capsys):  # noqa: F811
    measure(watcher_repair_inventory, capsys, TEN)


def measure(fixture, capsys, songs):
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Measured on GitHub's runners only.")
    root, roots, began = fixture.roots[0]["path"], {item["id"] for item in fixture.roots}, perf_counter()

    def say(text):
        with capsys.disabled():
            print(f"[final-hold] {perf_counter() - began:6.0f} s  {text}", flush=True)

    app_lines = logging.Handler()
    app_lines.emit = lambda record: "Library publication" in record.getMessage() and say(f"app: {record.getMessage()}")
    persistence._LOGGER.addHandler(app_lines)
    persistence._LOGGER.setLevel(logging.INFO)

    whole = {path: entry for album in range(ALBUMS) for path, entry in _album(root, album, songs).items()}
    fixture.adapter.save_snapshot(_album(root, 0, songs), "watcher-repair", 1.0, observed_library_root_ids=roots)
    _finish_live_startup(fixture.config)
    for first in range(0, ALBUMS, BATCH):
        brought = {
            path: entry for album in range(first, first + BATCH) for path, entry in _album(root, album, songs).items()}
        fixture.adapter.persist_targeted_inventory_mutation(
            root_id="repair-main", active_file_entries=brought, rebase_under_lock=lambda _latest, b=brought: b,
            caller="scan_batch")
        _finish_live_reconciliation(fixture.config)
        if first % 3000 == 0:
            say(f"{first + BATCH} albums published in batches")
    say(f"every album published in batches: {len(whole)} songs")

    spawn = multiprocessing.get_context("spawn")
    asked, answers = spawn.Queue(), spawn.Queue()
    user = spawn.Process(target=_user, args=(fixture.config, root, songs, asked, answers), daemon=True)
    user.start()
    failures = []

    def waited():
        took, failed = answers.get(timeout=900)
        failures.extend(failed)
        return {name: {"times": len(each), "longest_ms": max(each)} for name, each in took.items()}

    def watch(stop, blocked):
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            connection.autocommit = True
            while not stop.wait(0.1):
                for row in connection.execute(
                        "select query from pg_stat_activity where datname = current_database()"
                        " and cardinality(pg_blocking_pids(pid)) > 0").fetchall():
                    blocked[" ".join(row["query"].split())[:110]] += 1

    try:
        asked.put(90)
        waited()  # the first one plans and loads
        for turn in range(ROUNDS):
            asked.put(91 + turn)
            say(f"quiet: {waited()}")
            held, written, stop, blocked = _Held(fixture.runtime_url), [], threading.Event(), defaultdict(int)
            held.on_lock = lambda turn=turn: asked.put(turn)
            watcher = threading.Thread(target=watch, args=(stop, blocked))
            watcher.start()

            def look(connection, written=written):
                written.extend(dict(row) for row in connection.execute(
                    "select relname as name, n_tup_ins as new, n_tup_upd as updated, n_tup_del as deleted"
                    " from pg_stat_xact_user_tables where n_tup_ins + n_tup_upd + n_tup_del > 0 order by 1").fetchall())

            begun = perf_counter()
            try:
                persistence.PostgresScanCacheAdapter(fixture.config, connect=held).save_snapshot(
                    whole, "watcher-repair", 2.0, observed_library_root_ids=roots, before_commit=look,
                    rebuild_relation_projection=True)  # as a full scan's last publication does
                seconds = perf_counter() - begun
                beside = waited()
            finally:
                stop.set()
                watcher.join()
                held.connection.close()
            hold = held.released_at - held.locked_at
            app = sum(time_ for name, (_, time_) in held.spent.items() if name.startswith("APP"))
            say(f"publication {turn + 1}: {seconds:.1f} s, before the lock {held.locked_at - begun:.1f} s,"
                f" held {hold:.2f} s, of it the app between statements {app:.2f} s")
            for name, (count, time_) in sorted(held.spent.items(), key=lambda item: -item[1][1])[:32]:
                if time_ >= 0.1:
                    say(f"  {time_:6.2f} s {count:6d}x {name}")
            say(f"  rows written: {written}")
            say(f"  beside it: {beside}; failed so far: {failures}")
            for query, samples in sorted(blocked.items(), key=lambda item: -item[1]):
                say(f"  waited for a lock about {samples / 10:.1f} s: {query}")
            _finish_live_reconciliation(fixture.config)
    finally:
        asked.put(None)
        user.join(30)
        persistence._LOGGER.removeHandler(app_lines)
    assert failures == []
