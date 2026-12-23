"""Which local song an imported Last.fm play or love belongs to.

A play goes to the one song its evidence names. Plays of a title several songs share, where nothing names one,
are divided between those songs by estimate (`count_plays`), so the counts of different recordings add up to the
real total. Copies of one recording, on any edition of the album, all show that recording's count. Pure: the caller reads the songs and the plays, and stores the answers.
"""
from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache

from music_app.services.cover_provider_matching import transliterate_cyrillic

# Plays further apart than this belong to different sittings and say nothing about each other.
SESSION_GAP_SECONDS = 30 * 60
# Last.fm times a play's start, so the time to the next play is about the song's length.
LENGTH_TOLERANCE_SECONDS = 15
LENGTH_CLEAR_DIFFERENCE_SECONDS = 45
# Two copies of one recording differ by less than this.
SAME_RECORDING_SECONDS = 3
# An artist sent under another name is recognised by its songs: this many on the same albums, and this part of them.
SAME_ARTIST_SONGS = 3
SAME_ARTIST_PART = 1 / 3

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


@dataclass(frozen=True)
class LocalSong:
    id: int
    album_id: int | None
    artists: tuple[str, ...]
    title: str
    album: str = ""
    disc: int | None = None
    number: int | None = None
    duration: float | None = None
    mbid: str = ""


@dataclass(frozen=True)
class Play:
    timestamp: int
    artist: str
    title: str
    album: str = ""
    mbid: str = ""


@dataclass(frozen=True)
class Match:
    """`evidence` says what decided: mbid, album, only_song, neighbours, length or love_time. A match without a
    song says why: other_album, ambiguous or not_in_library."""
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
    folded = unicodedata.normalize("NFKD", transliterate_cyrillic(text)).casefold()
    words = "".join(
        " " if not (char.isalnum() or unicodedata.combining(char)) else char
        for char in folded if not "\u0300" <= char <= "\u036f"
    ).split()
    # A name made only of symbols ("?") is still a name.
    return " ".join(words) or "".join(str(value or "").split())


def artist_key(value: object) -> str:
    key = name_key(value)
    return key.removeprefix("the ") or key


def title_key(value: object) -> str:
    text = str(value or "")
    return name_key(_TITLE_LABEL.sub("", _FEATURED.sub("", text)).strip() or text)


@lru_cache(maxsize=65536)
def album_key(value: object) -> str:
    text = str(value or "")
    previous = None
    stripped = text
    while stripped != previous:
        previous, stripped = stripped, _ALBUM_LABEL.sub("", stripped)
    return name_key(stripped.strip() or text)


class PlayMatcher:
    def __init__(self, songs: Iterable[LocalSong]):
        self._songs = {song.id: song for song in songs}
        self._by_name: dict[tuple[str, str], list[LocalSong]] = defaultdict(list)
        self._by_mbid: dict[str, list[LocalSong]] = defaultdict(list)
        self._title_uses: Counter[tuple[int | None, str]] = Counter()
        for song in sorted(self._songs.values(), key=lambda item: item.id):
            title = title_key(song.title)
            self._title_uses[song.album_id, title] += 1
            for artist in dict.fromkeys(artist_key(name) for name in song.artists if name):
                self._by_name[artist, title].append(song)
            if song.mbid:
                self._by_mbid[song.mbid.casefold()].append(song)
        # Albums stored twice, as a second copy or another edition: some track number is taken twice.
        places = Counter((song.album_id, song.disc or 1, song.number) for song in self._songs.values()
                         if song.album_id is not None and song.number)
        self._doubled_albums = {album_id for (album_id, _disc, _number), count in places.items() if count > 1}
        self._recordings = self._group_copies()
        self._other_names: dict[str, tuple[str, ...]] = {}
        self._copies: dict[int, list[LocalSong]] = defaultdict(list)
        for song_id, recording in self._recordings.items():
            self._copies[recording].append(self._songs[song_id])

    def candidates(self, artist: str, title: str) -> list[LocalSong]:
        return self._by_name.get((artist_key(artist), title_key(title)), [])

    def learn_artist_names(self, plays: Iterable[Play]) -> dict[str, tuple[str, ...]]:
        """Which library artists the plays' artists are under other names: another alphabet, a joint credit or a
        band's full name. Judged by songs the library has on the same album under that other artist only."""
        holders: dict[tuple[str, str], set[str]] = defaultdict(set)
        for (artist, title), songs in self._by_name.items():
            for song in songs:
                if song.album:
                    holders[album_key(song.album), title].add(artist)
        unplaced: dict[str, set[tuple[str, str]]] = defaultdict(set)
        for play in plays:
            artist, song = artist_key(play.artist), (album_key(play.album), title_key(play.title))
            if play.album and artist not in holders.get(song, ()):
                unplaced[artist].add(song)
        self._other_names = {}
        for artist, songs in unplaced.items():
            shared = Counter(holder for song in songs for holder in holders.get(song, ()))
            names = tuple(name for name, count in shared.most_common()
                          if count >= SAME_ARTIST_SONGS and count >= len(songs) * SAME_ARTIST_PART)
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
        if not song.album or album_key(song.album) != album_key(other.album):
            return False
        alike = not (song.duration and other.duration) or abs(song.duration - other.duration) < SAME_RECORDING_SECONDS
        if (song.disc or 1, song.number) == (other.disc or 1, other.number) and song.number:
            return alike
        if not (alike and song.duration and other.duration):
            return False
        # Another edition numbers its songs anew. Within one album that needs the album stored twice; between two,
        # a title either of them uses twice cannot be paired.
        if song.album_id == other.album_id:
            return song.album_id in self._doubled_albums
        title = title_key(song.title)
        return self._title_uses[song.album_id, title] == self._title_uses[other.album_id, title] == 1

    def match_plays(self, plays: Sequence[Play]) -> list[Match]:
        """One match per play, in the order given. `plays` must be ordered by time."""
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
        return matches

    def count_plays(self, matches: Iterable[Match],
                    album_listens: Mapping[int, float] | None = None) -> dict[int, SongPlays]:
        """Every song's plays, with undecided plays divided between the songs they could be. Copies of one
        recording carry the same plays, so totals must count each `recording` once. `album_listens` is each
        album's popularity on Last.fm, for albums whose other songs the listener never played."""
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
            for song_id, share in self._divide(plays, song_ids, exact, album_songs, album_listens or {}).items():
                estimated[self._recordings[song_id]] += share
        return {song_id: SongPlays(placed[recording], estimated[recording])
                for song_id, recording in self._recordings.items() if recording in placed or recording in estimated}

    def _divide(self, plays: int, song_ids: Sequence[int], exact: Counter[int],
                album_songs: dict[int | None, list[int]], album_listens: Mapping[int, float]) -> dict[int, int]:
        """An album's part follows how often the listener plays its other songs, else how popular each album is.
        Within one album, the title's own placed plays decide. Only without any of these are the parts equal."""
        by_album: dict[int | None, list[int]] = defaultdict(list)
        for song_id in song_ids:
            by_album[self._songs[song_id].album_id].append(song_id)
        weights = {}
        for album_id, own in by_album.items():
            others = [song_id for song_id in album_songs[album_id] if song_id not in own]
            weights[album_id] = sum(exact[song_id] for song_id in others) / len(others) if others else 0.0
        if not any(weights.values()):
            weights = {album_id: album_listens.get(album_id, 0.0) for album_id in weights}
        shares: dict[int, int] = {}
        for album_id, part in _whole_shares(plays, weights).items():
            shares.update(_whole_shares(part, {song_id: exact[song_id] for song_id in by_album[album_id]}))
        return shares

    def match_love(self, artist: str, title: str, loved_at: int, plays: Sequence[Play],
                   matches: Sequence[Match]) -> Match:
        """A love names no album: the song playing when it was given, when several songs share the title."""
        named = self.candidates(artist, title) or self._under_other_names(artist, title)
        songs = self._distinct(named)
        if not songs:
            return Match("not_in_library")
        if len(songs) == 1:
            return self._placed(songs[0], "only_song", songs)
        ids = {song.id for song in named}
        index = bisect_right(plays, loved_at, key=lambda play: play.timestamp) - 1
        # People love what is playing or what just ended.
        while index >= 0 and loved_at - plays[index].timestamp <= SESSION_GAP_SECONDS:
            if matches[index].song_id in ids:
                return replace(matches[index], evidence="love_time")
            index -= 1
        return self._unplaced("ambiguous", songs)

    def _match_by_name(self, play: Play) -> tuple[Match, list[LocalSong]]:
        """The match by name, and the songs still to choose from when the names leave several."""
        if play.mbid:
            exact = self._distinct(self._by_mbid.get(play.mbid.casefold(), []))
            if len(exact) == 1:
                return self._placed(exact[0], "mbid", exact), []
        match, left = self._match_named(play, self.candidates(play.artist, play.title))
        if match.evidence in ("not_in_library", "other_album"):
            other, other_left = self._match_named(play, self._under_other_names(play.artist, play.title))
            if match.evidence == "not_in_library" or other.evidence not in ("not_in_library", "other_album"):
                return other, other_left
        return match, left

    def _match_named(self, play: Play, named: list[LocalSong]) -> tuple[Match, list[LocalSong]]:
        if not named:
            return Match("not_in_library"), []
        if play.album:
            wanted = album_key(play.album)
            on_album = [song for song in named if album_key(song.album) == wanted]
            # Of several editions, the one the play names in full.
            in_full = [song for song in on_album if name_key(song.album) == name_key(play.album)]
            on_album = self._distinct(in_full or on_album)
            if not on_album:
                # Another album's song of the same name may be another recording: never credit it here.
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
