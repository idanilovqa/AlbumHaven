"""Which programs a performance case's line names, and when it says the host held the machine back."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
READER = ROOT / "scripts" / "ci" / "program_times.py"
sys.path.insert(0, str(READER.parent))

from program_times import asked_for, interval, on_githubs_own_runner  # noqa: E402

OWN = 21
HOSTED = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted"}


def between(before: dict, after: dict, *, began: float = 0, ended: float = 200, fixed_work_ms: float = 0.5):
    return interval(before, after, began=began, ended=ended, fixed_work_ms=fixed_work_ms, own=OWN, cycles_per_ms=10)


def test_processes_of_one_program_are_added_and_a_reused_number_counts_from_its_start() -> None:
    seen = between(
        {0: (1000, ""), 30: (100, "chrome.exe"), 40: (900, "old.exe"), 50: (900, "same.exe"), OWN: (10, "python.exe")},
        {
            0: (4000, ""), 30: (600, "chrome.exe"), 31: (100, "chrome.exe"), 40: (60, "scanner.exe"),
            50: (20, "same.exe"), 60: (70, "python.exe"), OWN: (30, "python.exe"),
        },
    )

    assert seen.programs == {"chrome.exe": 60, "scanner.exe": 6, "same.exe": 2, "python.exe": 7}
    assert (seen.idle_ms, seen.own_ms) == (300, 2)


def test_a_stretch_gets_the_readings_around_it_and_its_three_largest_programs() -> None:
    def reading(began: float, **used: int):
        return between(
            {0: (0, "")}, {0: (4000, ""), **{pid: (ms * 10, f"{name}.exe") for pid, (name, ms) in enumerate(used.items(), 1)}},
            began=began, ended=began + 200,
        )

    intervals = [reading(0, early=390), reading(200, a=200, b=100, c=50, d=30), reading(400, d=40, a=10), reading(600, late=390)]

    seen = asked_for("around 390 20", intervals, processors=2)

    assert seen["programsOverMs"] == 400
    assert seen["largestPrograms"] == [["a.exe", 210], ["b.exe", 100], ["d.exe", 70]]
    assert (seen["otherProgramsMs"], seen["idleMs"]) == (50, 800)
    assert asked_for("case", intervals, processors=2)["programsOverMs"] == 800
    assert asked_for("around 5000 20", intervals, processors=2) == {"programsUnavailable": "no reading"}


def test_time_no_program_had_and_fixed_work_that_took_longer_show_a_machine_held_back() -> None:
    def reading(began: float, idle_ms: int, fixed_work_ms: float):
        return between(
            {0: (0, "")}, {0: (idle_ms * 10, ""), 1: (1000, "a.exe")}, began=began, ended=began + 200, fixed_work_ms=fixed_work_ms,
        )

    usual = [reading(200 * at, 300, 0.5) for at in range(5)]
    held = reading(1000, 60, 2.0)

    assert asked_for("case", usual, processors=2)["accountedPercent"] == 100
    seen = asked_for("around 1050 10", [*usual, held], processors=2)
    assert seen["accountedPercent"] == 40
    assert seen["fixedWork"] == {"usualMs": 0.5, "slowestMs": 2.0, "heldUp": 1, "of": 1}


def start(**environment: str) -> subprocess.Popen:
    others = {name: value for name, value in os.environ.items() if name not in HOSTED}
    return subprocess.Popen(
        [sys.executable, "-I", str(READER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env={**others, **environment},
    )


@pytest.mark.parametrize("environment", [
    {},
    {"GITHUB_ACTIONS": "true"},
    {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "self-hosted"},
    {"RUNNER_ENVIRONMENT": "github-hosted"},
], ids=["no-runner", "unknown-runner", "self-hosted", "no-actions"])
def test_it_reads_no_program_outside_githubs_own_runners(environment: dict[str, str]) -> None:
    written, _refused = (reader := start(**environment)).communicate(timeout=30)

    assert (written, reader.returncode) == ("", 1)


@pytest.mark.skipif(
    sys.platform != "win32" or not on_githubs_own_runner(), reason="names the machine's programs",
)
def test_on_a_runner_it_finds_the_program_that_worked_and_ends_with_its_input() -> None:
    reader = start(**HOSTED)

    def ask(line: str) -> dict:
        reader.stdin.write(line + "\n")
        reader.stdin.flush()
        return json.loads(reader.stdout.readline())

    try:
        assert json.loads(reader.stdout.readline()) == {}
        began = time.time() * 1000
        until = time.thread_time() + 1
        while time.thread_time() < until:
            pass
        seen = ask(f"around {began} {time.time() * 1000 - began}")
        assert dict(seen["largestPrograms"])[Path(sys.executable).name] >= 800
        assert 80 <= seen["accountedPercent"] <= 110
        assert 0 < seen["fixedWork"]["usualMs"] < 20
        assert all("\\" not in program and "/" not in program for program, _used in seen["largestPrograms"])
        assert seen["programsOverMs"] <= ask("case")["programsOverMs"]
        reader.stdin.close()
        assert reader.wait(10) == 0
    finally:
        reader.kill()
