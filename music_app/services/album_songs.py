"""The songs of an album whose files are not its songs: one file, or a few long ones, that hold several each.

THE ONE PLACE TO SWAP for the matcher's own reader of such albums, once it exists: ``album_songs`` is all that is called.

A song here has no file of its own. It carries the ``id`` and ``file_track_number`` of the file it is in and its ``start``
there (ms), with ``in_file`` set: nothing pairs it with a file, and a page that fits such songs is stored with its cuts.
An album whose CUE sheet is indexed needs none of this: its tracks are its songs already.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from music_app.services.musicbrainz_one_file import release_tracks

# The matcher's signals for a release held in fewer files than it has tracks.
IN_FEWER_FILES = frozenset({"whole_release_in_one_file", "release_in_several_files"})
# A file is its songs' lengths together, within this many seconds.
_WITHIN_SECONDS = 10
Song = dict[str, object]


def album_songs(album: Mapping[str, object]) -> tuple[list[Song], dict[str, object]] | None:
    """The album's songs with titles, lengths and starts, and the source they are from ({release_mbid} or {url}), where
    its files hold several songs each; None where its files are its songs, or nothing says what is in them.

    ``album``: ``tracks`` (its files, in order), and what was stored about it: ``signals`` and ``media`` of the release it
    was matched to (``release_mbid``), and ``cut_page``, the page that proved it by cutting its files ({url, tracks, cuts})."""
    files = list(album.get("tracks") or [])
    if not files:
        return None
    if IN_FEWER_FILES & set(album.get("signals") or ()) and album.get("release_mbid"):
        listed = [{"disc_number": track["disc_number"], "track_number": track["track_number"], "title": track["title"],
                   "length": track["length_ms"]} for track in release_tracks(album.get("media"))]
        if songs := _in_order(files, listed):
            return songs, {"release_mbid": str(album["release_mbid"])}
    page = album.get("cut_page") or {}
    if songs := _by_cuts(files, page.get("tracks") or [], page.get("cuts") or []):
        return songs, {"url": page["url"]}
    return None


def _song(file: Mapping[str, object], listed: Mapping[str, object], number: int, start: int) -> Song:
    return {"id": file.get("id"), "title": listed.get("title") or "", "duration_seconds": int(listed["length"]) / 1000,
            "disc_number": listed.get("disc_number") or listed.get("disc") or 1, "track_number": listed.get("track_number") or number,
            "file_track_number": file.get("track_number"), "start": start, "in_file": True}


def _in_order(files: Sequence[Mapping[str, object]], listed: Sequence[Mapping[str, object]]) -> list[Song] | None:
    """Each file takes the next songs of the list until their lengths make its own."""
    if len(listed) <= len(files) or not all(track.get("length") for track in listed):
        return None
    songs: list[Song] = []
    at = 0
    for file in files:
        whole, start = float(file.get("duration_seconds") or 0) * 1000, 0
        while at < len(listed) and start + int(listed[at]["length"]) / 2 < whole:
            songs.append(_song(file, listed[at], at + 1, start))
            start += int(listed[at]["length"])
            at += 1
        if not start or abs(start - whole) > _WITHIN_SECONDS * 1000:
            return None
    return songs if at == len(listed) else None


def _by_cuts(files: Sequence[Mapping[str, object]], listed: Sequence[Mapping[str, object]],
             cuts: Sequence[Mapping[str, object]]) -> list[Song] | None:
    """A page's list as it was cut into the files: a cut for each track, naming its file by disc and number."""
    if not cuts or len(cuts) != len(listed) or len(listed) <= len(files) or not all(track.get("length") for track in listed):
        return None
    by_place = {(int(file.get("disc_number") or 1), int(file.get("track_number") or place + 1)): file for place, file in enumerate(files)}
    songs = []
    for number, (track, cut) in enumerate(zip(listed, cuts), start=1):
        file = by_place.get((int(cut.get("disc") or 1), int(cut.get("number") or 0)))
        if file is None:
            return None
        songs.append(_song(file, track, number, int(cut.get("start") or 0)))
    return songs


def cuts_of(songs: Sequence[Mapping[str, object]]) -> list[dict[str, int]]:
    """Where each song starts in its file, as a page's cuts are stored."""
    return [{"disc": int(song.get("disc_number") or 1), "number": int(song.get("file_track_number") or 0), "start": int(song["start"])}
            for song in songs]
