"""A found track's own folder (Edits Queue kind ``release_folder``).

A paired track whose file sits in another album's folder is proposed its release's own folder. The user names the
folder to hold it; the album folder inside is named ``<year> - <album artist> - <album>`` (the original year, the
release's credited names as the album's shown values have them) until the user changes that name. Write to files
moves the file there, named as the release's track (``NN - Title``).
"""
from __future__ import annotations

import os
from collections.abc import Iterable, Mapping

from music_app.services.library_trash import TRASH_FOLDER
from music_app.services.move_planner import safe_path_name

OUTSIDE = "Choose a folder inside your library"
MISSING = "That folder doesn't exist"


class FolderRefused(ValueError):
    """A named folder that cannot hold the album folder; its message says why, never naming a path."""


def release_folder_name(year: int | None, album_artist: str, album: str) -> str:
    parts = [str(year)] if year else []
    return safe_path_name(" - ".join([*parts, str(album_artist or "").strip(), str(album or "").strip()]))


def moved_file_name(track_number: int, title: str, extension: str) -> str:
    return f"{int(track_number):02d} - {safe_path_name(title)}{extension}"


def _inside(path: str, folder: str) -> bool:
    path_key, folder_key = os.path.normcase(path), os.path.normcase(folder.rstrip("\\/"))
    return path_key == folder_key or (path_key.startswith(folder_key) and path_key[len(folder_key)] in "\\/")


def resolve_parent_folder(named: str, roots: Iterable[Mapping[str, object]]) -> dict[str, str]:
    """The folder ``named`` resolved inside the innermost configured root holding it: {path, root_id, root_path}.
    A relative path, a ".." or a link leaving every root, a missing folder or a file, and the app's trash folder
    are refused."""
    text = str(named or "").strip()
    if not text or not os.path.isabs(text):
        raise FolderRefused(OUTSIDE)
    path = os.path.realpath(os.path.normpath(text))
    found = None
    for root in roots:
        root_path = str(root.get("path") or "").rstrip("\\/")
        if root_path and _inside(path, os.path.realpath(root_path)) and (found is None or len(root_path) > len(found[1])):
            found = (str(root.get("id") or ""), root_path)
    if found is None or _inside(path, os.path.join(os.path.realpath(found[1]), TRASH_FOLDER)):
        raise FolderRefused(OUTSIDE)
    if not os.path.isdir(path):
        raise FolderRefused(MISSING)
    return {"path": path, "root_id": found[0], "root_path": found[1]}
