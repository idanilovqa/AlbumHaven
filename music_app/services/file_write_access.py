from __future__ import annotations

import logging
import os
import stat
import sys
import time
from pathlib import Path

_LOGGER = logging.getLogger(__name__)


def clear_read_only_flag(path: Path | str, found: os.stat_result | None = None) -> bool:
    """Clear Windows' read-only flag on the one file about to be written.

    Owner-approved (2026-12-02): files copied from CDs or archives often keep the
    flag, which makes a cover save or a tag edit fail with "Access is denied".
    Only the file being written is touched, at the moment it is written; nothing
    else in the library changes. Elsewhere "read-only" is a permission choice, so
    this does nothing outside Windows. ``found``: the caller's own look at the file, made just before.
    """
    try:
        info = found or os.stat(path)
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    if not attributes & getattr(stat, "FILE_ATTRIBUTE_READONLY", 0):
        return False
    os.chmod(path, info.st_mode | stat.S_IWRITE)
    _LOGGER.info("Cleared the read-only flag to write path=%s", path)
    return True


# ERROR_SHARING_VIOLATION and ERROR_LOCK_VIOLATION: another program holds the file, or a part of it.
HELD_BY_ANOTHER_PROGRAM = frozenset({32, 33})


def windows_open_error(path: Path | str, *, writing: bool) -> int | None:
    """Windows' error number for opening ``path`` now, 0 when it opens; None outside Windows.

    Python's open() reports a held file and a refused permission alike, as errno 13. This asks once with the access
    and sharing that open() uses, closes at once and changes nothing.
    """
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    generic_read, generic_write, share_read_and_write, open_existing = 0x80000000, 0x40000000, 0x3, 3
    handle = kernel32.CreateFileW(
        str(path), generic_read | (generic_write if writing else 0), share_read_and_write, None, open_existing, 0, None,
    )
    if handle == wintypes.HANDLE(-1).value:
        return ctypes.get_last_error()
    kernel32.CloseHandle(handle)
    return 0


# Waits before each retry of a refused replace: about two seconds in all.
_REPLACE_RETRY_DELAYS_SECONDS = (0.05, 0.1, 0.25, 0.5, 1.0)


def replace_file(source: Path | str, target: Path | str) -> None:
    """Move ``source`` over ``target``, retrying briefly while Windows refuses.

    Windows refuses to replace a file that another program has open, and in
    production (2026-12-04) 19 of 32 cover saves were refused for a moment right
    after the read-only flag was cleared, though the files were free soon after.
    When every retry is refused, the programs holding the file are logged.
    """
    for delay in (*_REPLACE_RETRY_DELAYS_SECONDS, None):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if delay is None or sys.platform != "win32":
                _LOGGER.warning(
                    "Replace refused path=%s holders=%s", target, _programs_holding(target)
                )
                raise
            time.sleep(delay)


def _programs_holding(path: Path | str) -> list[str]:
    """Name the programs that have ``path`` open, using Windows' Restart Manager."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    class _UniqueProcess(ctypes.Structure):
        _fields_ = [("pid", wintypes.DWORD), ("start", wintypes.FILETIME)]

    class _ProcessInfo(ctypes.Structure):
        _fields_ = [
            ("process", _UniqueProcess),
            ("app_name", wintypes.WCHAR * 256),
            ("service_name", wintypes.WCHAR * 64),
            ("app_type", ctypes.c_int),
            ("app_status", wintypes.ULONG),
            ("session_id", wintypes.DWORD),
            ("restartable", wintypes.BOOL),
        ]

    restart_manager = ctypes.WinDLL("rstrtmgr")
    session = wintypes.DWORD()
    if restart_manager.RmStartSession(ctypes.byref(session), 0, ctypes.create_unicode_buffer(64)):
        return ["unknown (Restart Manager unavailable)"]
    try:
        files = (wintypes.LPCWSTR * 1)(str(path))
        if restart_manager.RmRegisterResources(session, 1, files, 0, None, 0, None):
            return ["unknown (Restart Manager refused the file)"]
        infos = (_ProcessInfo * 16)()
        needed, count, reasons = wintypes.UINT(), wintypes.UINT(len(infos)), wintypes.DWORD()
        if restart_manager.RmGetList(
            session, ctypes.byref(needed), ctypes.byref(count), infos, ctypes.byref(reasons)
        ):
            return [f"unknown ({needed.value} programs)"]
        return [f"{info.app_name} pid={info.process.pid}" for info in infos[: count.value]]
    finally:
        restart_manager.RmEndSession(session)
