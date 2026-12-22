"""The launcher's worker supervisor: restart with back-off, stop through the worker's stdin, never outlive the
launcher."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from music_app.worker import supervisor as supervisor_module
from music_app.worker.supervisor import WorkerSupervisor

REPO_ROOT = Path(__file__).resolve().parents[2]

# A stand-in worker: records its pid, exits with 0 once its stdin closes (the supervisor's stop), or after
# `seconds` with 7.
_CHILD = """
import os, sys, threading
from pathlib import Path
with Path(sys.argv[1]).open("a") as handle:
    handle.write(str(os.getpid()) + " ")
stop = threading.Event()
def watch():
    while os.read(0, 4096):
        pass
    stop.set()
threading.Thread(target=watch, daemon=True).start()
sys.exit(0 if stop.wait(float(sys.argv[2])) else 7)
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


# A stand-in worker that stops the way the real one does: the worker's own stdin helper, no signal handler.
_STDIN_CHILD = """
import os, sys, threading
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from music_app.worker.__main__ import _stop_when_stdin_closes
with Path(sys.argv[2]).open("a") as handle:
    handle.write(str(os.getpid()) + " ")
stopped = threading.Event()
_stop_when_stdin_closes(lambda cause: (Path(sys.argv[3]).write_text(cause), stopped.set()))
sys.exit(0 if stopped.wait(120) else 7)
"""

# A launcher with no console, as production's: it runs the real supervisor and reports what its stop did.
_WINDOWLESS_LAUNCHER = """
import json, sys, time, traceback
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from music_app.worker.supervisor import WorkerSupervisor
pids, cause, report = sys.argv[3], sys.argv[4], Path(sys.argv[5])
supervisor = WorkerSupervisor(source=Path(sys.argv[1]), command=[sys.executable, "-c", sys.argv[2], sys.argv[1], pids, cause]).start()
deadline = time.monotonic() + 60
while not Path(pids).exists() and time.monotonic() < deadline:
    time.sleep(0.05)
started = time.monotonic()
try:
    result = {"code": supervisor.stop(timeout_seconds=10)}
except BaseException:
    result = {"raised": traceback.format_exc()}
result["seconds"] = time.monotonic() - started
report.write_text(json.dumps(result))
"""


@pytest.mark.skipif(sys.platform != "win32", reason="pythonw.exe, a launcher with no console, is Windows only.")
def test_a_launcher_with_no_console_stops_its_worker_cleanly(tmp_path):
    """Production runs the launcher under pythonw.exe: CTRL_BREAK raises there (no console), so the worker was
    killed at every service stop. Its stop now goes through the worker's stdin, which needs no console."""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pytest.skip("pythonw.exe is not next to this Python")
    pids, cause, report = tmp_path / "pids", tmp_path / "cause", tmp_path / "report.json"
    launcher = subprocess.run(
        [str(pythonw), "-c", _WINDOWLESS_LAUNCHER, str(REPO_ROOT), _STDIN_CHILD, str(pids), str(cause), str(report)],
        cwd=str(REPO_ROOT), timeout=120,
    )

    assert launcher.returncode == 0
    result = json.loads(report.read_text())
    assert result.get("code") == 0, result
    assert result["seconds"] < 5
    assert cause.read_text() == "stdin closed"
    assert not _alive(_pids(pids)[0])


# The worker's stdin helper running, then a child that inherits stdin (only its stdout is redirected).
_CHILD_STARTS_A_CHILD = """
import subprocess, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from music_app.worker.__main__ import _stop_when_stdin_closes
_stop_when_stdin_closes(lambda cause: None)
time.sleep(0.5)  # the helper's read is pending
started = time.monotonic()
try:
    out = subprocess.run([sys.executable, "-c", "print('ready')"], stdout=subprocess.PIPE, timeout=10).stdout
    Path(sys.argv[2]).write_text("started %.2f %s" % (time.monotonic() - started, out.decode().strip()))
except subprocess.TimeoutExpired:
    Path(sys.argv[2]).write_text("hung")
"""


@pytest.mark.skipif(sys.platform != "win32", reason="The pending-read hang is a Windows pipe behaviour.")
@pytest.mark.parametrize("executable", ["python.exe", "pythonw.exe"])
def test_a_child_the_worker_starts_does_not_hang_on_the_worker_stop_pipe(tmp_path, executable):
    """A child that inherits a synchronous pipe as stdin blocks at start while another thread has a read
    pending on it (GetFileType). The worker reads its stop pipe from a private copy; children inherit NUL."""
    python = Path(sys.executable).with_name(executable)
    if not python.exists():
        pytest.skip(f"{executable} is not next to this Python")
    report = tmp_path / "report"
    worker = subprocess.Popen(
        [str(python), "-c", _CHILD_STARTS_A_CHILD, str(REPO_ROOT), str(report)], cwd=str(REPO_ROOT),
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert _wait(lambda: report.exists(), timeout=60)  # the stop pipe stays open meanwhile
    finally:
        worker.stdin.close()
        worker.wait(30)

    assert report.read_text().endswith("ready"), report.read_text()
