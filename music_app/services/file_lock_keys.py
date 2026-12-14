"""Lock keys for media writes (design 2026-12-08, step 2): built without touching the disk.

``path:<key>``: every file locks on its path as the database compares paths (``library.local_path_key``,
mirrored here) after lexical normalization; Windows-style paths compare without case, as the filesystem does.
A file whose identity the index stored also locks on ``file:<volume>:<object>``; the media-write reservation
adds those keys in SQL from the stored rows, in the statement that queues the reservation.
"""

from __future__ import annotations

import ntpath
import posixpath
import re

_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_WINDOWS_SHARE = re.compile(r"^(\\\\|//)[^\\/]+[\\/][^\\/]+")


def local_path_key(path: object) -> str:
    """Python twin of ``library.local_path_key`` (0023), after lexical ``..``/``.`` normalization."""
    value = str(path or "").strip(" ")
    if _WINDOWS_DRIVE.match(value) or _WINDOWS_SHARE.match(value):
        return ntpath.normpath(value.replace("/", "\\")).rstrip("\\").lower() or value.lower()
    if value.startswith("/"):
        normalized = posixpath.normpath(value)
        return "/" if re.fullmatch(r"/+", normalized) else normalized.rstrip("/")
    return value


def path_lock_key(path: object) -> str:
    return f"path:{local_path_key(path)}"

