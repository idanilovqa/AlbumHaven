"""Read which folders changed on an NTFS volume since a saved journal position.

Windows keeps a change journal (USN journal) per NTFS volume. The app reads it
without administrator rights through FSCTL_READ_UNPRIVILEGED_USN_JOURNAL, which
omits file names but keeps each record's file and parent folder ids. A file
record therefore names the folder it changed in; that folder resolves to a path
with OpenFileById. A record about a folder itself (renamed, moved or deleted)
cannot name the folder's old path, so when it happened in the library it makes the
change set uncertain and the caller falls back to a background folder check.

A busy system drive changes thousands of folders outside the library every few
minutes (temp folders, other programs, build output). Records are therefore
narrowed to the library roots before anything is counted (production 2026-12-08:
counting the whole drive against the limit turned every catch-up into a full scan).
"""

from __future__ import annotations

import os
import struct
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

_FSCTL_QUERY_USN_JOURNAL = 0x000900F4
_FSCTL_READ_UNPRIVILEGED_USN_JOURNAL = 0x000903AB
_GENERIC_READ = 0x80000000
_FILE_SHARE_ALL = 0x7
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_ERROR_JOURNAL_NOT_ACTIVE = 1179
_ERROR_JOURNAL_DELETE_IN_PROGRESS = 1178
_ERROR_JOURNAL_ENTRY_DELETED = 1181
# A folder's own record with any of these reasons changes paths the journal cannot name.
_USN_REASON_FILE_DELETE = 0x00000200
_USN_REASON_RENAME_OLD_NAME = 0x00001000
_USN_REASON_RENAME_NEW_NAME = 0x00002000
_FOLDER_PATH_CHANGES = (
    _USN_REASON_FILE_DELETE | _USN_REASON_RENAME_OLD_NAME | _USN_REASON_RENAME_NEW_NAME
)
_READ_BUFFER_BYTES = 1 << 16
# Above this many changed library folders a folder check is cheaper than per-folder reconciliation.
MAX_CHANGED_FOLDERS = 2000
# Each distinct changed folder on the drive costs one id-to-path lookup; past this many the
# change list is not worth resolving and the caller falls back as for too many library folders.
MAX_RESOLVED_FOLDERS = 100_000


class ChangeJournalUnavailable(RuntimeError):
    """The volume's journal cannot say what changed; ``reason`` says why."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


@dataclass(frozen=True)
class JournalCursor:
    journal_id: int
    next_usn: int


@dataclass
class ChangedFolders:
    folders: set[Path] = field(default_factory=set)
    # Folders a file was deleted from or renamed out of; their old names are not known.
    folders_with_removals: set[Path] = field(default_factory=set)
    # Set when a library folder was renamed, moved or deleted, or a changed file's library
    # folder is gone.
    uncertain: bool = False
    cursor: JournalCursor | None = None
    # Journal records read, and those about files in library folders (diagnostics).
    records_read: int = 0
    library_records: int = 0


@dataclass(frozen=True)
class UsnRecord:
    file_id: int
    parent_id: int
    reason: int
    attributes: int

    @property
    def is_folder(self) -> bool:
        return bool(self.attributes & _FILE_ATTRIBUTE_DIRECTORY)


def volume_key(path: Path | str) -> str:
    """The drive a path lives on, as ``"D:"``; empty for paths without a drive."""
    drive, _rest = os.path.splitdrive(str(path))
    return drive.upper() if len(drive) == 2 and drive.endswith(":") else ""


def parse_usn_records(buffer: bytes, length: int) -> tuple[int, list[UsnRecord]]:
    """Return the next start USN and the version 2 records of one journal read."""
    if length < 8:
        return 0, []
    (next_start,) = struct.unpack_from("<q", buffer, 0)
    records: list[UsnRecord] = []
    offset = 8
    while offset + 60 <= length:
        record_length, major_version = struct.unpack_from("<IH", buffer, offset)
        if record_length < 60 or offset + record_length > length:
            break
        if major_version == 2:
            file_id, parent_id = struct.unpack_from("<QQ", buffer, offset + 8)
            (reason,) = struct.unpack_from("<I", buffer, offset + 40)
            (attributes,) = struct.unpack_from("<I", buffer, offset + 52)
            records.append(UsnRecord(file_id, parent_id, reason, attributes))
        offset += record_length
    return next_start, records


def _path_key(path: Path | str) -> str:
    """Case-insensitive on Windows (``normcase``), without a trailing separator."""
    return os.path.normcase(os.path.normpath(str(path))).rstrip("\\/")


class LibraryScope:
    """The library roots of one volume, as the final paths the journal names (junctions
    resolved, as ``Path.resolve`` gives them)."""

    def __init__(self, roots: Iterable[Path | str]) -> None:
        self._roots = tuple(Path(root) for root in roots)
        self._keys = tuple(sorted({_path_key(root) for root in self._roots}))

    def contains(self, path: Path | str) -> bool:
        key = _path_key(path)
        return any(key == root or key.startswith(root + os.sep) for root in self._keys)

    def is_above_a_root(self, path: Path | str) -> bool:
        key = _path_key(path)
        return any(root.startswith(key + os.sep) for root in self._keys)

    def every_root_exists(self) -> bool:
        return all(root.is_dir() for root in self._roots)


class _ChangeCollector:
    """Folds journal records into the library folders that changed.

    Each distinct folder id is resolved to its path once, and only folders inside the scope
    count against ``MAX_CHANGED_FOLDERS``. A folder's own path change (rename, move, delete)
    matters only where it happened: inside the scope, or above a root that is now gone."""

    def __init__(self, path_of: Callable[[int], Path | None], scope: LibraryScope | None, volume: str):
        self._path_of = path_of
        self._scope = scope
        self._volume = volume
        self._paths: dict[int, Path | None] = {}
        self._library: dict[int, bool] = {}
        self._outside: set[int] = set()
        self._gone: dict[int, bool] = {}
        self._moved_parents: dict[int, int] = {}
        self._roots_exist: bool | None = None
        self.records_read = 0
        self.library_records = 0

    def _path(self, folder_id: int) -> Path | None:
        if folder_id not in self._paths:
            if len(self._paths) >= MAX_RESOLVED_FOLDERS:
                raise ChangeJournalUnavailable("too_many_changes", self._volume)
            self._paths[folder_id] = self._path_of(folder_id)
        return self._paths[folder_id]

    def _in_scope(self, path: Path) -> bool:
        return self._scope is None or self._scope.contains(path)

    def add(self, records: Iterable[UsnRecord]) -> None:
        for record in records:
            self.records_read += 1
            if record.is_folder:
                # A folder created in place produces records for the files put in it.
                if record.reason & _FOLDER_PATH_CHANGES:
                    self._moved_parents[record.file_id] = record.parent_id
                continue
            removed = bool(record.reason & (_USN_REASON_FILE_DELETE | _USN_REASON_RENAME_OLD_NAME))
            folder_id = record.parent_id
            if folder_id in self._library:
                self._library[folder_id] |= removed
                self.library_records += 1
                continue
            if folder_id in self._outside:
                continue
            path = self._path(folder_id)
            if path is None:
                self._gone[folder_id] = self._gone.get(folder_id, False) or removed
            elif self._in_scope(path):
                self._library[folder_id] = removed
                self.library_records += 1
                if len(self._library) > MAX_CHANGED_FOLDERS:
                    raise ChangeJournalUnavailable("too_many_changes", self._volume)
            else:
                self._outside.add(folder_id)

    def _location(self, folder_id: int) -> Path | None:
        """The nearest existing folder at or above ``folder_id``, following the parents the
        journal recorded for folders that were moved or deleted since."""
        seen: set[int] = set()
        while folder_id not in seen:
            seen.add(folder_id)
            path = self._path(folder_id)
            if path is not None:
                return path
            if folder_id not in self._moved_parents:
                return None
            folder_id = self._moved_parents[folder_id]
        return None

    def _path_change_matters(self, parent: Path | None) -> bool:
        if parent is None:
            return True  # nowhere left to place it: assume the library
        if self._in_scope(parent):
            return True
        # A folder above a root was renamed, moved or deleted: only if a root went with it.
        if not self._scope.is_above_a_root(parent):
            return False
        if self._roots_exist is None:
            self._roots_exist = self._scope.every_root_exists()
        return not self._roots_exist

    def result(self, cursor: JournalCursor) -> ChangedFolders:
        result = ChangedFolders(
            cursor=cursor, records_read=self.records_read, library_records=self.library_records,
        )
        result.uncertain = any(
            self._path_change_matters(self._location(parent))
            for parent in self._moved_parents.values()
        ) or any(
            # A changed file's folder is gone; whatever was indexed under it needs a check.
            self._path_change_matters(self._location(folder_id)) for folder_id in self._gone
        )
        for folder_id, removed in self._library.items():
            path = self._paths[folder_id]
            result.folders.add(path)
            if removed:
                result.folders_with_removals.add(path)
        return result


class VolumeChangeJournal:
    """One NTFS volume's change journal; use as a context manager. Windows only."""

    def __init__(self, volume: str) -> None:
        if sys.platform != "win32":
            raise ChangeJournalUnavailable("unsupported_platform")
        if not volume_key(volume):
            raise ChangeJournalUnavailable("no_volume", str(volume))
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        kernel32.DeviceIoControl.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
        ]
        kernel32.OpenFileById.restype = wintypes.HANDLE
        kernel32.OpenFileById.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p, wintypes.DWORD,
        ]
        kernel32.GetFinalPathNameByHandleW.argtypes = [
            wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
        ]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32 = kernel32
        self._invalid = wintypes.HANDLE(-1).value
        self._volume = volume_key(volume)
        self._volume_handle = None
        self._root_handle = None

    def __enter__(self) -> "VolumeChangeJournal":
        self._volume_handle = self._open(f"\\\\.\\{self._volume}", _GENERIC_READ, 0)
        if self._volume_handle is None:
            raise ChangeJournalUnavailable("volume_refused", self._volume)
        self._root_handle = self._open(f"{self._volume}\\", 0, _FILE_FLAG_BACKUP_SEMANTICS)
        if self._root_handle is None:
            self.__exit__(None, None, None)
            raise ChangeJournalUnavailable("volume_refused", self._volume)
        return self

    def __exit__(self, *_exc) -> None:
        for handle in (self._root_handle, self._volume_handle):
            if handle is not None:
                self._kernel32.CloseHandle(handle)
        self._root_handle = self._volume_handle = None

    def _open(self, path: str, access: int, flags: int):
        handle = self._kernel32.CreateFileW(
            path, access, _FILE_SHARE_ALL, None, _OPEN_EXISTING, flags, None,
        )
        return None if handle == self._invalid else handle

    def _query(self) -> tuple[int, int, int]:
        out = self._ctypes.create_string_buffer(80)
        returned = self._wintypes.DWORD()
        if not self._kernel32.DeviceIoControl(
            self._volume_handle, _FSCTL_QUERY_USN_JOURNAL, None, 0, out, 80,
            self._ctypes.byref(returned), None,
        ):
            error = self._ctypes.get_last_error()
            if error in (_ERROR_JOURNAL_NOT_ACTIVE, _ERROR_JOURNAL_DELETE_IN_PROGRESS):
                raise ChangeJournalUnavailable("journal_inactive", self._volume)
            raise ChangeJournalUnavailable("volume_refused", f"{self._volume} error {error}")
        journal_id, first_usn, next_usn = struct.unpack_from("<Qqq", out.raw)
        return journal_id, first_usn, next_usn

    def cursor(self) -> JournalCursor:
        journal_id, _first_usn, next_usn = self._query()
        return JournalCursor(journal_id, next_usn)

    def changed_folders(
        self, since: JournalCursor, scope: LibraryScope | None = None,
    ) -> ChangedFolders:
        """Folders inside ``scope`` (the whole volume without one) whose files changed from
        ``since`` to now, as paths."""
        journal_id, first_usn, next_usn = self._query()
        if journal_id != since.journal_id:
            raise ChangeJournalUnavailable("journal_reset", self._volume)
        if since.next_usn < first_usn:
            raise ChangeJournalUnavailable("history_lost", self._volume)
        collector = _ChangeCollector(self._path_of, scope, self._volume)
        start = since.next_usn
        while start < next_usn:
            next_start, records = self._read_usn_chunk(start, journal_id)
            collector.add(records)
            if next_start <= start:
                break
            start = next_start
        return collector.result(JournalCursor(journal_id, next_usn))

    def _read_usn_chunk(self, start: int, journal_id: int) -> tuple[int, list[UsnRecord]]:
        """One read of the journal from ``start``: the next start USN and its records."""
        buffer = self._ctypes.create_string_buffer(_READ_BUFFER_BYTES)
        returned = self._wintypes.DWORD()
        request = struct.pack("<qIIQQQHH", start, 0xFFFFFFFF, 0, 0, 0, journal_id, 2, 2)
        if not self._kernel32.DeviceIoControl(
            self._volume_handle, _FSCTL_READ_UNPRIVILEGED_USN_JOURNAL, request,
            len(request), buffer, len(buffer), self._ctypes.byref(returned), None,
        ):
            error = self._ctypes.get_last_error()
            if error == _ERROR_JOURNAL_ENTRY_DELETED:
                raise ChangeJournalUnavailable("history_lost", self._volume)
            raise ChangeJournalUnavailable("read_failed", f"{self._volume} error {error}")
        return parse_usn_records(buffer.raw, returned.value)

    def _path_of(self, file_id: int) -> Path | None:
        descriptor = self._ctypes.create_string_buffer(
            struct.pack("<IIQQ", 24, 0, file_id, 0), 24,
        )
        handle = self._kernel32.OpenFileById(
            self._root_handle, descriptor, 0, _FILE_SHARE_ALL, None,
            _FILE_FLAG_BACKUP_SEMANTICS,
        )
        if handle == self._invalid:
            return None
        try:
            text = self._ctypes.create_unicode_buffer(32768)
            if not self._kernel32.GetFinalPathNameByHandleW(handle, text, 32768, 0):
                return None
            value = text.value
        finally:
            self._kernel32.CloseHandle(handle)
        if value.startswith("\\\\?\\UNC\\"):
            return None
        return Path(value[4:] if value.startswith("\\\\?\\") else value)
