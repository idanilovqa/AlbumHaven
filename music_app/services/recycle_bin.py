"""One file into the Windows Recycle Bin of the signed-in account, and the proof that it is there.

Windows' own call deletes a file for good, reporting success, when the bin is switched off or the file is larger than
its limit, and drops the bin's oldest items for good when there is no room. So the call is made only when the bin's
settings and contents rule all of that out (``refusal``), only for the exact file that was recorded (``take``), and
"in the bin" is said only once the file is found there by its own file ID (``whereabouts``). Nothing here opens the
database, lists a folder or the bin, or empties anything. Runs in the desktop session of the person whose bin it is.
"""
from __future__ import annotations

import ntpath
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass

# Why a file stays in its folder (library.replaced_files.reason).
TOO_LARGE, NO_ROOM, SWITCHED_OFF = "too_large", "no_room", "switched_off"
NO_BIN, IN_USE, REFUSED, UNSUPPORTED = "no_bin", "in_use", "refused", "unsupported"
# What became of it (library.replaced_files.state).
IN_BIN, NOT_MOVED, KEPT, GONE, UNKNOWN = "in_bin", "not_moved", "kept", "gone", "unknown"

# Left free below the bin's limit, so that nothing already in it is dropped for the new file.
SPARE_BYTES = 100 * 1024 * 1024
_SHELL_PATH_LIMIT = 260
_IN_USE_ERRORS = frozenset({32, 33})  # ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION


class NotHere(RuntimeError):
    """This process does not run in the desktop session a person is using: it moves nothing and reports nothing."""


@dataclass(frozen=True)
class Bin:
    """A drive's Recycle Bin for this account: switched off or not, its limit, and what it holds."""

    switched_off: bool
    max_bytes: int
    used_bytes: int
    items: int


def refusal(size: int, found: Bin | None, *, has_bin: bool = True, path_length: int = 0) -> str | None:
    """Why the bin cannot take a file of ``size`` bytes without a loss, or None. ``found`` None: Windows did not say
    how the drive's bin is set or what it holds, so nothing proves that it would keep the file."""
    if not has_bin:
        return NO_BIN
    if found is None or path_length >= _SHELL_PATH_LIMIT:
        return REFUSED
    if found.switched_off:
        return SWITCHED_OFF
    if size >= found.max_bytes:
        return TOO_LARGE
    if found.used_bytes and not found.items:
        return REFUSED  # Its numbers contradict each other: its room is not known.
    if found.used_bytes + size + SPARE_BYTES >= found.max_bytes:
        return NO_ROOM
    return None


def is_recorded_file(file: Mapping[str, object], path: str | None = None) -> bool:
    """Whether the file at ``path`` (its own path when None) is the one recorded: its drive's file ID, its size and
    its time."""
    from music_app.services.storage_devices import file_identity

    path = str(file["path"]) if path is None else path
    try:
        status = os.stat(path)
    except OSError:
        return False
    if file.get("object_id") is not None and file_identity(path, status) != (
            int(file["volume_id"]), int(file["object_id"])):
        return False
    return status.st_size == int(file["size_bytes"]) and status.st_mtime_ns == int(file["mtime_ns"])


def _plain_file_under(path: str, root: str) -> bool:
    """Whether ``path`` is a file of its own inside ``root``, with no link or junction on the way below it."""
    full, base = ntpath.normpath(path), ntpath.normpath(root).rstrip("\\")
    if full != path or not ntpath.normcase(full).startswith(ntpath.normcase(base) + "\\"):
        return False
    place = full
    try:
        while len(place) > len(base):
            status = os.lstat(place)
            if getattr(status, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or stat.S_ISLNK(
                    status.st_mode):
                return False
            if place == full and not stat.S_ISREG(status.st_mode):
                return False
            place = ntpath.dirname(place)
    except OSError:
        return False
    return True


class WindowsBin:
    """The Windows calls ``take`` makes, in one place; its tests hand in their own."""

    def signed_in(self) -> bool:
        """Whether this process runs in the desktop session a person is using: another session's bin may be one
        nobody sees."""
        import ctypes

        session = ctypes.c_uint32()
        kernel = ctypes.windll.kernel32
        if not kernel.ProcessIdToSessionId(kernel.GetCurrentProcessId(), ctypes.byref(session)):
            return False
        return session.value != 0 and session.value == kernel.WTSGetActiveConsoleSessionId()

    def has_bin(self, path: str) -> bool:
        """Only a fixed drive keeps one: a network share or a memory stick deletes at once."""
        import ctypes

        mount = _mount(path)
        return mount is not None and ctypes.windll.kernel32.GetDriveTypeW(mount) == 3

    def bin(self, path: str) -> Bin | None:
        """The drive's bin as Explorer keeps it for this account; None when any part of it cannot be read."""
        settings, totals = _settings(path), _totals(path)
        if settings is None:
            return None
        if settings[0]:
            return Bin(True, 0, 0, 0)
        return None if totals is None else Bin(False, settings[1], *totals)

    def in_use(self, path: str) -> bool:
        """Whether another program holds the file so that it cannot be moved now. Nothing is changed."""
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CreateFileW.argtypes = _CREATE_FILE_ARGUMENTS()
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        delete_access, share_all, open_existing = 0x00010000, 7, 3
        handle = kernel.CreateFileW(path, delete_access, share_all, None, open_existing, 0, None)
        if handle in (None, wintypes.HANDLE(-1).value):
            return ctypes.get_last_error() in _IN_USE_ERRORS
        kernel.CloseHandle(handle)
        return False

    def move(self, path: str) -> int:
        """Windows' own "move to the Recycle Bin" for this one file, with no window; its answer (0: done). Only after
        ``refusal``: the call itself cannot tell a kept file from one deleted for good."""
        import ctypes
        from ctypes import wintypes

        class _FileOperation(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", ctypes.c_uint), ("pFrom", wintypes.LPCWSTR),
                        ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort),
                        ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p),
                        ("lpszProgressTitle", wintypes.LPCWSTR)]

        delete, allow_undo, silent, no_confirmation, no_error_ui = 3, 0x40, 0x4, 0x10, 0x400
        operation = _FileOperation(None, delete, path + "\0", None, allow_undo | silent | no_confirmation
                                   | no_error_ui, False, None, None)
        result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
        return int(result) or (-1 if operation.fAnyOperationsAborted else 0)

    def find(self, file: Mapping[str, object]) -> str | None:
        """The path the recorded file has now, found by its file ID on its drive with no folder listed; "" when no
        file has that ID, None when the drive did not answer."""
        import ctypes
        from ctypes import wintypes

        class _FileId(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("Type", wintypes.DWORD), ("FileId", ctypes.c_int64),
                        ("rest", ctypes.c_int64)]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.restype = kernel.OpenFileById.restype = wintypes.HANDLE
        kernel.CreateFileW.argtypes = _CREATE_FILE_ARGUMENTS()
        kernel.OpenFileById.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                        ctypes.c_void_p, wintypes.DWORD]
        kernel.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        nothing = (None, wintypes.HANDLE(-1).value)
        read_attributes, share_all, open_existing, folders_too = 0x80, 7, 3, 0x02000000
        mount = _mount(str(file["path"]))
        if mount is None:
            return None
        drive = kernel.CreateFileW(mount, read_attributes, share_all, None, open_existing, folders_too, None)
        if drive in nothing:
            return None
        try:
            wanted = _FileId(ctypes.sizeof(_FileId), 0, int(file["object_id"]), 0)
            found = kernel.OpenFileById(drive, ctypes.byref(wanted), read_attributes, share_all, None, 0)
            if found in nothing:
                # ERROR_INVALID_PARAMETER, ERROR_FILE_NOT_FOUND: no file has this ID. Anything else says nothing.
                return "" if ctypes.get_last_error() in (87, 2) else None
            try:
                buffer = ctypes.create_unicode_buffer(32768)
                if not kernel.GetFinalPathNameByHandleW(found, buffer, len(buffer), 0):
                    return None
            finally:
                kernel.CloseHandle(found)
        finally:
            kernel.CloseHandle(drive)
        return buffer.value.removeprefix("\\\\?\\")

    def is_in_own_bin(self, path: str) -> bool:
        """Whether ``path`` is an item of this account's own bin that Windows can restore: its "$R" file, with the
        "$I" record beside it that holds its old place."""
        parts = path.split("\\")
        return (len(parts) >= 4 and parts[-3].casefold() == "$recycle.bin" and parts[-2] == _own_sid()
                and parts[-1].upper().startswith("$R")
                and os.path.isfile("\\".join([*parts[:-1], "$I" + parts[-1][2:]])))


def whereabouts(file: Mapping[str, object], windows) -> str:
    """Where the recorded file is now: "folder" (its own place), "bin", "gone" (no such file, or moved elsewhere by
    someone) or "unknown" (the drive did not say)."""
    if is_recorded_file(file):
        return "folder"
    found = windows.find(file)
    if found is None:
        return "unknown"
    if not found or not is_recorded_file(file, found):
        return "gone"  # No file has its ID any more, or another one took it over.
    return "bin" if windows.is_in_own_bin(found) else "gone"


def take(file: Mapping[str, object], windows=None) -> tuple[str, str | None] | None:
    """Move the recorded file ({path, root_path, volume_id, object_id, size_bytes, mtime_ns}) to the Recycle Bin and
    look that it is there: (state, reason) to report, or None when its drive does not answer (it keeps waiting). A file
    a stopped run already moved is found in the bin and reported; another file under its name is never touched."""
    windows = windows or WindowsBin()
    if not windows.signed_in():
        raise NotHere("not the desktop session a person is using")
    path = str(file["path"])
    if file.get("object_id") is None or int(file["object_id"]) >= 1 << 64 or not windows.has_bin(path):
        # Without a lasting file ID nothing could prove where the file went.
        return NOT_MOVED, NO_BIN
    place = whereabouts(file, windows)
    if place == "unknown":
        return None
    if place == "bin":
        return IN_BIN, None
    if place == "gone":
        return (KEPT if os.path.lexists(path) else GONE), None
    if not _plain_file_under(path, str(file["root_path"])):
        return NOT_MOVED, REFUSED
    why = refusal(int(file["size_bytes"]), windows.bin(path), path_length=len(path))
    if why is None and windows.in_use(path):
        why = IN_USE
    if why is not None:
        return NOT_MOVED, why
    if not is_recorded_file(file):  # Once more, right before the call.
        return None
    answer = windows.move(path)
    place = whereabouts(file, windows)
    if place == "bin":
        return IN_BIN, None
    if place == "folder":
        return NOT_MOVED, IN_USE if answer in _IN_USE_ERRORS else REFUSED
    return UNKNOWN, None


def _CREATE_FILE_ARGUMENTS():
    import ctypes
    from ctypes import wintypes

    return [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
            wintypes.HANDLE]


def _mount(path: str) -> str | None:
    """The root of the volume that holds ``path`` (a drive, or the folder a drive is mounted in)."""
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    return buffer.value if ctypes.windll.kernel32.GetVolumePathNameW(path, buffer, len(buffer)) else None


def _settings(path: str) -> tuple[bool, int] | None:
    """The bin's settings for the drive holding ``path``, as Explorer keeps them for this account: whether it removes
    files at once, and its limit in bytes. None when they cannot be read."""
    import ctypes
    import winreg

    mount, buffer = _mount(path), ctypes.create_unicode_buffer(1024)
    if mount is None or not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(mount, buffer, len(buffer)):
        return None
    volume = buffer.value.rstrip("\\").rsplit("Volume", 1)[-1]  # "{guid}"
    explorer = "Software\\Microsoft\\Windows\\CurrentVersion"
    try:
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, explorer + "\\Policies\\Explorer") as policy:
                    if winreg.QueryValueEx(policy, "NoRecycleFiles")[0]:
                        return True, 0
            except FileNotFoundError:
                pass
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{explorer}\\Explorer\\BitBucket\\Volume\\{volume}") as key:
            return (bool(winreg.QueryValueEx(key, "NukeOnDelete")[0]),
                    int(winreg.QueryValueEx(key, "MaxCapacity")[0]) * 1024 * 1024)
    except OSError:
        return None


def _totals(path: str) -> tuple[int, int] | None:
    """How many bytes and items the drive's bin holds: two numbers, no names."""
    import ctypes
    from ctypes import wintypes

    class _BinInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("i64Size", ctypes.c_int64), ("i64NumItems", ctypes.c_int64)]

    mount = _mount(path)
    ask = ctypes.windll.shell32.SHQueryRecycleBinW
    ask.argtypes, ask.restype = [wintypes.LPCWSTR, ctypes.POINTER(_BinInfo)], ctypes.c_long
    info = _BinInfo(ctypes.sizeof(_BinInfo), -1, -1)
    if mount is None or ask(mount, ctypes.byref(info)) != 0 or info.i64Size < 0 or info.i64NumItems < 0:
        return None
    return int(info.i64Size), int(info.i64NumItems)


def _own_sid() -> str | None:
    """The account's own security identifier, which names its folder in the bin."""
    import ctypes
    from ctypes import wintypes

    advapi, kernel = ctypes.WinDLL("advapi32"), ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                           ctypes.POINTER(wintypes.DWORD)]
    advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    token, needed, token_query, token_user = wintypes.HANDLE(), wintypes.DWORD(), 0x8, 1
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), token_query, ctypes.byref(token)):
        return None
    try:
        user = ctypes.create_string_buffer(256)
        if not advapi.GetTokenInformation(token, token_user, user, len(user), ctypes.byref(needed)):
            return None
        text = ctypes.c_void_p()
        if not advapi.ConvertSidToStringSidW(ctypes.cast(user, ctypes.POINTER(ctypes.c_void_p))[0],
                                             ctypes.byref(text)):
            return None
        try:
            return ctypes.wstring_at(text.value)
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.CloseHandle(token)
