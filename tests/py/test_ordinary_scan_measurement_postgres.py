"""Diagnosis on a trial branch, never merged: what an ordinary scan costs, as a user meets it.

40,000 small real songs in 4,000 folders, the production app with its worker process, and the status menu's scan (POST
/refresh-api); a scan the app starts by itself runs the same job. Batches of 50 and of 200 albums in turns, each while a user searches, clicks an
artist, opens an album and saves, with a second save close behind every other one, and while a second page stands open on the gallery.
"""
from __future__ import annotations

import http.client
import json
import os
import random
import re
import socket
import statistics
import struct
import subprocess
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

ROOT = Path(__file__).resolve().parents[2]
ARTISTS, ALBUMS, SONGS = 400, 4000, 10
USERS_ALBUMS = 100  # the last albums belong to the user's saves; no scan finds a change there
RESULTS = ROOT / "test-results" / "regression-gates" / "ordinary-scan"
CASES = (  # name, folders, changed songs in each, rounds
    ("0", 0, 0, 3), ("300 in 300 folders", 300, 1, 8), ("3000 in 3000 folders", 3000, 1, 8),
)
SIZES = (50, 200)
ROUNDS = 8
LAST_START_SECONDS = 150 * 60


def _folder(root: Path, album: int) -> Path:
    return root / f"Artist {album % ARTISTS:03d}" / f"Album {album:04d}"


def _song(root: Path, album: int, number: int) -> Path:
    return _folder(root, album) / f"{number:02d} Song.flac"


def _write_title(path: Path, title: str, tags: dict[str, str] | None = None) -> None:
    from mutagen.flac import FLAC

    audio = FLAC(path)
    for key, value in {**(tags or {}), "title": title}.items():
        audio[key] = [value]
    audio.save()


def _write_library(root: Path) -> None:
    from PIL import Image

    cover = BytesIO()
    Image.new("RGB", (600, 600), (40, 90, 140)).save(cover, "JPEG")
    packed = (44100 << 44) | (1 << 41) | (15 << 36) | (44100 * 200)
    info = struct.pack(">HH", 4096, 4096) + bytes(6) + packed.to_bytes(8, "big") + bytes(16)
    empty_song = b"fLaC" + bytes((0x80,)) + len(info).to_bytes(3, "big") + info + bytes(4096)

    def write(album: int) -> None:
        folder, artist = _folder(root, album), f"Artist {album % ARTISTS:03d}"
        folder.mkdir(parents=True)
        (folder / "cover.jpg").write_bytes(cover.getvalue())
        for number in range(1, SONGS + 1):
            path = _song(root, album, number)
            path.write_bytes(empty_song)
            _write_title(path, f"Song {number}", {
                "album": f"Album {album:04d}", "artist": artist, "albumartist": artist, "tracknumber": str(number),
                "date": str(1970 + album % 50), "genre": "Rock"})

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(write, range(ALBUMS)))


class _Page:
    """One signed-in browser's requests."""

    def __init__(self, port: int):
        self.port, self.cookies = port, {}

    def request(self, method: str, target: str, body: bytes | None = None, **headers):
        # A connection per request, as the browser's own pool is not under test.
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=180)
        try:
            if self.cookies:
                headers["Cookie"] = "; ".join(f"{name}={value}" for name, value in self.cookies.items())
            if method == "POST":
                headers["Origin"] = f"http://127.0.0.1:{self.port}"
                headers["X-Album-Haven-CSRF"] = self.cookies.get("__Host-album_haven_csrf", "")
            connection.request(method, target, body, headers)
            response = connection.getresponse()
            content = response.read()
            for header in response.headers.get_all("Set-Cookie") or ():
                name, _, value = header.partition(";")[0].partition("=")
                self.cookies[name] = value
            return response.status, content
        finally:
            connection.close()

    def json(self, method: str, target: str, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        status, content = self.request(method, target, body, **{"Content-Type": "application/json"} if body else {})
        assert status == 200, f"{method} {target.partition('?')[0]} answered {status}: {content[:300]!r}"
        return json.loads(content)

    def sign_in(self) -> None:
        _status, page = self.request("GET", "/login")
        token = re.search(rb'name="csrf_token" value="([^"]+)"', page)[1].decode()
        status, content = self.request("POST", "/login", urlencode({
            "csrf_token": token, "username": isolatedPostgres.PERFORMANCE_AUTH_USERNAME,
            "password": isolatedPostgres.PERFORMANCE_AUTH_PASSWORD, "return_to": "/health",
        }).encode(), **{"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        assert status == 200 and "__Host-album_haven_session" in self.cookies, f"sign-in answered {status}"

    def status(self) -> dict:
        return self.json("GET", "/status")


class _App:
    def __init__(self, temp_root: Path, runtime_url: str):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.log = open(RESULTS / "server.log", "ab")
        self.process = subprocess.Popen(
            [sys.executable, "-m", "tests.e2e.support.ordinaryScanApp", str(port), str(temp_root)], cwd=ROOT,
            env={**os.environ, "ORDINARY_SCAN_RUNTIME_URL": runtime_url, "ALBUM_HAVEN_SCAN_PROBE": str(RESULTS)},
            stdin=subprocess.PIPE, stdout=self.log, stderr=subprocess.STDOUT)
        self.page = _Page(port)
        deadline = time.monotonic() + 600
        while True:
            assert self.process.poll() is None, "the app ended while it started; see server.log"
            try:
                self.page.request("GET", "/health")
                break
            except OSError:
                assert time.monotonic() < deadline, "the app did not start"
                time.sleep(0.5)
        self.page.sign_in()

    def stop(self) -> None:
        self.process.stdin.close()
        try:
            self.process.wait(90)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.log.close()


class _OpenPage:
    """A page left open on the gallery, by the rules of library-live-events.js and gallery-refresh-and-status.js: live events
    are gathered for 150 ms and lead to a status read at most once a second; the status is read once a second during a scan
    and every 3 s otherwise; a moved inventory revision reloads the view, during a scan at most every 5 s. Modelled, no browser."""

    def __init__(self, page: _Page):
        self.page, self.counts, self.failures = page, defaultdict(int), []
        self._stop, self._changed = threading.Event(), threading.Event()
        status = page.status()
        self.revision = int(status.get("inventory_mutation_revision") or 0)
        self._stream = http.client.HTTPConnection("127.0.0.1", page.port, timeout=180)
        self._stream.request("GET", "/api/live/library-events", headers={
            "Cookie": "; ".join(f"{name}={value}" for name, value in page.cookies.items())})
        self._answer = self._stream.getresponse()
        assert self._answer.status == 200, f"the live events answered {self._answer.status}"
        self._threads = [threading.Thread(target=self._listen, daemon=True), threading.Thread(target=self._follow)]
        for thread in self._threads:
            thread.start()

    def _listen(self) -> None:
        try:
            while line := self._answer.readline():
                if line.startswith(b"event: "):
                    self.counts["live events"] += 1
                    self._changed.set()
        except (OSError, ValueError, AttributeError):
            pass  # the page closed
        if not self._stop.is_set():
            self.failures.append("the live events ended")

    def _follow(self) -> None:
        busy, pending, next_poll, next_live, last_reload = False, False, 0.0, 0.0, 0.0
        while not self._stop.is_set():
            live = self._changed.wait(max(0.0, min(0.25, next_poll - time.monotonic())))
            if live and time.monotonic() >= next_live:
                time.sleep(0.15)
                self._changed.clear()
                next_live = time.monotonic() + 1
                pending = True
                self.counts["status reads for live events"] += 1
            elif time.monotonic() < next_poll:
                if live:
                    self._stop.wait(0.05)
                continue
            try:
                status = self.page.status()
                self.counts["status reads"] += 1
                revision = int(status.get("inventory_mutation_revision") or 0)
                pending, self.revision = pending or revision > self.revision, max(revision, self.revision)
                busy = bool(status["scan_in_progress"] or status.get("relations_in_progress"))
                due = not busy or (status["scan_in_progress"] and status.get("scan_phase") != "finalizing"
                                   and not status.get("relations_in_progress") and time.monotonic() - last_reload >= 5)
                if pending and due:
                    pending, last_reload = False, time.monotonic()
                    self.counts["view reloads"] += 1
                    self.page.json("GET", "/view-data?" + urlencode({"surface": "albums"}))
            except Exception as error:
                self.failures.append(f"open page: {type(error).__name__}: {str(error)[:200]}")
            next_poll = time.monotonic() + (1 if busy else 3)

    def taken(self) -> dict[str, int]:
        return dict(self.counts)

    def close(self) -> None:
        self._stop.set()
        self._threads[1].join()
        self._stream.close()


class _User:
    """A search, an artist click and an album opening in turn, one every 0.3 s; one song saved every 4 s, and every other time
    a song of another album 0.1 s after it."""

    def __init__(self, page: _Page, album_keys: list[str], own_keys: list[str], seed: int):
        self.page, self.album_keys, self.own_keys = page, album_keys, own_keys
        self.random = random.Random(seed)
        self.times: list[dict] = []
        self.failures: list[str] = []
        self._stop = threading.Event()
        self._threads = [threading.Thread(target=self._pace, args=arguments) for arguments in (
            (0.3, (self._search, self._artist, self._album)), (4.0, (self._save, self._save_two)))]

    def __enter__(self):
        for thread in self._threads:
            thread.start()
        return self

    def __exit__(self, *_error):
        self._stop.set()
        for thread in self._threads:
            thread.join()

    def _pace(self, every: float, actions) -> None:
        due, turn = time.monotonic(), 0
        while not self._stop.is_set():
            action = actions[turn % len(actions)]
            started_at, started = time.time(), time.perf_counter()
            try:
                action()
                if action not in (self._save, self._save_two):
                    self.times.append({"at": started_at, "kind": action.__name__[1:],
                                       "ms": (time.perf_counter() - started) * 1000})
            except Exception as error:
                self.failures.append(f"{action.__name__[1:]}: {type(error).__name__}: {str(error)[:200]}")
            turn, due = turn + 1, max(due + every, time.monotonic())
            self._stop.wait(max(0.0, due - time.monotonic()))

    def _search(self) -> None:
        self.page.json("GET", "/view-data?" + urlencode(
            {"surface": "albums", "q": f"Album {self.random.randrange(ALBUMS):04d}"}))

    def _artist(self) -> None:
        self.page.json("GET", "/view-data?" + urlencode(
            {"surface": "albums", "artist": f"Artist {self.random.randrange(ARTISTS):03d}"}))

    def _album(self) -> None:
        self.page.json("GET", "/album-details?" + urlencode({"album_key": self.random.choice(self.album_keys)}))

    def _save(self) -> None:
        self._save_one(self.random.choice(self.own_keys), "one-song save")

    def _save_two(self) -> None:
        first_key, second_key = self.random.sample(self.own_keys, 2)
        ended = []

        def first() -> None:
            try:
                self._save_one(first_key, "first of two saves")
            except Exception as error:
                self.failures.append(f"first of two saves: {type(error).__name__}: {str(error)[:200]}")
            ended.append(time.time())

        thread = threading.Thread(target=first)
        thread.start()
        time.sleep(0.1)
        second = self._save_one(second_key, "second of two saves")
        thread.join()
        if ended[0] <= second["at"]:
            second["kind"] = "second save, the first had ended"

    def _save_one(self, album_key: str, kind: str) -> dict:
        album = self.page.json("GET", "/album-details?" + urlencode({"album_key": album_key}))["album"]
        path = self.random.choice(album["tracks"])["path"]
        started_at, started = time.time(), time.perf_counter()
        saved = self.page.json("POST", "/utilities/edit-tags", {
            "confirmed": True, "album": album, "updates": {path: {"title": f"Saved {time.time_ns()}"}}})
        status, deadline = saved.get("save_task_status"), time.monotonic() + 180
        while status not in ("completed", "failed"):
            assert time.monotonic() < deadline, "the save did not end"
            time.sleep(0.05)
            status = self.page.json("GET", f"/utilities/save-task/{saved['save_task_id']}").get("status")
        assert status == "completed", "the save failed"
        save = {"at": started_at, "kind": kind, "ms": (time.perf_counter() - started) * 1000}
        self.times.append(save)
        return save


def _wait_for_the_scan(page: _Page, finished_scans, before: int, seconds: float = 1200) -> float:
    """Until the page shows no scan and the scan's job after the ``before`` earlier ones has ended; the moment the page
    showed it. (The page's own scan counter stays at zero here: the worker counts its scans itself.)"""
    deadline, shown_at = time.monotonic() + seconds, 0.0
    while time.monotonic() < deadline:
        status = page.status()
        shown_at = 0.0 if status["scan_in_progress"] else shown_at or time.time()
        if shown_at:
            states = finished_scans()
            if len(states) > before:
                assert states[-1] == "succeeded" and status["scan_outcome"] == "completed", (states[-1], status["scan_outcome"])
                return shown_at
            assert time.time() - shown_at < 60, f"no scan runs and none ended: {_last_state(status, states)}"
        time.sleep(0.25)
    raise AssertionError(f"the scan did not end: {_last_state(status, finished_scans())}")


def _last_state(status: dict, states: list[str]) -> str:
    shown = {name: status.get(name) for name in (
        "scan_in_progress", "scan_phase", "scan_outcome", "scan_processed", "scan_total", "scan_elapsed_seconds")}
    return f"page {shown}, ended scans {states[-3:]}"


def _probe_lines(process: str, start: float, end: float) -> list[dict]:
    lines = []
    for file in RESULTS.glob(f"{process}-*.jsonl"):
        for text in file.read_text(encoding="utf-8").splitlines():
            try:
                line = json.loads(text)
            except ValueError:
                continue  # the line being written
            if start <= line["at"] <= end + 1:
                lines.append(line)
    return lines


def _spread(values: list[float]) -> str:
    return f"median {statistics.median(values):.0f}, slowest {max(values):.0f} ({len(values)})" if values else "none"


def test_what_an_ordinary_scan_costs(monkeypatch, tmp_path, capsys):
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("Measured on GitHub's Windows runners only.")
    begun = time.monotonic()
    RESULTS.mkdir(parents=True, exist_ok=True)

    def say(text: str) -> None:
        with capsys.disabled():
            print(f"[ordinary-scan] {time.monotonic() - begun:6.0f} s  {text}", flush=True)

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    root = tmp_path / "media"
    root.mkdir()
    _write_library(root)
    say(f"wrote {ALBUMS * SONGS} songs")
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    PostgresLibraryRootSettingsStore({"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url, "MUSIC_DIR": str(root)}).save_settings({
        "main_library_roots": [{"id": "main", "path": str(root), "layout_mode": "artist",
                                "category": "main_library_roots"}],
        "hoarding_library_roots": [], "new_arrivals_roots": [],
    })

    def stored(sql: str, *values):
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute(sql, values).fetchall()

    def finished_scans() -> list[str]:
        return [row["state"] for row in stored(
            "select state from ops.background_jobs where kind = 'library.scan' and finished_at is not null order by id")]

    (RESULTS / "batch-albums").write_text("200")
    during: dict[tuple[str, str], list[float]] = defaultdict(list)
    in_batch: dict[tuple[str, str], list[float]] = defaultdict(list)
    without: dict[str, list[float]] = defaultdict(list)
    scans, failures, open_page = [], [], None
    app = _App(tmp_path, runtime_url)
    try:
        if not finished_scans() and not app.page.status()["scan_in_progress"]:
            app.page.json("POST", "/refresh-api", {"full_rescan": True})
        _wait_for_the_scan(app.page, finished_scans, 0)
        files = stored("select count(*) as n from library.local_track_files where not scan_cache_stale")[0]["n"]
        assert files == ALBUMS * SONGS, files
        say("the first scan has stored the library")
        keys = [row["album_key"] for row in stored("select album_key from library.local_albums order by title")]
        assert len(keys) == ALBUMS
        time.sleep(60)  # what follows a first scan
        open_page = _OpenPage(app.page)

        def user(seed: int) -> _User:
            return _User(app.page, keys[:-USERS_ALBUMS], keys[-USERS_ALBUMS:], seed)

        def without_a_scan(seed: int) -> None:
            with user(seed) as now:
                time.sleep(60)
            failures.extend(now.failures)
            assert not failures, failures[:5]
            for one in now.times:
                without[one["kind"]].append(one["ms"])

        def change(folders: int, songs: int, mark: str) -> None:
            chosen = random.Random(mark).sample(range(ALBUMS - USERS_ALBUMS), folders)
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(lambda one: _write_title(_song(root, *one), mark),
                              [(album, number) for album in chosen for number in range(1, songs + 1)]))

        def measure(name: str, size: int, mark: str, expected: int) -> None:
            (RESULTS / "batch-albums").write_text(str(size))
            before = len(finished_scans())
            case, name = name, f"{name}, {size} albums a batch"
            now = user(len(scans))
            opened = open_page.taken()
            started = time.time()
            app.page.json("POST", "/refresh-api", {})
            with now:
                ended = _wait_for_the_scan(app.page, finished_scans, before)
            failures.extend(now.failures)
            for one in now.times:
                if one["at"] <= ended:
                    during[name, one["kind"]].append(one["ms"])
            followed = {what: count - opened.get(what, 0) for what, count in open_page.taken().items()}
            found = stored("select count(*) as n from library.local_tracks where title = %s", mark)[0]["n"]
            assert found == expected, f"{name}: {found} changed songs stored, not {expected}"
            time.sleep(2)
            lines = _probe_lines("worker", started, ended)
            assert [line["batch_albums"] for line in lines if "batch_albums" in line] == [size], "another batch size ran"
            steps, holds = defaultdict(list), defaultdict(list)
            for line in lines:
                if "step" in line or "stage" in line:
                    steps[line.get("step") or f"stage {line['stage']}"].append(line["seconds"])
                elif "lock" in line:
                    holds[line["lock"]].append(line["held_ms"])
            batches = [(line["at"] - line["held_ms"] / 1000, line["at"]) for line in lines
                       if line.get("lock") == "scan_batch"]
            for one in now.times:
                if any(one["at"] < end and one["at"] + one["ms"] / 1000 > begin for begin, end in batches):
                    in_batch[name, one["kind"]].append(one["ms"])
            memory = [line["memory_mb"] for line in lines if "memory_mb" in line]
            all_holds = [held for each in holds.values() for held in each]
            job = stored("""select extract(epoch from started_at)::float8 as begun, extract(epoch from finished_at)::float8 as done
                from ops.background_jobs where kind = 'library.scan' and finished_at is not null order by id desc limit 1""")[0]
            scan = {
                "case": case, "size": size, "seconds": round(ended - started, 1),
                "open_page_a_minute": {what: round(count * 60 / (ended - started), 1) for what, count in followed.items()},
                "job_waited_s": round(job["begun"] - started, 1), "job_ran_s": round(job["done"] - job["begun"], 1),
                "steps": {step: [len(each), round(sum(each), 2), round(max(each), 2)] for step, each in steps.items()},
                "lock": {"times": len(all_holds), "longest_ms": max(all_holds, default=0),
                         "sum_ms": round(sum(all_holds))},
                "lock_by_caller": {caller: [len(each), max(each), round(sum(each))] for caller, each in holds.items()},
                "worker_memory_mb": [memory[0], max(memory)] if memory else None,
            }
            scans.append(scan)
            say(json.dumps(scan))

        for turn in range(ROUNDS):
            if turn % 3 == 0:
                without_a_scan(1000 + turn)
            for number, (name, folders, songs, rounds) in enumerate(CASES):
                for size in SIZES if (turn + number) % 2 else tuple(reversed(SIZES)):
                    if turn >= rounds:
                        continue
                    if time.monotonic() - begun > LAST_START_SECONDS:
                        say(f"left out for time: {name}")
                        continue
                    mark = f"Changed {turn}-{number}-{size}"
                    change(folders, songs, mark)
                    measure(name, size, mark, folders * songs)
        without_a_scan(1002)
    finally:
        if open_page is not None:
            open_page.close()
            failures.extend(open_page.failures)
        app.stop()
        log = tmp_path / "worker.log"
        if log.exists():
            say("worker log's end:\n" + "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]))
        (RESULTS / "summary.json").write_text(json.dumps({
            "scans": scans, "without_a_scan": without, "failures": failures,
            "in_batch": [{"case": case, "kind": kind, "ms": each} for (case, kind), each in in_batch.items()],
            "during": [{"case": case, "kind": kind, "ms": each} for (case, kind), each in during.items()],
        }), encoding="utf-8")
        for kind in ("search", "artist", "album", "one-song save", "first of two saves", "second of two saves"):
            say(f"{kind}: without a scan {_spread(without[kind])}")
            for case in dict.fromkeys(case for case, _kind in during):
                say(f"{kind}: during {case}: {_spread(during[case, kind])}; "
                    f"while a batch held the lock: {_spread(in_batch[case, kind])}")
        for name, *_rest in CASES:
            pairs = defaultdict(list)
            for scan in scans:
                if scan["case"] == name:
                    pairs[scan["size"]].append(scan)
            for size, each in pairs.items():
                say(f"{name}, {size} albums: whole scan {_spread([scan['seconds'] for scan in each])} s; batches "
                    f"{[scan['lock_by_caller'].get('scan_batch', [0])[0] for scan in each]}; lock held in all "
                    f"{[scan['lock_by_caller'].get('scan_batch', [0, 0, 0])[2] for scan in each]} ms; longest batch "
                    f"{[scan['lock_by_caller'].get('scan_batch', [0, 0])[1] for scan in each]} ms")
                for what in sorted({what for scan in each for what in scan["open_page_a_minute"]}):
                    say(f"{name}, {size} albums: open page, {what} a minute "
                        f"{_spread([scan['open_page_a_minute'].get(what, 0) for scan in each])}")
            ratios = [one["seconds"] / other["seconds"] for one, other in zip(pairs[50], pairs[200])]
            if ratios:
                say(f"{name}: whole scan, 50 against 200: {[round(ratio, 3) for ratio in ratios]}, "
                    f"median {statistics.median(ratios):.3f}")
    assert failures == []
