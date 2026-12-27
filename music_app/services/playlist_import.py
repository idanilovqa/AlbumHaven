"""Finds a playlist file's songs in the library and says whether the file reads as an Album Top.

A file's paths may be of another drive, folder or computer. A song is found by its exact path, else by its folder and
file name, else by its names. The library's own rows are read by key, never as a whole.
"""
from __future__ import annotations

import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePath, PureWindowsPath
from typing import Any

from music_app.services import foobar_store, lastfm_history_store, saved_lists
from music_app.services.lastfm_play_matching import Play, PlayMatcher, name_key
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.playlist_files import PlaylistEntry, PlaylistFileError, read_playlist

# A list whose albums are in it whole, most of them, is a list of albums. A one-song album says nothing.
ALBUM_TOP_PART = 0.7
# The preview names at most this many of the entries that were not found.
MISSING_SHOWN = 200
# Plays this far apart are never read as one sitting: a playlist's order says nothing about what was heard.
_APART_SECONDS = 86400


@dataclass(frozen=True)
class _File:
    parts: tuple[str, ...]
    track_id: int
    title: str
    album: str


def preview(connection: Any, account_id: int, library_id: int, filename: str, data: bytes) -> dict[str, object]:
    """Reads the file, keeps what was found for the import, and says what the import would make."""
    entries = read_playlist(filename, data)
    if not entries:
        raise PlaylistFileError("This playlist is empty.")
    found = find_songs(connection, library_id, entries)
    songs = list(dict.fromkeys(track_id for track_id in found if track_id is not None))
    missing = [entry for entry, track_id in zip(entries, found) if track_id is None]
    albums, whole, several = _albums(connection, songs)
    counts = {
        "entries": len(entries), "songs": len(songs), "albums": albums, "whole_albums": whole,
        "repeated": len(entries) - len(missing) - len(songs), "missing": len(missing),
        "kind": "album_top" if several and whole >= ALBUM_TOP_PART * several else "playlist",
    }
    title = saved_lists.clean_title(PurePath(filename).stem) or "Playlist"
    ref = saved_lists.keep_import(connection, account_id, library_id, title, counts, songs) if songs else None
    return {**counts, "ref": ref, "title": title, "missing_names": [_shown(entry) for entry in missing[:MISSING_SHOWN]]}


def find_songs(connection: Any, library_id: int, entries: Sequence[PlaylistEntry]) -> list[int | None]:
    """Each entry's library song, or None."""
    found: list[int | None] = [None] * len(entries)
    paths = {index: _spelled(entry.path) for index, entry in enumerate(entries) if entry.path and not entry.subsong}
    by_path = foobar_store.tracks_by_path(connection, library_id, sorted(
        {written for path in paths.values() for written in (path, path.replace("\\", "/"), path.replace("/", "\\"))}))
    working = _with_files(connection, list(by_path.values()))
    by_path = {_parts(_spelled(path)): track_id for path, track_id in by_path.items() if track_id in working}
    for index, path in paths.items():
        found[index] = by_path.get(_parts(path))
    moved = {index: _parts(path) for index, path in paths.items() if found[index] is None}
    if moved:
        files = _files_by_name(connection, library_id, sorted({parts[-1] for parts in moved.values() if parts}))
        for index, parts in moved.items():
            found[index] = _same_file(entries[index], parts, files.get(parts[-1], ()) if parts else ())
    _find_by_names(connection, library_id, entries, found)
    return found


def relink(connection: Any, list_id: int, library_id: int) -> None:
    """Finds by their names the entries whose song's row is gone (a file deleted and added again)."""
    lost = saved_lists.lost_items(connection, list_id)
    if not lost:
        return
    found = find_songs(connection, library_id, [
        PlaylistEntry("", artist=item["artist"], album=item["album"], title=item["title"]) for item in lost])
    saved_lists.link_items(connection, list_id, {
        item["id"]: track_id for item, track_id in zip(lost, found) if track_id is not None})


def _spelled(path: str) -> str:
    return unicodedata.normalize("NFC", path)


def _parts(path: str) -> tuple[str, ...]:
    return tuple(part.lower() for part in PureWindowsPath(path.replace("/", "\\")).parts)


def _files_by_name(connection: Any, library_id: int, names: Sequence[str]) -> dict[str, list[_File]]:
    files: dict[str, list[_File]] = defaultdict(list)
    for row in connection.execute(
            """select files.private_path, files.track_id, tracks.title, coalesce(albums.title, '') as album
               from unnest(%s::text[]) as sought(name)
               join library.local_track_files files
                 on lower(btrim(regexp_replace(coalesce(files.private_path, ''), '^.*[\\\\/]', ''))) = sought.name
               join library.local_tracks tracks on tracks.id = files.track_id
               left join library.local_albums albums on albums.id = tracks.album_id
               where tracks.library_id = %s and files.scan_cache_stale is false""", (list(names), library_id)):
        parts = _parts(_spelled(row["private_path"]))
        files[parts[-1]].append(_File(parts, row["track_id"], row["title"], row["album"]))
    return files


def _same_file(entry: PlaylistEntry, parts: tuple[str, ...], files: Sequence[_File]) -> int | None:
    """The one file whose path ends as the entry's does, by the longest common end and at least its folder. A folder
    like "CD1" is on many albums, so the names must not contradict the file."""
    ends = [(_common_end(parts, file.parts), file) for file in files]
    longest = max((length for length, _file in ends), default=0)
    if longest < 2:
        return None
    songs = {file.track_id for length, file in ends if length == longest and _agrees(entry, file)}
    return songs.pop() if len(songs) == 1 else None


def _common_end(one: tuple[str, ...], other: tuple[str, ...]) -> int:
    length = 0
    for left, right in zip(reversed(one), reversed(other)):
        if left != right:
            break
        length += 1
    return length


def _agrees(entry: PlaylistEntry, file: _File) -> bool:
    if not entry.title:
        return True
    return name_key(entry.title) == name_key(file.title) or bool(
        entry.album and name_key(entry.album) == name_key(file.album))


def _find_by_names(connection: Any, library_id: int, entries: Sequence[PlaylistEntry], found: list[int | None]) -> None:
    waiting = [index for index, entry in enumerate(entries)
               if found[index] is None and entry.title and (entry.artist or entry.album_artist)]
    names = {local_inventory_identity_key(name) for index in waiting
             for name in (entries[index].artist, entries[index].album_artist)} - {""}
    artist_ids = [row["id"] for row in connection.execute(
        "select id from library.local_artists where library_id = %s and artist_key = any(%s)",
        (library_id, sorted(names)))] if names else []
    if not artist_ids:
        return
    songs, _artists = lastfm_history_store.read_songs(connection, library_id, artist_ids)
    working = _with_files(connection, [song.id for song in songs])
    matches = PlayMatcher([song for song in songs if song.id in working]).match_plays([
        Play(order * _APART_SECONDS, entries[index].artist or entries[index].album_artist, entries[index].title,
             entries[index].album) for order, index in enumerate(waiting)])
    for index, match in zip(waiting, matches):
        found[index] = match.song_id


def _with_files(connection: Any, track_ids: Sequence[int]) -> set[int]:
    return {row["track_id"] for row in connection.execute(
        "select track_id from library.local_track_files where track_id = any(%s) and scan_cache_stale is false",
        (list(track_ids),))}


def _albums(connection: Any, track_ids: Sequence[int]) -> tuple[int, int, int]:
    """How many albums these songs are on, how many of them they fill, and how many of them have several songs."""
    listed = Counter({row["album_id"]: row["songs"] for row in connection.execute(
        """select album_id, count(*) as songs from library.local_tracks
           where id = any(%s) and album_id is not null group by album_id""", (list(track_ids),))})
    sizes = {row["album_id"]: row["songs"] for row in connection.execute(
        """select tracks.album_id, count(*) as songs from library.local_tracks tracks
           where tracks.album_id = any(%s)
             and exists (select 1 from library.local_track_files files
                         where files.track_id = tracks.id and files.scan_cache_stale is false)
           group by tracks.album_id""", (list(listed),))}
    several = [album_id for album_id in listed if sizes.get(album_id, 0) > 1]
    return len(listed), sum(listed[album_id] >= sizes[album_id] for album_id in several), len(several)


def _shown(entry: PlaylistEntry) -> str:
    """How the preview names an entry that was not found: by its names, else its file's name, never a whole path."""
    artist = entry.artist or entry.album_artist
    if entry.title:
        return f"{artist} - {entry.title}" if artist else entry.title
    return PureWindowsPath(entry.path.replace("/", "\\")).name or "Unnamed entry"
