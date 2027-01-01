"""The supposed artist of a Loose Tracks entry whose files name none.

Files without an artist tag (often broken ones, whose tags can't be read) are listed under "Unknown Artist" even
in a folder that plainly is one artist's. The entry then shows a supposed artist, read from the names of the
folders the file is in:

* ``Artist/Album/file``: the folder around the album's;
* ``Artist - Album/file``: the album folder's own name;
* ``Artist/Year - Album/CD1/file``: a disc folder is stepped over, and a year says nothing of an artist.

A folder that sorts by genre or gathers albums, a disc, a year and "Various Artists" name no artist. It is shown
only: nothing is read from the library for it, no file is moved or written, and the files stay loose.
"""
from __future__ import annotations

from pathlib import PurePosixPath

from music_app.services.filename_evidence import names_no_artist_folder, parse_album_folder
from music_app.services.folder_named_albums import VARIOUS, folder_artist

# An album filed under one of these names no artist.
_NO_ARTIST = (VARIOUS, "Unknown Artist")


def supposed_artist(path: str, root: str) -> str:
    """The artist the folders of a loose file under its library root name, "" for none."""
    folder = path.replace("\\", "/").rpartition("/")[0]
    root = root.replace("\\", "/").rstrip("/")
    if not root or not folder.casefold().startswith(f"{root.casefold()}/"):
        return ""
    parts = list(PurePosixPath(folder[len(root) + 1:]).parts)
    # A disc folder (and one that names nothing) is not the album's.
    while parts and not any(parse_album_folder(parts[-1]).values()):
        parts.pop()
    if not parts:
        return ""
    own = str(parse_album_folder(parts[-1])["artist_hint"] or "")
    artist = own if own and not names_no_artist_folder(own) else folder_artist("/".join(parts))
    return "" if artist in _NO_ARTIST else artist
