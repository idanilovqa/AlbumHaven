"""The supposed artist of a Loose Tracks entry whose files name none.

Files without an artist tag (often broken ones, whose tags can't be read) are listed under "Unknown Artist" even
in a folder that plainly is one artist's. The entry then shows a supposed artist: the one artist of the albums
the folder's other files belong to, where they agree (every such file's album is by the same artist), else the
artist its folders' names give. It is shown only: no file is moved or written, and the files stay loose.

Read when one entry's details are opened, for its files' folders, in one statement: never for the list, whose
stored entries would not learn of another file's arrival or tag change.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from music_app.services.folder_named_albums import VARIOUS, folder_artist

# The folder is written as 0088's index holds it, as broken_file_copies reads a folder's files.
_FOLDER_ARTISTS_SQL = """
    select folders.paths, roots.root_path,
           (select array_agg(distinct artists.name)
            from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id and tracks.album_id is not null
            join library.local_albums albums on albums.id = tracks.album_id
            join library.local_artists artists on artists.id = albums.artist_id
            where files.library_root_id = folders.library_root_id
              and library.local_file_folder_key(files.private_path) = folders.scan_physical_parent
              and files.scan_cache_stale is false) as artists
    from (select loose.library_root_id, loose.scan_physical_parent, array_agg(loose.private_path) as paths
          from library.local_track_files loose
          where loose.private_path = any(%(paths)s) and loose.scan_cache_stale is false
          group by loose.library_root_id, loose.scan_physical_parent) folders
    join library.library_roots roots on roots.id = folders.library_root_id
"""


# An album filed under one of these names no artist.
_NO_ARTIST = (VARIOUS, "Unknown Artist")


def _by_folder_names(path: str, root: str) -> str:
    folder = path.replace("\\", "/").rpartition("/")[0]
    root = root.replace("\\", "/").rstrip("/")
    if not root or not folder.casefold().startswith(f"{root.casefold()}/"):
        return ""
    artist = folder_artist(folder[len(root) + 1:])
    return "" if artist in _NO_ARTIST else artist


def load_supposed_artists(connection: Any, paths: Iterable[str]) -> dict[str, str]:
    """{loose file's path: its supposed artist}, for the files that have one."""
    asked = sorted({path for path in paths if path})
    if not asked:
        return {}
    found: dict[str, str] = {}
    for row in connection.execute(_FOLDER_ARTISTS_SQL, {"paths": asked}).fetchall():
        beside = [name for name in (row["artists"] or ()) if name and name not in _NO_ARTIST]
        for path in row["paths"]:
            artist = beside[0] if len(beside) == 1 else "" if beside else _by_folder_names(path, str(row["root_path"] or ""))
            if artist:
                found[path] = artist
    return found
