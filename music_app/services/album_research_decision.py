"""An album Claude decided on itself: is what it says of each file complete, and true to the page it names?

The free steps are judged by our own comparison (``album_page_match``). An album they leave open is Claude's to decide: it
gets the files as F1, F2 and so on, and says for each which track of the page it is. Nothing here compares a file with a track
again. It is only made sure that every file is accounted for once, that each track named is on the page's list under that
title, and that none is given twice. One slip and nothing of the answer is used.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence

from music_app.services.musicbrainz_evidence import fold

TRACK, PART, JOINED, BONUS, EXTRA, UNSURE = "track", "part", "joined", "bonus", "extra", "unsure"
FILE_KINDS = (TRACK, PART, JOINED, BONUS, EXTRA, UNSURE)
BY_APP = "app"  # In place of a model's name: our own comparison paired the files with a longer edition, for its numbers alone.
PAIR_LIMIT = 1000  # As the row's own check allows (0512).

Place = tuple[int, int]


def places_of(tracks: Sequence[Mapping[str, object]]) -> dict[Place, Mapping[str, object]]:
    """Each track of a page's list by its disc and its place there, counted from 1."""
    counts: Counter[int] = Counter()
    places = {}
    for track in tracks:
        disc = int(track.get("disc") or 1)
        counts[disc] += 1
        places[disc, counts[disc]] = track
    return places


def _held(item: Mapping[str, object]) -> list[Place]:
    """The places of the page's list a file is said to hold."""
    disc = item["disc"] or 1
    if item["kind"] == JOINED:
        return [(disc, number) for number in range(item["first"], item["last"] + 1)]
    return [(disc, item["number"])] if item["kind"] in (TRACK, PART) else []


def _named(places: Sequence[Place]) -> str:
    return ", ".join(f"{number}" if disc == 1 else f"{number} of disc {disc}" for disc, number in places[:10])


def slip(files: Sequence[Mapping[str, object]], missing: Sequence[Mapping[str, object]], count: int,
         places: Mapping[Place, Mapping[str, object]], known: Callable[[object], bool]) -> str | None:
    """What is wrong with the answer's table of ``count`` files, in words for whoever wrote it; None when nothing is.
    ``places``: the page's list; ``known``: whether an address is one it really came across."""
    given = Counter(item["file"] for item in files)
    for problem, numbers in (("is not one of the files", [number for number in given if not 1 <= number <= count]),
                             ("is missing from \"files\"", [number for number in range(1, count + 1) if number not in given]),
                             ("is in \"files\" more than once", [number for number in given if given[number] > 1])):
        if numbers:
            return f"{', '.join(f'F{number}' for number in sorted(numbers)[:10])} {problem}."
    taken: dict[Place, str] = {}
    for item in sorted(files, key=lambda item: item["file"]):
        name, kind = f"F{item['file']}", item["kind"]
        if kind == JOINED and not (item["first"] and item["last"] and 0 < item["first"] < item["last"] <= len(places)):
            return f"{name} holds several tracks: \"first\" and \"last\" must name them."
        if kind == BONUS and not known(item["url"]):
            return f"{name}: \"url\" must be the page of the edition it is on, one you opened or a search returned."
        for place in _held(item):
            if place not in places:
                return f"{name}: the page's list has no track {_named([place]) if place[1] else 'without a number'}."
            if place in taken and not kind == taken[place] == PART:
                return f"{name}: track {_named([place])} is given to another file too."
            taken[place] = kind
        if kind in (TRACK, PART) and item["title"] and fold(item["title"]) != fold(places[_held(item)[0]]["title"]):
            return f"{name}: track {_named(_held(item))} of the page's list has another title."
    if not taken:
        return "No file is paired with a track of the page."
    left_out = {(item["disc"] or 1, item["number"]) for item in missing}
    if wrong := sorted(left_out - places.keys() | left_out & taken.keys()):
        return f"\"missing\" names track {_named(wrong)}, which has a file or is not on the list."
    # A file it could not tell may be any of these.
    if (untold := sorted(places.keys() - taken.keys() - left_out)) and not any(item["kind"] == UNSURE for item in files):
        return f"Track {_named(untold)} has no file and is not in \"missing\"."
    return None


def track_places(files: Sequence[Mapping[str, object]], album: Mapping[str, object], places: Mapping[Place, object]) -> dict[int, Place]:
    """The disc and number of the file each listed track is, by its index in the list; of the files that have a number."""
    index = {place: at for at, place in enumerate(places)}
    paired = [(index[place], album["tracks"][item["file"] - 1]) for item in files if item["kind"] == TRACK for place in _held(item)]
    return {at: (int(file.get("disc_number") or 1), int(file["track_number"])) for at, file in paired if file.get("track_number")}


def file_pairs(files: Sequence[Mapping[str, object]], album: Mapping[str, object]) -> list[dict[str, object]]:
    """Each file that is one track of the page, in every copy the library holds, with the track's place and its own artist
    where the page names one. A part of a track, several tracks in one, and a file of no track say nothing about tags."""
    copies: dict[object, list[object]] = {}
    for file, song in album.get("copies") or []:
        copies.setdefault(song, []).append(file)
    paired = [(album["tracks"][item["file"] - 1]["id"], item) for item in files if item["kind"] == TRACK]
    return [{"local_track_id": file, "disc": item["disc"] or 1, "number": item["number"], "artist": " ".join(item["artist"].split())[:512] or None}
            for own_copy in (True, False) for song, item in paired
            for file in ([song] if own_copy else copies.get(song, []))][:PAIR_LIMIT]


def cuts(files: Sequence[Mapping[str, object]], album: Mapping[str, object],
         places: Mapping[Place, Mapping[str, object]]) -> list[dict[str, int]]:
    """Where a file that holds several tracks would be cut, for each track of the page as ``Match.cuts`` has it. Empty when
    no file does, or a track has no file or no length."""
    if not any(item["kind"] == JOINED for item in files):
        return []
    found = {}
    for item in files:
        file, start = album["tracks"][item["file"] - 1], 0
        for place in _held(item):
            if item["kind"] == PART or not places[place].get("length"):
                return []
            found[place] = {"disc": file.get("disc_number") or 1, "number": file.get("track_number") or item["file"], "start": start}
            start += int(places[place]["length"])
    return [found[place] for place in places] if found.keys() == places.keys() else []
