"""A mixed track list: an album that holds songs of another album.

Songs renamed onto the name of an album that already held songs join it; the album they came from keeps its row
(library.local_album_song_returns, 0994: one row per such song, with its own album's key and the key of the album
it joined). While a song is still on the album it joined, that album is a mixed track list: Problematic Files
lists it under the label, and Album Details marks each such song with the album it belongs to.

Both read the songs inside a statement they already run (the index batch's label column, Album Details' one
MusicBrainz statement), by the joined album's key.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

MIXED_TRACK_LIST_LABEL = "Mixed track list"


def foreign_songs_sql(album: str) -> str:
    """A column: the songs of ``album`` (the statement's name for its library.local_albums row) that belong to
    another album, as [{path, album_key, title}] with the key and title of the album each goes back to; null
    without one. A row whose song has left the album again says nothing, and neither does a row that only keeps
    where a song of a new album came from (origin_only).
    Each song, its file and its album are looked up per row, each behind its own fence: a plain join lets the
    planner read a whole table for one album."""
    return f"""(
      select jsonb_agg(jsonb_build_object(
               'path', file.private_path, 'album_key', returned.album_key,
               'title', (select home.title from library.local_albums home
                         where home.library_id = returned.library_id and home.album_key = returned.album_key))
             order by file.private_path)
      from library.local_album_song_returns returned
      cross join lateral (
        select track.id from library.local_tracks track
        where track.id = returned.local_track_id and track.album_id = {album}.id
        offset 0) song
      cross join lateral (
        select files.private_path from library.local_track_files files
        where files.track_id = song.id and files.scan_cache_stale is false
        offset 0) file
      where returned.library_id = {album}.library_id and returned.joined_album_key = {album}.album_key
        and not returned.origin_only)"""


def _songs(songs: Iterable[object] | None) -> list[Mapping[str, object]]:
    return [song for song in songs or () if isinstance(song, Mapping) and song.get("path")]


def details(songs: Iterable[object] | None) -> dict[str, object]:
    """What a listed album carries about its foreign songs: the albums they belong to, once each in title
    order, and each song's file with its album's key. Empty without one."""
    found = _songs(songs)
    if not found:
        return {}
    albums = {str(song.get("album_key") or ""): str(song.get("title") or "").strip() for song in found}
    return {"mixed_track_list": {
        "albums": [{"album_key": key, "title": title}
                   for key, title in sorted(albums.items(), key=lambda item: (item[1].casefold(), item[0]))],
        "songs": [{"path": str(song["path"]), "album_key": str(song.get("album_key") or "")} for song in found]}}


def mark_foreign_songs(tracks: Iterable[object], songs: Iterable[object] | None) -> None:
    """Album Details' tracks: each foreign song carries the Problematic Files mark, naming its album."""
    belongs = {str(song["path"]): str(song.get("title") or "").strip() for song in _songs(songs)}
    for track in tracks:
        if not isinstance(track, dict) or (title := belongs.get(str(track.get("path") or ""))) is None:
            continue
        note = f"Belongs to {title}" if title else MIXED_TRACK_LIST_LABEL
        track["is_problematic"] = True
        track["problem_reasons"] = [*(track.get("problem_reasons") or []), note]
