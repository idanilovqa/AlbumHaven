"""Which library song a name from outside means, whoever that source credits for it.

Sources credit one song differently: the composer or the soloist, the band or its member, one of a soundtrack's
singers, another spelling or alphabet. So the title and the album name the song, its length bears them out, and the
artist is support only. Nothing here belongs to one source: Last.fm, MusicBrainz and Discogs names are all judged
alike. Pure: the caller brings the songs."""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol

from music_app.services.song_names import (
    NUMBER_SIGN, OTHER_RECORDING, SAME_SPELLING, album_key, alike, artist_key, name_key, numbers_in, other_title_keys,
    plain_titles, plain_words, title_key)

# Within the album a source names, a title this close is that album's song.
LOOSE_SPELLING = 0.72
# A word of an artist's name this close can be that word, when a title and its length agree.
NEARLY_THE_NAME = 0.8
# Old tags cut titles at 30 characters.
CUT_TITLE_LENGTH = 28
# Shorter names say too little to stand on their own.
TELLING_LENGTH = 5
# An album name of this many words is no other artist's album by chance.
SURE_WORDS = 4
# A song heard to its end leaves at most this much between its length and the time to the next play.
HEARD_SECONDS = 8
# With no album to vouch for it, only a length this close does.
SURE_SECONDS = 3
# Closer than chance: one recording under two notes ("live", "2015 remaster") is as long as itself.
EXACT_SECONDS = 2
# An album sent under another name is the library's when this many of its songs, and this part, are exactly as long.
SAME_ALBUM_SONGS = 3
SAME_ALBUM_PART = 2 / 3

_FOLDED = [(re.compile(pattern), plain) for pattern, plain in (
    ("shch|sch", "sh"), ("kh", "h"), ("ph", "f"), ("ck", "k"), ("tz|cz", "ts"), ("x", "ks"), ("w", "v"), ("[jy]", "i"),
    (r"(\w)\1+", r"\1"))]
_MOVEMENT = re.compile(r"^[ivxlc]+ |^\d+ |\b(?:allegro|adagio|andante|largo|presto|allegretto|vivace|moderato|finale)\b")
# A movement by its number ("III. Allegro", "2: Largo") or its tempo. "I Want You" and "7 Seas" are songs.
_NUMBERED_MOVEMENT = re.compile(r"^\s*(?:[IVXLC]+|\d+)\s*[.:)]\s")
_TEMPO = re.compile(r"\b(?:allegro|adagio|andante|largo|presto|allegretto|vivace|moderato|finale)\b")
# Words a title gains or loses without becoming another title.
LITTLE_WORDS = frozenset("the a an o oh".split())
# What a title says beside its name about the version: "(Radio Edit)", " - Live", " - Live - 1991", " - 2012 - Remaster",
# "[feat. Somebody]".
_VERSION_NOTE = re.compile(
    r"\s*(?:[(\[][^)\]]*\b{0}\b[^)\]]*[)\]]|(?:\s-\s\d{{4}})?\s-\s{1}\b{0}\b{1}(?:\s-\s\d{{4}})?$)".format(
        r"(?:live|version|edit|re-?mix(?:ed)?|mix|re-?master(?:ed)?|demo|acoustic|instrumental|unplugged|feat|ft|bonus"
        r"|mono|stereo|cover|концерт\w*|акусти\w*|бонус\w*)", r"(?:(?!\s-\s).)*"), re.I)
# Names many pieces share: two of them by one artist need not be one song.
_COMMON_NAMES = frozenset(
    "intro outro overture prologue epilogue prelude interlude finale opening ending reprise introduction credits end"
    " main title titles theme suite untitled part".split())
# What stands in for an artist on a collection.
NO_ONE = frozenset(("various artists", "various", "va", "v a"))
# Written either way in one alphabet.
_ONE_LETTER = str.maketrans("ёЁ", "еЕ")
_OTHER_CUT = re.compile(r"\b(?:mix|edit|extended)\b", re.I)
_BESIDE_TITLE = re.compile(r"[(\[][^)\]]*[)\]]?|\s-\s.*$|\b(?:remix|mix|edit|demo|acoustic|instrumental|unplugged)$", re.I)
_QUOTED = re.compile(r"[\"«“„]([^\"«»“”„]{4,})[\"»”“]")
_SAME_MARK = {"акуст": "acous", "конце": "live"}
_AFTER_ARTIST = re.compile(r":\s+|\s+[-–—]\s+")
_JOINT = re.compile(r"\s+(?:feat|ft|featuring|with|vs|and|und|et|y|e|i|и)\.?\s+|\s*[&,/;+()\[\]]\s*", re.I)
# Words an album name gains or loses between releases and sources.
_PLAIN_ALBUM_WORDS = frozenset(
    "the a an of from and in to by ost original motion picture soundtrack score music film movie game tv series season"
    " broadway cast recording album cd disc disk disque vol volume edition version deluxe expanded limited special"
    " legacy anniversary remaster remastered reissue bonus track tracks complete collection best greatest hits gold"
    " episode part pt ep lp single i".split())


class Song(Protocol):
    id: int
    album_id: int | None
    artists: tuple[str, ...]
    title: str
    album: str
    duration: float | None
    # Whether the album is several artists' together, also when only some of its songs are here.
    collection: bool


@lru_cache(maxsize=262144)
def spelling(key: str) -> str:
    """A key without what varies between spellings and romanizations: spaces, doubled letters, y/i/j, kh/h."""
    folded = key.replace(" ", "")
    for pattern, plain in _FOLDED:
        folded = pattern.sub(plain, folded)
    return folded


@lru_cache(maxsize=262144)
def same_artist(left: str, right: str) -> bool:
    """Whether two artist names are one, or one is part of the other's joint credit."""
    left, right = left.translate(_ONE_LETTER), right.translate(_ONE_LETTER)
    keys = artist_key(left), artist_key(right)
    if sorted(keys[0].split()) == sorted(keys[1].split()):
        return True
    names = [{spelling(artist_key(part)) for part in (name, *_JOINT.split(name)) if part and part.strip()}
             for name in (left, right)]
    if any(len(name) >= 3 for name in names[0] & names[1]):
        return True
    if numbers_in(keys[0]) != numbers_in(keys[1]):
        return False
    return any(min(len(one), len(other)) > TELLING_LENGTH and alike(one, other)
               for one in names[0] for other in names[1])


def stands_for_many(artist: str) -> bool:
    """Whether the name ("Various", "V.A.") says only that a collection is by several artists."""
    return name_key(artist) in NO_ONE


def credited_artists(name: str) -> tuple[str, ...]:
    """The artists a joint credit names; none for a single one."""
    parts = tuple(dict.fromkeys(part.strip() for part in _JOINT.split(name) if part and len(part.strip()) > 1))
    return parts if len(parts) > 1 or parts != (name.strip(),) else ()


@lru_cache(maxsize=262144)
def title_words(title: str) -> str:
    """A title without what varies in writing it: little words, "Mr." for "Mister", one letter for another of its
    alphabet. Another word, even one letter away, is another title: "Fight" is not "Flight"."""
    words = plain_words(title_key(title.translate(_ONE_LETTER)))
    return " ".join(spelling(word) for word in words if word not in LITTLE_WORDS)


@lru_cache(maxsize=262144)
def song_name(title: str) -> str:
    """The words that name the song in any version of it; empty for a name that many pieces share."""
    bare = _VERSION_NOTE.sub("", title).strip()
    key = title_key(bare)
    words = [word for word in key.split() if word not in LITTLE_WORDS]
    telling = [word for word in words if not word.isdigit()]
    # A number alone names a song ("'39"); a shared name with its number ("Part 2") does not.
    shared = _COMMON_NAMES.issuperset(telling) and bool(telling or not words)
    return "" if _NUMBERED_MOVEMENT.search(bare) or _TEMPO.search(key) or shared else title_words(bare)


def _nearly_same_artist(left: str, right: str) -> bool:
    """Whether the names share a word in another case form or with a typo: enough only beside other proof."""
    return any(min(len(one), len(other)) >= TELLING_LENGTH and (
        one.startswith(other) or other.startswith(one) or alike(one, other, NEARLY_THE_NAME))
        for one in map(spelling, artist_key(left).split()) for other in map(spelling, artist_key(right).split()))


@lru_cache(maxsize=65536)
def telling_words(album: str) -> tuple[str, ...]:
    """What names an album: its words without the ones that only describe a release."""
    words = [word for word in plain_words(album_key(album.translate(_ONE_LETTER))) if not re.fullmatch(r"(?:19|20)\d\d", word)]
    return tuple(dict.fromkeys(spelling(word) for word in words if word not in _PLAIN_ALBUM_WORDS))


def _names_in(album: str) -> tuple[str, ...]:
    """The album name, the name it quotes, and what follows an artist or series before a dash or colon."""
    return album, *_QUOTED.findall(album), *(part for part in _AFTER_ARTIST.split(album, maxsplit=1)[1:] if part)


def _same_words(left: str, right: str) -> bool:
    """Whether two album names are the same words in any order, "Volume 4" and "Volume IV" alike, and enough of them."""
    names = [sorted(plain_words(album_key(name.translate(_ONE_LETTER)))) for name in (left, right)]
    return names[0] == names[1] and len(names[0]) >= SURE_WORDS and sum(map(len, names[0])) >= TELLING_LENGTH


def _holds_the_other(left: str, right: str) -> bool:
    """Whether every telling word of one album name is in the other. A single word must open it: "Riverfall" is
    "Riverfall: The Longest Road", but "Winter" is not "White Winter"."""
    short, long = sorted((telling_words(left), telling_words(right)), key=len)
    if not short or not set(short) <= set(long):
        return False
    return len(short) == len(long) or sum(map(len, short)) >= TELLING_LENGTH and (len(short) > 1 or short[0] == long[0])


@lru_cache(maxsize=262144)
def same_album(left: str, right: str) -> bool:
    """Whether two album names are one album's: alike, or one holds every telling word of the other."""
    keys = album_key(left.translate(_ONE_LETTER)), album_key(right.translate(_ONE_LETTER))
    if not all(keys):
        return False
    if keys[0] == keys[1]:
        return True
    numbers = [numbers_in(re.sub(r"\b(?:19|20)\d\d\b", " ", key)) for key in keys]
    # Another volume, or a sequel: "Film" and "Film 2". A first one often goes without its number.
    if numbers[0] != numbers[1] and (all(numbers) or any(int(number) > 1 for number in numbers[0] + numbers[1])):
        return False
    if any(_holds_the_other(one, other) for one in _names_in(left) for other in _names_in(right)):
        return True
    folded = [spelling(key) for key in keys]
    return numbers[0] == numbers[1] and min(map(len, folded)) > TELLING_LENGTH and alike(*folded)


def _marked(text: str) -> frozenset[str]:
    words = (word.casefold()[:5] for pattern in (OTHER_RECORDING, _OTHER_CUT) for word in pattern.findall(text))
    return frozenset(_SAME_MARK.get(word, word) for word in words)


@lru_cache(maxsize=262144)
def recording_marks(title: str, album: str) -> frozenset[str]:
    """What the names say about the recording: live, demo, remix, acoustic, an edit. In the title only what stands
    beside the name counts: "Live Forever" is no concert."""
    return _marked(" ".join(_BESIDE_TITLE.findall(title))) | _marked(album)


@dataclass(frozen=True)
class Identified:
    """The songs the names fit equally well, and what decided: album_title, artist_title or title_length."""
    evidence: str
    songs: tuple[Song, ...]


class SongIdentity:
    """Finds songs by title, album and length first, for names whose artist led nowhere."""

    def __init__(self, songs: Iterable[Song]):
        self._by_title: dict[str, list[Song]] = defaultdict(list)
        self._by_words: dict[str, list[Song]] = defaultdict(list)
        self._by_artist: dict[str, list[Song]] = defaultdict(list)
        self._albums: dict[int, list[Song]] = defaultdict(list)
        for song in songs:
            for name in _title_names(song.title):
                self._by_title[name].append(song)
            self._by_words[title_words(song.title)].append(song)
            for name in {spelling(artist_key(artist.translate(_ONE_LETTER))) for artist in song.artists}:
                self._by_artist[name].append(song)
            if song.album_id is not None:
                self._albums[song.album_id].append(song)
        self._by_word: dict[str, set[int]] = defaultdict(set)
        for album_id, held in self._albums.items():
            for word in _album_words(held[0].album):
                self._by_word[word].add(album_id)
        self._album_ids: dict[str, tuple[int, ...]] = {}
        # Titles each album was sent with, by who was credited, and how long their plays lasted.
        self._sent: dict[tuple[str, str], dict[str, Sequence[int]]] = defaultdict(dict)
        self._shared: dict[tuple[str, str, int], int] = {}
        self._as_long: dict[tuple[str, str], frozenset[int]] = {}

    def learn(self, names: Iterable[tuple[str, str, str, Sequence[int]]]) -> None:
        """The (artist, title, album, lengths heard) a source sent: songs sent from one album speak for each other."""
        self._sent.clear()
        self._shared.clear()
        self._as_long.clear()
        for artist, title, album, heard in names:
            if album:
                self._sent[artist_key(artist), album_key(album)][title] = heard

    def _albums_named(self, album: str) -> tuple[int, ...]:
        """Library albums this name can mean."""
        if album not in self._album_ids:
            near = set().union(*(self._by_word.get(word, ()) for word in _album_words(album)))
            self._album_ids[album] = tuple(sorted(
                album_id for album_id in near if same_album(album, self._albums[album_id][0].album)))
        return self._album_ids[album]

    def _albums_as_long(self, artist: str, album: str) -> frozenset[int]:
        """The artist's albums whose songs are exactly as long as the ones sent from this album, whatever its name
        says: "9:07 (Live)" is the library's "9:7"."""
        sent = artist_key(artist), album_key(album)
        if sent not in self._as_long:
            held: dict[int, list[bool]] = defaultdict(list)
            for title, heard in self._sent.get(sent, {}).items():
                fits: dict[int, bool] = {}
                for song in self._titled(title) if heard else ():
                    if song.album_id is not None and song.duration and self._is_by(song, artist):
                        fits[song.album_id] = fits.get(song.album_id, False) or _lasts(song, heard, EXACT_SECONDS)
                for album_id, fit in fits.items():
                    held[album_id].append(fit)
            self._as_long[sent] = frozenset(
                album_id for album_id, fits in held.items()
                if sum(fits) >= max(SAME_ALBUM_SONGS, SAME_ALBUM_PART * len(fits)))
        return self._as_long[sent]

    def _titled(self, title: str) -> list[Song]:
        found = {song.id: song for name in _title_names(title) for song in self._by_title.get(name, ())}
        words = title_words(title)
        return list(found.values()) or (self._by_words.get(words, []) if len(words) >= TELLING_LENGTH else [])

    @staticmethod
    def _is_by(song: Song, artist: str) -> bool:
        return any(same_artist(artist, name) for name in song.artists)

    def _titles_shared(self, artist: str, album: str, album_id: int) -> int:
        """How many of the titles sent from this album the library's album holds."""
        sent = artist_key(artist), album_key(album)
        shared = (*sent, album_id)
        if shared not in self._shared:
            held = {name for song in self._albums[album_id] for name in _title_names(song.title)}
            self._shared[shared] = sum(not held.isdisjoint(_title_names(title)) for title in self._sent.get(sent, ()))
        return self._shared[shared]

    def _is_collection(self, album_id: int) -> bool:
        artists = {artist_key(name) for song in self._albums[album_id] for name in song.artists}
        return len(artists) > 2 or self._albums[album_id][0].collection or not artists.isdisjoint(NO_ONE)

    def find(self, artist: str, title: str, album: str = "", heard: Sequence[int] = (),
             distinct: Callable[[Sequence[Song]], Sequence[Song]] = lambda songs: songs) -> Identified | None:
        """The song, or the songs that fit equally. `heard` is how long plays of it lasted, where known."""
        before, dash, after = title.partition(" - ")
        if dash and after and same_artist(artist, before):
            title = after
        as_long = self._albums_as_long(artist, album) if album else frozenset()
        marks = recording_marks(title, album)

        def on_album(song: Song) -> bool:
            return bool(album) and song.album_id is not None and (
                song.album_id in as_long or same_album(album, song.album))

        def same_recording(song: Song) -> bool:
            """Its notes agree, or its length says they only word one recording differently."""
            return recording_marks(song.title, song.album) == marks or song.album_id in as_long \
                or on_album(song) and _lasts(song, heard, EXACT_SECONDS) or _mostly_lasts(song, heard, 2, EXACT_SECONDS / 2)

        titled = [song for song in self._titled(title) if same_recording(song)]
        there = [song for song in titled if on_album(song)]
        own = [song for song in titled if self._is_by(song, artist)]
        own_there = [song for song in own if on_album(song)]
        if not own_there:
            own_there = [song for song in there if self._vouched(song, artist, title, album, heard)]
        songs = own_there or self._loosely_on_album(artist, title, album, as_long, heard, same_recording)
        if songs:
            return Identified("album_title", tuple(distinct(_best(songs, title, album, heard))))
        # From an album the library lacks, the artist's title may be another song or take: its length must say.
        songs = [song for song in own if (_lasts(song, heard, SURE_SECONDS) if album
                                          else _length_verdict(song, heard) is not False)] \
            or self._loosely_the_artists(artist, title, heard) \
            or [song for song in titled if _mostly_lasts(song, heard, 1 if len(title.split()) >= 3 else 2)
                and any(_nearly_same_artist(artist, name) for name in song.artists)]
        if not songs and not album and len(distinct(own)) == 1:
            songs = own
        return Identified("artist_title", tuple(distinct(_best(songs, title, album, heard)))) if songs else None

    def _vouched(self, song: Song, artist: str, title: str, album: str, heard: Sequence[int]) -> bool:
        """Whether a song credited to someone else on an album of this name is the one: by its length, by the album
        being a collection or named in full, or by other songs sent from it."""
        # Lengths heard are weaker than a name this full: a player may report a play halfway or at its end.
        if _same_words(album, song.album):
            return True
        lasted = _length_verdict(song, heard)
        # A single is named after its song: that album name adds nothing.
        if lasted is False or _named_alike(title, album) or _named_alike(song.title, song.album):
            return False
        return bool(lasted) or self._is_collection(song.album_id) \
            or len(album_key(album)) >= TELLING_LENGTH and album_key(album) == album_key(song.album) \
            or self._titles_shared(artist, album, song.album_id) >= 2

    def _loosely_on_album(self, artist: str, title: str, album: str, as_long: frozenset[int], heard: Sequence[int],
                          same_recording: Callable[[Song], bool]) -> list[Song]:
        """The one song of the album whose title is nearly this one or holds it. The album must be the artist's own or
        known by other songs sent from it, or the song as long as its plays."""
        found: dict[str, list[Song]] = defaultdict(list)
        for album_id in as_long.union(self._albums_named(album)) if album else ():
            sure = album_id in as_long or self._is_by(self._albums[album_id][0], artist) \
                or self._titles_shared(artist, album, album_id) >= 2
            for song in self._albums[album_id]:
                lasted = _lasts(song, heard, HEARD_SECONDS)
                if (sure or lasted) and _loosely_titled(title, song.title, lasted) and same_recording(song):
                    found[title_key(song.title)].append(song)
        if len(found) > 1:
            # Several songs holding this title are a suite in parts: the part that was played is as long as the play.
            # Without one, a song of just this title is it.
            plain = title_key(_BESIDE_TITLE.sub("", title))
            found = {key: fitting for key, songs in found.items()
                     if (fitting := [song for song in songs if _lasts(song, heard, EXACT_SECONDS)])} \
                or {key: songs for key, songs in found.items() if key == plain}
        songs = next(iter(found.values())) if len(found) == 1 else []
        return [song for song in songs if _length_verdict(song, heard) is not False]

    def _loosely_the_artists(self, artist: str, title: str, heard: Sequence[int]) -> list[Song]:
        """The artist's one song nearly of this title that plays were exactly as long as."""
        wanted = title_key(title.translate(_ONE_LETTER))
        found: dict[str, list[Song]] = defaultdict(list)
        for song in self._by_artist.get(spelling(artist_key(artist.translate(_ONE_LETTER))), ()) if heard else ():
            exact = sum(abs((song.duration or 0) - length) <= EXACT_SECONDS for length in heard)
            held = title_key(song.title.translate(_ONE_LETTER))
            if exact and numbers_in(wanted) == numbers_in(held) and alike(
                    spelling(wanted), spelling(held), LOOSE_SPELLING if exact > 1 else SAME_SPELLING):
                found[held].append(song)
        return next(iter(found.values())) if len(found) == 1 else []


@lru_cache(maxsize=262144)
def _title_names(title: str) -> tuple[str, ...]:
    """Every spelling a title can be found under."""
    title = title.translate(_ONE_LETTER)
    keys = [title_key(name) for name in plain_titles(title)]
    # A movement's name ("III. Allegro") is every work's: only the whole title names it.
    parts = [key for key in other_title_keys(title) if not _MOVEMENT.search(key)]
    return tuple(dict.fromkeys(spelling(NUMBER_SIGN.sub("", key)) for key in (*keys, *parts) if key))


def _album_words(album: str) -> set[str]:
    return {word for name in _names_in(album) for word in telling_words(name)}


def _named_alike(title: str, album: str) -> bool:
    return spelling(title_key(title)) == spelling(album_key(album))


def _loosely_titled(sent: str, title: str, lasted: bool) -> bool:
    """Whether one title is nearly the other or holds it. `lasted`: plays were as long as the song, so a number only
    one of them has, or a looser spelling, is no other song."""
    sent, title = sent.translate(_ONE_LETTER), title.translate(_ONE_LETTER)
    names = [title, plain_titles(title.rpartition(": ")[2])[-1]] if ": " in title else [title]
    pairs = [(plain_titles(sent)[-1], name) for name in names]
    if lasted and _numbers_agree(title_key(sent), title_key(title)):
        # The recording is known, so what stands beside the name no longer matters, but for a date or a part.
        pairs += [(_BESIDE_TITLE.sub("", sent), _BESIDE_TITLE.sub("", title)), (sent, title.rpartition(" - ")[2])]
    return any(_nearly_titled(title_key(one), title_key(other), lasted) for one, other in dict.fromkeys(pairs)
               if one.strip() and other.strip() and (other == title or not _MOVEMENT.search(title_key(other))))


def title_likeness(left: str, right: str) -> int:
    """2: the titles share a name and tell of one version; 1: they are nearly spelled alike or one holds the other;
    0: two songs, or two versions (live, remix) of one."""
    if recording_marks(left, "") != recording_marks(right, ""):
        return 0
    if title_words(left) == title_words(right) or set(_title_names(left)) & set(_title_names(right)):
        return 2
    return int(_loosely_titled(left, right, False) or _loosely_titled(right, left, False))


def _numbers_agree(left: str, right: str) -> bool:
    """Whether one key has no numbers, or none the other lacks."""
    fewer, more = sorted((set(numbers_in(left)), set(numbers_in(right))), key=len)
    return fewer <= more


def _nearly_titled(wanted: str, held: str, lasted: bool) -> bool:
    short, long = sorted((wanted, held), key=len)
    numbers = numbers_in(wanted), numbers_in(held)
    if len(short) < TELLING_LENGTH - lasted or not _numbers_agree(wanted, held):
        return False
    words = sorted((set(plain_words(wanted)), set(plain_words(held))), key=len)
    return (len(words[0]) >= 3 - lasted and words[0] <= words[1]
            or (lasted or numbers[0] == numbers[1]) and f" {short} " in f" {long} "
            or len(short) >= CUT_TITLE_LENGTH and long.startswith(short)
            or (lasted and not all(numbers) or numbers[0] == numbers[1]) and alike(
                spelling(wanted), spelling(held), LOOSE_SPELLING if lasted else SAME_SPELLING))


def _lasts(song: Song, heard: Sequence[int], within: int) -> bool:
    return bool(song.duration) and any(abs(song.duration - length) <= within for length in heard)


def _mostly_lasts(song: Song, heard: Sequence[int], least: int, within: float = EXACT_SECONDS) -> bool:
    """Whether most plays, and at least so many, were exactly as long as the song."""
    exact = sum(abs((song.duration or 0) - length) <= within for length in heard)
    return exact >= least and 2 * exact > len(heard)


def _length_verdict(song: Song, heard: Sequence[int]) -> bool | None:
    """Whether plays lasted as long as the song: None when too little is known to say."""
    if not song.duration or not heard:
        return None
    # One play may be cut short or followed by a pause; several that never fit are another recording.
    return True if _lasts(song, heard, HEARD_SECONDS) else False if len(heard) > 2 else None


def _best(songs: Sequence[Song], title: str, album: str, heard: Sequence[int]) -> list[Song]:
    """Of several, those under the very title, then on the very album ("Film" before "Film: Special Edition"), then
    as long as their plays."""
    for fits in (lambda song: title_key(song.title) == title_key(title),
                 lambda song: album_key(song.album) == album_key(album),
                 lambda song: _length_verdict(song, heard)):
        songs = [song for song in songs if fits(song)] or songs
    return sorted(songs, key=lambda song: song.id)
