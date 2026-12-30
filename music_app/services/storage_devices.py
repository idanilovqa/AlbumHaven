"""Identify the physical disk behind a path, so scans read each disk sequentially.

A spinning disk read by several threads at once seeks between files instead of
streaming them. Scans therefore use one reader per physical disk and read
different disks in parallel. Partitions of one disk share a key; when the disk
cannot be identified the volume stands in for it.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

_IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x2D1080


@lru_cache(maxsize=64)
def _windows_disk_number(drive: str) -> int | None:
    import ctypes
    from ctypes import wintypes

    class StorageDeviceNumber(ctypes.Structure):
        _fields_ = [("DeviceType", wintypes.DWORD), ("DeviceNumber", wintypes.DWORD), ("PartitionNumber", wintypes.DWORD)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    # Zero access rights: querying the device number needs no read access.
    handle = kernel32.CreateFileW(f"\\\\.\\{drive}", 0, 3, None, 3, 0, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        return None
    try:
        number = StorageDeviceNumber()
        returned = wintypes.DWORD()
        if not kernel32.DeviceIoControl(
            handle, _IOCTL_STORAGE_GET_DEVICE_NUMBER, None, 0,
            ctypes.byref(number), ctypes.sizeof(number), ctypes.byref(returned), None,
        ):
            return None
        return int(number.DeviceNumber)
    finally:
        kernel32.CloseHandle(handle)


def physical_disk_key(path: Path | str) -> str:
    """A key equal for paths on the same physical disk."""
    candidate = Path(path)
    if sys.platform == "win32" and candidate.drive.endswith(":"):
        try:
            number = _windows_disk_number(candidate.drive.upper())
        except Exception:
            number = None
        if number is not None:
            return f"disk:{number}"
    for probe in (candidate, *candidate.parents):
        try:
            return f"volume:{os.stat(probe).st_dev}"
        except OSError:
            continue
    return f"path:{candidate.anchor}"


# Stored file identity (design 2026-12-08, migration 0358): a file's (volume, object) pair, read from the stat
# the scan already makes. Stored only where the volume keeps file IDs stable across remounts and reboots; FAT,
# exFAT and some network shares do not, so their files keep no identity and lock on their path instead.
_FILE_SUPPORTS_OPEN_BY_FILE_ID = 0x01000000
_UNSTABLE_POSIX_FILESYSTEMS = frozenset({"vfat", "msdos", "exfat", "fat", "fuseblk", "ntfs3", "cifs", "smb3", "9p"})
# Per volume (st_dev), a property of the mounted filesystem, never app data: one lookup per volume per process.
_PERSISTENT_FILE_ID_VOLUMES: dict[int, bool] = {}
# Whether a deleted file's ID may soon be given to a new file. NTFS and ReFS on a local drive count each reuse in
# the ID itself; any other volume, and a share whose server only calls itself NTFS, may hand the same ID out again.
_FILE_ID_REUSING_VOLUMES: dict[str, bool] = {}
_DRIVE_REMOTE = 4
_SIGNED_64 = 1 << 63


def _windows_volume_reuses_file_ids(root: str) -> bool:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if kernel32.GetDriveTypeW(root) == _DRIVE_REMOTE:
        return True
    name = ctypes.create_unicode_buffer(64)
    if not kernel32.GetVolumeInformationW(root, None, 0, None, None, None, name, len(name)):
        return True
    return name.value.casefold() not in {"ntfs", "refs"}


def volume_reuses_file_ids(path: Path | str) -> bool:
    """Whether the volume of `path` may give a deleted file's ID to another file; one lookup per folder."""
    if sys.platform != "win32":
        return True
    import ctypes

    # A folder can be another volume's mount point, so the volume is asked for the folder, once per folder.
    folder = str(Path(path).parent)
    if folder not in _FILE_ID_REUSING_VOLUMES:
        try:
            root = ctypes.create_unicode_buffer(1024)
            found = ctypes.WinDLL("kernel32", use_last_error=True).GetVolumePathNameW(folder, root, len(root))
            answer = not found or _windows_volume_reuses_file_ids(root.value)
        except Exception:
            return True
        if len(_FILE_ID_REUSING_VOLUMES) >= 4096:
            _FILE_ID_REUSING_VOLUMES.clear()
        _FILE_ID_REUSING_VOLUMES[folder] = answer
    return _FILE_ID_REUSING_VOLUMES[folder]


def _windows_volume_supports_file_ids(path: Path) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    root = ctypes.create_unicode_buffer(1024)
    if not kernel32.GetVolumePathNameW(str(path), root, len(root)):
        return False
    flags = wintypes.DWORD()
    if not kernel32.GetVolumeInformationW(root.value, None, 0, None, None, ctypes.byref(flags), None, 0):
        return False
    return bool(flags.value & _FILE_SUPPORTS_OPEN_BY_FILE_ID)


def _posix_filesystem(device: int) -> str | None:
    """The type of the mounted filesystem, or None where the mount table does not name it."""
    # mountinfo names each mount's device ("major:minor") and filesystem type: no mount point is touched.
    try:
        with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
            lines = mounts.read().splitlines()
    except OSError:
        return None  # no mount table (macOS)
    for line in lines:
        fields, _, tail = line.partition(" - ")
        parts = fields.split()
        if len(parts) < 3 or not tail:
            continue
        major, _, minor = parts[2].partition(":")
        if major.isdigit() and minor.isdigit() and os.makedev(int(major), int(minor)) == device:
            return tail.split()[0].casefold()
    return None


def _posix_volume_supports_file_ids(device: int) -> bool:
    return _posix_filesystem(device) not in _UNSTABLE_POSIX_FILESYSTEMS  # unnamed: APFS and HFS+ keep inode numbers


def volume_supports_file_ids(path: Path | str, device: int) -> bool:
    """Whether the volume `device` (the st_dev of `path`) keeps persistent file IDs; read once per volume."""
    known = _PERSISTENT_FILE_ID_VOLUMES.get(device)
    if known is None:
        try:
            known = (
                _windows_volume_supports_file_ids(Path(path)) if sys.platform == "win32"
                else _posix_volume_supports_file_ids(device)
            )
        except Exception:
            known = False
        _PERSISTENT_FILE_ID_VOLUMES[device] = known
    return known


def ignores_case(path: str) -> bool:
    """Whether the folder holding ``path`` takes names that differ only in case for one file (Windows does, unless
    the folder is set otherwise; a Linux drive does not): its name in the other case finds the same file."""
    folder, name = os.path.split(path)
    try:
        return os.path.samefile(path, os.path.join(folder, "".join(
            letter.swapcase() if letter.isascii() else letter for letter in name)))
    except OSError:
        return False


def same_file_name(one: str, other: str) -> bool:
    """Whether two paths name one file and differ at most in case: a file found at its own new name."""
    if one == other:
        return True
    try:
        return one.casefold() == other.casefold() and ignores_case(one) and os.path.samefile(one, other)
    except OSError:
        return False


def own_new_name(target: str, renamed: Iterable[str]) -> bool:
    """Whether the file found at ``target`` is one of the files being ``renamed``, there under its old spelling."""
    return any(same_file_name(source, target) for source in renamed)


# The time of a file on a network drive comes from the computer that has the drive, whose clock may run behind.
_LOCAL_POSIX_FILESYSTEMS = frozenset({
    "ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "tmpfs", "vfat", "msdos", "exfat", "fuseblk", "ntfs3",
})
_LOCAL_WINDOWS_DRIVE_TYPES = frozenset({2, 3, 6})  # removable, fixed, RAM disk
_OWN_CLOCK_VOLUMES: dict[int, bool] = {}  # per volume (st_dev), like _PERSISTENT_FILE_ID_VOLUMES


def _windows_volume_is_local(path: Path | str) -> bool:
    import ctypes

    real = os.path.realpath(path, strict=True)  # a mapped drive or a link shows its network path
    if real.startswith("\\\\"):
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    root = ctypes.create_unicode_buffer(1024)
    return bool(kernel32.GetVolumePathNameW(real, root, len(root))) and (
        kernel32.GetDriveTypeW(root.value) in _LOCAL_WINDOWS_DRIVE_TYPES)


def volume_has_this_computers_clock(path: Path | str, device: int) -> bool:
    """Whether files on the volume `device` (the st_dev of `path`) get their times from this computer's clock; False
    where that cannot be told. Read once per volume."""
    if not device:
        return False
    known = _OWN_CLOCK_VOLUMES.get(device)
    if known is None:
        try:
            known = (
                _windows_volume_is_local(path) if sys.platform == "win32"
                else _posix_filesystem(device) in _LOCAL_POSIX_FILESYSTEMS
            )
        except Exception:
            return False  # perhaps only this once: asked again for the next file
        _OWN_CLOCK_VOLUMES[device] = known
    return known


def file_identity(path: Path | str, stat_result: os.stat_result) -> tuple[int, int] | None:
    """The stored identity (volume id, object id) of the file `path` stat'ed as `stat_result`, or None.

    None when either value is zero (Windows directory listings report no file index) or the volume has no
    persistent file IDs. The volume id is the st_dev folded into a signed 64-bit integer for its bigint column.
    """
    device, inode = int(stat_result.st_dev), int(stat_result.st_ino)
    if device == 0 or inode <= 0 or not volume_supports_file_ids(path, device):
        return None
    return (device - (1 << 64) if device >= _SIGNED_64 else device), inode
