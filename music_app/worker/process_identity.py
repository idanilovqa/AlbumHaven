"""Who a pid is: its OS start time and command line, so a pid the OS handed to a new process after the old one
died is never taken for the old one (owner, Q34 and Q57, 2026-12-21). Standard library only."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

# Start times are compared within this tolerance: Linux counts them in clock ticks from a boot time rounded to
# the second; Windows reports them exactly.
START_TIME_TOLERANCE = timedelta(seconds=1)


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    pid: int
    started_at: datetime | None
    command_line: str


def process_identity(pid: int) -> ProcessIdentity | None:
    """The running process with this pid, or None when no process has it (or it cannot be opened)."""
    if pid <= 0:
        return None
    try:
        if sys.platform == "win32":
            return _windows_identity(pid)
        return _posix_identity(pid)
    except OSError:
        return None


def same_process(pid: int, started_at: datetime | None) -> bool:
    """True while the process that had `pid` and started at `started_at` still runs. Without a recorded start
    time only the pid can be checked."""
    identity = process_identity(pid)
    if identity is None:
        return False
    if started_at is None or identity.started_at is None:
        return True
    return abs(identity.started_at - started_at) <= START_TIME_TOLERANCE


def current_process_started_at() -> datetime | None:
    identity = process_identity(os.getpid())
    return identity.started_at if identity is not None else None


def _windows_identity(pid: int) -> ProcessIdentity | None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) or exit_code.value != 259:
            return None  # An exited process whose handle someone still holds: not running (STILL_ACTIVE = 259).
        creation, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(
            handle, ctypes.byref(creation), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user),
        ):
            return None
        ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime  # 100 ns since 1601-01-01 UTC
        started_at = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ticks // 10)
        return ProcessIdentity(pid, started_at, _windows_command_line(ntdll, handle))
    finally:
        kernel32.CloseHandle(handle)


def _windows_command_line(ntdll, handle) -> str:
    import ctypes
    from ctypes import wintypes

    class _UnicodeString(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]

    size = wintypes.ULONG(0)
    # ProcessCommandLineInformation (60, Windows 8.1 and later): a UNICODE_STRING followed by its characters.
    ntdll.NtQueryInformationProcess(handle, 60, None, 0, ctypes.byref(size))
    if not size.value:
        return ""
    buffer = ctypes.create_string_buffer(size.value)
    if ntdll.NtQueryInformationProcess(handle, 60, buffer, size, ctypes.byref(size)) != 0:
        return ""
    text = _UnicodeString.from_buffer(buffer)
    if not text.Buffer or not text.Length:
        return ""
    return ctypes.wstring_at(text.Buffer, text.Length // 2)


def _posix_identity(pid: int) -> ProcessIdentity | None:
    proc = f"/proc/{pid}"
    if not os.path.isdir(proc):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            pass
        return ProcessIdentity(pid, None, "")
    with open(f"{proc}/stat", "rb") as handle:
        fields = handle.read().rsplit(b")", 1)[1].split()
    if fields[0] == b"Z":
        return None  # A zombie has exited.
    start_ticks = int(fields[19])  # Field 22 of /proc/<pid>/stat, counted after the command name.
    with open("/proc/stat", "rb") as handle:
        boot = next(int(line.split()[1]) for line in handle if line.startswith(b"btime "))
    started_at = datetime.fromtimestamp(boot + start_ticks / os.sysconf("SC_CLK_TCK"), tz=timezone.utc)
    with open(f"{proc}/cmdline", "rb") as handle:
        command_line = handle.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    return ProcessIdentity(pid, started_at, command_line)
