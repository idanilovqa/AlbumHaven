"""The worker's own Windows calls: it lowers its CPU priority, and it moves the launcher's pipe off its standard input."""
from __future__ import annotations

import logging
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


# After the hand-over the Windows standard input handle is the one behind fd 0, and that is NUL (a character
# device), not the launcher's pipe; the private copy still reads what the launcher writes.
_TAKE_STDIN = (
    "import ctypes, msvcrt, os\n"
    "from ctypes import wintypes\n"
    "from music_app.worker.__main__ import _take_stdin\n"
    "pipe = _take_stdin()\n"
    "kernel = ctypes.WinDLL('kernel32', use_last_error=True)\n"
    "kernel.GetStdHandle.argtypes = [wintypes.DWORD]\n"
    "kernel.GetStdHandle.restype = wintypes.HANDLE\n"
    "kernel.GetFileType.argtypes = [wintypes.HANDLE]\n"
    "standard_input = kernel.GetStdHandle(wintypes.DWORD(-10))\n"
    "print(standard_input == msvcrt.get_osfhandle(0), kernel.GetFileType(standard_input), os.read(pipe, 64).decode())\n"
)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows standard handles")
def test_the_worker_points_its_standard_input_handle_at_nul_and_keeps_the_pipe():
    child = subprocess.run(
        [sys.executable, "-c", _TAKE_STDIN],
        cwd=ROOT, input="from the launcher", capture_output=True, text=True, timeout=120,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )

    assert child.returncode == 0, child.stderr
    file_type_char = "2"
    assert child.stdout.split(maxsplit=2) == ["True", file_type_char, "from the launcher\n"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows standard handles")
def test_a_refused_standard_input_move_is_logged_and_the_start_goes_on(caplog):
    from music_app.worker.__main__ import _set_standard_input_handle

    class RefusingKernel:
        @staticmethod
        def SetStdHandle(_which, _handle):
            return 0

    with caplog.at_level(logging.ERROR, logger="music_app.worker"):
        moved = _set_standard_input_handle(1234, kernel32=RefusingKernel())

    assert moved is False
    [record] = caplog.records
    assert record.levelno == logging.ERROR
    assert "could not move its standard input (Windows error" in record.getMessage()
    assert "may inherit the launcher's pipe" in record.getMessage()
