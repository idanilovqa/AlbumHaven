"""Finds one library song on Last.fm when its artist's list does not hold it: under its own names, then by a search for
its title, then under each artist of a joint credit. Every answer must name the song: the same title, also as a version
(live, remix), by the artist or one it is credited with. Which song is meant is decided here, for any library; the
requests are the caller's."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from music_app.services.name_repair import repaired_names
from music_app.services.song_identity import credited_artists, same_artist, title_likeness
from music_app.services.song_names import plain_titles

# Every name asked for is a request.
NAMES, PARTS, FOUND = 3, 4, 3


@dataclass(frozen=True)
class RemoteSong:
    artist: str
    title: str
    plays: int = 0
    listeners: int | None = None


Read = Callable[[str, str], "RemoteSong | None"]
Search = Callable[[str, str], Sequence[RemoteSong]]


def find_song(artists: Iterable[str], titles: Iterable[str], read: Read, search: Search) -> RemoteSong | None:
    """`artists` and `titles` are what the song is called here, the best first. `read` gives Last.fm's page of an
    artist and title, `search` the songs it finds for a title and, unless empty, near an artist's name."""
    names = _distinct(name for artist in artists for name in (artist, *repaired_names(artist)))[:NAMES]
    titles = _distinct(plain for title in titles for plain in plain_titles(title))[:NAMES]
    for title in titles:
        for name in names:
            if (found := read(name, title)) and found.plays:
                return found
    if not names or not titles:
        return None
    # Under a spelling nobody here knows, or another artist of the credit. The search looks near the artist's name
    # and, for a name Last.fm writes in another way, in artist and title together.
    pages: list[tuple[str, str]] = []
    for words in ((titles[-1], names[0]), (f"{names[0]} {titles[-1]}", "")):
        fitting = [(title_likeness(titles[0], found.title), found) for found in search(*words)
                   if any(same_artist(found.artist, name) for name in names)]
        best = max((likeness for likeness, _found in fitting), default=0)
        pages = [(found.artist, found.title) for likeness, found in fitting if best and likeness == best][:FOUND]
        if pages:
            break
    if not pages:
        pages = [(part, titles[0]) for part in _distinct(
            part for name in names for part in credited_artists(name) if part not in names)[:PARTS]]
    heard = [found for page in pages if (found := read(*page))]
    return max(heard, key=lambda found: found.plays, default=None)


def _distinct(names: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(" ".join(name.split()) for name in names if name and name.strip()))
