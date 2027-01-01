"""Reads a playlist file for its preview, says whether it reads as an Album Top, and names what it would import.
Which library song an entry is belongs to `playlist_song_matching`."""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from pathlib import PurePath, PureWindowsPath
from typing import Any

from music_app.services import saved_lists
from music_app.services.artist_family_links import family_related_artist_ids_sql
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
from music_app.services.playlist_files import PlaylistEntry, PlaylistFileError, read_playlist
from music_app.services.playlist_song_matching import Progress, find_songs, unheard

# A list whose albums are in it whole, most of them, is a list of albums. A one-song album says nothing.
ALBUM_TOP_PART = 0.7
# A chronological relisten: this many albums of this many artists, this part of them in the order of their years.
RELISTEN_ALBUMS, RELISTEN_ARTISTS, RELISTEN_PART = 10, 3, 0.9
# How many of a file's songs, and of its albums, the import window lists.
SONGS_SHOWN, ALBUMS_SHOWN = 200, 2000
# Audio files foobar2000 plays and this app's library does not read.
_UNREAD_AUDIO = {".opus", ".ape", ".mpc", ".wma", ".aiff", ".aif", ".dsf", ".dff", ".mka", ".tak"} - set(LIBRARY_AUDIO_EXTENSIONS)
# The preview names at most this many of the entries that were not found.
MISSING_SHOWN = 200


def preview(connection: Any, account_id: int, library_id: int, filename: str, data: bytes,
            progress: Progress = unheard) -> dict[str, object]:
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
    # The counting that follows takes its time on a large playlist: the bar keeps moving through it.
    progress(0.92)
    albums, whole, several = _albums(connection, songs)
    progress(0.95)
    counts = {
        "entries": len(entries), "songs": len(songs), "albums": albums, "whole_albums": whole,
        "repeated": _repeated(entries, found) + sum(track_id is None for track_id in found) - len(missing),
        "missing": len(missing), "without_album": _without_album(connection, songs),
        "kind": "album_top" if several and whole >= ALBUM_TOP_PART * several else "playlist",
    }
    counts["relisten"] = counts["kind"] == "album_top" and _is_relisten(connection, songs)
    progress(0.97)
    title = saved_lists.clean_title(PurePath(filename).stem) or "Playlist"
    ref = saved_lists.keep_import(connection, account_id, library_id, title, counts, songs) if songs else None
    return {**counts, "ref": ref, "title": title, "missing_names": missing[:MISSING_SHOWN]}


def _repeated(entries: Sequence[PlaylistEntry], found: Sequence[int | None]) -> int:
    """How many entries name a song again. The songs of a cue sheet that is one file here are not each other's repeats."""
    named = [(track_id, entry.subsong) for entry, track_id in zip(entries, found) if track_id is not None]
    parts = defaultdict(set)
    for track_id, subsong in named:
        parts[track_id].add(subsong)
    return len(named) - sum(len(subsongs - {0}) or 1 for subsongs in parts.values())


def _without_album(connection: Any, songs: Sequence[int]) -> int:
    """How many of the songs an Album Top cannot take: they are on no album."""
    return connection.execute("select count(*) as songs from library.local_tracks where id = any(%s) and album_id is null",
                              (list(songs),)).fetchone()["songs"]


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


def read_import(connection: Any, account_id: int, library_id: int, ref: object,
                kind: str) -> tuple[list[dict[str, Any]], list[int]]:
    """The first songs, or the first albums, of a read file that waits for its owner's answer, in the file's order, and
    the ids of those after them."""
    songs = saved_lists.kept_import(connection, account_id, library_id, ref)["track_ids"]
    if kind == saved_lists.PLAYLIST:
        return [dict(row) for row in connection.execute(
            """select tracks.id, tracks.title, coalesce(tracks.metadata ->> 'artist', artists.name, '') as artist,
                      coalesce(albums.title, '') as album, albums.cover_path
               from unnest(%s::bigint[]) with ordinality as sent(track_id, number)
               join library.local_tracks tracks on tracks.id = sent.track_id
               left join library.local_albums albums on albums.id = tracks.album_id
               left join library.local_artists artists on artists.id = tracks.artist_id
               order by sent.number""", (songs[:SONGS_SHOWN],))], songs[SONGS_SHOWN:]
    albums = [row["album_id"] for row in connection.execute(
        """select tracks.album_id from unnest(%s::bigint[]) with ordinality as sent(track_id, number)
           join library.local_tracks tracks on tracks.id = sent.track_id
           where tracks.album_id is not null group by tracks.album_id order by min(sent.number)""", (songs,))]
    return [dict(row) for row in connection.execute(
        f"""select albums.id, albums.title, coalesce(artists.name, '') as artist, albums.release_year as year,
                   albums.cover_path, listed.position, {saved_lists.SORT_KEYS}
            from unnest(%s::bigint[]) with ordinality as listed(album_id, position)
            join library.local_albums albums on albums.id = listed.album_id
            left join library.local_artists artists on artists.id = albums.artist_id
            order by listed.position""", (albums[:ALBUMS_SHOWN],))], albums[ALBUMS_SHOWN:]


def relink(connection: Any, list_id: int, library_id: int) -> None:
    """Finds by their names the entries whose song's row is gone (a file deleted and added again)."""
    lost = [item for item in saved_lists.lost_items(connection, list_id) if item["title"]]
    if not lost:
        return
    found = find_songs(connection, library_id, [
        PlaylistEntry("", artist=item["artist"], album=item["album"], title=item["title"]) for item in lost],
        artists_as_stored=True)
    saved_lists.link_items(connection, list_id, {
        item["id"]: track_id for item, track_id in zip(lost, found) if track_id is not None})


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
    kind = PurePath(entry.audio).suffix.lower() or file.suffix.lower()
    return f"{name} ({kind} files are not supported yet)" if kind in _UNREAD_AUDIO else name
