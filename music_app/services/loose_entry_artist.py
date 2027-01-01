"""The supposed artist of a Loose Tracks entry whose files name none.

Files without an artist tag (often broken ones, whose tags can't be read) are listed under "Unknown Artist" even
in a folder that plainly is one artist's. The entry then shows a supposed artist: the one artist of the albums
the folder's other files belong to, where they agree (every such file's album is by the same artist), else the
artist its folders' names give. It is shown only: no file is moved or written, and the files stay loose.

Read when one entry's details are opened, in one statement keyed by its files' folders: never for the list, whose
stored entries would not learn of another file's arrival or tag change. The entry's own files, their roots and
their paths are the detail's rows already; only the albums of the folders' other files are read.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from music_app.services.folder_named_albums import VARIOUS, folder_artist

# A folder is found by 0448's index on the folder key of each file's path.
_FOLDER_ARTISTS_SQL = """
    select folders.paths,
           (select array_agg(distinct artists.name)
            from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id and tracks.album_id is not null
            join library.local_albums albums on albums.id = tracks.album_id
            join library.local_artists artists on artists.id = albums.artist_id
            where files.library_root_id = folders.root_id
              and library.local_file_folder_key(files.private_path) = folders.folder
              and files.scan_cache_stale is false) as artists
    from (select asked.root_id, library.local_file_folder_key(asked.path) as folder, array_agg(asked.path) as paths
          from unnest(%(roots)s::bigint[], %(paths)s::text[]) as asked(root_id, path)
          group by asked.root_id, library.local_file_folder_key(asked.path)) folders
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


def load_supposed_artists(connection: Any, files: Iterable[tuple[str, int, str]]) -> dict[str, str]:
    """{loose file's path: its supposed artist}, for the files that have one. Each file is given as its path, its
    library root's id and that root's path."""
    asked = {path: (root_id, root_path) for path, root_id, root_path in files if path and root_id is not None}
    if not asked:
        return {}
    paths = sorted(asked)
    found: dict[str, str] = {}
    parameters = {"paths": paths, "roots": [asked[path][0] for path in paths]}
    for row in connection.execute(_FOLDER_ARTISTS_SQL, parameters).fetchall():
        beside = [name for name in (row["artists"] or ()) if name and name not in _NO_ARTIST]
        for path in row["paths"]:
            artist = beside[0] if len(beside) == 1 else "" if beside else _by_folder_names(path, str(asked[path][1] or ""))
            if artist:
                found[path] = artist
    return found
