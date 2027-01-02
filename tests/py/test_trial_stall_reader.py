"""Never merged: the stall reader against a small program of its own, before it stands beside the measured app."""
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TARGET = """
import gc, sys, threading
from pathlib import Path
from tests.e2e.support import stallReader
threading.Thread(target=lambda: [sum(range(500)) for _ in iter(int, 1)], daemon=True).start()
stallReader.start(Path(sys.argv[1]))
many = [[number] for number in range(500_000)]
gc.collect()
sys.stdin.read()
"""

pytestmark = pytest.mark.skipif(
    os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted",
    reason="only on GitHub's own runners")


def _stalls(folder: Path) -> list[dict]:
    return [json.loads(line) for path in folder.glob("stalls-*.jsonl") for line in path.read_text(encoding="utf-8").splitlines()]


def _stand_still(processes: list, seconds: float) -> None:
    """Both processes stop for a while, as on a machine that stands still."""
    system, kernel = ctypes.WinDLL("ntdll"), ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    handles = [ctypes.c_void_p(kernel.OpenProcess(0x0800, False, process)) for process in processes]
    assert [system.NtSuspendProcess(handle) for handle in handles] == [0] * len(handles)
    time.sleep(seconds)
    assert [system.NtResumeProcess(handle) for handle in reversed(handles)] == [0] * len(handles)


def _machine(folder: Path) -> list[dict]:
    return [json.loads(line) for path in folder.glob("machine-*.jsonl") for line in path.read_text(encoding="utf-8").splitlines()]


def test_both_provoked_stalls_are_named_and_the_reader_ends_with_the_app(tmp_path, capsys):
    installed = subprocess.run([sys.executable, str(ROOT / "scripts/ci/trial_install_reader.py"), str(tmp_path / "package")],
                               capture_output=True, text=True, timeout=240)
    assert installed.returncode == 0
    (tmp_path / "reader.txt").write_text(installed.stdout.strip(), encoding="utf-8")
    (tmp_path / "side.txt").write_text("provoked", encoding="utf-8")
    app = subprocess.Popen([sys.executable, "-c", TARGET, str(tmp_path)], cwd=ROOT, stdin=subprocess.PIPE)
    try:
        time.sleep(5)
        (tmp_path / "provoke.txt").write_text("", encoding="utf-8")
        until = time.monotonic() + 30
        while len([stall for stall in _stalls(tmp_path) if stall["wholeMs"] > 800]) < 2:
            assert time.monotonic() < until and app.poll() is None
            time.sleep(0.2)
        named = len(_stalls(tmp_path))
        _stand_still([app.pid, _machine(tmp_path)[0]["reader"]], 0.6)
        time.sleep(1)
    finally:
        app.kill()
        app.wait(timeout=30)
        time.sleep(1)
        with capsys.disabled():
            print("".join(f"\n[stall-reader] {json.dumps(entry)}" for entry in _stalls(tmp_path) + _machine(tmp_path)), flush=True)
    *stalls, end = _stalls(tmp_path)
    provoked = [stall for stall in stalls[:named] if stall["wholeMs"] > 800]
    for stall, name in zip(provoked, ("keeps_the_lock_for_a_second", "waits_in_openssl_with_the_lock"), strict=True):
        during = [reading for reading in stall["readings"] if reading["stillSilent"]]
        assert len(during) >= 3
        assert len({holder[0] for reading in during for holder in reading["holders"]}) == 1, "one long call, one place"
        assert all(len(reading["holders"]) == 1 and reading["holders"][0][0].startswith(f"stallReader.{name}:") for reading in during)
        rows = [row for row in stall["machine"] if row[0] <= stall["wholeMs"]]
        assert len(rows) >= 10 and max(row[1] for row in rows) < stall["wholeMs"] / 2, "the reader was awake"
        assert all(0 <= row[2] <= 100 and row[4] for row in rows), "processors and at least one disk measured"
    assert any(entry.get("lateMs", 0) >= 450 for entry in _machine(tmp_path)), "a machine that stands still makes the reader late"
    assert end["stalls"] == len(stalls)
    collections = [json.loads(line) for path in tmp_path.glob("collections-*.jsonl")
                   for line in path.read_text(encoding="utf-8").splitlines()]
    assert any(entry["generation"] == 2 and entry["ms"] >= 2 for entry in collections)
