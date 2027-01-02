"""Which entries of an artist's Last.fm lists are one song or album under a noisier name: with the album or the artist
in a song's title, a track number, a year or an edition. Each entry gets the key of the plain one, so their plays add
up wherever they are read. A noisy name is only ever another name of an entry that the same artist's lists hold and
that is played more; it is never guessed.

And which artists' pages are one artist under several names."""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass

from music_app.services.song_identity import credited_artists, recording_marks, song_name
from music_app.services.song_names import (
    GUEST_WORDS, OTHER_RECORDING, album_key, artist_key, title_key, within_typo_distance)

# Two pages with at least so many listeners, and this near to each other, are one page at two addresses.
TWIN_LISTENERS = 1000
SAME_LISTENERS_LEAST = 0.98
# Songs that prove a misspelled or turned name: at least so many, and this part of the shorter list.
SHARED_SONGS = 3
SHARED_PART = 0.5
# What stands between the artists of a joint credit, as a key has it ("+" and "," leave nothing).
_JOINT_WORDS = ("", *GUEST_WORDS, "and", "with", "vs", "i")
_THE_LAST = re.compile(r",\s*the\s*$", re.I)
_PARTS = re.compile(r"\s+[-–—|]+\s+|\s*[()\[\]]+\s*|:\s+|_+")
_YEAR = r"(?:19|20)\d\d"
_NUMBER_ALONE = re.compile(rf"{_YEAR}|\d{{1,2}}")
_EDITION_WORDS = re.compile(r"(?:\s+(?:super|digital|deluxe|expanded|special|limited|anniversary|remastered|edition|version|\d+th))+$")
_EDITION_NAMED = re.compile(r"\b(?:edition|version|deluxe|remastered)$")
# What an edition adds: "The Tide - Bonus Disc", "Tide [Japan Bonus Tracks]", "Tide with Bonus Track Version".
_BONUS = re.compile(r"(?:\s+(?:with|w|the|japan|japanese|uk|us|\d+))*\s+bonus(?:\s+(?:tracks?|songs?|disc|disk|cd|dvd|edition|version|content|material|\d+))*$")
_YEAR_BESIDE = re.compile(rf"^{_YEAR}\s+(?=\S)|(?<=\S)\s+{_YEAR}$")


@dataclass(frozen=True)
class Page:
    """An artist's page: its name, MusicBrainz id ('' when unknown), listeners, and the keys of its songs if read."""

    id: int
    name: str
    mbid: str
    listeners: int
    songs: frozenset[str] = frozenset()


def _written(name: str) -> str:
    return artist_key(_THE_LAST.sub("", name))


def name_keys(name: str) -> tuple[str, ...]:
    """The keys an artist's other spellings can have: the name's own and, for "Last, First" and "First Last", the other
    order. The words of a name in any order are not one name: "Ada Moss" is not "Moss Ada"."""
    own = artist_key(name)
    first, comma, last = (part.strip() for part in name.partition(","))
    if comma and first and last and "," not in last and " " not in first:
        return tuple(dict.fromkeys((own, artist_key(f"{last} {first}"))))
    words = own.split()
    turned = (" ".join((words[-1], *words[:-1])),) if len(words) > 1 and not comma else ()
    # A joint credit is written in many ways: "One + Other", "Other & One", "One feat. Other".
    parts = [artist_key(part) for part in credited_artists(name)]
    joint = (f"{' '.join(order[:-1])} {word} {order[-1]}".replace("  ", " ")
             for order in (parts, parts[::-1]) if len(parts) > 1 for word in _JOINT_WORDS)
    return tuple(dict.fromkeys((own, *turned, *joint)))


def _same_credit(left: str, right: str) -> bool:
    """Whether two names credit the same artists together, however that is written."""
    credits = [{artist_key(part) for part in credited_artists(name)} for name in (left, right)]
    return len(credits[0]) > 1 and credits[0] == credits[1]


def one_artist(left: Page, right: Page) -> bool:
    """Whether two pages are one artist's. A name alone is no proof, for artists share names: MusicBrainz's id decides
    where both have one, unless Last.fm counts nearly the same listeners for both, as it does for one artist's page
    under two addresses. Pages written the same but for case, accents, punctuation or "The" need no id, nor do two ways
    to credit the same artists together. A name in the other order or misspelled needs songs that both list."""
    twins = min(left.listeners, right.listeners) >= SAME_LISTENERS_LEAST * max(left.listeners, right.listeners) > 0 \
        and max(left.listeners, right.listeners) >= TWIN_LISTENERS
    alike = _written(left.name) == _written(right.name)
    if left.mbid and right.mbid and left.mbid != right.mbid:
        return alike and twins
    if left.mbid and left.mbid == right.mbid or alike or _same_credit(left.name, right.name):
        return True
    turned = ("," in left.name) != ("," in right.name) and bool({*name_keys(left.name)} & {*name_keys(right.name)})
    if not turned and not within_typo_distance(artist_key(left.name), artist_key(right.name)):
        return False
    shared = len(left.songs & right.songs)
    return shared >= SHARED_SONGS and shared >= SHARED_PART * min(len(left.songs), len(right.songs))


def _without_year(key: str) -> str:
    return _YEAR_BESIDE.sub("", key)


def _album_named(part: str) -> str:
    """The key of the album that part of a title names, its edition aside."""
    return _without_year(_EDITION_WORDS.sub("", album_key(part)))


def _plain(name: str, noise: Set[str], key) -> tuple[str, tuple[str, ...]]:
    """The key of what a name says beside the parts that are only noise, and the keys of those; an empty key when
    nothing or everything is noise, or when what goes tells of another recording ("Live" is an album too)."""
    parts = [part.strip() for part in _PARTS.split(name) if part and part.strip()]
    kept, dropped = [], []
    for part in parts:
        repeated = artist_key(part) in map(artist_key, kept)
        if repeated or _NUMBER_ALONE.fullmatch(part) or artist_key(part) in noise or _album_named(part) in noise:
            dropped.append(part)
        else:
            kept.append(part)
    if not kept or not dropped:
        return "", ()
    plain = " - ".join(kept)
    if recording_marks(plain, "") != recording_marks(name, "") or any(map(OTHER_RECORDING.search, dropped)):
        return "", ()
    return key(plain), tuple(other for other in map(key, dropped) if other != key(plain))


def _joined(plays: Mapping[str, int], plain: Iterable[tuple[str, str, tuple[str, ...]]], key) -> dict[str, str]:
    """name -> key: that of the plain name where the lists hold it and it is played more than the noisy name and than
    whatever the noise would be a name of ("The Night: Evening Lanterns" is no "The Night")."""
    keys = {name: key(name) for name in plays}
    played: dict[str, int] = {}
    keys_before = dict(keys)
    for name, own in keys_before.items():
        played[own] = max(played.get(own, 0), plays[name])
    for name, other, dropped in plain:
        if other and other != keys[name] and played.get(other, -1) > max(
                plays[name], *(played.get(part, 0) for part in dropped), 0):
            keys[name] = other
    # The plain name may be a noisy one itself: the key it went to counts.
    moved = {own: keys[name] for name, own in keys_before.items() if keys[name] != own and plays[name] == played[own]}
    for name in keys:
        # Each step goes to a name played more, so this ends.
        while (further := moved.get(keys[name], keys[name])) != keys[name]:
            keys[name] = further
    return keys


def _letters(key: str) -> str:
    """The key without "The" and spaces; with them where a number would become another one ("1 0", "10")."""
    whole = key.removeprefix("the ").replace(" ", "")
    return whole if whole.isalpha() else key


def album_keys(artist: str, plays: Mapping[str, int]) -> dict[str, str]:
    """The key of each album an artist's list names (name -> plays)."""
    noise = frozenset((artist_key(artist),))
    # "SMPT:e", "S.M.P.Te" and "SMPTe": the letters are the name, wherever the words are parted.
    spelled: dict[str, str] = {}
    for name in sorted(plays, key=lambda name: (-plays[name], name)):
        spelled.setdefault(_letters(album_key(name)), album_key(name))

    def key(name: str) -> str:
        return spelled.get(_letters(album_key(name)), album_key(name))

    def plain(name: str) -> tuple[str, tuple[str, ...]]:
        found, _dropped = _plain(name, noise, key)
        other = found or _without_year(album_key(name))
        if _EDITION_NAMED.search(other):
            other = _EDITION_WORDS.sub("", other)
        other = _BONUS.sub("", other)
        return spelled.get(_letters(other), other), ()

    return _joined(plays, ((name, *plain(name)) for name in plays), key)


def track_keys(artist: str, plays: Mapping[str, int], albums: Iterable[str]) -> dict[str, str]:
    """The key of each song an artist's list names, given the keys of the artist's albums."""
    noise = frozenset((artist_key(artist), *map(_without_year, albums))) - {""}

    def plain(name: str) -> tuple[str, tuple[str, ...]]:
        found, dropped = _plain(name, noise, title_key)
        # "Finale" is a song of every album, and only the album beside it tells which.
        return (found, dropped) if song_name(found) else ("", ())

    return _joined(plays, ((name, *plain(name)) for name in plays), title_key)
