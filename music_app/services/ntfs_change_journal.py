"""Read which folders changed on an NTFS volume since a saved journal position.

Windows keeps a change journal (USN journal) per NTFS volume. The app reads it
without administrator rights through FSCTL_READ_UNPRIVILEGED_USN_JOURNAL, which
omits file names but keeps each record's file and parent folder ids. A file
record therefore names the folder it changed in; that folder resolves to a path
with OpenFileById. A record about a folder itself (renamed, moved or deleted)
cannot name the folder's old path, so it makes the change set uncertain and the
caller falls back to a quick scan, but only when the parent it names (the old one
or the new one) is inside a library root or above one. A parent that no longer
resolves is followed up through the folder records of the same read; a chain that
breaks counts as uncertain.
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
# Above this many changed folders a quick scan is cheaper than per-folder reconciliation.
# It counts the whole volume: telling which changes fall under a root takes one path lookup
# per folder, which is exactly the work this limit bounds.
MAX_CHANGED_FOLDERS = 2000
# A deleted folder deeper than this below the nearest folder that still exists is uncertain.
_MAX_DELETED_DEPTH = 64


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
    # Set when a folder inside or above a root was renamed, moved or deleted, or a changed
    # file's folder is gone and was (or may have been) inside or above a root.
    uncertain: bool = False
    cursor: JournalCursor | None = None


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


@dataclass
class JournalChanges:
    """What journal records say, by file id, before any id is resolved to a path."""

    # Folder ids whose files changed, each with whether a file left it.
    file_folders: dict[int, bool] = field(default_factory=dict)
    # Every parent the records named for each folder: a move names the old and the new one.
    folder_parents: dict[int, set[int]] = field(default_factory=dict)
    # Folders renamed, moved or deleted.
    moved_folders: set[int] = field(default_factory=set)

    @property
    def size(self) -> int:
        return len(self.file_folders) + len(self.folder_parents)


def collect_changes(records: list[UsnRecord], changes: JournalChanges | None = None) -> JournalChanges:
    """Add one read's records to ``changes`` (a new set when omitted) and return it."""
    changes = JournalChanges() if changes is None else changes
    for record in records:
        if record.is_folder:
            # A folder created in place produces records for the files put in it.
            changes.folder_parents.setdefault(record.file_id, set()).add(record.parent_id)
            if record.reason & _FOLDER_PATH_CHANGES:
                changes.moved_folders.add(record.file_id)
            continue
        removed = bool(record.reason & (_USN_REASON_FILE_DELETE | _USN_REASON_RENAME_OLD_NAME))
        folders = changes.file_folders
        folders[record.parent_id] = folders.get(record.parent_id, False) or removed
    return changes


def _path_key(path: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(path))).rstrip("\\/")


def _inside_or_above_a_root(path: Path, root_keys: list[str]) -> bool:
    key = _path_key(path)
    return any(
        key == root or key.startswith(root + os.sep) or root.startswith(key + os.sep)
        for root in root_keys
    )


def resolve_changes(
    changes: JournalChanges,
    resolve: Callable[[int], Path | None],
    roots: Iterable[Path | str],
) -> ChangedFolders:
    """The changed folders as paths, uncertain only for what touches ``roots``.

    ``resolve`` gives a folder id's current path, or None when the folder is gone. A record
    names the folder a change happened in, never its name, so a folder that is gone counts by
    the nearest folder above it that still exists. A change there is certain to miss every
    root only when that folder is neither inside a root nor above one; anything else, or a
    chain the records cannot follow, is uncertain.
    """
    root_keys = [_path_key(root) for root in roots]
    paths: dict[int, Path | None] = {}
    located: dict[int, frozenset[Path] | None] = {}

    def path_of(folder_id: int) -> Path | None:
        if folder_id not in paths:
            paths[folder_id] = resolve(folder_id)
        return paths[folder_id]

    def locate(folder_id: int, depth: int = 0) -> frozenset[Path] | None:
        """The folders still there at or above where ``folder_id`` was; None when unknown."""
        if folder_id in located:
            return located[folder_id]
        located[folder_id] = None  # a cycle or a chain too deep stays unknown
        path = path_of(folder_id)
        if path is not None:
            found: frozenset[Path] | None = frozenset({path})
        elif depth >= _MAX_DELETED_DEPTH or not changes.folder_parents.get(folder_id):
            found = None
        else:
            found = frozenset()
            for parent in changes.folder_parents[folder_id]:
                above = locate(parent, depth + 1)
                if above is None:
                    found = None
                    break
                found |= above
        located[folder_id] = found
        return found

    def touches_a_root(places: frozenset[Path] | None) -> bool:
        return places is None or any(_inside_or_above_a_root(path, root_keys) for path in places)

    result = ChangedFolders()
    for folder_id in changes.moved_folders:
        if any(touches_a_root(locate(parent)) for parent in changes.folder_parents[folder_id]):
            result.uncertain = True
    for folder_id, removed in changes.file_folders.items():
        path = path_of(folder_id)
        if path is None:
            # The folder is gone; whatever was indexed under it needs a scan.
            result.uncertain |= touches_a_root(locate(folder_id))
            continue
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

    def changed_folders(self, since: JournalCursor, roots: Iterable[Path | str]) -> ChangedFolders:
        """Folders whose files changed from ``since`` to now, as paths; uncertain only for
        folder moves and deletions inside or above ``roots``."""
        journal_id, first_usn, next_usn = self._query()
        if journal_id != since.journal_id:
            raise ChangeJournalUnavailable("journal_reset", self._volume)
        if since.next_usn < first_usn:
            raise ChangeJournalUnavailable("history_lost", self._volume)
        changes = JournalChanges()
        buffer = self._ctypes.create_string_buffer(_READ_BUFFER_BYTES)
        returned = self._wintypes.DWORD()
        start = since.next_usn
        while start < next_usn:
            request = struct.pack(
                "<qIIQQQHH", start, 0xFFFFFFFF, 0, 0, 0, journal_id, 2, 2,
            )
            if not self._kernel32.DeviceIoControl(
                self._volume_handle, _FSCTL_READ_UNPRIVILEGED_USN_JOURNAL, request,
                len(request), buffer, len(buffer), self._ctypes.byref(returned), None,
            ):
                error = self._ctypes.get_last_error()
                if error == _ERROR_JOURNAL_ENTRY_DELETED:
                    raise ChangeJournalUnavailable("history_lost", self._volume)
                raise ChangeJournalUnavailable("read_failed", f"{self._volume} error {error}")
            next_start, records = parse_usn_records(buffer.raw, returned.value)
            collect_changes(records, changes)
            if changes.size > MAX_CHANGED_FOLDERS:
                raise ChangeJournalUnavailable("too_many_changes", self._volume)
            if next_start <= start:
                break
            start = next_start
        # Journal paths are final paths; a root reached through a junction or link is compared
        # in both spellings so a change under it is never missed.
        roots = [root for path in roots for root in (Path(path), Path(os.path.realpath(path)))]
        result = resolve_changes(changes, self._path_of, roots)
        result.cursor = JournalCursor(journal_id, next_usn)
        return result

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
