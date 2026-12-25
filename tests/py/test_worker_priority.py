"""The worker lowers its own CPU priority, so presses keep the machine first."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# Read back by the OS call with declared types: an undeclared call passes the process pseudo-handle as a 32-bit
# int, which 64-bit Windows refuses.
_READ_PRIORITY = (
    "import ctypes, logging\n"
    "from music_app.worker.__main__ import _lower_priority\n"
    "kernel = ctypes.WinDLL('kernel32', use_last_error=True)\n"
    "kernel.GetCurrentProcess.restype = ctypes.c_void_p\n"
    "kernel.GetPriorityClass.argtypes = [ctypes.c_void_p]\n"
    "before = kernel.GetPriorityClass(kernel.GetCurrentProcess())\n"
    "logging.basicConfig(level=logging.WARNING)\n"
    "_lower_priority(logging.getLogger('priority-test'))\n"
    "print(before, kernel.GetPriorityClass(kernel.GetCurrentProcess()))\n"
)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows priority classes")
def test_the_worker_process_really_runs_below_normal_priority():
    # The test runner itself may run below normal and a child inherits that, so the child starts at normal.
    child = subprocess.run(
        [sys.executable, "-c", _READ_PRIORITY],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
        creationflags=subprocess.NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW,
    )

    assert child.returncode == 0, child.stderr
    before, after = (int(value) for value in child.stdout.split())
    assert before == subprocess.NORMAL_PRIORITY_CLASS
    assert after == subprocess.BELOW_NORMAL_PRIORITY_CLASS
    assert "could not lower its priority" not in child.stderr
