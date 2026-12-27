"""The background worker, a process of its own, steps aside for the requests the server has in flight.

Moving the scan into the worker had cost it that: requests were counted in the server's memory alone, so the scan's
pause points never saw one."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from music_app.services import foreground_requests, scan_cache_persistence
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

REPO_ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Only Windows names shared memory without a file.")

# A worker: it follows the server's requests, then steps aside with the limit each line names and says how long it waited.
_WORKER = """
import sys, time
from music_app.services import foreground_requests
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
foreground_requests.follow_server(sys.argv[1])
print("ready", flush=True)
for line in sys.stdin:
    print(foreground_requests.step_aside(float(line)), flush=True)
"""


class _Worker:
    def __init__(self, name: str):
        self._process = subprocess.Popen(
            [sys.executable, "-c", _WORKER, name], cwd=REPO_ROOT, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        assert self._process.stdout.readline().strip() == "ready"

    def ask(self, limit: float) -> None:
        self._process.stdin.write(f"{limit}\n")
        self._process.stdin.flush()

    def waited(self) -> float:
        return float(self._process.stdout.readline())

    def stop(self) -> None:
        self._process.stdin.close()
        self._process.wait(30)
        self._process.stdout.close()


@pytest.fixture
def worker():
    started = _Worker(foreground_requests.share_with_worker())
    yield started
    started.stop()


def test_the_worker_waits_for_the_servers_request_and_goes_on_when_it_ends(worker):
    worker.ask(30)
    assert worker.waited() == 0, "nothing is in flight"

    with foreground_requests.foreground_request():
        with foreground_requests.foreground_request():
            worker.ask(30)
            time.sleep(0.3)
        time.sleep(0.3)  # one of the two has ended
    assert 0.4 < worker.waited() < 20, "it waited for both requests, not for its limit"
    worker.ask(30)
    assert worker.waited() == 0


def test_a_request_that_never_ends_holds_the_worker_no_longer_than_its_limit(worker):
    with foreground_requests.foreground_request():
        worker.ask(0.25)
        assert 0.2 < worker.waited() < 20


def test_a_worker_started_again_follows_the_same_server_and_one_whose_server_is_gone_never_waits(worker):
    name = foreground_requests.share_with_worker()
    with foreground_requests.foreground_request():
        again, orphan = _Worker(name), _Worker(name + "-gone")
        try:
            for process in (again, orphan):
                process.ask(0.25)
            assert again.waited() > 0.2
            assert orphan.waited() == 0
        finally:
            again.stop()
            orphan.stop()


def test_the_supervisor_hands_every_worker_the_servers_name_and_the_worker_follows_it(monkeypatch):
    import music_app
    from music_app.worker import __main__ as worker_main
    from music_app.worker.supervisor import WorkerSupervisor

    command = WorkerSupervisor(source=REPO_ROOT)._command
    name = command[command.index("--follow-requests") + 1]
    assert name == foreground_requests.share_with_worker()

    followed = []
    monkeypatch.setattr(foreground_requests, "follow_server", followed.append)

    class Started(Exception):
        pass

    def start():
        raise Started

    monkeypatch.setattr(music_app, "_create_asgi_runtime_state", start)
    with pytest.raises(Started):
        worker_main.main(["--follow-requests", name])
    assert followed == [name], "before the worker's runtime starts"


# The worker's read of the stored file list, one file a page: it says how many files it read and how long each pause was.
_READER = """
import json, os, sys
from music_app.services import foreground_requests, scan_cache_persistence
foreground_requests.follow_server(sys.argv[1])
scan_cache_persistence._SNAPSHOT_PAGE_ROWS = 1
step_aside, pauses = foreground_requests.step_aside, []
def measured(max_wait_seconds):
    print("page", flush=True)
    pauses.append(step_aside(max_wait_seconds))
    return pauses[-1]
foreground_requests.step_aside = measured
adapter = scan_cache_persistence.PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": os.environ["READER_DATABASE_URL"]})
files = adapter.load_snapshot_strict(sys.argv[2])[0]
print(json.dumps([len(files), pauses]), flush=True)
"""


def test_live_the_scans_next_page_waits_for_the_servers_request(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.seed(*(fixture.entry(f"Kept Artist/Kept/{number:02d}.flac", album="Kept") for number in range(1, 4)))

    def read(during=lambda _reader: None):
        reader = subprocess.Popen(
            [sys.executable, "-c", _READER, foreground_requests.share_with_worker(), "watcher-repair"], cwd=REPO_ROOT,
            env={**os.environ, "READER_DATABASE_URL": fixture.runtime_url}, text=True, stdout=subprocess.PIPE)
        during(reader)
        lines = [line for line in reader.communicate(timeout=120)[0].splitlines() if line != "page"]
        assert reader.returncode == 0
        return json.loads(lines[-1])

    assert read() == [3, [0.0, 0.0, 0.0]], "with nobody browsing no page waits"

    a_whole_wait = scan_cache_persistence._SNAPSHOT_STEP_WAIT_SECONDS * 0.8

    def one_request_until_the_second_page(reader):
        with foreground_requests.foreground_request():
            for _page in range(2):
                assert reader.stdout.readline().strip() == "page"

    count, pauses = read(one_request_until_the_second_page)
    assert count == 3
    assert a_whole_wait < pauses[0] < 2 and pauses[2] == 0.0, "a page waits while the request is there, not after it"

    with foreground_requests.foreground_request():
        count, pauses = read()
    assert count == 3, "a request that stays open slows the read and never stops it"
    assert all(a_whole_wait < pause < 2 for pause in pauses)
