"""Diagnosis on a trial branch, never merged: how many names a tag save asks the published aliases for, and whether the
next save waits for the publication lock because of that read.

30,000 small real songs in 1,000 compilations of 30 artists each (6,000 artists in all), the production app with its worker.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py import test_ordinary_scan_measurement_postgres as scans
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

ALBUMS, SONGS, ARTISTS, TIMES = 1000, 30, 6000, 8


def _write_library(root) -> None:
    import struct

    packed = (44100 << 44) | (1 << 41) | (15 << 36) | (44100 * 200)
    info = struct.pack(">HH", 4096, 4096) + bytes(6) + packed.to_bytes(8, "big") + bytes(16)
    empty_song = b"fLaC" + bytes((0x80,)) + len(info).to_bytes(3, "big") + info + bytes(4096)

    def write(album: int) -> None:
        folder = root / f"Compilation {album:04d}"
        folder.mkdir(parents=True)
        for number in range(1, SONGS + 1):
            path = folder / f"{number:02d} Song.flac"
            path.write_bytes(empty_song)
            scans._write_title(path, f"Song {number}", {
                "album": f"Compilation {album:04d}", "artist": f"Artist {(album * SONGS + number) % ARTISTS:04d}",
                "albumartist": "Various Artists", "tracknumber": str(number), "date": "2000", "genre": "Rock"})

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(write, range(ALBUMS)))


def test_what_a_save_asks_the_aliases_for(monkeypatch, tmp_path, capsys):
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Measured on GitHub's Windows runners only.")
    monkeypatch.setattr(scans, "RESULTS", scans.RESULTS.with_name("alias-lookup"))
    scans.RESULTS.mkdir(parents=True, exist_ok=True)

    def say(text: str) -> None:
        with capsys.disabled():
            print(f"[alias-lookup] {text}", flush=True)

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    root = tmp_path / "media"
    root.mkdir()
    _write_library(root)
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    PostgresLibraryRootSettingsStore({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url, "MUSIC_DIR": str(root)}).save_settings({
        "main_library_roots": [{"id": "main", "path": str(root), "layout_mode": "artist",
                                "category": "main_library_roots"}],
        "hoarding_library_roots": [], "new_arrivals_roots": [],
    })

    def stored(sql: str):
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute(sql).fetchall()

    def finished_scans() -> list[str]:
        return [row["state"] for row in stored(
            "select state from ops.background_jobs where kind = 'library.scan' and finished_at is not null order by id")]

    saves = []
    app = scans._App(tmp_path, runtime_url)
    page = app.page
    try:
        if not finished_scans() and not page.status()["scan_in_progress"]:
            page.json("POST", "/refresh-api", {"full_rescan": True})
        scans._wait_for_the_scan(page, finished_scans, 0)
        entries = stored("""select count(*) as n from library.local_relation_projection_entries
            where section = 'alias_to_canonical'""")[0]["n"]
        say(f"alias entries: {entries}")
        time.sleep(60)  # what follows a first scan
        keys = iter([row["album_key"] for row in stored("select album_key from library.local_albums order by title")])

        def save(kind: str, songs: int, key: str) -> None:
            album = page.json("GET", "/album-details?" + urlencode({"album_key": key}))["album"]
            paths = [track["path"] for track in album["tracks"]][:songs]
            mark = f"Edited {time.time_ns()}"
            begun, started = time.time(), time.perf_counter()
            answer = page.json("POST", "/utilities/edit-tags", {
                "confirmed": True, "album": album,
                "updates": {path: {"title" if kind == "titles" else "album": mark} for path in paths}})
            answered = (time.perf_counter() - started) * 1000
            state, deadline = answer.get("save_task_status"), time.monotonic() + 180
            while state not in ("completed", "failed"):
                assert time.monotonic() < deadline, "the save did not end"
                time.sleep(0.02)
                state = page.json("GET", f"/utilities/save-task/{answer['save_task_id']}").get("status")
            assert state == "completed", "the save failed"
            saves.append({"kind": kind, "songs": songs, "answered_ms": answered, "begun": begun, "ended": time.time(),
                          "phases": answer.get("phase_timings_ms")})

        for _turn in range(TIMES):
            for songs in (1, 5, 30):
                for kind in ("titles", "album"):
                    # Two saves in a row on two albums: the second meets what the first left running.
                    save(kind, songs, next(keys))
                    save(kind, songs, next(keys))
        time.sleep(5)
        lines = [line for process in ("server", "worker")
                 for line in scans._probe_lines(process, saves[0]["begun"], time.time())]
        groups = defaultdict(list)
        for one in saves:
            groups[one["kind"], one["songs"]].append(one)
        for (kind, songs), group in groups.items():
            within = [line for line in lines if any(one["begun"] <= line["at"] <= one["ended"] for one in group)]
            reads, locks = defaultdict(list), defaultdict(list)
            for line in within:
                if "aliases" in line:
                    reads[line["caller"], line["lock"]].append(line)
                elif "held_ms" in line:
                    locks[line["lock"]].append(line)
            answered = [one["answered_ms"] for one in group]
            say(f"{kind}, {songs} songs: answered median {statistics.median(answered):.0f} ms, slowest {max(answered):.0f}")
            for (caller, lock), each in reads.items():
                say(f"  aliases read by {caller}, lock {lock}: {len(each)} times, names {min(x['aliases'] for x in each)}"
                    f"-{max(x['aliases'] for x in each)}, median {statistics.median(x['ms'] for x in each):.2f} ms,"
                    f" slowest {max(x['ms'] for x in each):.2f}")
            for lock, each in locks.items():
                say(f"  lock {lock}: {len(each)} times, longest wait {max(x['wait_ms'] for x in each):.0f} ms,"
                    f" longest hold {max(x['held_ms'] for x in each):.0f} ms")
    finally:
        app.stop()
        (scans.RESULTS / "saves.json").write_text(json.dumps(saves), encoding="utf-8")
