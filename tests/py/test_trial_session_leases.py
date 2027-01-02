"""Never merged: how long a second and a third save right after another wait for its session connections, and what an idle one costs.

A save holds two at a time; the job listener holds one throughout. Each round starts with fresh pools: a pool that once had
none for a lease grows, and would stay larger for two minutes."""
import contextlib
import subprocess
import threading
import time
from statistics import median

import pytest

from music_app.services import foreground_requests, postgres_connections
from tests.e2e.support import statusPartsTrial
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

ROUNDS = 10
SAVES = 3
# After how long each next save starts, and whether requests run all the while.
CASES = ((0.0, False), (0.05, False), (0.1, False), (0.2, False), (0.6, False), (0.1, True), (0.6, True))


def _idle(url) -> int:
    return postgres_connections._pools[(url, "session")].get_stats()["pool_available"]


def _until(condition) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@contextlib.contextmanager
def _listener(url, side, monkeypatch, note):
    postgres_connections.close_pools()
    monkeypatch.setattr(postgres_connections, "session_pool_class", statusPartsTrial.session_pool_class(side, note))
    monkeypatch.setitem(postgres_connections._SAVE_POOLS, ("session", 0), statusPartsTrial.SIDES[side])
    listener = postgres_connections.session_connection(url)
    try:
        _until(lambda: _idle(url) == statusPartsTrial.SIDES[side] - 1)
        yield
    finally:
        listener.close()
        postgres_connections.close_pools()


def _save(url) -> None:
    def holds():
        with postgres_connections.session_connection(url) as connection:
            connection.execute("select pg_advisory_lock(hashtext('trial' || pg_backend_pid()))")
            time.sleep(0.1)

    threads = [threading.Thread(target=holds) for _ in range(2)]
    [thread.start() for thread in threads]
    [thread.join(30) for thread in threads]


@pytest.mark.parametrize("side", list(statusPartsTrial.SIDES))
def test_how_long_the_next_saves_wait(watcher_repair_inventory, monkeypatch, capsys, side):  # noqa: F811
    url, lines = watcher_repair_inventory.runtime_url, []
    for gap, requests in CASES:
        found = {number: [] for number in range(2, SAVES + 1)}
        for _ in range(ROUNDS):
            waits = []
            with _listener(url, side, monkeypatch, waits.append):
                with foreground_requests.foreground_request() if requests else contextlib.nullcontext():
                    _save(url)
                    for number, longest in found.items():
                        time.sleep(gap)
                        waits.clear()
                        _save(url)
                        assert len(waits) == 2
                        longest.append(max(entry["sessionWait"] for entry in waits))
        for number, longest in found.items():
            lines.append(f"[session-leases] {side}, {gap * 1000:.0f} ms apart, requests {'running' if requests else 'none'}, save {number}: "
                         f"longer wait of its two leases, median {median(longest):.1f}, highest {max(longest):.1f} ms")
    with capsys.disabled():
        print("\n" + "\n".join(lines), flush=True)


def test_what_an_idle_session_connection_takes_in_memory(watcher_repair_inventory, monkeypatch, capsys):  # noqa: F811
    url = watcher_repair_inventory.runtime_url
    with _listener(url, "five", monkeypatch, lambda _entry: None):
        for _ in range(3):
            _save(url)
            _until(lambda: _idle(url) == 4)
        pids = [connection.info.backend_pid for connection in postgres_connections._pools[(url, "session")]._pool]
        script = "(Get-Process -Id " + ",".join(map(str, pids)) + " | ForEach-Object { $_.PrivateMemorySize64, $_.WorkingSet64 }) -join ' '"
        answer = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=60)
        numbers = [int(number) / 2**20 for number in answer.stdout.split()]
    assert len(numbers) == 8 and all(numbers)
    with capsys.disabled():
        print(f"\n[session-memory] {len(pids)} idle session connections after 3 saves, private MB each: "
              f"{', '.join(f'{number:.1f}' for number in numbers[::2])}; working set MB each: "
              f"{', '.join(f'{number:.1f}' for number in numbers[1::2])}", flush=True)
