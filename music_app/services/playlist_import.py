"""Finds a playlist file's songs in the library and says whether the file reads as an Album Top.

A file's paths may be of another drive, folder or computer. A song is found by its path, else by its folder and
file name, else by its names. The library's own rows are read by key, never as a whole.
"""
from __future__ import annotations

import unicodedata
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import PurePath, PureWindowsPath
from typing import Any

from music_app.services import lastfm_history_store, saved_lists
from music_app.services.artist_family_links import family_related_artist_ids_sql
from music_app.services.lastfm_play_matching import Play, PlayMatcher, name_key
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.playlist_files import PlaylistEntry, PlaylistFileError, read_playlist

# A list whose albums are in it whole, most of them, is a list of albums. A one-song album says nothing.
ALBUM_TOP_PART = 0.7
# A chronological relisten: this many albums of this many artists, this part of them in the order of their years.
RELISTEN_ALBUMS, RELISTEN_ARTISTS, RELISTEN_PART = 10, 3, 0.9
# How many of a file's songs, and of its albums, the import window lists.
ENTRIES_SHOWN = 200
# Audio files foobar2000 plays and this app's library does not read.
_UNREAD_AUDIO = {".opus", ".ape", ".mpc", ".wma", ".aiff", ".aif", ".dsf", ".dff", ".mka", ".tak"} - set(LIBRARY_AUDIO_EXTENSIONS)
# The preview names at most this many of the entries that were not found.
MISSING_SHOWN = 200
# Plays this far apart are never read as one sitting: a playlist's order says nothing about what was heard.
_APART_SECONDS = 86400
# A path given from the library's folder down, this long and equal to a file's end, is that file whatever its names.
_WHOLE_PATH_PARTS = 4
# An ID3v1 tag cuts a name at 30 characters; a space at the cut is lost as well.
_CUT_NAME_LENGTH = 28
# Entries looked up at once: between batches the reader hears how far it is.
_FILES_AT_ONCE = 5000
_NAMES_AT_ONCE = 1000

# Told how much of the work is done, from 0 to 1. What it raises ends the work.
Progress = Callable[[float], None]


def _unheard(_done: float) -> None:
    pass


@dataclass(frozen=True)
class _File:
    parts: tuple[str, ...]
    track_id: int
    title: str
    album: str


def preview(connection: Any, account_id: int, library_id: int, filename: str, data: bytes,
            progress: Progress = _unheard) -> dict[str, object]:
    """Reads the file, keeps what was found for the import, and says what the import would make."""
    entries = read_playlist(filename, data)
    if not entries:
        raise PlaylistFileError("This playlist is empty.")
    # Each step's share is its part of the time the largest playlists take.
    progress(0.15)
    found = find_songs(connection, library_id, entries, lambda done: progress(0.15 + 0.75 * done))
    songs = list(dict.fromkeys(track_id for track_id in found if track_id is not None))
    # A song listed twice is missing once, as it would be found once.
    missing = list(dict.fromkeys(_shown(entry) for entry, track_id in zip(entries, found) if track_id is None))
    albums, whole, several = _albums(connection, songs)
    counts = {
        "entries": len(entries), "songs": len(songs), "albums": albums, "whole_albums": whole,
        "repeated": len(entries) - len(missing) - len(songs), "missing": len(missing),
        "kind": "album_top" if several and whole >= ALBUM_TOP_PART * several else "playlist",
    }
    counts["relisten"] = counts["kind"] == "album_top" and _is_relisten(connection, songs)
    progress(0.97)
    title = saved_lists.clean_title(PurePath(filename).stem) or "Playlist"
    ref = saved_lists.keep_import(connection, account_id, library_id, title, counts, songs) if songs else None
    return {**counts, "ref": ref, "title": title, "missing_names": missing[:MISSING_SHOWN],
            "listed": _listed(connection, songs)}


def _is_relisten(connection: Any, songs: Sequence[int]) -> bool:
    """Whether the albums follow each other by year and are mostly those of connected bands: sorting by year is then
    suggested."""
    albums = connection.execute(
        """select albums.release_year as year, albums.artist_id
           from (select tracks.album_id, min(sent.number) as first
                 from unnest(%s::bigint[]) with ordinality as sent(track_id, number)
                 join library.local_tracks tracks on tracks.id = sent.track_id
                 where tracks.album_id is not null group by tracks.album_id) listed
           join library.local_albums albums on albums.id = listed.album_id order by listed.first""",
        (list(songs),)).fetchall()
    years = [album["year"] for album in albums if album["year"]]
    artists = {album["artist_id"] for album in albums if album["artist_id"]}
    follows = sum(later >= earlier for earlier, later in zip(years, years[1:]))
    if len(artists) < RELISTEN_ARTISTS or len(years) < RELISTEN_ALBUMS or follows < RELISTEN_PART * (len(years) - 1):
        return False
    related = {row["artist_id"] for row in connection.execute(
        f"""select artists.artist_id from unnest(%(artists)s::bigint[]) as artists(artist_id)
            where exists (select 1 from ({family_related_artist_ids_sql("artists.artist_id")}) related
                          where related.artist_id = any(%(artists)s) and related.artist_id <> artists.artist_id)""",
        {"artists": list(artists)})}
    return sum(album["artist_id"] in related for album in albums) * 2 >= len(albums)


def _listed(connection: Any, songs: Sequence[int]) -> dict[str, list[dict[str, object]]]:
    """The first songs and the first albums in the file's order, by name: what the window shows of a long list."""
    return {kind: [dict(row) for row in connection.execute(names, (list(ids), ENTRIES_SHOWN))] for kind, ids, names in (
        (saved_lists.PLAYLIST, songs[:ENTRIES_SHOWN], """
            select tracks.title, coalesce(tracks.metadata ->> 'artist', artists.name, '') as artist
            from unnest(%s::bigint[]) with ordinality as sent(track_id, number)
            join library.local_tracks tracks on tracks.id = sent.track_id
            left join library.local_artists artists on artists.id = tracks.artist_id
            order by sent.number limit %s"""),
        (saved_lists.ALBUM_TOP, songs, """
            with listed as (
              select tracks.album_id, min(sent.number) as first
              from unnest(%s::bigint[]) with ordinality as sent(track_id, number)
              join library.local_tracks tracks on tracks.id = sent.track_id
              where tracks.album_id is not null group by tracks.album_id order by first limit %s)
            select albums.title, coalesce(artists.name, '') as artist, albums.release_year as year
            from listed join library.local_albums albums on albums.id = listed.album_id
            left join library.local_artists artists on artists.id = albums.artist_id
            order by listed.first"""))}


def find_songs(connection: Any, library_id: int, entries: Sequence[PlaylistEntry],
               progress: Progress = _unheard) -> list[int | None]:
    """Each entry's library song, or None."""
    found: list[int | None] = [None] * len(entries)
    paths = {index: _parts(entry.path) for index, entry in enumerate(entries) if entry.path and not entry.subsong}
    names = sorted({parts[-1] for parts in paths.values() if parts})
    files: dict[str, list[_File]] = {}
    for start in range(0, len(names), _FILES_AT_ONCE):
        files.update(_files_by_name(connection, library_id, names[start:start + _FILES_AT_ONCE]))
        progress(0.35 * min(1, (start + _FILES_AT_ONCE) / len(names)))
    exact = {file.parts: file.track_id for named in files.values() for file in named}
    for index, parts in paths.items():
        if parts:
            found[index] = exact.get(parts) or _same_file(entries[index], parts, files.get(parts[-1], ()))
    _find_by_names(connection, library_id, entries, found, lambda done: progress(0.4 + 0.6 * done))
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


def _parts(path: str) -> tuple[str, ...]:
    spelled = unicodedata.normalize("NFC", path).replace("/", "\\").lower()
    return tuple(part for part in spelled.split("\\") if part)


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
        parts = _parts(row["private_path"])
        files[parts[-1]].append(_File(parts, row["track_id"], row["title"], row["album"]))
    return files


def _same_file(entry: PlaylistEntry, parts: tuple[str, ...], files: Sequence[_File]) -> int | None:
    """The one file whose path ends as the entry's does, by the longest common end and at least its folder. A folder
    like "CD1" is on many albums, so the names must not contradict the file."""
    ends = [(_common_end(parts, file.parts), file) for file in files]
    longest = max((length for length, _file in ends), default=0)
    if longest < 2:
        return None
    whole = longest == len(parts) and longest >= _WHOLE_PATH_PARTS
    songs = {file.track_id for length, file in ends if length == longest and (whole or _agrees(entry, file))}
    return songs.pop() if len(songs) == 1 else None


def _common_end(one: tuple[str, ...], other: tuple[str, ...]) -> int:
    length = 0
    for left, right in zip(reversed(one), reversed(other)):
        if left != right:
            break
        length += 1
    return length


def _agrees(entry: PlaylistEntry, file: _File) -> bool:
    return not entry.title or _same_name(entry.title, file.title) or bool(
        entry.album and _same_name(entry.album, file.album))


def _same_name(one: str, other: str) -> bool:
    """The same name, also when one of them was cut short by its tag."""
    if one == other or name_key(one) == name_key(other):
        return True
    short, long = sorted((one.casefold().strip(), other.casefold().strip()), key=len)
    return len(short) >= _CUT_NAME_LENGTH and long.startswith(short)


def _find_by_names(connection: Any, library_id: int, entries: Sequence[PlaylistEntry], found: list[int | None],
                   progress: Progress) -> None:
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
    progress(0.3)
    matcher = PlayMatcher([song for song in songs if song.id in working])
    progress(0.6)
    for start in range(0, len(waiting), _NAMES_AT_ONCE):
        batch = waiting[start:start + _NAMES_AT_ONCE]
        matches = matcher.match_plays([
            Play(order * _APART_SECONDS, entries[index].artist or entries[index].album_artist, entries[index].title,
                 entries[index].album) for order, index in enumerate(batch, start)])
        for index, match in zip(batch, matches):
            found[index] = match.song_id
        progress(0.6 + 0.4 * (start + len(batch)) / len(waiting))


def _with_files(connection: Any, track_ids: Sequence[int]) -> set[int]:
    return {row["track_id"] for row in connection.execute(
        "select track_id from library.local_track_files where track_id = any(%s) and scan_cache_stale is false",
        (list(track_ids),))}


def _albums(connection: Any, track_ids: Sequence[int]) -> tuple[int, int, int]:
    """How many albums these songs are on, how many of them they fill, and how many of them have several songs."""
    albums = connection.execute(
        """select count(sent.track_id) as listed, count(*) as songs
           from library.local_tracks tracks
           left join unnest(%(songs)s::bigint[]) as sent(track_id) on sent.track_id = tracks.id
           where tracks.album_id in (select album_id from library.local_tracks where id = any(%(songs)s))
             -- Deleted files are few and have their own index; working ones are the whole library.
             and not exists (select 1 from library.local_track_files files
                             where files.track_id = tracks.id and files.scan_cache_stale is true)
           group by tracks.album_id""", {"songs": list(track_ids)}).fetchall()
    several = [album for album in albums if album["songs"] > 1]
    return len(albums), sum(album["listed"] >= album["songs"] for album in several), len(several)


def _shown(entry: PlaylistEntry) -> str:
    """How the preview names an entry that was not found: by its names, else its file's name, never a whole path. A
    file of a type the library does not read says so: it is on the disk, and still not in the library."""
    artist = entry.artist or entry.album_artist
    file = PureWindowsPath(entry.path.replace("/", "\\"))
    name = (f"{artist} - {entry.title}" if artist else entry.title) if entry.title else file.name or "Unnamed entry"
    kind = file.suffix.lower()
    return f"{name} ({kind} files are not supported yet)" if kind in _UNREAD_AUDIO else name
