"""What the matching run leaves for its owner to look at: names without a sure song, each with the songs it may be, and
albums that were played and are not in the library. Pure: the run hands in what it matched (lastfm_history_import)."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from music_app.services.scrobble_matching import LocalSong, Match, Play
from music_app.services.song_identity import same_album, same_artist
from music_app.services.song_names import album_key, artist_key, title_key

SUGGESTIONS = 6
# How alike a title must be to be suggested, and to be chosen at all.
SUGGESTED_LIKENESS = 0.72
CHOOSABLE_LIKENESS = 0.6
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
                    related: Mapping[tuple[str, str], Sequence[int]]) -> list[Unmatched]:
    """A row per name with plays the matcher did not place for sure. `keys` holds each name row's artist key,
    `linked` the library artists of a key, and `related` the songs of that very title by an artist's family."""
    names: dict[tuple[str, str, str], _Name] = {}
    for name_id, play, match in matched:
        name = names.setdefault((play.artist, play.title, play.album), _Name(name_id, keys[name_id], Counter()))
        name.name_id = min(name.name_id, name_id)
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
            near = _alike(held, title, album)
            row.candidates = near or list(related.get((name.artist_key, title), ()))[:SUGGESTIONS]
            row.section = "need" if row.candidates else "none"
            row.reason = ("song_not_in_library" if held else "artist_not_in_library") if not row.candidates else \
                "related_artist" if not near else \
                "same_title" if title_key(songs[near[0]].title) == title_key(title) else "similar_title"
        else:
            row.candidates = list(candidates)[:SUGGESTIONS]
            row.reason = "several_recordings" if section == "split" else "other_version"
        rows.append(row)
    return rows


def _alike(songs: Iterable[LocalSong], title: str, album: str) -> list[int]:
    """The songs with a title like the played one, the likest first and those of the played album before others."""
    wanted, found = title_key(title), {}
    for song in songs:
        likeness = _likeness(wanted, title_key(song.title), SUGGESTED_LIKENESS)
        if likeness >= SUGGESTED_LIKENESS:
            on_album = bool(album and song.album) and same_album(album, song.album)
            found[song.id] = (-likeness - on_album / 4, song.id)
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
