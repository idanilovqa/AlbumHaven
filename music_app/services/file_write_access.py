from __future__ import annotations

import logging
import os
import stat
import sys
import time
from pathlib import Path

_LOGGER = logging.getLogger(__name__)


def clear_read_only_flag(path: Path | str) -> bool:
    """Clear Windows' read-only flag on the one file about to be written.

    Owner-approved (2026-12-02): files copied from CDs or archives often keep the
    flag, which makes a cover save or a tag edit fail with "Access is denied".
    Only the file being written is touched, at the moment it is written; nothing
    else in the library changes. Elsewhere "read-only" is a permission choice, so
    this does nothing outside Windows.
    """
    try:
        info = os.stat(path)
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    if not attributes & getattr(stat, "FILE_ATTRIBUTE_READONLY", 0):
        return False
    os.chmod(path, info.st_mode | stat.S_IWRITE)
    _LOGGER.info("Cleared the read-only flag to write path=%s", path)
    return True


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
