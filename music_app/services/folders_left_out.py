"""Folders inside the library paths that the app never reads (owner, 2027-01-02: "add exclude at the bottom
of library Paths").

Every place that lists a library folder asks here, so a left-out folder's files are never scanned, watched
into the library, checked or searched: the full scan, the watcher's targeted pass, the change-journal
catch-up, the folder check and the search for a moved album. Saved paths are resolved once at their save,
as the roots are, so a path is compared as written and nothing here asks the filesystem.
"""
from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path

LEFT_OUT_KEY = "folders_left_out"
# On a root definition: the saved left-out folders inside that root.
ROOT_LEFT_OUT_KEY = "left_out"


def _key(path: object) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


class FoldersLeftOut:
    __slots__ = ("_keys",)

    def __init__(self, folders: Iterable[object] = ()) -> None:
        self._keys = tuple(sorted({_key(folder) for folder in folders if str(folder or "").strip()}))

    @classmethod
    def of_roots(cls, roots: Iterable[Mapping[str, object]] | None) -> "FoldersLeftOut":
        """The left-out folders the root definitions carry (``library_roots`` attaches them)."""
        return cls(folder for root in roots or () for folder in (root.get(ROOT_LEFT_OUT_KEY) or ()))

    def __bool__(self) -> bool:
        return bool(self._keys)

    def covers(self, path: object) -> bool:
        """True for a left-out folder and for everything inside one."""
        if not self._keys:
            return False
        key = _key(path)
        return any(key == folder or key.startswith(folder + os.sep) for folder in self._keys)
