"""The runtime asset version: hashed once per process, then kept current per changed file.

The version is a digest over ``app.js``, ``js/**/*.js``, ``css/**/*.css`` and the named
images in ``NAMED_IMAGES``. The first
``get`` for a static root (app start-up) hashes every tracked file. After that a request
only drains the change notifications the operating system queued for the root and
re-hashes the files they name, so an unchanged tree costs no file reads and an edit costs
one file. Content is hashed, never compared by size or timestamp, so same-size edits with
a restored timestamp still change the version.

When notifications are lost (a buffer overflow, a failed poll, a replaced root) the
request serves a fresh interim token, which still busts every client cache, and one
background thread re-hashes the tree. No request ever hashes the whole tree.

A file that cannot be read when hashed (held open exclusively for a moment) is left out
until its next change notification; the version still changes with it.
"""
from __future__ import annotations

import atexit
import hashlib
import itertools
import os
import threading
import time
from pathlib import Path

_DIGEST_BYTES = 16
_UNRELEASED_BUFFERS: list = []
_VERSION_LENGTH = 20
# Served while a rebuild runs; never cached as immutable (compressed_static_files.py).
INTERIM_VERSION_PREFIX = "rebuild-"


# Images served with ``?v=``, so cached as immutable. Each sits directly in a top-level
# folder; the scan lists that folder's own files and never walks below it.
NAMED_IMAGES = frozenset({"images/album-haven-cloud-vinyl.png"})
_IMAGE_FOLDERS = frozenset(image.rsplit("/", 1)[0] for image in NAMED_IMAGES)


def _in_script_tree(key: str) -> bool:
    return key in {"js", "css"} or key.startswith(("js/", "css/"))


def _tracked(relative: str) -> bool:
    return relative == "app.js" or relative in NAMED_IMAGES or (
        relative.startswith("js/") and relative.endswith(".js")
    ) or (relative.startswith("css/") and relative.endswith(".css"))


def _key(relative: str) -> str:
    return os.path.normcase(relative).replace("\\", "/").strip("/")


def _file_digest(root: Path, relative: str) -> int | None:
    """One file's contribution to the version; None when it cannot be read."""
    digest = hashlib.sha256(relative.encode("utf-8") + b"\0")
    try:
        with (root / relative).open("rb") as asset_file:
            for chunk in iter(lambda: asset_file.read(64 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return None
    return int.from_bytes(digest.digest()[:_DIGEST_BYTES], "big")


def _may_hold_tracked(key: str) -> bool:
    return key == "app.js" or _in_script_tree(key) or key in NAMED_IMAGES or key in _IMAGE_FOLDERS


def _scan(root: Path, relative: str = "") -> list[str]:
    """Tracked files at or under ``relative`` (the whole tree when empty)."""
    if relative and not _may_hold_tracked(_key(relative)):
        return []  # An added image folder below a named image's folder is never walked.
    base = root / relative if relative else root
    if relative and base.is_file():
        return [_key(relative)] if _tracked(_key(relative)) else []
    found = []
    for directory, subdirectories, files in os.walk(base):
        if not relative and directory == str(base):
            subdirectories[:] = [name for name in subdirectories if _key(name) in {"js", "css", *_IMAGE_FOLDERS}]
        elif _key(os.path.relpath(directory, root)) in _IMAGE_FOLDERS:
            subdirectories[:] = []
        for name in files:
            key = _key(os.path.relpath(os.path.join(directory, name), root))
            if _tracked(key):
                found.append(key)
    return found


def _hash_all(root: Path, keys: list[str]) -> dict[str, int]:
    digests = {}
    for key in keys:
        value = _file_digest(root, key)
        if value is not None:
            digests[key] = value
    return digests


class _WindowsDirectoryChanges:
    """Names of the files changed under a root, from ReadDirectoryChangesW (overlapped)."""

    _BUFFER_BYTES = 64 * 1024
    # Names, directories, sizes and writes; reads do not invalidate assets.
    _FILTER = 0x1B
    _KINDS = {1: "added", 2: "removed", 3: "modified", 4: "removed", 5: "added"}

    def __init__(self, root: Path):
        import ctypes
        from ctypes import wintypes

        class Overlapped(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                ("hEvent", wintypes.HANDLE),
            ]

        self._ctypes = ctypes
        self._root = root
        stat = root.stat()
        if not stat.st_ino:
            raise OSError("Static directory identity is unavailable.")
        self._identity = (stat.st_dev, stat.st_ino)
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        handle, dword = wintypes.HANDLE, wintypes.DWORD
        signatures = (
            ("CreateFileW", [wintypes.LPCWSTR, dword, dword, wintypes.LPVOID, dword, dword, handle], handle),
            ("CreateIoCompletionPort", [handle, handle, ctypes.c_size_t, dword], handle),
            ("ReadDirectoryChangesW", [handle, wintypes.LPVOID, dword, wintypes.BOOL, dword,
                                       wintypes.LPVOID, wintypes.LPVOID, wintypes.LPVOID], wintypes.BOOL),
            ("GetQueuedCompletionStatus", [handle, ctypes.POINTER(dword), ctypes.POINTER(ctypes.c_size_t),
                                           ctypes.POINTER(ctypes.c_void_p), dword], wintypes.BOOL),
            ("CancelIoEx", [handle, wintypes.LPVOID], wintypes.BOOL),
            ("CloseHandle", [handle], wintypes.BOOL),
        )
        for name, arguments, result in signatures:
            function = getattr(api, name)
            function.argtypes, function.restype = arguments, result
        self._api, self._dword = api, dword
        self._directory = self._port = None
        # FILE_LIST_DIRECTORY; share read, write and delete; OPEN_EXISTING;
        # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED.
        directory = api.CreateFileW(str(root), 0x1, 0x7, None, 3, 0x42000000, None)
        if directory in (None, ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        self._directory = directory
        # On a completion port the read survives the exit of the thread that issued it (request
        # threads come from a pool that retires idle threads, which would cancel it), and its
        # completion is queued without waiting for that thread to run. No concurrency limit:
        # under a limit, a thread that dequeued earlier and is still running counts as active,
        # and another thread's zero-timeout dequeue then misses a queued change.
        self._port = api.CreateIoCompletionPort(directory, None, 0, 0x7FFFFFFF)
        self._buffer = ctypes.create_string_buffer(self._BUFFER_BYTES)
        self._overlapped = Overlapped()
        self._pending = False
        try:
            if not self._port:
                raise ctypes.WinError(ctypes.get_last_error())
            self._issue()
        except OSError:
            self.close()
            raise

    def _issue(self) -> None:
        if not self._api.ReadDirectoryChangesW(
            self._directory, self._buffer, self._BUFFER_BYTES, True, self._FILTER,
            None, self._ctypes.byref(self._overlapped), None,
        ):
            raise self._ctypes.WinError(self._ctypes.get_last_error())
        self._pending = True

    def _completed(self, timeout_ms: int) -> int | None:
        """Bytes of the next completed read, or None while the read is still pending."""
        ctypes = self._ctypes
        transferred, key, overlapped = self._dword(0), ctypes.c_size_t(0), ctypes.c_void_p()
        if self._api.GetQueuedCompletionStatus(
            self._port, ctypes.byref(transferred), ctypes.byref(key), ctypes.byref(overlapped), timeout_ms,
        ):
            self._pending = False
            return transferred.value
        error = ctypes.get_last_error()
        if not overlapped.value:
            if error == 258:  # WAIT_TIMEOUT
                return None
            raise ctypes.WinError(error)
        self._pending = False
        raise ctypes.WinError(error)

    def changes(self) -> list[tuple[str, str]] | None:
        """Changes since the last call; None when some were lost; OSError when unreliable."""
        if self._directory is None:
            raise OSError("Asset change notification is closed.")
        stat = self._root.stat()
        if (stat.st_dev, stat.st_ino) != self._identity:
            raise OSError("The static asset directory was replaced.")
        found: list[tuple[str, str]] = []
        # A completed read holds the first changes; the rest wait in the system buffer and
        # complete the re-issued read at once, so drain until a read stays pending.
        while (transferred := self._completed(0)) is not None:
            raw = self._buffer.raw[:transferred]
            self._issue()
            if not raw:
                return None  # The system's change buffer overflowed.
            found.extend(self._parse(raw))
        return found

    def _parse(self, raw: bytes) -> list[tuple[str, str]]:
        found, offset = [], 0
        while True:
            next_offset, action, length = (
                int.from_bytes(raw[offset + start: offset + start + 4], "little") for start in (0, 4, 8)
            )
            name = raw[offset + 12: offset + 12 + length].decode("utf-16-le")
            kind = self._KINDS.get(action)
            if kind is not None:
                if "~" in name:  # An 8.3 short name: report the long one when it still exists.
                    long_path = os.path.realpath(self._root / name)
                    if os.path.exists(long_path):
                        name = os.path.relpath(long_path, os.path.realpath(self._root))
                found.append((kind, name))
            if not next_offset:
                return found
            offset += next_offset

    def close(self) -> None:
        if self._directory is not None:
            if self._pending:
                self._api.CancelIoEx(self._directory, self._ctypes.byref(self._overlapped))
                # The kernel owns the buffer until the cancelled read completes.
                try:
                    drained = self._completed(5000) is not None
                except OSError:
                    drained = True  # The cancelled read completed with an error.
                if not drained:  # Never free memory the kernel may still write.
                    _UNRELEASED_BUFFERS.append((self._buffer, self._overlapped))
                self._pending = False
            self._api.CloseHandle(self._directory)
            self._directory = None
        if self._port:
            self._api.CloseHandle(self._port)
            self._port = None


class _StatChanges:
    """Fallback without native notifications: compares each tracked file's stat.

    Size, modification time and change time (``st_ctime`` is the inode change time
    outside Windows, which a restored timestamp cannot hide) mark a file to re-hash.
    It walks the tracked tree on every call, so it is only the degraded mode: outside
    Windows, or where a Windows volume refuses change notifications (there ``st_ctime``
    is the creation time, and a same-size edit with a restored timestamp goes unseen).
    """

    def __init__(self, root: Path):
        self._root = root
        self._signatures = self._read()

    def _read(self) -> dict[str, tuple[int, int, int]]:
        signatures = {}
        for key in _scan(self._root):
            try:
                stat = (self._root / key).stat()
            except OSError:
                continue
            signatures[key] = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        return signatures

    def changes(self) -> list[tuple[str, str]]:
        current = self._read()
        previous, self._signatures = self._signatures, current
        return [("removed", key) for key in previous.keys() - current.keys()] + [
            ("added" if key not in previous else "modified", key)
            for key, signature in current.items()
            if previous.get(key) != signature
        ]

    def close(self) -> None:
        self._signatures = {}


def _directory_changes(root: Path):
    if os.name == "nt":
        try:
            return _WindowsDirectoryChanges(root)
        except OSError:
            pass
    return _StatChanges(root)


class RuntimeAssetVersionCache:
    """The version of one static root, with per-file digests kept current incrementally."""

    def __init__(self, watcher_factory=_directory_changes):
        self._factory = watcher_factory
        self._lock = threading.Lock()
        self._generation = itertools.count(1)
        self._root: Path | None = None
        self._watcher = None
        self._digests: dict[str, int] | None = None
        self._combined = 0
        self._interim: str | None = None
        self._rebuild_thread: threading.Thread | None = None
        self._rebuild_generation = 0

    def _close(self) -> None:
        if self._watcher is not None:
            self._watcher.close()
        self._watcher = self._root = self._digests = self._interim = None
        self._combined = 0
        self._rebuild_generation = 0

    def close(self) -> None:
        with self._lock:
            self._close()

    def _version(self) -> str:
        if self._interim is not None:
            return self._interim
        if "app.js" not in self._digests:
            return "missing"
        return format(self._combined, f"0{_DIGEST_BYTES * 2}x")[:_VERSION_LENGTH]

    def _set(self, key: str, value: int | None) -> None:
        old = self._digests.pop(key, None)
        if old is not None:
            self._combined ^= old
        if value is not None:
            self._digests[key] = value
            self._combined ^= value

    def _drop(self, key: str) -> None:
        prefix = key + "/"
        for tracked in [tracked for tracked in self._digests if tracked == key or tracked.startswith(prefix)]:
            self._set(tracked, None)

    def _apply(self, changes: list[tuple[str, str]]) -> None:
        refreshed: set[str] = set()  # One file often reports several writes in a batch.

        def refresh(key: str) -> None:
            if key not in refreshed:
                refreshed.add(key)
                self._set(key, _file_digest(self._root, key))

        for kind, name in changes:
            key = _key(name)
            if kind == "removed":
                self._drop(key)
                refreshed.discard(key)
            elif kind == "modified":
                # A directory reports a modification whenever a child changes; the child reports itself.
                if _tracked(key):
                    refresh(key)
            else:
                self._drop(key)
                for added in _scan(self._root, key):
                    refreshed.discard(added)
                    refresh(added)

    def _install(self, root: Path, watcher, digests: dict[str, int]) -> None:
        self._root, self._watcher, self._digests = root, watcher, digests
        self._combined = 0
        for value in digests.values():
            self._combined ^= value
        self._interim = None

    def _start_rebuild(self) -> None:
        """Replace the lost notifications off the request path; serve an interim token meanwhile."""
        if self._watcher is not None:
            self._watcher.close()
            self._watcher = None
        generation = next(self._generation)
        self._rebuild_generation = generation
        self._interim = f"{INTERIM_VERSION_PREFIX}{time.time_ns():x}-{generation}"
        root = self._root
        self._rebuild_thread = threading.Thread(
            target=self._rebuild, args=(root, generation),
            name="runtime-asset-version-rebuild", daemon=True,
        )
        self._rebuild_thread.start()

    def _open_change_feed(self, root: Path):
        try:
            return self._factory(root)
        except OSError:
            return _StatChanges(root)

    def _rebuild(self, root: Path, generation: int) -> None:
        watcher = self._open_change_feed(root)
        digests = _hash_all(root, _scan(root))
        with self._lock:
            if self._root == root and self._rebuild_generation == generation:
                self._install(root, watcher, digests)
                return
        watcher.close()

    def get(self, root: Path) -> str:
        with self._lock:
            if root != self._root:
                # A root's first sight is app start-up: open its watcher before hashing so
                # no edit made during the hash is missed.
                self._close()
                watcher = self._open_change_feed(root)
                self._install(root, watcher, _hash_all(root, _scan(root)))
                return self._version()
            if self._watcher is None:
                if not self._rebuild_thread.is_alive():
                    self._start_rebuild()  # The last rebuild died before installing its result.
                return self._version()
            try:
                changes = self._watcher.changes()
            except OSError:
                changes = None
            if changes is None:
                self._start_rebuild()
            else:
                self._apply(changes)
            return self._version()


runtime_asset_version_cache = RuntimeAssetVersionCache()
atexit.register(runtime_asset_version_cache.close)
