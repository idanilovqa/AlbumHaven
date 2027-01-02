"""The trash folder an earlier version kept in each library root for removed files; the app adds nothing to it.

It is never library content: every walker skips it and the watcher ignores changes inside it.
"""
from __future__ import annotations

from pathlib import PurePath

TRASH_FOLDER = ".album-haven-trash"


def is_trash_folder(name: str) -> bool:
    return name.casefold() == TRASH_FOLDER


def in_trash(path: PurePath | str) -> bool:
    """Whether any folder of ``path`` (or the path itself) is a trash folder."""
    return any(is_trash_folder(part) for part in PurePath(path).parts)
