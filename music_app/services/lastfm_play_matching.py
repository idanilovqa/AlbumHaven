"""Which local song an imported Last.fm play or love belongs to.

A play goes to the one song its evidence names. Plays of a title several songs share, where nothing names one,
are divided between those songs by estimate (`count_plays`), so the counts of different recordings add up to the
real total. Copies of one recording, on any edition of the album, all show that recording's count. Pure: the caller reads the songs and the plays, and stores the answers.
"""
from __future__ import annotations

import re
import time
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from functools import lru_cache

from music_app.services.audio_fingerprint import same_recording
from music_app.services.cover_provider_matching import transliterate_cyrillic
from music_app.services.name_repair import kana_as_latin, repaired_names, script_parts, short_vowels

# Plays further apart than this belong to different sittings and say nothing about each other.
SESSION_GAP_SECONDS = 30 * 60
# Last.fm times a play's start, so the time to the next play is about the song's length.
LENGTH_TOLERANCE_SECONDS = 15
LENGTH_CLEAR_DIFFERENCE_SECONDS = 45
# A recording heard to its end leaves at most this much between its length and the time to the next play.
HEARD_LENGTH_SECONDS = 8
# Two copies of one recording differ by less than this.
SAME_RECORDING_SECONDS = 3
# Two copies of an album are editions of one recording when this part of their songs differs by at most this much.
SAME_EDITION_SECONDS = 6
SAME_EDITION_PART = 2 / 3
# Songs played in a row are an album's when their lengths fit it: how many, how closely, and how unlike each other.
IN_ORDER_SONGS = 4
IN_ORDER_SECONDS = 4
IN_ORDER_SPREAD_SECONDS = 20
# Old tags cut titles at 30 characters, and Last.fm shortens long ones itself.
CUT_TITLE_LENGTH = 28
# How many plays on each side show whether a player stamped them when a song began or when it ended.
STAMP_NEIGHBOURS = 100
# An artist sent under another name is recognised by its songs: this many on the same albums, and this part of them.
SAME_ARTIST_SONGS = 3
SAME_ARTIST_PART = 1 / 3
# Two spellings of one name are at least this alike.
SAME_SPELLING = 0.86
SAME_RECORDING_ELSEWHERE_SECONDS = 2.0
# Songs further apart than this are not compared by sound: an edit begins like the whole song.
SAME_SOUND_SECONDS = 15
# A title this close, or wholly inside the other, is the same song when the album named is the song's own.
LOOSE_SPELLING = 0.72
LOOSE_TITLE_LENGTH = 5
# Plays whose length must be known before a length vouches for a title.
HEARD_PLAYS = 2

_FEATURED = re.compile(r"\s*[\(\[]\s*(?:feat|ft|featuring)\b\.?[^)\]]*[\)\]]|\s+(?:feat\.|ft\.|featuring\s).*$", re.I)
# The same recording under another label. Live, demo, acoustic and remix are other recordings and stay in the key.
_SAME_RECORDING = (r"(?:\d{4}\s+)?(?:digital(?:ly)?\s+)?re-?master(?:ed)?(?:\s+(?:version|edition))?(?:\s+\d{4})?"
                   r"|explicit|clean|album version|single|ep|bonus track")
_TITLE_LABEL = re.compile(rf"\s*[\(\[]\s*(?:{_SAME_RECORDING})\s*[\)\]]|\s+-\s+(?:{_SAME_RECORDING})\s*$", re.I)
_EDITION = (r"[^)\]]*\b(?:edition|deluxe|expanded|re-?master(?:ed)?|re-?issue|bonus|explicit|anniversary|digipak"
            r"|limited|version)\b[^)\]]*")
_ALBUM_LABEL = re.compile(
    rf"\s*[\(\[](?![^)\]]*\b(?:remix(?:ed)?|live|demos?|acoustic|orchestral|instrumental)\b){_EDITION}[\)\]]|\s*[\(\[,]?\s*\b(?:cd|dis[ck])\s*\.?\s*\d+\s*[\)\]]?\s*$"
    r"|\s+-\s+(?:single|ep|(?:\d{4}\s+)?re-?master(?:ed)?)\s*$", re.I)

_INSTRUMENTAL_NOTE = re.compile(r"\s*[(\[]\s*instrumental(?:\s+version)?\s*[)\]]\s*$", re.I)
_OTHER_RECORDING = re.compile(
    r"\b(?:remix(?:ed|es)?|live|demos?|acoustic|orchestral|instrumentals?|unplugged|karaoke|концерт\w*|акустик\w*)\b", re.I)
# A later edition named by its year: "(2025 Remixed & Remastered)", " - 2011 Remaster".
_YEAR_EDITION = re.compile(
    r"\s*(?:[\(\[]|\s-\s)\s*((?:19|20)\d\d)\s+(?:re-?mix(?:ed)?|re-?master(?:ed)?|re-?record(?:ed|ing)?|mix|version|edition)"
    r"\b[^)\]]*[\)\]]?\s*$", re.I)
_NUMBERS = {word: str(number) for number, words in enumerate((
    "one i", "two ii", "three iii", "four iv", "five v", "six vi", "seven vii", "eight viii", "nine ix", "ten x"), 1)
    for word in words.split()}
# What some players put before a title: "07. ", "VIII. ".
_TITLE_NUMBER = re.compile(r"^\s*(?:\d{1,3}\s*[.\-)]|[IVXLC]+\.)\s*(?=\S)")
_TITLE_NOTE = re.compile(r"\s*[(\[][^()\[\]]*[)\]]\s*$")
_SHORT_WORDS = {"pt": "part", "pts": "parts", "vol": "volume"}


@dataclass(frozen=True)
class LocalSong:
    """A library song under its corrected names. `tag_title` and `tag_album` are the file's names where a
    correction differs: plays were sent under those before it."""
    id: int
    album_id: int | None
    artists: tuple[str, ...]
    title: str
    album: str = ""
    disc: int | None = None
    number: int | None = None
    duration: float | None = None
    mbid: str = ""
    tag_title: str = ""
    tag_album: str = ""
    # The year this copy of the album came out.
    year: int | None = None
    # What the file sounds like (audio_fingerprint), once that was worked out.
    fingerprint: bytes = field(default=b"", compare=False, repr=False)


@dataclass(frozen=True)
class Play:
    timestamp: int
    artist: str
    title: str
    album: str = ""
    mbid: str = ""


@dataclass(frozen=True)
class Match:
    """`evidence` says what decided: mbid, album, only_song, neighbours, length, full_title (the other
    songs carry a label the play lacks), album_order (played in the album's order, each as long as its song) or
    repeated_song (a library song played from a compilation, single or reissue the library lacks) or foobar (a
    foobar2000 play settled a play the history left undecided). A match without a song
    says why: other_album, ambiguous or not_in_library."""
    evidence: str
    song_id: int | None = None
    album_id: int | None = None
    candidates: tuple[int, ...] = ()


@dataclass(frozen=True)
class SongPlays:
    """A song's plays: `exact` ones the history places, and its `estimated` share of undecided ones."""
    exact: int = 0
    estimated: int = 0

    @property
    def total(self) -> int:
        return self.exact + self.estimated


def name_key(value: object) -> str:
    """One spelling for a name: case, accents, punctuation, "&" and Cyrillic aside; other scripts stay."""
    text = unicodedata.normalize("NFKC", str(value or "")).replace("&", " and ").replace("'", "").replace("’", "")
    folded = (text if text.isascii() else unicodedata.normalize("NFKD", transliterate_cyrillic(text))).casefold()
    words = "".join(
        " " if not (char.isalnum() or unicodedata.combining(char)) else char
        for char in folded if not "\u0300" <= char <= "\u036f"
    ).split()
    # A name made only of symbols ("?") is still a name.
    return " ".join(words) or "".join(str(value or "").split())


@lru_cache(maxsize=262144)
def artist_key(value: object) -> str:
    key = name_key(value)
    return key.removeprefix("the ") or key


@lru_cache(maxsize=262144)
def title_key(value: object) -> str:
    text = str(value or "")
    return name_key(_TITLE_LABEL.sub("", _FEATURED.sub("", text)).strip() or text)


def _song_title_key(song: "LocalSong") -> str:
    """The song's title key. A corrected title that lost what the file says about the recording ("instrumental
    version", "live") gives way to the file's title: those are other recordings and keep their own plays."""
    if song.tag_title and _OTHER_RECORDING.search(song.tag_title) and not _OTHER_RECORDING.search(song.title):
        return title_key(song.tag_title)
    return title_key(song.title)


@lru_cache(maxsize=65536)
def album_key(value: object) -> str:
    text = str(value or "")
    previous = None
    stripped = text
    while stripped != previous:
        previous, stripped = stripped, _ALBUM_LABEL.sub("", stripped)
    return name_key(stripped.strip() or text)


def _spelled_alike(left: str, right: str) -> bool:
    """Whether two keys are one name with a typo or another way to write its numbers. Other numbers, other name."""
    left_words, right_words = ([_NUMBERS.get(word, _SHORT_WORDS.get(word, word)) for word in key.split()]
                               for key in (left, right))
    if [word for word in left_words if word.isdigit()] != [word for word in right_words if word.isdigit()]:
        return False
    matcher = SequenceMatcher(None, " ".join(left_words), " ".join(right_words), autojunk=False)
    return matcher.real_quick_ratio() >= SAME_SPELLING and matcher.quick_ratio() >= SAME_SPELLING \
        and matcher.ratio() >= SAME_SPELLING


@lru_cache(maxsize=262144)
def _other_title_keys(title: str) -> tuple[str, ...]:
    """Keys of a title's parts in each script, and of its kana in Latin letters. Latin keys have short vowels."""
    parts = script_parts(title)
    whole = _TITLE_NOTE.sub("", title).strip()
    named = [] if _OTHER_RECORDING.search(title) else [whole] if whole else []
    # "Suite, Part 3: Song" is also "Song".
    named += [name.rpartition(": ")[2] for name in (title, *named) if ": " in name]
    keys = [title_key(name) for name in named if name != title]
    keys += [title_key(part) for part in parts]
    keys += [short_vowels(key) for key in (*keys, title_key(title)) if key.isascii()]
    keys += [kana_as_latin(part) for part in (parts[1:] or (title,)) if not part.isascii()]
    return tuple(dict.fromkeys(key for key in keys if key))


def _reading(name: str, known: Callable[[str], bool]) -> str:
    """A garbled name as something known, else its likeliest reading. A sound or known name stays as it is."""
    readings = repaired_names(name)
    if not readings or known(name):
        return name
    return next((reading for reading in readings if known(reading)), readings[0])


def _fitting_streaks(lengths: Sequence[int], durations: Sequence[float | None]) -> Iterable[tuple[int, int, int]]:
    """Where `IN_ORDER_SONGS` or more lengths in a row fit durations in a row: both places and how many. Lengths all
    alike fit anything and do not count."""
    def fits(at: int, place: int) -> bool:
        duration = durations[place]
        return duration is not None and abs(duration - lengths[at]) <= IN_ORDER_SECONDS

    for at in range(len(lengths)):
        for place in range(len(durations)):
            if not fits(at, place) or (at and place and fits(at - 1, place - 1)):
                continue
            count = 1
            while at + count < len(lengths) and place + count < len(durations) and fits(at + count, place + count):
                count += 1
            streak = lengths[at:at + count]
            if count >= IN_ORDER_SONGS and max(streak) - min(streak) >= IN_ORDER_SPREAD_SECONDS:
                yield at, place, count


def _is_shortened(sent: str, held: str) -> bool:
    """Whether an album was sent by the beginning of its name ("Passion", "Passion: Music for a Film"), and not of its
    live album, remix or another volume. A longer name than the library's is another release ("at the BBC")."""
    rest = held.removeprefix(sent + " ") if held.startswith(sent + " ") else ""
    return bool(rest) and not _OTHER_RECORDING.search(rest) and not any(
        word.isdigit() or word in _NUMBERS or word in ("part", "parts", "pt", "vol", "volume", "ii", "iii", "iv", "v")
        for word in rest.split())


def _share_a_title_word(left: str, right: str) -> bool:
    words = [{word for word in title_key(title).split() if len(word) >= 4} for title in (left, right)]
    return bool(words[0] & words[1])


def _share_a_word(left: str, right: str) -> bool:
    """Whether two names share a long word, in any case form ("Nalich", "Nalicha")."""
    return any(len(word) >= 5 and len(other) >= 5 and (word.startswith(other) or other.startswith(word))
               for word in left.split() for other in right.split())


class PlayMatcher:
    def __init__(self, songs: Iterable[LocalSong]):
        self._songs = {song.id: song for song in songs}
        self._by_name: dict[tuple[str, str], list[LocalSong]] = defaultdict(list)
        self._by_part: dict[tuple[str, str], list[LocalSong]] = defaultdict(list)
        self._artist_albums: dict[str, set[int]] = defaultdict(set)
        self._by_mbid: dict[str, list[LocalSong]] = defaultdict(list)
        self._on_albums: dict[tuple[str, str], list[LocalSong]] = defaultdict(list)
        self._title_uses: Counter[tuple[int | None, str]] = Counter()
        # Each song's album, corrected name first.
        self._album_keys = {song.id: tuple(dict.fromkeys(album_key(name) for name in (song.album, song.tag_album) if name))
                            for song in self._songs.values()}
        for song in sorted(self._songs.values(), key=lambda item: item.id):
            title = _song_title_key(song)
            self._title_uses[song.album_id, title] += 1
            for artist in dict.fromkeys(artist_key(name) for name in song.artists if name):
                if song.album_id is not None:
                    self._artist_albums[artist].add(song.album_id)
                for name in dict.fromkeys((title, title_key(song.tag_title or song.title))):
                    self._by_name[artist, name].append(song)
                for name in _other_title_keys(song.title):
                    self._by_part[artist, name].append(song)
            if song.mbid:
                self._by_mbid[song.mbid.casefold()].append(song)
            for album in self._album_keys[song.id]:
                for name in dict.fromkeys((title, title_key(song.tag_title or song.title))):
                    self._on_albums[album, name].append(song)
        # Albums stored twice, as a second copy or another edition: some track number is taken twice.
        places = Counter((song.album_id, song.disc or 1, song.number) for song in self._songs.values()
                         if song.album_id is not None and song.number)
        self._doubled_albums = {album_id for (album_id, _disc, _number), count in places.items() if count > 1}
        self._album_songs: dict[int, list[LocalSong]] = defaultdict(list)
        for song in self._songs.values():
            if song.album_id is not None:
                self._album_songs[song.album_id].append(song)
        self._editions: dict[tuple[int, int], bool] = {}
        self._year_editions: set[int | None] = set()
        self._sound_verdicts: dict[tuple[int, int], bool | None] = {}
        self._recordings = self._group_copies()
        self._known_albums = {name for names in self._album_keys.values() for name in names}
        self._as_written: dict[tuple[str, str, str], tuple[str, str, str]] = {}
        self._by_order: dict[tuple[str, str, str], LocalSong] = {}
        # Answers per names sent, until more is learned: a history repeats its songs many times.
        self._by_names: dict[tuple[str, str, str, str, int], tuple[Match, list[LocalSong]]] = {}
        self._other_names: dict[str, tuple[str, ...]] = {}
        self._album_names: dict[tuple[str, str], str] = {}
        self._repeating_albums: set[tuple[str, str]] = set()
        self._heard_lengths: dict[tuple[str, str, str], list[int]] = {}
        self._heard_titles: dict[tuple[str, str], list[int]] = {}
        self._titles: dict[str, list[str]] = defaultdict(list)
        self._title_artists: dict[str, list[str]] = defaultdict(list)
        for artist, title in self._by_name:
            self._titles[artist].append(title)
            self._title_artists[title].append(artist)
        self._similar_titles: dict[tuple[str, str], list[LocalSong]] = {}
        self._rewritten_titles: dict[tuple[str, str], list[LocalSong]] = {}
        self._copies: dict[int, list[LocalSong]] = defaultdict(list)
        for song_id, recording in self._recordings.items():
            self._copies[recording].append(self._songs[song_id])

    def candidates(self, artist: str, title: str) -> list[LocalSong]:
        return self._by_name.get((artist_key(artist), title_key(title)), [])

    def as_written(self, play: Play) -> Play:
        """The play with garbled names repaired: to what the library has, else to the likeliest reading."""
        sent = play.artist, play.title, play.album
        if all(name.isascii() for name in sent):
            return play
        if sent not in self._as_written:
            artist = _reading(play.artist, lambda name: artist_key(name) in self._titles)
            self._as_written[sent] = (
                artist, _reading(play.title, lambda name: bool(self.candidates(artist, name))),
                _reading(play.album, lambda name: album_key(name) in self._known_albums))
        artist, title, album = self._as_written[sent]
        return play if (artist, title, album) == sent else replace(play, artist=artist, title=title, album=album)

    def learn_names(self, plays: Sequence[Play]) -> None:
        """Learn from the whole history how it names the library's artists, albums and songs, before matching it."""
        plays = [self.as_written(play) for play in plays]
        self._learn_year_editions(plays)
        self.learn_artist_names(plays)
        self._learn_album_names(plays)
        self._by_names = {}
        self._learn_album_orders(plays)
        self._by_names = {}

    def _learn_year_editions(self, plays: Sequence[Play]) -> None:
        """Albums the history names as a remix or remaster of a year: played apart from the album's other copy,
        so they keep their own plays instead of sharing the count as one recording."""
        named = {song.album_id for song in map(self._of_year_edition, {
            replace(play, timestamp=0) for play in plays if _YEAR_EDITION.search(play.album)
            or _YEAR_EDITION.search(play.title)}) if song is not None}
        if named == self._year_editions:
            return
        self._year_editions, self._editions = named, {}
        self._recordings = self._group_copies()
        self._copies = defaultdict(list)
        for song_id, recording in self._recordings.items():
            self._copies[recording].append(self._songs[song_id])

    def _learn_album_orders(self, plays: Sequence[Play]) -> None:
        """Songs sent under names nothing else explains, such as translated titles: played in an album's order,
        each as long as the song in its place."""
        self._by_order = {}
        votes: dict[tuple[str, str, str], Counter[int]] = defaultdict(Counter)
        run: list[Play] = []
        for index, play in enumerate(plays):
            run.append(play)
            following = plays[index + 1] if index + 1 < len(plays) else None
            if following is None or following.artist != play.artist or following.album != play.album \
                    or not 0 < following.timestamp - play.timestamp <= SESSION_GAP_SECONDS:
                if len(run) > IN_ORDER_SONGS:
                    self._vote_by_order(plays, index + 1 - len(run), run, votes)
                run = []
        for sent, songs in votes.items():
            (song_id, count), *others = songs.most_common(2)
            if not others or others[0][1] < count:
                self._by_order[sent] = self._songs[song_id]

    def _known_length(self, play: Play) -> float | None:
        """How long the played song is, when its names place it."""
        song_id = self._match_by_name(play)[0].song_id
        return self._songs[song_id].duration if song_id is not None else None

    def _stamped_at_end(self, plays: Sequence[Play], first: int, last: int) -> bool | None:
        """Whether plays around here are stamped when their song ended: the wait before a play, not after it, is as
        long as its song. None when nothing around tells."""
        begun = ended = 0
        for index in range(max(0, first - STAMP_NEIGHBOURS), min(len(plays) - 1, last + STAMP_NEIGHBOURS)):
            wait = plays[index + 1].timestamp - plays[index].timestamp
            if not 0 < wait <= SESSION_GAP_SECONDS:
                continue
            fits = [length is not None and abs(length - wait) <= IN_ORDER_SECONDS
                    for length in map(self._known_length, plays[index:index + 2])]
            begun += fits == [True, False]
            ended += fits == [False, True]
        return None if begun == ended else ended > begun

    def _vote_by_order(self, plays: Sequence[Play], first: int, run: Sequence[Play],
                       votes: dict[tuple[str, str, str], Counter[int]]) -> None:
        if sum(self._match_by_name(play)[0].evidence in ("not_in_library", "other_album") for play in run) < IN_ORDER_SONGS:
            return
        at_end = self._stamped_at_end(plays, first, first + len(run))
        if at_end is None:
            return
        # Each length belongs to the play of the same place here.
        played = run[at_end:]
        artist, album = artist_key(run[0].artist), album_key(run[0].album)
        lengths = [following.timestamp - play.timestamp for play, following in zip(run, run[1:])]
        names = artist, *self._other_names.get(artist, ())
        for album_id in set().union(*(self._artist_albums.get(name, ()) for name in names)):
            in_place = {(song.disc or 1, song.number): song for song in self._album_songs[album_id] if song.number}
            songs = [in_place[place] for place in sorted(in_place)]
            for start, place, count in _fitting_streaks(lengths, [song.duration for song in songs]):
                # When the listening stopped after a streak, its last play has no length of its own but is the next song.
                if start + count == len(lengths) < len(played) and place + count < len(songs):
                    count += 1
                for step in range(count):
                    sent, song = played[start + step].title, songs[place + step]
                    # Order and length alone name a song written in another alphabet; in the same one, a title
                    # sharing no word with the song's is another song.
                    if sent.isascii() != song.title.isascii() or _share_a_title_word(sent, song.title):
                        votes[artist, album, title_key(sent)][song.id] += 1

    def _learn_album_names(self, plays: Sequence[Play]) -> None:
        """Albums the history spells differently, and albums the library lacks that only repeat its songs."""
        sent: dict[tuple[str, str], set[str]] = defaultdict(set)
        spelled: dict[tuple[str, str], str] = {}
        for play in plays:
            if play.album:
                album = artist_key(play.artist), album_key(play.album)
                sent[album].add(title_key(play.title))
                spelled[album] = play.album
        self._album_names, self._repeating_albums, self._heard_lengths = {}, set(), defaultdict(list)
        for (artist, album), titles in sent.items():
            held: dict[str, set[str]] = defaultdict(set)
            repeated = set()
            for title in titles:
                for song in self._songs_named(artist, title):
                    for name in self._album_keys[song.id]:
                        held[name].add(title)
                    if not self._is_other_recording(song):
                        repeated.add(title)
            if album in held:
                continue
            alike = [name for name in held if (_spelled_alike(album, name) or _is_shortened(album, name))
                     and 2 * len(held[name]) >= len(titles)]
            if alike:
                self._album_names[artist, album] = max(alike, key=lambda name: len(held[name]))
            # One shared title may be another song of that name ("Overture"), unless the album is that song's single.
            elif not _OTHER_RECORDING.search(spelled[artist, album]) and (
                    len(repeated) >= 2 and 2 * len(repeated) >= len(titles) or titles == repeated == {album}):
                self._repeating_albums.add((artist, album))
        self._heard_titles = defaultdict(list)
        for play, following in zip(plays, plays[1:]):
            album = artist_key(play.artist), album_key(play.album)
            heard = following.timestamp - play.timestamp
            if not 0 < heard <= SESSION_GAP_SECONDS:
                continue
            if album in self._repeating_albums:
                self._heard_lengths[(*album, title_key(play.title))].append(heard)
            if title_key(play.title) not in self._titles.get(album[0], ()):
                self._heard_titles[album[0], title_key(play.title)].append(heard)

    def _heard_as_long(self, sent: tuple[str, str, str], song: LocalSong) -> bool:
        """Whether some play lasted as long as the song. Unknown lengths say nothing against it."""
        heard = self._heard_lengths.get(sent)
        return not heard or not song.duration or any(
            abs(song.duration - length) <= HEARD_LENGTH_SECONDS for length in heard)

    @staticmethod
    def _is_other_recording(song: LocalSong) -> bool:
        return bool(_OTHER_RECORDING.search(song.album) or _OTHER_RECORDING.search(song.title))

    def _songs_named(self, artist: str, title: str) -> list[LocalSong]:
        found = {song.id: song for name in (artist, *self._other_names.get(artist, ()))
                 for song in self._by_name.get((name, title), ())}
        return [found[song_id] for song_id in sorted(found)]

    def _with_similar_title(self, artist: str, title: str) -> list[LocalSong]:
        """The artist's songs whose title is this one with a typo, when only one title is that close."""
        wanted = artist_key(artist), title_key(title)
        if wanted not in self._similar_titles:
            titles = {held for name in (wanted[0], *self._other_names.get(wanted[0], ()))
                      for held in self._titles.get(name, ()) if _spelled_alike(wanted[1], held)}
            self._similar_titles[wanted] = self._songs_named(wanted[0], titles.pop()) if len(titles) == 1 else []
        return self._similar_titles[wanted]

    def _alike_on_album(self, play: Play) -> list[LocalSong]:
        """The one song of the album the play names whose title is loosely this one: the album vouches for it.
        "(Instrumental)" on a piece the album holds once says how it sounds, not that it is another recording."""
        title = _INSTRUMENTAL_NOTE.sub("", play.title).strip()
        if not title or _OTHER_RECORDING.search(title):
            return []
        artist, wanted = artist_key(play.artist), title_key(title)
        album = album_key(play.album)
        album = self._album_names.get((artist, album), album)
        numbers = [word for word in wanted.split() if word.isdigit()]
        found: dict[int, LocalSong] = {}
        for name in (artist, *self._other_names.get(artist, ())):
            named = [*self._by_name.get((name, wanted), ()), *self._by_part.get((name, wanted), ())]
            for held in () if named else self._titles.get(name, ()):
                if [word for word in held.split() if word.isdigit()] != numbers:
                    continue
                if min(len(wanted), len(held)) < LOOSE_TITLE_LENGTH:
                    continue
                inside = f" {wanted} " in f" {held} " or f" {held} " in f" {wanted} "
                if inside or SequenceMatcher(None, wanted, held, autojunk=False).ratio() >= LOOSE_SPELLING:
                    named += self._by_name.get((name, held), ())
            found.update((song.id, song) for song in named
                         if album in self._album_keys[song.id] and not self._is_other_recording(song))
        songs = [found[song_id] for song_id in sorted(found)]
        return songs if len(self._distinct(songs)) == 1 else []

    def _inside_and_as_long(self, play: Play) -> list[LocalSong]:
        """The artist's one song whose title is inside this one, or holds it, when the plays lasted as long as it:
        no album vouches, so the length must."""
        if _OTHER_RECORDING.search(play.title):
            return []
        artist, wanted = artist_key(play.artist), title_key(play.title)
        heard = self._heard_titles.get((artist, wanted), ())
        found: dict[int, LocalSong] = {}
        for name in (artist, *self._other_names.get(artist, ())):
            for held in self._titles.get(name, ()):
                short, long = sorted((wanted, held), key=len)
                if len(short) >= LOOSE_TITLE_LENGTH and " " in short and f" {short} " in f" {long} ":
                    found.update((song.id, song) for song in self._by_name[name, held]
                                 if not self._is_other_recording(song))
        songs = [found[song_id] for song_id in sorted(found)]
        if len({_song_title_key(song) for song in songs}) != 1 or len(heard) < HEARD_PLAYS:
            return []
        # Several copies of that one title (an album's and a loose one): those as long as the plays.
        songs = [song for song in songs if song.duration and 2 * sum(
            abs(song.duration - length) <= HEARD_LENGTH_SECONDS for length in heard) >= len(heard)]
        return self._distinct(songs)

    def _with_rewritten_title(self, artist: str, title: str) -> list[LocalSong]:
        """The artist's songs whose title this is with a number, the artist or another script beside it, or cut off."""
        wanted = artist_key(artist), title_key(title)
        if wanted not in self._rewritten_titles:
            self._rewritten_titles[wanted] = self._find_rewritten_title(wanted[0], artist, title)
        return self._rewritten_titles[wanted]

    def _find_rewritten_title(self, key: str, artist: str, title: str) -> list[LocalSong]:
        names = (key, *self._other_names.get(key, ()))
        plain = _TITLE_NUMBER.sub("", title)
        before, dash, after = plain.partition(" - ")
        if dash and artist_key(before) in names:
            plain = after
        # A medley sent with all its parts: "Song: First Part/Second Part".
        medley = [plain.partition(":")[0]] if "/" in plain.partition(":")[2] else []
        for wanted in dict.fromkeys((title_key(plain), *_other_title_keys(plain), *map(title_key, medley))):
            found = {song.id: song for name in names
                     for song in (*self._by_name.get((name, wanted), ()), *self._by_part.get((name, wanted), ()))}
            if found:
                return [found[song_id] for song_id in sorted(found)]
        if len(title.rstrip(". …")) < CUT_TITLE_LENGTH:
            return []
        cut = name_key(title)
        longer = {held for name in names for held in self._titles.get(name, ()) if held.startswith(cut)}
        return self._songs_named(key, longer.pop()) if len(longer) == 1 else []

    def learn_artist_names(self, plays: Iterable[Play]) -> dict[str, tuple[str, ...]]:
        """Which library artists the plays' artists are under other names: another alphabet, a joint credit or a
        band's full name. Judged by songs the library has on the same album under that other artist only, or for an
        artist the library lacks, by the titles of one whose name shares a word."""
        plays = list(plays)
        holders: dict[tuple[str, str], set[str]] = defaultdict(set)
        for (artist, title), songs in self._by_name.items():
            for song in songs:
                for name in self._album_keys[song.id]:
                    holders[name, title].add(artist)
        unplaced: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for play in plays:
            artist, song = artist_key(play.artist), (album_key(play.album), title_key(play.title))
            if play.album and artist not in holders.get(song, ()):
                unplaced[artist].add(song)
        self._other_names, self._similar_titles, self._rewritten_titles, self._by_names = {}, {}, {}, {}
        for artist, songs in unplaced.items():
            shared = Counter(holder for song in songs for holder in holders.get(song, ()))
            names = tuple(name for name, count in shared.most_common()
                          if count >= SAME_ARTIST_SONGS and count >= len(songs) * SAME_ARTIST_PART)
            if names:
                self._other_names[artist] = names
        titles: dict[str, set[str]] = defaultdict(set)
        for play in plays:
            artist = artist_key(play.artist)
            if artist not in self._titles and artist not in self._other_names:
                titles[artist].add(title_key(play.title))
        for artist, sent in titles.items():
            shared = Counter(holder for title in sent for holder in self._title_artists.get(title, ())
                             if _share_a_word(artist, holder))
            names = tuple(name for name, count in shared.most_common()
                          if count >= SAME_ARTIST_SONGS and count >= len(sent) * SAME_ARTIST_PART)
            if names:
                self._other_names[artist] = names
        return self._other_names

    def _under_other_names(self, artist: str, title: str) -> list[LocalSong]:
        found = {song.id: song for name in self._other_names.get(artist_key(artist), ())
                 for song in self._by_name.get((name, title_key(title)), [])}
        return [found[song_id] for song_id in sorted(found)]

    def recording(self, song_id: int) -> int:
        """The recording a song is a copy of. Artist and album totals add up recordings, not songs."""
        return self._recordings[song_id]

    def _distinct(self, songs: Sequence[LocalSong]) -> list[LocalSong]:
        """The songs that are really different: the first of several copies stands for them."""
        kept: list[LocalSong] = []
        for song in songs:
            if not any(self._same_song(song, other) for other in kept):
                kept.append(song)
        return kept

    def _group_copies(self) -> dict[int, int]:
        """Each song's recording, named by its earliest copy."""
        earliest: dict[int, int] = {}
        for songs in self._by_name.values():
            kept: list[LocalSong] = []
            for song in songs:
                copy = next((other for other in kept if self._same_song(song, other)), None)
                if copy is None:
                    kept.append(song)
                else:
                    earliest[song.id] = copy.id
        recordings: dict[int, int] = {}
        # Copies point at lower ids only, so each one's target is already resolved.
        for song_id in sorted(self._songs):
            first = earliest.get(song_id, song_id)
            recordings[song_id] = recordings.get(first, first)
        return recordings

    def _same_song(self, song: LocalSong, other: LocalSong) -> bool:
        if (song.album_id in self._year_editions) != (other.album_id in self._year_editions):
            return False
        # MusicBrainz's word first, then the sound, then titles, places and lengths.
        elsewhere = self._album_keys[song.id][:1] != self._album_keys[other.id][:1]
        if song.mbid and other.mbid:
            if song.mbid.casefold() == other.mbid.casefold():
                return bool(song.album)
            if elsewhere:
                # MusicBrainz keeps them as two recordings: a remix, a new take, the live one.
                return False
        sounds_same = self._sounds_same(song, other)
        if sounds_same is not None:
            return sounds_same
        if not song.album:
            return False
        if elsewhere:
            # On another album (a compilation, a single): the same recording when it is exactly as long. Another
            # take of the title, live or recorded anew, differs by more.
            return bool(other.album and song.duration and other.duration
                        and abs(song.duration - other.duration) <= SAME_RECORDING_ELSEWHERE_SECONDS)
        alike = not (song.duration and other.duration) or abs(song.duration - other.duration) < SAME_RECORDING_SECONDS
        if (song.disc or 1, song.number) == (other.disc or 1, other.number) and song.number:
            return alike or (_song_title_key(song) == _song_title_key(other)
                             and self._are_editions(song.album_id, other.album_id))
        if not (alike and song.duration and other.duration):
            return False
        # Another edition numbers its songs anew. Within one album that needs the album stored twice; between two,
        # a title either of them uses twice cannot be paired.
        if song.album_id == other.album_id:
            return song.album_id in self._doubled_albums
        title = _song_title_key(song)
        return self._title_uses[song.album_id, title] == self._title_uses[other.album_id, title] == 1

    def _sounds_same(self, song: LocalSong, other: LocalSong) -> bool | None:
        """Whether the two files hold one recording by their sound; None while that is not known."""
        if not song.fingerprint or not other.fingerprint or (
                song.duration and other.duration and abs(song.duration - other.duration) > SAME_SOUND_SECONDS):
            return None
        pair = min(song.id, other.id), max(song.id, other.id)
        if pair not in self._sound_verdicts:
            self._sound_verdicts[pair] = same_recording(song.fingerprint, other.fingerprint)
        return self._sound_verdicts[pair]

    def songs_to_compare(self) -> list[int]:
        """The songs whose sound can decide something: several of one artist's share a title, and MusicBrainz does
        not know every one of them."""
        return sorted({song.id for songs in self._by_name.values()
                       if len(songs) > 1 and not all(song.mbid for song in songs) for song in songs})

    def _are_editions(self, album_id: int | None, other_id: int | None) -> bool:
        """Whether two copies of an album, or one stored twice, hold the same recordings: most songs are as long.
        A few may be cut or extended. An album recorded anew differs in most of them."""
        if album_id is None or other_id is None:
            return False
        pair = min(album_id, other_id), max(album_id, other_id)
        if pair not in self._editions:
            places: dict[tuple[int, int | None, str], list[float]] = defaultdict(list)
            for held in {pair[0], pair[1]}:
                for song in self._album_songs[held]:
                    if song.number and song.duration:
                        places[song.disc or 1, song.number, _song_title_key(song)].append(song.duration)
            differences = [max(lengths) - min(lengths) for lengths in places.values() if len(lengths) > 1]
            same = sum(difference <= SAME_EDITION_SECONDS for difference in differences)
            self._editions[pair] = same > 1 and same >= len(differences) * SAME_EDITION_PART
        return self._editions[pair]

    def match_plays(self, plays: Sequence[Play]) -> list[Match]:
        """One match per play, in the order given. `plays` must be ordered by time."""
        plays = [self.as_written(play) for play in plays]
        matches: list[Match] = []
        open_songs: dict[int, list[LocalSong]] = {}
        for index, play in enumerate(plays):
            match, left = self._match_by_name(play)
            matches.append(match)
            if left:
                open_songs[index] = left
        # A play placed by its neighbours can place the one beside it: forwards, then backwards.
        for order in (sorted(open_songs), sorted(open_songs, reverse=True)):
            for index in order:
                if index in open_songs:
                    song = self._by_neighbours(plays, matches, index, open_songs[index])
                    if song is not None:
                        matches[index] = self._placed(song, "neighbours", open_songs.pop(index))
        for index, left in open_songs.items():
            song = self._by_length(plays, index, left)
            if song is not None:
                matches[index] = self._placed(song, "length", left)
                continue
            # Within one album, a label the play lacks ("alternate mix") speaks for the song without one.
            in_full = [song for song in left if _song_title_key(song) == title_key(plays[index].title)] \
                if len({self._album_keys[song.id][:1] for song in left}) == 1 else []
            if len(in_full) == 1:
                matches[index] = self._placed(in_full[0], "full_title", left)
            elif in_full:
                matches[index] = self._unplaced("ambiguous", in_full)
        return matches

    def count_plays(self, matches: Iterable[Match]) -> dict[int, SongPlays]:
        """Every song's plays, with undecided plays divided between the songs they could be. Copies of one
        recording carry the same plays, so totals must count each `recording` once."""
        placed: Counter[int] = Counter()
        undecided: Counter[tuple[int, ...]] = Counter()
        for match in matches:
            if match.song_id is not None:
                placed[self._recordings[match.song_id]] += 1
            elif match.evidence == "ambiguous":
                undecided[match.candidates] += 1
        album_songs: dict[int | None, list[int]] = defaultdict(list)
        for song in self._songs.values():
            album_songs[song.album_id].append(song.id)
        exact = Counter({song_id: placed[recording] for song_id, recording in self._recordings.items()
                         if recording in placed})
        estimated: Counter[int] = Counter()
        for song_ids, plays in undecided.items():
            for song_id, share in self._divide(plays, song_ids, exact, album_songs).items():
                estimated[self._recordings[song_id]] += share
        return {song_id: SongPlays(placed[recording], estimated[recording])
                for song_id, recording in self._recordings.items() if placed[recording] or estimated[recording]}

    def _divide(self, plays: int, song_ids: Sequence[int], exact: Counter[int],
                album_songs: dict[int | None, list[int]]) -> dict[int, int]:
        """An album's part follows how often the listener plays its other songs. Within one album, the title's
        own placed plays decide. Only without any of these are the parts equal."""
        by_album: dict[int | None, list[int]] = defaultdict(list)
        for song_id in song_ids:
            by_album[self._songs[song_id].album_id].append(song_id)
        weights = {}
        for album_id, own in by_album.items():
            others = [song_id for song_id in album_songs[album_id] if song_id not in own]
            weights[album_id] = sum(exact[song_id] for song_id in others) / len(others) if others else 0.0
        shares: dict[int, int] = {}
        for album_id, part in _whole_shares(plays, weights).items():
            shares.update(_whole_shares(part, {song_id: exact[song_id] for song_id in by_album[album_id]}))
        return shares

    def loved_songs(self, artist: str, title: str) -> tuple[int, ...]:
        """The songs a Last.fm love marks. It names no album, so it is every song of that artist and title."""
        play = self.as_written(Play(0, artist, title))
        named = {song.id for song in (*self.candidates(play.artist, play.title),
                                      *self._under_other_names(play.artist, play.title))}
        return tuple(sorted(named or {song.id for song in self._with_similar_title(play.artist, play.title)
                                      or self._with_rewritten_title(play.artist, play.title)}))

    def _match_by_name(self, play: Play) -> tuple[Match, list[LocalSong]]:
        """The match by name, and the songs still to choose from when the names leave several."""
        # The year too: a play is never of a copy that came out later.
        names = play.artist, play.title, play.album, play.mbid, time.gmtime(play.timestamp).tm_year
        if names not in self._by_names:
            self._by_names[names] = self._find_by_name(play)
        return self._by_names[names]

    def _find_by_name(self, play: Play) -> tuple[Match, list[LocalSong]]:
        if play.mbid:
            exact = self._distinct(self._by_mbid.get(play.mbid.casefold(), []))
            if len(exact) == 1:
                return self._placed(exact[0], "mbid", exact), []
        of_year = self._of_year_edition(play)
        if of_year is not None:
            return self._placed(of_year, "album", [of_year]), []
        match, left = self._match_named(play, self.candidates(play.artist, play.title))
        if match.evidence in ("not_in_library", "other_album"):
            other, other_left = self._match_named(play, self._under_other_names(play.artist, play.title))
            if match.evidence == "not_in_library" or other.evidence not in ("not_in_library", "other_album"):
                match, left = other, other_left
        if match.evidence in ("not_in_library", "other_album"):
            in_order = self._by_order.get((artist_key(play.artist), album_key(play.album), title_key(play.title)))
            if in_order is not None:
                return self._placed(in_order, "album_order", [in_order]), []
        if match.evidence == "not_in_library":
            match, left = self._match_named(play, self._with_similar_title(play.artist, play.title)
                                            or self._with_rewritten_title(play.artist, play.title))
            if match.evidence == "not_in_library" and play.album:
                match, left = self._match_named(play, self._alike_on_album(play))
            if match.evidence == "not_in_library":
                as_long = self._inside_and_as_long(play)
                if len(as_long) == 1:
                    return self._placed(as_long[0], "title_length", as_long), []
                if as_long:
                    return self._unplaced("ambiguous", as_long), []
            if match.evidence == "not_in_library" and play.album:
                # A soundtrack, a classical album or a collection: the library credits someone else for the song.
                on_album = self._on_albums.get((album_key(play.album), title_key(play.title)), [])
                # Two albums of that name (the film's and a cover of it): the one crediting this artist.
                credited = [song for song in on_album
                            if any(_share_a_word(artist_key(play.artist), artist_key(name)) for name in song.artists)]
                on_album = self._distinct(credited or on_album)
                if len(on_album) == 1 and len(album_key(play.album)) >= LOOSE_TITLE_LENGTH:
                    return self._placed(on_album[0], "album_title", on_album), []
            return match, left
        if match.evidence == "other_album" and len(match.candidates) == 1:
            # The artist's only song of this title is the one played, whatever the album is called there ("OST"
            # for the soundtrack, tracks cut to other lengths). A live, demo or remix release is another recording.
            song = self._songs[match.candidates[0]]
            if not _OTHER_RECORDING.search(play.album) or self._is_other_recording(song):
                return self._placed(song, "only_song", [song]), []
        return match, left

    def _of_year_edition(self, play: Play) -> LocalSong | None:
        """The song on the edition a play names by its year, when the library has that year's copy of the album."""
        in_title, in_album = _YEAR_EDITION.search(play.title), _YEAR_EDITION.search(play.album)
        if not (in_title or in_album):
            return None
        year = int((in_title or in_album).group(1))
        title = play.title[:in_title.start()] if in_title else play.title
        album = play.album[:in_album.start()] if in_album else play.album
        songs = [song for song in self.candidates(play.artist, title)
                 if song.year == year and (not album or album_key(album) in self._album_keys[song.id])]
        return songs[0] if len({song.album_id for song in songs}) == 1 and len(songs) == 1 else None

    def _match_named(self, play: Play, named: list[LocalSong]) -> tuple[Match, list[LocalSong]]:
        if not named:
            return Match("not_in_library"), []
        if play.album:
            sent = artist_key(play.artist), album_key(play.album)
            wanted = self._album_names.get(sent, sent[1])
            on_album = [song for song in named if wanted in self._album_keys[song.id]]
            # Of several editions, the one the play names in full.
            in_full = [song for song in on_album if name_key(play.album) in (name_key(song.album), name_key(song.tag_album))]
            # A copy of the album that came out after the play was not the one played.
            played_in = time.gmtime(play.timestamp).tm_year if play.timestamp else None
            in_time = [song for song in in_full or on_album if not (played_in and song.year and song.year > played_in)]
            on_album = self._distinct(in_time or in_full or on_album)
            repeats = [] if on_album or sent not in self._repeating_albums else [
                song for song in named if not self._is_other_recording(song)
                and self._heard_as_long((*sent, title_key(play.title)), song)]
            if repeats:
                songs = self._distinct(repeats)
                if len(songs) == 1:
                    return self._placed(songs[0], "repeated_song", songs), []
                return self._unplaced("ambiguous", songs), songs
            if not on_album:
                # Another album's song of the same name may be another recording; _find_by_name decides.
                return self._unplaced("other_album", self._distinct(named), album_known=False), []
            if len(on_album) == 1:
                return self._placed(on_album[0], "album", on_album), []
            return self._unplaced("ambiguous", on_album), on_album
        songs = self._distinct(named)
        if len(songs) == 1:
            return self._placed(songs[0], "only_song", songs), []
        return self._unplaced("ambiguous", songs), songs

    def _by_neighbours(self, plays: Sequence[Play], matches: Sequence[Match], index: int,
                       songs: list[LocalSong]) -> LocalSong | None:
        scores = dict.fromkeys((song.id for song in songs), 0)
        for step in (-1, 1):
            other = index + step
            if not 0 <= other < len(plays):
                continue
            if abs(plays[other].timestamp - plays[index].timestamp) > SESSION_GAP_SECONDS:
                continue
            beside = self._songs.get(matches[other].song_id or 0)
            if beside is None:
                continue
            # Any edition's order will do: a copy may be numbered differently.
            next_to = {(copy.album_id, copy.disc or 1, copy.number - step)
                       for copy in self._copies[self._recordings[beside.id]] if copy.number is not None}
            for song in songs:
                if any((copy.album_id, copy.disc or 1, copy.number) in next_to
                       for copy in self._copies[self._recordings[song.id]]):
                    scores[song.id] += 1
        return _clear_best(songs, scores)

    @staticmethod
    def _by_length(plays: Sequence[Play], index: int, songs: list[LocalSong]) -> LocalSong | None:
        if index + 1 >= len(plays) or any(not song.duration for song in songs):
            return None
        played = plays[index + 1].timestamp - plays[index].timestamp
        if not 0 < played <= SESSION_GAP_SECONDS:
            return None
        ranked = sorted(songs, key=lambda song: abs(song.duration - played))
        best, second = (abs(song.duration - played) for song in ranked[:2])
        if best <= LENGTH_TOLERANCE_SECONDS and second - best >= LENGTH_CLEAR_DIFFERENCE_SECONDS:
            return ranked[0]
        return None

    @staticmethod
    def _placed(song: LocalSong, evidence: str, songs: Sequence[LocalSong]) -> Match:
        return Match(evidence, song.id, song.album_id, tuple(item.id for item in songs))

    @staticmethod
    def _unplaced(evidence: str, songs: Sequence[LocalSong], *, album_known: bool = True) -> Match:
        albums = {song.album_id for song in songs}
        return Match(evidence, None, albums.pop() if album_known and len(albums) == 1 else None,
                     tuple(song.id for song in songs))


def _clear_best(songs: Sequence[LocalSong], scores: dict[int, int]) -> LocalSong | None:
    top = max(scores.values(), default=0)
    best = [song for song in songs if scores[song.id] == top]
    return best[0] if top and len(best) == 1 else None


def _whole_shares(total: int, weights: dict) -> dict:
    """`total` in whole parts by weight; what rounding leaves goes to the largest remainders."""
    weight_sum = sum(weights.values())
    if not weight_sum:
        weights, weight_sum = dict.fromkeys(weights, 1), len(weights)
    quotas = {key: total * weight / weight_sum for key, weight in weights.items()}
    shares = {key: int(quota) for key, quota in quotas.items()}
    by_remainder = sorted(quotas, key=lambda key: shares[key] - quotas[key])
    for key in by_remainder[:total - sum(shares.values())]:
        shares[key] += 1
    return shares
