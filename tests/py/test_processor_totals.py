"""Whose processor time a slow attempt's record names (scripts/ci/processor_totals.py)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))

from processor_totals import between  # noqa: E402

SERVER, WORKER, RUNNER, READER = 10, 12, 20, 21


def test_each_process_counts_for_its_role() -> None:
    before = {0: (1000, "", 0), SERVER: (50, "python.exe", 1), 30: (0, "postgres.exe", 1), 40: (900, "old.exe", 1)}
    after = {
        0: (1300, "", 0),
        SERVER: (80, "python.exe", 1),
        # A launcher stands between the server and its worker.
        11: (1, "py.exe", SERVER),
        WORKER: (7, "python.exe", 11),
        RUNNER: (5, "node.exe", 1),
        READER: (2, "python.exe", RUNNER),
        30: (40, "postgres.exe", 1),
        31: (4, "chrome.exe", RUNNER),
        # Another process took over the number of one that ended.
        40: (60, "scanner.exe", 1),
        41: (3, "scanner.exe", 1),
        # Its parent chain is a circle, as after a number was used again.
        50: (1, "a.exe", 51),
        51: (1, "b.exe", 50),
    }

    seen = between(before, after, server=SERVER, runner=RUNNER, own=READER, per_ms=1.0, named=True)

    assert seen["idleMs"] == 300
    assert seen["byRole"] == {
        "server": 30, "worker": 8, "runner": 5, "reader": 2, "database": 40, "browser": 4, "others": 65,
    }
    assert seen["browserByPid"] == {"31": 4}
    assert seen["others"][0] == ["scanner.exe", 63]
    unnamed = between(before, after, server=SERVER, runner=RUNNER, own=READER, per_ms=1.0, named=False)
    assert unnamed == {**seen, "others": []}


@pytest.mark.skipif(sys.platform != "win32", reason="the totals come from a Windows system call")
@pytest.mark.parametrize("hosted", ["true", "false", None])
def test_the_reader_answers_each_line_and_names_other_programs_on_a_hosted_runner_only(hosted: str | None) -> None:
    environment = {name: value for name, value in os.environ.items() if name != "GITHUB_ACTIONS"}
    reader = subprocess.Popen(
        [sys.executable, "-I", str(ROOT / "scripts" / "ci" / "processor_totals.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        env=environment if hosted is None else {**environment, "GITHUB_ACTIONS": hosted},
    )

    def ask(line: str) -> dict:
        reader.stdin.write(line + "\n")
        reader.stdin.flush()
        return json.loads(reader.stdout.readline())

    try:
        first = ask("read")["id"]
        until = time.thread_time() + 0.2
        while time.thread_time() < until:
            pass
        last = ask("read")["id"]
        seen = ask(f"between {first} {last} 1 {os.getpid()}")
        assert seen["byRole"]["runner"] >= 150
        assert bool(seen["others"]) == (hosted == "true" and seen["byRole"]["others"] > 0)
        assert seen["machineMs"] == pytest.approx(seen["wallMs"] * seen["processors"], rel=0.01)
        assert ask(f"between {first} 99 1 1") == {}
        reader.stdin.close()
        assert reader.wait(10) == 0
    finally:
        reader.kill()
