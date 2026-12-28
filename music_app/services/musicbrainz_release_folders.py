"""A found track's own folder (Edits Queue kind ``release_folder``).

A paired track whose file sits in another album's folder is proposed its release's own folder. The user names the
folder to hold it (the one its artist's other albums stand in is proposed: ``usual_parent``); the album folder inside
is named ``<year> - <album artist> - <album>`` (the original year, the release's credited names as the album's shown
values have them) until the user changes that name. Write to files moves the file there, named as the release's track
(``NN - Title``).
"""
from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Iterable, Mapping

from music_app.services.album_separation import folder_above_album
from music_app.services.filename_evidence import is_placeholder
from music_app.services.library_trash import TRASH_FOLDER
from music_app.services.move_planner import safe_path_name

OUTSIDE = "Choose a folder inside your library"
MISSING = "That folder doesn't exist"
VARIOUS_ARTISTS = "Various Artists"
_VARIOUS = {"va", "v.a.", "v/a", "various", "various artist", "various artists"}
_DASH_RUN = re.compile(r"\s-(?:\s+-)+\s")


class FolderRefused(ValueError):
    """A named folder that cannot hold the album folder; its message says why, never naming a path."""


def release_folder_name(year: int | None, album_artist: str | None, album: str | None, *,
                        compilation: bool = False) -> str:
    """``<year> - <album artist> - <album>`` of the parts that are known. An album filed under Various Artists says
    so; a placeholder ("Unknown Artist", "Unknown Album") is no part of a name."""
    artist = "" if is_placeholder("artist", album_artist) else str(album_artist)
    if artist.strip().casefold() in _VARIOUS or (compilation and not artist):
        artist = VARIOUS_ARTISTS
    title = "" if is_placeholder("album", album) else str(album)
    return " - ".join(filter(None, [str(year) if year else "", _name_part(artist), _name_part(title)])) or safe_path_name("")


def _name_part(text: str) -> str:
    """``text`` as a part of a folder name: safe for the file system, with no dash of its own at either end."""
    return _DASH_RUN.sub(" - ", safe_path_name(text)).strip(" -") if text.strip() else ""


def album_folder_name(album: Mapping[str, object]) -> str:
    """The name the app gives a found track's album folder, by the album as it is shown (its ``folder_*`` facts)."""
    from music_app.services.edition_title_normalization import title_with_edition

    return release_folder_name(album.get("folder_year"), album.get("folder_artist"),
                               title_with_edition(album.get("folder_album"), album.get("folder_edition")),
                               compilation=album.get("folder_compilation") is True)


def usual_parent(folders: Iterable[Mapping[str, object]]) -> str | None:
    """The folder that holds most of the given album folders ({folder, root_path, main}), the main library's before
    the others; None when they stand in none inside a library root."""
    counts: dict[bool, Counter[str]] = {True: Counter(), False: Counter()}
    spelled: dict[str, str] = {}
    for entry in folders:
        parent, root = folder_above_album(str(entry.get("folder") or "")), str(entry.get("root_path") or "")
        if not parent or not root or not _inside(parent, root):
            continue
        key = os.path.normcase(parent)
        spelled.setdefault(key, parent)
        counts[entry.get("main") is True][key] += 1
    held = counts[True] or counts[False]
    return spelled[min(held, key=lambda key: (-held[key], key))] if held else None


def told_apart(source: str, target: str) -> tuple[str, str]:
    """Two folders by name, with as many of the folders above them as it takes to tell them apart."""
    parts = [[part for part in re.split(r"[\\/]", folder) if part] for folder in (source, target)]
    longest = max(map(len, parts))
    for depth in range(1, longest + 1):
        names = tuple("/".join(folder[-depth:]) for folder in parts)
        if names[0].casefold() != names[1].casefold():
            break
    return names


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
