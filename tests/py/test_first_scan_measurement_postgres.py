"""Diagnosis on a trial branch, never merged: the first scan of an empty library with batches of 50 and of 200 albums.

The library of the ordinary scan's measurement, emptied database rows before each scan, a page left open on the gallery.
Each scan is timed until its first albums show, until it ends, and until the relations and the gallery have caught up."""
from __future__ import annotations

import json
import os
import re
import shutil
import statistics
import sys
import threading
import time
from collections import defaultdict

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip
from tests.py.test_ordinary_scan_measurement_postgres import (
    ALBUMS, RESULTS, SONGS, _App, _OpenPage, _probe_lines, _wait_for_the_scan, _write_library)

ORDER = ((200, 50), (50, 200), (200, 50), (50, 200))
LAST_START_SECONDS = 100 * 60
SHOWN = "first albums on the page"


def test_what_a_first_scan_costs(monkeypatch, tmp_path, capsys):
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Measured on GitHub's Windows runners only.")
    begun = time.monotonic()
    RESULTS.mkdir(parents=True, exist_ok=True)

    def say(text: str) -> None:
        with capsys.disabled():
            print(f"[first-scan] {time.monotonic() - begun:6.0f} s  {text}", flush=True)

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    root = tmp_path / "media"
    root.mkdir()
    _write_library(root)
    say(f"wrote {ALBUMS * SONGS} songs")
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    def stored(sql: str):
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute(sql).fetchall()

    def finished_scans() -> list[str]:
        return [row["state"] for row in stored(
            "select state from ops.background_jobs where kind = 'library.scan' and finished_at is not null order by id")]

    def first_scan(size: int) -> dict:
        for name in ("app-data", "session", "tmp"):
            shutil.rmtree(tmp_path / name, ignore_errors=True)
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        PostgresLibraryRootSettingsStore({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url, "MUSIC_DIR": str(root)}).save_settings({
            "main_library_roots": [{"id": "main", "path": str(root), "layout_mode": "artist",
                                    "category": "main_library_roots"}],
            "hoarding_library_roots": [], "new_arrivals_roots": [],
        })
        (RESULTS / "batch-albums").write_text(str(size))
        opened_at, seen, stop, open_page = time.time(), {}, threading.Event(), None
        app = _App(tmp_path, runtime_url)

        def watch() -> None:
            while not stop.is_set() and SHOWN not in seen:
                status, content = app.page.request("GET", "/view-data?surface=albums")
                if status == 200 and re.search(rb"Album \d{4}", content):
                    seen[SHOWN] = time.time()
                stop.wait(0.25)

        watcher = threading.Thread(target=watch)
        try:
            watcher.start()
            open_page = _OpenPage(app.page)
            waited_until = time.monotonic() + 60  # the app starts the first scan of an empty library by itself
            while not stored("select 1 as one from ops.background_jobs where kind = 'library.scan' limit 1"):
                if time.monotonic() > waited_until:
                    asked, answer = app.page.request("POST", "/refresh-api", b"{}", **{"Content-Type": "application/json"})
                    assert asked in (200, 409), (asked, answer[:200])  # 409: it has just begun by itself
                    break
                time.sleep(0.1)
            _wait_for_the_scan(app.page, finished_scans, 0)
            quiet_since, deadline = None, time.monotonic() + 600
            while quiet_since is None or time.time() - quiet_since < 5:
                assert time.monotonic() < deadline, "the relations did not catch up"
                busy = app.page.status().get("relations_in_progress") or stored(
                    "select 1 as one from library.local_relation_dirty_albums limit 1")
                quiet_since = None if busy else quiet_since or time.time()
                time.sleep(0.25)
            watcher.join(30)
            followed = open_page.taken()
        finally:
            stop.set()
            watcher.join()
            if open_page is not None:
                open_page.close()
            app.stop()
        assert open_page.failures == []
        counts = stored("select (select count(*) from library.local_track_files where not scan_cache_stale) as files,"
                        " (select count(*) from library.local_albums) as albums")[0]
        assert (counts["files"], counts["albums"]) == (ALBUMS * SONGS, ALBUMS), dict(counts)
        jobs = stored("""select payload, extract(epoch from started_at)::float8 as begun, extract(epoch from finished_at)::float8 as done
            from ops.background_jobs where kind = 'library.scan' order by id""")
        assert len(jobs) == 1, f"{len(jobs)} scans ran"
        started, done = jobs[0]["begun"], jobs[0]["done"]
        lines = _probe_lines("worker", opened_at, quiet_since)
        assert [line["batch_albums"] for line in lines if "batch_albums" in line] == [size], "another batch size ran"
        holds, steps = defaultdict(list), defaultdict(list)
        for line in lines:
            if "lock" in line:
                holds[line["lock"]].append(line["held_ms"])
            elif "step" in line or "stage" in line:
                steps[line.get("step") or f"stage {line['stage']}"].append(line["seconds"])
        batches = holds.get("scan_batch", [])
        scan = {
            "size": size, "kind": [bool(jobs[0]["payload"].get("force")), jobs[0]["payload"].get("scan_mode")],
            "first shown_s": round(seen[SHOWN] - started, 1) if SHOWN in seen else None,
            "scan_s": round(done - started, 1), "caught_up_s": round(quiet_since - started, 1),
            "batches": len(batches), "batch_lock_ms": round(sum(batches)), "longest_batch_ms": max(batches, default=0),
            "all_locks_ms": {caller: [len(each), round(max(each)), round(sum(each))] for caller, each in holds.items()},
            "steps": {step: [len(each), round(sum(each), 2), round(max(each), 2)] for step, each in steps.items()},
            "open_page": followed,
        }
        say(json.dumps(scan))
        return scan

    scans = []
    try:
        for pair in ORDER:
            if time.monotonic() - begun > LAST_START_SECONDS:
                say("a pair left out for time")
                break
            scans.append({size: first_scan(size) for size in pair})
            assert scans[-1][50]["kind"] == scans[-1][200]["kind"], "the pair ran two kinds of scan"
    finally:
        (RESULTS / "first-scans.json").write_text(json.dumps(scans), encoding="utf-8")
        for what in ("first shown_s", "scan_s", "caught_up_s", "batches", "batch_lock_ms", "longest_batch_ms"):
            for size in (50, 200):
                say(f"{what}, {size} albums a batch: {[pair[size][what] for pair in scans]}")
        for what in ("scan_s", "caught_up_s"):
            ratios = [pair[50][what] / pair[200][what] for pair in scans]
            if ratios:
                say(f"{what}, 50 against 200: {[round(ratio, 3) for ratio in ratios]}, median {statistics.median(ratios):.3f}")
    assert len(scans) >= 3
