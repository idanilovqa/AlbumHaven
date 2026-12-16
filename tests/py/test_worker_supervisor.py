"""The launcher's worker supervisor: restart with back-off, stop with CTRL_BREAK, never outlive the launcher."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from music_app.worker import supervisor as supervisor_module
from music_app.worker.supervisor import WorkerSupervisor

REPO_ROOT = Path(__file__).resolve().parents[2]

# A stand-in worker: records its pid, exits on CTRL_BREAK/SIGTERM with 0, or after `seconds` with 7.
_CHILD = """
import signal, sys, time
from pathlib import Path
import os
with Path(sys.argv[1]).open("a") as handle:
    handle.write(str(os.getpid()) + " ")
stop = []
for name in ("SIGBREAK", "SIGTERM"):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), lambda *_: stop.append(1))
deadline = time.monotonic() + float(sys.argv[2])
while not stop and time.monotonic() < deadline:
    time.sleep(0.05)
sys.exit(0 if stop else 7)
"""


def _pids(path: Path) -> list[int]:
    return [int(line) for line in path.read_text().split()] if path.exists() else []


def _wait(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def test_a_worker_that_exits_is_restarted_after_its_delay(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor_module, "RESTART_DELAYS", (0.2, 0.2))
    pids = tmp_path / "pids"
    supervisor = WorkerSupervisor(source=REPO_ROOT, command=[sys.executable, "-c", _CHILD, str(pids), "0.3"]).start()
    try:
        assert _wait(lambda: len(_pids(pids)) >= 3), "the worker was not restarted after it exited"
    finally:
        supervisor.stop(timeout_seconds=10)
    assert len(set(_pids(pids))) == len(_pids(pids))


def test_stop_asks_the_worker_to_stop_and_it_exits_cleanly(tmp_path):
    pids = tmp_path / "pids"
    supervisor = WorkerSupervisor(source=REPO_ROOT, command=[sys.executable, "-c", _CHILD, str(pids), "120"]).start()
    assert _wait(lambda: _pids(pids))
    started = time.monotonic()
    assert supervisor.stop(timeout_seconds=30) == 0
    assert time.monotonic() - started < 30
    assert not _alive(_pids(pids)[0])
    assert supervisor.starts == 1


_LAUNCHER = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from music_app.worker.supervisor import WorkerSupervisor
WorkerSupervisor(source=Path(sys.argv[1]), command=[sys.executable, "-c", sys.argv[2], sys.argv[3], "600"]).start()
time.sleep(600)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="The Job Object is the Windows launcher's guarantee.")
def test_the_worker_never_outlives_a_killed_launcher(tmp_path):
    pids = tmp_path / "pids"
    launcher = subprocess.Popen([sys.executable, "-c", _LAUNCHER, str(REPO_ROOT), _CHILD, str(pids)], cwd=str(REPO_ROOT))
    try:
        assert _wait(lambda: _pids(pids), timeout=60)
        worker = _pids(pids)[0]
        assert _alive(worker)
    finally:
        launcher.kill()
        launcher.wait(30)
    assert _wait(lambda: not _alive(worker), timeout=20), "the worker outlived its launcher"


def test_inprocess_mode_starts_no_worker(monkeypatch):
    monkeypatch.delenv("ALBUM_HAVEN_BACKGROUND_MODE", raising=False)
    assert supervisor_module.start_worker_supervisor({}, source=REPO_ROOT) is None
