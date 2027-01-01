"""What fits of a page that does not prove an album, for whoever looks at it later: how many of the files' songs it has
with their lengths, which last another time, and how many it lacks. Computed once, when an answer is stored."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import lru_cache

from music_app.services.album_page_match import LONE_SECONDS, TRACK_LIMIT, seconds_longer
from music_app.services.musicbrainz_evidence import fold
from music_app.services.musicbrainz_track_order import same_track_title, track_length_agrees
from music_app.services.release_suggestion_rule import songs_support

_APART_SHOWN = 3
_TITLE_LIMIT = 120
# One title alone is on many a page.
_TITLES_FROM = 2
_NUMBER = re.compile(r"^\s*\d{1,3}\s*[.:)\-\u2013\u2014]?\s+(?=\S)")
# A title cut short, by a tag or a page, still says this much.
_CUT_FROM = 12
# Comparing two titles closely is slow, so only those with this share of the shorter one's letter pairs in common are; a
# Greek or East Asian title may be the other's in another script.
_LIKE_SHARE = 0.4
_OTHER_SCRIPT = re.compile("[\u0370-\u03ff\u1f00-\u1fff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
Track = Mapping[str, object]


def page_fit(album: Mapping[str, object], tracks: Sequence[Track], title: str | None, artist: str | None, *,
             whole: bool = True, from_search: bool = False) -> dict[str, object] | None:
    """``{title, artist, files, listed, same, by_title, apart: [{id, title, seconds}], apart_count, has_lengths, from_search}``, or None
    when nothing on the page supports the album. ``tracks``: [{title, length in milliseconds}]. ``whole``: the page lists a
    release; else it has single songs, and ``listed`` is None. ``in_place`` is there, and true, where a page without lengths
    lists as many songs as the album, those it shares each at its own place."""
    local = album.get("tracks") or []
    if not local or not tracks or max(len(local), len(tracks)) > TRACK_LIMIT:
        return None
    by_length, by_title = _songs(local, tracks)
    same = len(by_length)
    pairs = [(file, tracks[at]) for file, at in by_title]
    apart = [(file, track) for file, track in pairs if track.get("length") and file.get("duration_seconds")]
    if not same and len(pairs) < min(_TITLES_FROM, len(local)):
        return None
    has_lengths = any(track.get("length") for track in tracks)
    places = {id(file): place for place, file in enumerate(local)}
    in_place = whole and not has_lengths and len(tracks) == len(local) and all(places[id(file)] == at for file, at in by_title)
    seconds = sorted(((round(abs(seconds_longer(file, track))), str(file.get("title") or "")[:_TITLE_LIMIT], file.get("id")) for file, track in apart),
                     key=lambda song: -song[0])
    return {"title": title and title[:_TITLE_LIMIT], "artist": artist and artist[:_TITLE_LIMIT], "files": len(local),
            "listed": len(tracks) if whole else None, "same": same, "by_title": len(pairs) - len(apart),
            "apart": [{"id": number, "title": name, "seconds": far} for far, name, number in seconds[:_APART_SHOWN]], "apart_count": len(apart),
            "has_lengths": has_lengths, "from_search": from_search, **({"in_place": True} if in_place else {})}


def page_supports(fit: Mapping[str, object]) -> bool:
    """Whether the songs of a page (its ``page_fit``) let what it lists be suggested: those with the files' lengths, or by their
    titles alone where it lists them ``in_place``."""
    return songs_support(fit["same"] + (fit["by_title"] if fit.get("in_place") else 0), fit["files"])


def supported_replacements(replacements: Iterable[Mapping[str, object]], pages: Iterable[Mapping[str, object]]) -> list[Mapping[str, object]]:
    """Of the releases an answer says could stand in for an album those whose page has its songs: ``pages``, each with its
    ``url`` and, where it was compared, its ``fit``."""
    supported = {page_address(page["url"]) for page in pages if page.get("fit") and page_supports(page["fit"])}
    return [item for item in replacements if page_address(item["url"]) in supported]


def page_address(url: object) -> str:
    return str(url).split("://", 1)[-1].removeprefix("www.").rstrip("/")


def song_pairs(album: Mapping[str, object], tracks: Sequence[Track]) -> dict[int, int]:
    """The file (its index) each track of the page (its index) is, as ``page_fit`` counts them; not one that lasts so much
    longer or shorter that it is another recording."""
    local = album.get("tracks") or []
    index = {id(file): place for place, file in enumerate(local)}
    by_length, by_title = _songs(local, tracks)
    return {at: index[id(file)] for file, at in (*by_length, *by_title) if (file, at) in by_length or not tracks[at].get("length")
            or not file.get("duration_seconds") or abs(seconds_longer(file, tracks[at])) <= LONE_SECONDS}


def _songs(local: Sequence[Track], tracks: Sequence[Track]) -> tuple[list[tuple[Track, int]], list[tuple[Track, int]]]:
    """The files the page has with their length, then those it has by title alone or with another length, each with its
    track's index."""
    left = dict(enumerate(tracks))
    by_length: list[tuple[Track, int]] = []
    by_title: list[tuple[Track, int]] = []
    # The songs with the file's length first: of two uploads of one song, the other may be another recording.
    waiting = _paired(local, left, lambda file, track: bool(track.get("length")) and track_length_agrees(file, track)
                      and (_same_song(file, track) or _cut_short(file, track)), by_length)
    waiting = _paired(waiting, left, lambda file, track: _like(str(file.get("title") or ""), str(track.get("title") or "")) and _same_song(file, track), by_title)
    # A list without lengths may write a longer title's first words alone.
    _paired(waiting, left, lambda file, track: not track.get("length") and _begins(file, track), by_title)
    return by_length, by_title


def _paired(files: Sequence[Track], left: dict[int, Track], agrees: Callable[[Track, Track], bool],
            pairs: list[tuple[Track, int]]) -> list[Track]:
    """Takes for each file the first track left that agrees, into ``pairs``; returns the files without one."""
    without = []
    for file in files:
        found = next((index for index, track in left.items() if agrees(file, track)), None)
        if found is None:
            without.append(file)
            continue
        del left[found]
        pairs.append((file, found))
    return without


def _same_song(file: Track, track: Track) -> bool:
    """As the matcher compares titles; the page may number its own."""
    own, written = str(file.get("title") or ""), str(track.get("title") or "")
    return any(same_track_title(own, title) for title in dict.fromkeys((written, _NUMBER.sub("", written))))


def _cut_short(file: Track, track: Track) -> bool:
    own, written = _letters(file.get("title")), _letters(_NUMBER.sub("", str(track.get("title") or "")))
    return min(len(own), len(written)) >= _CUT_FROM and (own.startswith(written) or written.startswith(own))


def _begins(file: Track, track: Track) -> bool:
    """Whether one title of two words or more is the beginning of the other."""
    own, written = fold(file.get("title")).split(), fold(_NUMBER.sub("", str(track.get("title") or ""))).split()
    shorter = min(len(own), len(written))
    return shorter > 1 and own[:shorter] == written[:shorter]


def _like(own: str, written: str) -> bool:
    if _OTHER_SCRIPT.search(own + written):
        return True
    one, other = _pairs_of(own), _pairs_of(written)
    return len(one & other) >= _LIKE_SHARE * min(len(one), len(other))


@lru_cache(maxsize=4 * TRACK_LIMIT)
def _pairs_of(title: str) -> frozenset[str]:
    letters = _letters(title)
    return frozenset(letters[at:at + 2] for at in range(max(1, len(letters) - 1)))


def _letters(title: object) -> str:
    return fold(title).replace(" ", "")
