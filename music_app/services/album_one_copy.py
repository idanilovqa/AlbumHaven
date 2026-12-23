"""An album's songs from one copy of it, from the files alone or with the copies the app has stored.

An album may be in the library twice (two folders, two formats). Compared with every copy it holds twice the songs, so
only one copy's list counts, and what is found for a song goes to that song's file in every copy (``copies``).
``album_one_copy_postgres`` reads the stored copies."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from music_app.services.filename_evidence import is_placeholder
from music_app.services.musicbrainz_evidence import GUEST, part_numbers, title_agreement
from music_app.services.musicbrainz_track_order import same_track_title

# A whole-album file: one track of 20 minutes or more, named like the album, beside the album's
# songs and as long as they are together, within 5% (matcher 12: a long title track of its own is a song).
_WHOLE_ALBUM_SECONDS = 20 * 60
_WHOLE_ALBUM_AGREEMENT = 0.05
# Copies of one song differ by a few seconds at most.
COPY_SECONDS = 5


def is_whole_album(track: Mapping[str, object], album: Mapping[str, object]) -> bool:
    """Whether a file may be the whole album: long, and titled as the album is."""
    return _seconds(track) >= _WHOLE_ALBUM_SECONDS and title_agreement(album.get("title"), track.get("title")) == "exact"


def fold_copies(album: dict[str, object]) -> dict[str, object]:
    """The album with each song once: files at one disc and track place with the same title and
    lengths within a few seconds are copies of one song (``copies`` pairs each with the song kept),
    and a whole-album file is set aside. A file with no disc tag is at disc 1's place, and a copy's
    title may differ by a guest ("(feat. …)") or a spelling, never by its part number; two files
    with no title (empty, a placeholder, "?") at one place are copies too. Files that disagree at a
    place leave the album as it is."""
    tracks = list(album.get("tracks") or [])

    def seconds(track):
        return float(track.get("duration_seconds") or 0)

    def place(track):
        return int(track.get("disc_number") or 1), int(track.get("track_number") or 0)

    def same_song(track, song):
        titles = [GUEST.sub("", str(item.get("title") or "")) for item in (track, song)]
        if all(is_placeholder("title", title) for title in titles):
            return True
        return same_track_title(*titles) and part_numbers(titles[0]) == part_numbers(titles[1])

    whole = [track for track in tracks if is_whole_album(track, album)]
    others = [track for track in tracks if track is not whole[0]] if len(whole) == 1 else tracks
    album_seconds = sum({place(track): seconds(track) for track in reversed(others)}.values())
    # Beside one song alone, a file of its length is the other song (a long song and its instrumental).
    set_aside = whole if len(whole) == 1 and len({place(track) for track in others}) > 1 and abs(
        seconds(whole[0]) - album_seconds) <= _WHOLE_ALBUM_AGREEMENT * album_seconds else []
    kept, copies = {}, []
    for track in others if set_aside else tracks:
        song = kept.setdefault(place(track), track)
        if song is track:
            continue
        if not same_song(track, song) or abs(seconds(track) - seconds(song)) > COPY_SECONDS:
            return album
        copies.append((track, song))
    if not copies and not set_aside:
        return album
    return {**album, "tracks": list(kept.values()), "copies": copies}


def one_copy(album: Mapping[str, object], *, stored: bool) -> dict[str, object]:
    """``album`` with one copy's ``tracks``. ``stored``: each track's ``copy`` is the current stored result's, or None
    for a file of no copy; otherwise it is not looked at. The copy kept is the one with the most songs, then the most
    filled tags, then the first by the stored order or by folder and format."""
    copies: dict[object, list[dict[str, object]]] = {}
    free = []
    for track in album["tracks"]:
        if stored and track.get("copy") is not None:
            copies.setdefault(track["copy"], []).append(track)
        else:
            free.append(track)
    for name in [name for name, files in copies.items() if len(copies) > 1 and len(files) == 1 and _is_numbered_among(files[0], album["tracks"])]:
        free += copies.pop(name)  # The stored result takes a long title track for an image of the whole album.
    kept, *others = _ranked(copies) or [[]]
    pairs, unpaired = _paired(others, kept)

    # What the stored result does not cover: files of one song at one place, then whole folders or formats.
    groups: dict[object, list[dict[str, object]]] = {}
    for track in free:
        groups.setdefault((str(track.get("folder") or ""), str(track.get("format") or "")), []).append(track)
    parts = [part for part in [kept, *_ranked(groups)] if part]
    files = [track for part in parts for track in part]
    folded = fold_copies({"title": album.get("title"), "tracks": files})
    if any(_is_numbered_among(track, files) for track in _lost(folded, files)):
        folded = fold_copies({"title": None, "tracks": files})
    pairs += folded.get("copies") or []
    songs = folded["tracks"]
    unpaired += _lost(folded, files)
    if len(songs) == len(files):
        songs = []
        for part in parts:
            if songs and _is_copy(part, songs):
                more, rest = _paired([part], songs)
                pairs, unpaired = pairs + more, unpaired + rest
            else:
                songs = songs + part
    # A song kept above may itself be another's copy, which its copies then follow, or a file of the whole album.
    into, held = {id(track): song for track, song in pairs}, {id(song) for song in songs}
    pairs = [(track, into.get(id(song), song)) for track, song in pairs]
    unpaired += [track for track, song in pairs if id(song) not in held]
    return {**album, "tracks": sorted(songs, key=_order), "copies": [pair for pair in pairs if id(pair[1]) in held],
            "unpaired": sorted(unpaired, key=_order)}


def _ranked(copies: Mapping[Any, list[dict[str, object]]]) -> list[list[dict[str, object]]]:
    def filled(track):
        return sum((not is_placeholder("title", str(track.get("title") or "")), bool(track.get("track_number")),
                    bool(track.get("disc_number")), bool(track.get("duration_seconds")), bool(track.get("artist"))))
    return [copies[name] for name in sorted(copies, key=lambda name: (
        -len(copies[name]), -sum(map(filled, copies[name])), name))]


def _paired(copies: list[list[dict[str, object]]], songs: list[dict[str, object]]
            ) -> tuple[list[tuple[dict[str, object], dict[str, object]]], list[dict[str, object]]]:
    """Each file of ``copies`` with its song: the same title at the same place, else the one song of that title, else
    the same place and length. And the files with none."""
    pairs, unpaired = [], []
    for copy in copies:
        left, open_files = list(songs), list(copy)
        for fits in (lambda track, song: _place(track) == _place(song) and _same_song(track, song), _same_song,
                     lambda track, song: _place(track) == _place(song)
                     and abs(_seconds(track) - _seconds(song)) <= COPY_SECONDS):
            for track in list(open_files):
                found = [song for song in left if fits(track, song)]
                if len(found) == 1:
                    pairs.append((track, found[0]))
                    left = [song for song in left if song is not found[0]]
                    open_files = [other for other in open_files if other is not track]
        unpaired += open_files
    return pairs, unpaired


def _lost(folded: Mapping[str, object], files: list[dict[str, object]]) -> list[dict[str, object]]:
    """The file ``fold_copies`` sets aside as the whole album, which it names nowhere."""
    known = {id(track) for track in folded["tracks"]} | {id(track) for track, _song in folded.get("copies") or []}
    return [track for track in files if id(track) not in known]


def _is_numbered_among(whole: Mapping[str, object], files: list[dict[str, object]]) -> bool:
    """Whether a file as long as the album's other songs is one of them: a title track that fills a side of a record
    is numbered among the songs beside it or alone on a later disc, a file of the whole album is not."""
    disc = _place(whole)[0]
    numbers = sorted(_place(track)[1] for track in files if _place(track)[0] == disc and (disc > 1 or track.get("folder") == whole.get("folder")))
    return (len(numbers) > 1 or disc > 1) and numbers == list(range(1, len(numbers) + 1))


def _is_copy(part: list[dict[str, object]], songs: list[dict[str, object]]) -> bool:
    """Whether a folder's files are a copy of songs of ``songs``: at least half have the title of the song at their
    place, or all of three or more its length to two seconds, however the titles are written."""
    at = {_place(song): song for song in songs}
    placed = [(track, at[_place(track)]) for track in part if _place(track) in at]
    return 2 * sum(_same_song(*pair) for pair in placed) >= len(part) or len(placed) == len(part) >= 3 and all(
        _seconds(track) and abs(_seconds(track) - _seconds(song)) <= 2 for track, song in placed)


def _place(track: Mapping[str, object]) -> tuple[int, int]:
    return int(track.get("disc_number") or 1), int(track.get("track_number") or 0)


def _order(track: Mapping[str, object]) -> tuple[object, ...]:
    return *_place(track), str(track.get("title") or ""), int(track.get("id") or 0)


def _seconds(track: Mapping[str, object]) -> float:
    return float(track.get("duration_seconds") or 0)


def _same_song(track: Mapping[str, object], song: Mapping[str, object]) -> bool:
    titles = [GUEST.sub("", str(item.get("title") or "")) for item in (track, song)]
    return same_track_title(*titles) and part_numbers(titles[0]) == part_numbers(titles[1])
