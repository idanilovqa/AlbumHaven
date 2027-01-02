"""What the matching run leaves for the listener to look at: names without a sure song, each with the songs it may be, and
albums that were played and are not in the library. Pure: the run hands in what it matched (lastfm_history_import)."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher

from music_app.services.scrobble_matching import SESSION_GAP_SECONDS, LocalSong, Match, Play
from music_app.services.song_identity import same_album, same_artist
from music_app.services.song_names import album_key, artist_key, numbers_in, title_key

SUGGESTIONS = 6
# How alike a title must be to be suggested, and to be chosen at all.
SUGGESTED_LIKENESS = 0.72
# How alike two words must be to be one word with a typo, and how long: a short word with another letter is another word.
WORD_LIKENESS = 0.75
TYPO_LETTERS = 5
# How much of each title must be in the other for the two to be one title.
WORDS_PART = 2 / 3
CHOOSABLE_LIKENESS = 0.6
# A song this near the length Last.fm gives for the played one is as long as it; a related artist's song of the
# title is only suggested when it is no further from it than this.
AS_LONG_SECONDS = 3
NEAR_LENGTH_SECONDS = 10
# The next play began this near the song's end: it was played through. So many signs of its place on the album
# (the track before it played before, the track after it after, played through) place a similar name on a song.
PLAYED_THROUGH_SECONDS = 8
SIGNS_OF_ITS_PLACE = 2
# A library artist many of a name's plays are on is that name's artist, whatever it is called.
KNOWN_PLAYS, KNOWN_PART = 10, 0.1
# Plays of an album that were placed by its name show that the library has it.
_ON_ITS_ALBUM = frozenset({"mbid", "album", "album_title", "album_order", "full_title", "neighbours"})


@dataclass
class Unmatched:
    """One song as Last.fm names it: artist, title and album."""
    name_id: int
    artist: str
    title: str
    album: str
    artist_key: str
    section: str
    reason: str
    plays: int
    track_id: int | None = None
    candidates: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class MissingAlbum:
    artist_key: str
    album_key: str
    artist: str
    album: str
    songs: int
    plays: int
    counted: int


@dataclass
class _Name:
    name_id: int
    artist_key: str
    answers: Counter
    # When it was first played.
    first: int
    # Where its plays are among the matched ones.
    at: list[int] = field(default_factory=list)


def can_be(played: str, title: str) -> bool:
    """Whether a library title can be the played one at all: every word of the shorter is in the longer, or they are
    nearly spelled alike. A song that fails cannot be chosen."""
    left, right = title_key(played), title_key(title)
    if not left or not right:
        return False
    short, long = sorted((left.split(), right.split()), key=len)
    if set(short) <= set(long) and (len(short) > 1 or len(long) < 4):
        return True
    return _likeness(left, right, CHOOSABLE_LIKENESS) >= CHOOSABLE_LIKENESS


def _likeness(left: str, right: str, least: float) -> float:
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    if matcher.real_quick_ratio() < least or matcher.quick_ratio() < least:
        return 0.0
    return matcher.ratio()


def _words_alike(left: str, right: str) -> bool:
    """Whether two titles are made of the same words: most words of each are the other's, as they are or with a typo.
    Letters alone do not tell: a shared "the" makes any two short titles look alike."""
    ours, theirs = left.split(), right.split()
    few, many = sorted(([word for word in ours if word not in theirs], [word for word in theirs if word not in ours]),
                       key=len)
    slipped: list[str] = []
    for word in few:
        twin = next((other for other in many if min(len(word), len(other)) >= TYPO_LETTERS
                     and _likeness(word, other, WORD_LIKENESS) >= WORD_LIKENESS), None)
        if twin is not None:
            many.remove(twin)
            slipped += [word, twin]
    slips = set(slipped)
    # By words and by letters: two little words in common ("Bed of ...") do not make three-word titles one.
    return all(sum(size(word) for word in words if word in others or word in slips) >= WORDS_PART * sum(map(size, words))
               for words, others in ((ours, theirs), (theirs, ours)) for size in (len, lambda _word: 1))


def _other_numbers(left: Sequence[str], right: Sequence[str]) -> bool:
    """Whether two names number different things: neither's numbers are all among the other's. "VI" is "Part 2 - VI"
    and never "VII"; a name without its number may be any of its parts."""
    ours, theirs = Counter(left), Counter(right)
    return bool(ours - theirs) and bool(theirs - ours)


class Connected:
    """Which library artists a played name stands for: a same or similar name, or one most of its plays are on."""

    def __init__(self, matched: Iterable[tuple[int, Play, Match]], songs: Mapping[int, LocalSong]) -> None:
        self._on: Counter = Counter()
        self._all: Counter = Counter()
        for _name_id, play, match in matched:
            if match.song_id in songs:
                sent = artist_key(play.artist)
                self._all[sent] += 1
                self._on.update((sent, artist_key(name)) for name in set(songs[match.song_id].artists))

    def __call__(self, played: str, artist: str) -> bool:
        sent = artist_key(played)
        plays = self._on[sent, artist_key(artist)]
        return same_artist(played, artist) or plays >= KNOWN_PLAYS and plays >= KNOWN_PART * self._all[sent]


def unmatched_names(matched: Sequence[tuple[int, Play, Match]], songs: Mapping[int, LocalSong],
                    keys: Mapping[int, str], linked: Mapping[str, set[int]], song_artists: Mapping[int, int | None],
                    related: Mapping[tuple[str, str], Sequence[int]],
                    lengths: Mapping[int, int] | None = None) -> list[Unmatched]:
    """A row per name with plays the matcher did not place for sure. `keys` holds each name row's artist key,
    `linked` the library artists of a key, `related` the songs of that very title by an artist's family, and
    `lengths` what Last.fm says a name's song lasts, where it was asked. A name whose only similar song is as long
    as that is placed on it (section "length"): the caller counts its plays there."""
    lengths = lengths or {}
    names: dict[tuple[str, str, str], _Name] = {}
    for index, (name_id, play, match) in enumerate(matched):
        name = names.setdefault((play.artist, play.title, play.album), _Name(name_id, keys[name_id], Counter(), play.timestamp))
        name.at.append(index)
        name.name_id = min(name.name_id, name_id)
        name.first = min(name.first, play.timestamp)
        section = {"ambiguous": "split", "other_version": "version"}.get(
            match.evidence, None if match.song_id is not None else "none")
        if section:
            name.answers[section, match.song_id, match.candidates] += 1
    connected = Connected(matched, songs)
    of_artist: dict[int, list[LocalSong]] = defaultdict(list)
    for song in songs.values():
        if song_artists.get(song.id):
            of_artist[song_artists[song.id]].append(song)
    rows = []
    for (artist, title, album), name in names.items():
        if not name.answers:
            continue
        sections: Counter = Counter()
        for (section, _song_id, _candidates), plays in name.answers.items():
            sections[section] += plays
        section = sections.most_common(1)[0][0]
        song_id, candidates = next(answer[1:] for answer, _plays in name.answers.most_common() if answer[0] == section)
        row = Unmatched(name.name_id, artist, title, album, name.artist_key, section, "", sum(sections.values()), song_id)
        if section == "none":
            # A name is tied to another artist also by a song once chosen for it.
            held = [song for artist_id in linked.get(name.artist_key, ()) for song in of_artist.get(artist_id, ())
                    if any(connected(artist, name) for name in song.artists)]
            played_year = datetime.fromtimestamp(name.first, timezone.utc).year
            near, wrong_album = _alike(held, title, album, played_year)
            length = lengths.get(name.name_id)
            # A related artist's song of that title is the played one only on the album the play names; without one,
            # only a song that was out by then and, once Last.fm's length is known, is about as long.
            row.candidates = near or [
                song_id for song_id in related.get((name.artist_key, title), ()) if song_id in songs and (
                    same_album(album, songs[song_id].album) if album else
                    (not songs[song_id].year or songs[song_id].year <= played_year)
                    and _as_long(songs[song_id], length, NEAR_LENGTH_SECONDS, unknown=True))][:SUGGESTIONS]
            row.section = "need" if row.candidates else "none"
            as_long = [] if wrong_album or not near else [
                song_id for song_id in near if _as_long(songs[song_id], length, AS_LONG_SECONDS)]
            if not as_long and near and not wrong_album:
                # Heard in its place on the album, and no length that says otherwise.
                as_long = [song_id for song_id in _in_their_place(matched, songs, name.at, near)
                           if _as_long(songs[song_id], length, NEAR_LENGTH_SECONDS, unknown=True)]
            if as_long and len({title_key(songs[song_id].title) for song_id in as_long}) == 1:
                # Copies of one title, all as long: one song, and its first copy stands for it.
                row.section, row.track_id = "length", min(as_long)
            row.reason = ("song_not_in_library" if held else "artist_not_in_library") if not row.candidates else \
                "related_artist" if not near else "wrong_album" if wrong_album else \
                "same_title" if title_key(songs[near[0]].title) == title_key(title) else "similar_title"
        else:
            row.candidates = list(candidates)[:SUGGESTIONS]
            row.reason = "several_recordings" if section == "split" else "other_version"
        rows.append(row)
    return rows


def _in_their_place(matched: Sequence[tuple[int, Play, Match]], songs: Mapping[int, LocalSong],
                    at: Sequence[int], candidates: Sequence[int]) -> list[int]:
    """The candidates the plays around a name's plays speak for: the play before was the track before the song on
    its disc, the play after the track after it, the next play began when the song ended. Each is a sign; an album
    heard through gives several, on every play of it."""
    signs: Counter = Counter()
    for index in at:
        started = matched[index][1].timestamp
        for song_id in candidates:
            song = songs[song_id]
            for step in (-1, 1):
                other = index + step
                if not 0 <= other < len(matched) or abs(matched[other][1].timestamp - started) > SESSION_GAP_SECONDS:
                    continue
                beside = songs.get(matched[other][2].song_id)
                signs[song_id] += (
                    beside is not None and song.album_id is not None and song.number is not None
                    and beside.album_id == song.album_id and (beside.disc or 1) == (song.disc or 1)
                    and beside.number == song.number + step)
                signs[song_id] += bool(
                    step == 1 and song.duration
                    and abs(matched[other][1].timestamp - started - song.duration) <= PLAYED_THROUGH_SECONDS)
    return [song_id for song_id in candidates if signs[song_id] >= SIGNS_OF_ITS_PLACE]


def _as_long(song: LocalSong, length: int | None, within: int, *, unknown: bool = False) -> bool:
    """Whether a song lasts what Last.fm says the played one does; `unknown` answers for a length not known."""
    if not length or not song.duration:
        return unknown
    return abs(song.duration - length) <= within


def _alike(songs: Iterable[LocalSong], title: str, album: str, played_year: int) -> tuple[list[int], bool]:
    """The songs with a title like the played one, the likest first. A play that names its album is a song of that
    album and of no other. Second: the library has that album and it holds no such song, so Last.fm names the wrong
    album, and the songs are those of the artist's other albums that were out when it was first played."""
    songs = list(songs)
    on_album = [song for song in songs if album and song.album and same_album(album, song.album)]
    near = _titled_alike(on_album if album else songs, title)
    if near or not on_album:
        return near, False
    elsewhere = _titled_alike([song for song in songs if not song.year or song.year <= played_year], title)
    return elsewhere, bool(elsewhere)


def _titled_alike(songs: Iterable[LocalSong], title: str) -> list[int]:
    wanted, found = title_key(title), {}
    for song in songs:
        held = title_key(song.title)
        # Other numbers, other song.
        if _other_numbers(numbers_in(wanted), numbers_in(held)):
            continue
        likeness = _likeness(wanted, held, SUGGESTED_LIKENESS)
        if likeness >= SUGGESTED_LIKENESS and _words_alike(wanted, held):
            found[song.id] = (-likeness, song.id)
    return sorted(found, key=found.__getitem__)[:SUGGESTIONS]


def missing_albums(matched: Sequence[tuple[int, Play, Match]], songs: Mapping[int, LocalSong],
                   keys: Mapping[int, str]) -> list[MissingAlbum]:
    """The played albums the library lacks: none of that name by the artist or by several artists together, and no
    play of the album placed on one."""
    albums: dict[int, tuple[str, set[str], bool]] = {}
    by_artist: dict[str, set[int]] = defaultdict(set)
    shared = set()
    for song in songs.values():
        if song.album_id is not None:
            _name, artists, _shared = albums.setdefault(song.album_id, (song.album, set(), song.collection))
            artists.update(song.artists)
            for artist in song.artists:
                by_artist[artist_key(artist)].add(song.album_id)
            if song.collection:
                shared.add(song.album_id)
    shared_by_word: dict[str, set[int]] = defaultdict(set)
    for album_id in shared:
        for word in album_key(albums[album_id][0]).split():
            shared_by_word[word].add(album_id)
    played: dict[tuple[str, str], list] = {}
    for name_id, play, match in matched:
        name = album_key(play.album)
        if not name:
            continue
        album = played.setdefault((keys[name_id], name), [play, set(), 0, 0, False])
        album[1].add(title_key(play.title))
        album[2] += 1
        album[3] += match.song_id is not None
        song = songs.get(match.song_id)
        album[4] = album[4] or match.evidence in _ON_ITS_ALBUM and song is not None and song.album_id is not None \
            or match.evidence == "ambiguous" and any(
                same_album(play.album, songs[held].album) for held in match.candidates if held in songs)
    rows = []
    for (sent, name), (play, titles, plays, counted, held) in played.items():
        if held:
            continue
        near = min((shared_by_word.get(word, set()) for word in name.split()), key=len, default=set())
        if any(same_album(play.album, albums[album_id][0])
               for album_id in by_artist.get(artist_key(play.artist), set()) | near):
            continue
        rows.append(MissingAlbum(sent, name, play.artist, play.album, len(titles), plays, counted))
    return rows
