"""The songs of an untagged folder that is a release as a whole (0952) are grouped as that release's album.

This is the one place that makes such a folder an album: ``with_folder_albums`` remembers, with a song's scan entry,
the album its folder's match gives it ("album_from_folder"), and ``in_its_folders_album`` reads the entry with it.
Without the former the songs stay loose tracks, their tags corrected all the same. The entry's own tags are kept as
they were read, and one of the song's own always comes first.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# Each file by its path, then its folder's match by the folder's key: the folder it is in, or the one around its disc
# folder. Nothing else is read, however many files the library has.
_FOLDER_ALBUMS_SQL = """
    select files.private_path, folders.album, folders.album_artist, folders.release_year, song ->> 'title' as title,
           song ->> 'artist' as artist
    from unnest(%(paths)s::text[]) as asked(path)
    join lateral (select files.id, files.private_path, files.library_root_id, files.scan_physical_parent
                  from library.local_track_files files where files.private_path = asked.path offset 0) files on true
    join library.library_roots roots on roots.id = files.library_root_id
    cross join lateral (values (files.scan_physical_parent),
                               (regexp_replace(files.scan_physical_parent, '/[^/]*$', ''))) as around(folder)
    join lateral (select folders.* from library.untagged_folder_matches folders
                  where folders.library_id = roots.library_id and folders.root_id = roots.id
                    and folders.folder = around.folder and folders.applies offset 0) folders on true
    cross join lateral jsonb_array_elements(folders.songs) as songs(song)
    where (song ->> 'track_file_id')::bigint = files.id
"""


def in_its_folders_album(entry: Mapping[str, object]) -> Mapping[str, object]:
    """The entry as the app groups it: with its folder's album where its own tags name neither artist nor album, and
    with that album's artist where its own tags are that album's and name none."""
    from music_app.services.album_local_membership import NO_ALBUM_ARTIST, untagged

    held = entry.get("album_from_folder")
    if not held:
        return entry
    if untagged(entry):
        return {**entry, **held, "artists": [held["artist"]]}
    if same_name(entry.get("album"), held["album"]) and entry.get("album_artist") in NO_ALBUM_ARTIST:
        return {**entry, "album_artist": held["album_artist"]}
    return entry


def in_their_folders_albums(file_cache: dict[str, dict[str, object]]) -> dict[str, dict[str, object]]:
    if not any(isinstance(entry, dict) and entry.get("album_from_folder") for entry in file_cache.values()):
        return file_cache
    return {key: in_its_folders_album(entry) if isinstance(entry, dict) else entry
            for key, entry in file_cache.items()}


def with_folder_albums(connection: Any, file_cache: dict[str, dict[str, object]]) -> dict[str, dict[str, object]]:
    """The entries with the album each untagged song's folder gives it now, and without one that no longer does. A song
    that has its folder's album in its own tags stays with it. Nothing is asked where no entry is such a song."""
    from music_app.services.album_local_membership import untagged
    from music_app.services.filename_evidence import title_missing
    from music_app.services.metadata import normalize_exception_value

    asked = [key for key, entry in file_cache.items() if isinstance(entry, dict)
             and (entry.get("album_from_folder") or untagged(entry))
             and not normalize_exception_value(entry.get("exception_type"))]
    paths = {str(file_cache[key].get("path") or key): key for key in asked}
    found = {}
    for row in connection.execute(_FOLDER_ALBUMS_SQL, {"paths": sorted(paths)}).fetchall() if paths else ():
        entry = file_cache[key := paths[row["private_path"]]]
        if not untagged(entry) and not same_name(entry.get("album"), row["album"]):
            continue
        found[key] = {"album": row["album"], "album_artist": row["album_artist"], "artist": row["artist"],
                      **({"year": row["release_year"]} if row["release_year"] and not entry.get("year") else {}),
                      **({"title": row["title"]} if title_missing(entry.get("title"), row["private_path"]) else {})}
    return {key: _held(entry, found.get(key)) for key, entry in file_cache.items()}


def _held(entry: dict[str, object], album: dict[str, object] | None) -> dict[str, object]:
    if not isinstance(entry, dict) or entry.get("album_from_folder") == album:
        return entry
    kept = {key: value for key, value in entry.items() if key != "album_from_folder"}
    return {**kept, "album_from_folder": album} if album else kept


def same_name(value: object, other: object) -> bool:
    return " ".join(str(value or "").casefold().split()) == " ".join(str(other or "").casefold().split())
