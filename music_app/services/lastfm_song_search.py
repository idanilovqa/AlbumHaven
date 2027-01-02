"""Finds one library song on Last.fm when its artist's list does not hold it: under its own names, then by a search for
its title, then under each artist of a joint credit. Every answer must name the song: the same title, also as a version
(live, remix), by the artist or one it is credited with. Which song is meant is decided here, for any library; the
requests are the caller's. A song credited only to
"Various" is asked for under the names its title and path give (names_in_path), then under the artist its album's titles
share (find_by_album)."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from music_app.services.name_repair import repaired_names
from music_app.services.song_identity import (credited_artists, same_artist, song_name, stands_for_many,
                                               title_likeness)
from music_app.services.song_names import TITLE_NUMBER, artist_key, name_key, numbers_in, plain_titles

# Every name asked for is a request.
NAMES, PARTS, FOUND = 3, 4, 3
# How many titles of an album are searched for, and how many of them must be one artist's.
ALBUM_TITLES, ALBUM_AGREE = 4, 3
# How many folders above a file may name its artist.
FOLDERS = 4
_DASH = re.compile(r"\s+[-–—]\s+")
_WORK = re.compile(r":\s+|\s+[-–—]\s+")
_PLACE = re.compile(r"^(?:(?:cd|dis[ck])\s*\d+\s*[-–—.)]?\s*)?(?:\d{1,3}(?:\s*[-–—.)]\s*|\s+))?(?=\S)", re.I)
_YEAR = re.compile(r"^(?:19|20)\d\d\s*[-–—.]\s*(?=\S)|\s*[(\[](?:19|20)\d\d[)\]]\s*$")


@dataclass(frozen=True)
class RemoteSong:
    artist: str
    title: str
    plays: int = 0
    listeners: int | None = None


Read = Callable[[str, str], "RemoteSong | None"]
Search = Callable[[str, str], Sequence[RemoteSong]]


# A ripper's name for a song it did not know.
NO_TITLE = r"(?:audio\s*)?(?:track|pista|piste|titel|traccia|faixa|дорожка|трек)\s*\d+|[\[(]\d+[\])]"
_NO_TITLE = re.compile(NO_TITLE, re.I)


def is_placeholder_title(title: str) -> bool:
    return _NO_TITLE.fullmatch(title.strip()) is not None


def find_song(artists: Iterable[str], titles: Iterable[str], read: Read, search: Search) -> RemoteSong | None:
    """`artists` and `titles` are what the song is called here, the best first. `read` gives Last.fm's page of an
    artist and title, `search` the songs it finds for a title and, unless empty, near an artist's name."""
    names = _distinct(name for artist in artists for name in (artist, *repaired_names(artist)))[:NAMES]
    titles = _distinct(plain for title in titles for name in (title, *repaired_names(title))
                       for plain in plain_titles(name))[:NAMES]
    for title in titles:
        for name in names:
            if (found := read(name, title)) and found.plays:
                return found
    if not names or not titles:
        return None
    # Under a spelling nobody here knows, or another artist of the credit. The search looks near the artist's name
    # and, for a name Last.fm writes in another way, in artist and title together, then near each artist of a credit.
    pages: list[tuple[str, str]] = []
    parts = _distinct(part for name in names for part in credited_artists(name) if part not in names)[:PARTS]
    for words in ((titles[-1], names[0]), (f"{names[0]} {titles[-1]}", ""), *((titles[-1], part) for part in parts)):
        fitting = [(max(title_likeness(title, found.title) for title in titles), found) for found in search(*words)
                   if any(same_artist(found.artist, name) for name in names) and same_work(titles[0], found.title)]
        best = max((likeness for likeness, _found in fitting), default=0)
        pages = [(found.artist, found.title) for likeness, found in fitting if best and likeness == best][:FOUND]
        if pages:
            break
    if not pages:
        pages = [(part, titles[0]) for part in parts]
    heard = [found for page in pages if (found := read(*page))]
    return max(heard, key=lambda found: found.plays, default=None)


def find_by_album(title: str, album_titles: Iterable[str], read: Read, search: Search) -> RemoteSong | None:
    """The song of an album that names no artist: one title is many artists', several titles of one album are not."""
    others = sorted((other for other in _distinct(album_titles) if other != title and not is_placeholder_title(other)),
                    key=lambda other: (-len(other), other))
    titles = [title, *others[:ALBUM_TITLES - 1]]
    if is_placeholder_title(title) or len(titles) < ALBUM_AGREE:
        return None
    heard: dict[str, dict[str, RemoteSong]] = {}
    for name in titles:
        for found in search(name, ""):
            if not stands_for_many(found.artist) and title_likeness(name, found.title) == 2:
                heard.setdefault(artist_key(found.artist), {}).setdefault(name, found)
    agreed = [songs for songs in heard.values() if title in songs and len(songs) >= ALBUM_AGREE]
    if not agreed:
        return None
    best = max(agreed, key=lambda songs: (len(songs), songs[title].listeners or 0))[title]
    found = read(best.artist, best.title)
    return found if found and found.plays else None


def same_work(title: str, found: str) -> bool:
    """Whether a movement found is of the title's work: "IV. Presto" alone, or of a work with other numbers, is not."""
    work, *movement = _WORK.split(title, maxsplit=1)
    if not movement or song_name(TITLE_NUMBER.sub("", movement[0])):
        return True
    return set(numbers_in(name_key(work))) <= set(numbers_in(name_key(found)))


def names_in_path(title: str, folders: Sequence[str]) -> list[tuple[str, tuple[str, ...], bool]]:
    """What a file without an artist may be called: an artist, the titles to ask for under it, and whether "Artist -
    ..." is written there; a folder's whole name is an artist only if the library has one of that name. `folders`: the
    nearest first."""
    parts = _DASH.split(_PLACE.sub("", title.strip()))
    titles = tuple(_distinct(" - ".join(parts[place:]) for place in range(len(parts))))
    named = [(parts[0], titles[1:], True)] if len(parts) > 1 else []
    for folder in folders[:FOLDERS]:
        name = _YEAR.sub("", folder.strip())
        artist, *album = _DASH.split(name, maxsplit=1)
        named.append((artist, titles, bool(album)))
    return [guess for guess in dict.fromkeys(named) if guess[0] and guess[1]]


def _distinct(names: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(" ".join(name.split()) for name in names if name and name.strip()))
