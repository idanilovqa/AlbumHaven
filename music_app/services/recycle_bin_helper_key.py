"""The Recycle Bin helper's own key: it opens the helper's two routes (recycle_bin_helper_asgi) and nothing else.

The server makes it and keeps only its hash (ops.recycle_bin_helper_keys). The key itself is in one file under the
server's data directory that no Windows account but the server's own can read; the helper runs under that account.
The key is never logged, answered or named in an error.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte

HEADER = "x-album-haven-recycle-bin-key"
KEY_FILE_NAME = "helper.key"
_KEY = re.compile(r"[A-Za-z0-9_-]{43}")
_LOGGER = logging.getLogger(__name__)

_STORED_SQL = _active_library_cte() + """
    select active_library.library_id, keys.key_hash
    from active_library left join ops.recycle_bin_helper_keys keys on keys.library_id = active_library.library_id
"""
_STORE_SQL = """
    insert into ops.recycle_bin_helper_keys (library_id, key_hash) values (%(library_id)s, %(key_hash)s)
    on conflict (library_id) do update set key_hash = excluded.key_hash, created_at = now()
"""
_OPENS_SQL = "select library_id from ops.recycle_bin_helper_keys where key_hash = %(key_hash)s"


def helper_key_path(config: Mapping[str, object]) -> Path:
    from config import DataDirectory, data_directory

    return data_directory(DataDirectory.RECYCLE_BIN, data_dir=config["DATA_DIR"]) / KEY_FILE_NAME


def prepare_helper_key(config: Mapping[str, object]) -> None:
    """Make the helper's key where old files can be handed to one and it has none that opens its routes; never
    raises. A lost, changed or restored key file gets a new key, and the old one stops working."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.services.replaced_files_postgres import cannot_be_handed

    if cannot_be_handed(config) is not None:
        return
    try:
        path = helper_key_path(config)
        with leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")) as connection:
            stored = dict(connection.execute(_STORED_SQL).fetchone() or {})
            if not stored or stored["key_hash"] and stored["key_hash"] == _file_hash(path):
                return
            key = secrets.token_urlsafe(32)
            _write_private(path, key)
            connection.execute(_STORE_SQL, {"library_id": int(stored["library_id"]), "key_hash": _hash(key)})
    except Exception as error:  # Files wait in their folders until a later write makes the key.
        _LOGGER.warning("The Recycle Bin helper's key could not be made (%s).", type(error).__name__)


def library_for_key(connection: Any, key: str | None) -> int | None:
    """The library whose helper presented ``key``, or None. Looked up by its hash, so nothing compares the key."""
    if not key or not _KEY.fullmatch(key):
        return None
    row = connection.execute(_OPENS_SQL, {"key_hash": _hash(key)}).fetchone()
    return None if row is None else int(dict(row)["library_id"])


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def _file_hash(path: Path) -> str | None:
    try:
        key = path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError):
        return None
    return _hash(key) if _KEY.fullmatch(key) else None


def _write_private(path: Path, text: str) -> None:
    """``text`` in a file that only this Windows account may open, from the moment it exists: written under a new
    name, then put in the place of the old one, which keeps its own access list."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(f"{path.name}.{secrets.token_hex(8)}")
    descriptor = _create_for_this_account(fresh)
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as file:
            file.write(text)
        os.replace(fresh, path)
    except BaseException:
        fresh.unlink(missing_ok=True)
        raise


def _create_for_this_account(path: Path) -> int:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    from music_app.services.recycle_bin import _own_sid

    class _Security(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                    ("bInheritHandle", wintypes.BOOL)]

    sid = _own_sid()
    if sid is None:
        raise OSError("the account is not known")
    advapi, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    descriptor = ctypes.c_void_p()
    advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_Security),
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    # Protected (P): nothing is inherited from the folder. One entry: this account, everything.
    if not advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(f"D:P(A;;FA;;;{sid})", 1,
                                                                       ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        security = _Security(ctypes.sizeof(_Security), descriptor, False)
        generic_write, create_new, normal = 0x40000000, 1, 0x80
        handle = kernel.CreateFileW(str(path), generic_write, 0, ctypes.byref(security), create_new, normal, None)
        if handle in (None, wintypes.HANDLE(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(descriptor)
    return msvcrt.open_osfhandle(handle, os.O_WRONLY)
