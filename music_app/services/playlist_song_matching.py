"""Which library song each entry of a playlist file is.

An entry's path may be of another drive, folder or computer. A song is found by its path, else by its folder and
file name, else as one of a renamed folder's files, else by its names (`PlayMatcher`, as a play is), else by a title
much like it on the album its tags or folders name, else by its title or its place on that album and its length, else
on the album its folder's other songs are on, else on an album of that name by an artist the library spells otherwise.
A cue sheet's song is the library's song of that sheet, else the one audio file the sheet is about.
The library's songs are read by key, never as a whole. Spelling rules shared with other sources (name, artist, title
and album keys, other recordings) belong to `lastfm_play_matching`; only what a path or a playlist tells is decided here.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import PureWindowsPath
from typing import Any

from music_app.services import lastfm_history_store
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.lastfm_play_matching import (
    LocalSong, Play, PlayMatcher, artist_key, is_other_recording, name_key, title_key)
from music_app.services.playlist_files import PlaylistEntry

# Plays this far apart are never read as one sitting: a playlist's order says nothing about what was heard.
_APART_SECONDS = 86400
# A path given from the library's folder down, this long and equal to a file's end, is that file whatever its names.
_WHOLE_PATH_PARTS = 4
# An ID3v1 tag cuts a name at 30 characters; a space at the cut is lost as well.
_CUT_NAME_LENGTH = 28
# Two names this alike, on the album the entry names, are one name with a typo.
_ALIKE = 0.86
# So many songs of a folder on one album say that the folder is that album.
_SONGS_NAME_ALBUM = 2
# A song under a slightly different title may differ in length by this part.
_ALIKE_LENGTH = 0.15
# Copies of one recording are this close in length.
_SAME_LENGTH_SECONDS = 2
# On an album known by its name alone, a song of another title is told by its number and this length.
_SAME_PLACE_SECONDS = 1
# A file name that is only a number says nothing about the song.
_NUMBERED_NAME = re.compile(r"\d+|\btrack\b|\bтрек\b|\bдорожка\b|\W|_", re.I)
# A title inside another says something from this length.
_INSIDE_LENGTH = 4
# How many folders above a file may name its album and its artist.
_NAMING_FOLDERS = 4
# "07. ", "1-07 - " before a title and "2008 - ", "[2008] " before an album.
_LEADING_NUMBER = re.compile(r"^\s*[\[(]?(?:\d+[-.])?\d+[\])]?[\s.\-_]+(?=\S)")
# "(минус)": the backing track of a song, without its voice.
_BACKING = re.compile(r"\bминус\b", re.I)
_BRACKETED = re.compile(r"\s*[(\[][^()\[\]]*[)\]]")
_NOTE = re.compile(r"[(\[]([^()\[\]]*)[)\]]")
# "Paradise / The Spell": two songs in one.
_SONGS_IN_ONE = re.compile(r"\s+/\s+")
# Entries looked up at once: between batches the reader hears how far it is.
_FILES_AT_ONCE = 5000
_NAMES_AT_ONCE = 1000

# Told how much of the work is done, from 0 to 1. What it raises ends the work.
Progress = Callable[[float], None]
# Of each folder, the songs found for its entries, and those entries' numbers.
_Taken = dict[str, dict[int, set[int | None]]]


def unheard(_done: float) -> None:
    pass


@dataclass(frozen=True)
class _File:
    parts: tuple[str, ...]
    track_id: int
    title: str
    album: str
    seconds: float | None


def find_songs(connection: Any, library_id: int, entries: Sequence[PlaylistEntry],
               progress: Progress = unheard, *, artists_as_stored: bool = False) -> list[int | None]:
    """Each entry's library song, or None. `artists_as_stored`: the entries' artists came from the library, so they are
    looked up by its own key; else by every spelling of their names."""
    found: list[int | None] = [None] * len(entries)
    paths = {index: _parts(entry.path) for index, entry in enumerate(entries) if entry.path and not entry.subsong}
    names = sorted({parts[-1] for parts in paths.values() if parts})
    files: dict[str, list[_File]] = {}
    for start in range(0, len(names), _FILES_AT_ONCE):
        files.update(_files_by_name(connection, library_id, names[start:start + _FILES_AT_ONCE]))
        progress(0.35 * min(1, (start + _FILES_AT_ONCE) / len(names)))
    exact = {file.parts: file.track_id for named in files.values() for file in named}
    for index, parts in paths.items():
        if parts:
            found[index] = exact.get(parts) or _same_file(entries[index], parts, files.get(parts[-1], ()))
    _find_in_renamed_folders(entries, paths, files, found)
    _find_by_names(connection, library_id, entries, found, lambda done: progress(0.4 + 0.6 * done), artists_as_stored)
    _find_under_other_artists(connection, library_id, entries, found)
    _find_whole_files(connection, library_id, entries, found)
    return found


def _parts(path: str) -> tuple[str, ...]:
    """The folders and the file name, as they are compared. Spaces around a name are left out, as the file name's
    index leaves them out."""
    spelled = unicodedata.normalize("NFC", path).replace("/", "\\").lower()
    return tuple(name for part in spelled.split("\\") if (name := part.strip(" ")))


def _files_by_name(connection: Any, library_id: int, names: Sequence[str]) -> dict[str, list[_File]]:
    files: dict[str, list[_File]] = defaultdict(list)
    for row in connection.execute(
            """select files.private_path, files.track_id, tracks.title, coalesce(albums.title, '') as album,
                      tracks.duration_seconds::float as seconds
               from unnest(%s::text[]) as sought(name)
               join library.local_track_files files
                 on lower(btrim(regexp_replace(coalesce(files.private_path, ''), '^.*[\\\\/]', ''))) = sought.name
               join library.local_tracks tracks on tracks.id = files.track_id
               left join library.local_albums albums on albums.id = tracks.album_id
               where tracks.library_id = %s and files.scan_cache_stale is false""", (list(names), library_id)):
        parts = _parts(row["private_path"])
        files[parts[-1]].append(_File(parts, row["track_id"], row["title"], row["album"], row["seconds"]))
    return files


def _same_file(entry: PlaylistEntry, parts: tuple[str, ...], files: Sequence[_File]) -> int | None:
    """The one file whose path ends as the entry's does, by the longest common end and at least its folder. A folder
    like "CD1" is on many albums, so the names must not contradict the file."""
    ends = [(_common_end(parts, file.parts), file) for file in files]
    longest = max((length for length, _file in ends), default=0)
    if longest < 2:
        return None
    whole = longest == len(parts) and longest >= _WHOLE_PATH_PARTS
    songs = {file.track_id for length, file in ends if length == longest and (whole or _agrees(entry, file))}
    return songs.pop() if len(songs) == 1 else None


def _find_in_renamed_folders(entries: Sequence[PlaylistEntry], paths: dict[int, tuple[str, ...]],
                             files: dict[str, list[_File]], found: list[int | None]) -> None:
    """A folder that got another name, and its songs other tags, kept its files' names and lengths. It is the library's
    folder where most of its files are, and at least two."""
    sought: Counter[tuple[str, ...]] = Counter()
    held: dict[tuple[str, ...], dict[tuple[str, ...], dict[int, int]]] = defaultdict(lambda: defaultdict(dict))
    for index, parts in paths.items():
        seconds = entries[index].seconds
        if found[index] is not None or not parts or not seconds:
            continue
        if len(_NUMBERED_NAME.sub("", parts[-1].rpartition(".")[0])) < _INSIDE_LENGTH:
            continue
        sought[parts[:-1]] += 1
        for file in files.get(parts[-1], ()):
            if file.seconds and abs(file.seconds - seconds) <= _SAME_LENGTH_SECONDS:
                held[parts[:-1]][file.parts[:-1]][index] = file.track_id
    for folder, places in held.items():
        songs = max((places[place] for place in sorted(places)), key=len)
        if len(set(songs.values())) >= _SONGS_NAME_ALBUM and len(songs) * 2 > sought[folder]:
            for index, track_id in songs.items():
                found[index] = track_id


def _common_end(one: tuple[str, ...], other: tuple[str, ...]) -> int:
    length = 0
    for left, right in zip(reversed(one), reversed(other)):
        if left != right:
            break
        length += 1
    return length


def _agrees(entry: PlaylistEntry, file: _File) -> bool:
    return not entry.title or _same_name(entry.title, file.title) or bool(
        entry.album and _same_name(entry.album, file.album))


def _same_name(one: str, other: str) -> bool:
    """The same name, also when one of them was cut short by its tag."""
    if one == other or name_key(one) == name_key(other):
        return True
    short, long = sorted((one.casefold().strip(), other.casefold().strip()), key=len)
    return len(short) >= _CUT_NAME_LENGTH and long.startswith(short)


def _find_whole_files(connection: Any, library_id: int, entries: Sequence[PlaylistEntry],
                      found: list[int | None]) -> None:
    """A cue sheet's songs where the library has only the sheet's audio file, as one song: that song."""
    files = {index: _parts(entry.path)[:-1] + _parts(entry.audio or entry.path)[-1:]
             for index, entry in enumerate(entries) if found[index] is None and entry.subsong and entry.path}
    if not files:
        return
    held = _files_by_name(connection, library_id, sorted({parts[-1] for parts in files.values()}))
    whole = {index: track_id for index, parts in files.items()
             if (track_id := _same_file(entries[index]._replace(title=""), parts, held.get(parts[-1], ())))}
    # Where the library has split the file, each entry is its own song of the sheet, whatever its names.
    songs = {(row["file_track_id"], row["number"]): row["track_id"] for row in connection.execute(
        """select files.track_id as file_track_id, segments.program_ordinal + 1 as number, segments.track_id
           from library.local_track_files files
           join library.cue_media_sources media on media.private_path = files.private_path and media.library_id = %s
           join library.cue_track_segments segments on segments.media_source_id = media.id
           join library.cue_programs programs on programs.id = segments.program_id
           where files.track_id = any(%s) and programs.is_active and programs.is_valid""",
        (library_id, sorted(set(whole.values()))))} if whole else {}
    for index, track_id in whole.items():
        found[index] = songs.get((track_id, entries[index].subsong), track_id)


def _find_by_names(connection: Any, library_id: int, entries: Sequence[PlaylistEntry], found: list[int | None],
                   progress: Progress, artists_as_stored: bool) -> None:
    waiting = [index for index, song in enumerate(found) if song is None]
    # The folders name the artist where the tags do not, or name one the library does not have.
    names = {index: _artist_names(entries[index]) for index in waiting}
    # Compared as the matcher compares them: accents, punctuation and the script aside ("Cafe" is "Café").
    keys = {artist_key(name) for sent in names.values() for name in sent} - {""}
    if artists_as_stored:
        stored = {local_inventory_identity_key(name) for sent in names.values() for name in sent} - {""}
        artist_ids = [row["id"] for row in connection.execute(
            "select id from library.local_artists where library_id = %s and artist_key = any(%s)",
            (library_id, sorted(stored)))]
    else:
        artist_ids = _artists_spelled(connection, library_id, keys) if keys else []
    if not artist_ids:
        _find_beside_found_songs(connection, entries, found)
        return
    songs, _artists = lastfm_history_store.read_songs(connection, library_id, artist_ids)
    working = _playable(connection, [song.id for song in songs])
    songs = [song for song in songs if song.id in working]
    progress(0.3)
    matcher = PlayMatcher(songs)
    by_id = {song.id: song for song in songs}
    albums: dict[str, dict[str, list[LocalSong]]] = defaultdict(lambda: defaultdict(list))
    for song in songs:
        for artist in {artist_key(name) for name in song.artists}:
            albums[artist][_plain(song.album)].append(song)

    def artists_of(index: int) -> set[str]:
        """The entry's artists. Its folders name them only where its tags name none that the library has."""
        entry = entries[index]
        tagged = {artist_key(name) for name in (entry.artist, entry.album_artist)} & albums.keys()
        return tagged or {artist_key(name) for name in names[index]}

    def is_theirs(index: int, song: LocalSong) -> bool:
        """Whether the song is by the entry's artist, or else as long as the entry."""
        return _fits(entries[index], song) or not artists_of(index).isdisjoint(map(artist_key, song.artists))

    progress(0.6)
    tagged = [index for index in waiting if entries[index].title and (entries[index].artist or entries[index].album_artist)]
    for start in range(0, len(tagged), _NAMES_AT_ONCE):
        batch = tagged[start:start + _NAMES_AT_ONCE]
        matches = matcher.match_plays([
            Play(order * _APART_SECONDS, entries[index].artist or entries[index].album_artist, entries[index].title,
                 entries[index].album) for order, index in enumerate(batch, start)])
        for index, match in zip(batch, matches):
            song = by_id.get(match.song_id)
            # Another artist's song of the same name on an album of the same name is told by its length.
            if song and is_theirs(index, song) and _is_meant(entries[index], song):
                found[index] = song.id
        progress(0.6 + 0.4 * (start + len(batch)) / len(tagged))
    _find_beside_found_songs(connection, entries, found)
    titled: dict[tuple[str, str], list[LocalSong]] = defaultdict(list)
    for song in songs:
        for artist in {artist_key(name) for name in song.artists}:
            titled[artist, title_key(song.title)].append(song)
    taken = _taken_in_folders(entries, found)
    for index in waiting:
        if found[index] is None:
            entry = entries[index]
            named = _named_albums(entry, [albums[key] for name in names[index] if (key := artist_key(name)) in albums])
            song = by_id.get(_titled_alike(entry, [song for held in named for song in held]))
            if song and is_theirs(index, song):
                found[index] = song.id
                continue
            artists = artists_of(index)
            # One of the artist's recordings of the title, told by its length.
            versions = [song for artist in artists for song in titled.get((artist, title_key(entry.title)), ())
                        if entry.title and _as_long(entry, song)]
            if versions:
                found[index] = min(versions, key=lambda song: (_apart(entry, song), song.id)).id
                continue
            free = [song for held in named for song in held
                    if _is_free(entry, song, taken) and not artists.isdisjoint(map(artist_key, song.artists))]
            found[index] = _in_its_place(entry, free, _SAME_PLACE_SECONDS)


def _taken_in_folders(entries: Sequence[PlaylistEntry], found: Sequence[int | None]) -> _Taken:
    """The songs that each folder's entries are, with the numbers of those entries."""
    taken: _Taken = defaultdict(lambda: defaultdict(set))
    for entry, track_id in zip(entries, found):
        if track_id is not None:
            taken[_folder(entry)][track_id].add(entry.number)
    return taken


def _is_free(entry: PlaylistEntry, song: LocalSong, taken: _Taken) -> bool:
    """Whether no entry of the folder with another number is the song. One with the same number is this entry under the
    names it had at another time."""
    numbers = taken[_folder(entry)].get(song.id)
    return not numbers or entry.number in numbers


def _find_beside_found_songs(connection: Any, entries: Sequence[PlaylistEntry], found: list[int | None]) -> None:
    """A folder is an album, also when the library calls it something else: that of the songs found from it. Its other
    songs are looked for there, whoever they are by."""
    taken = _taken_in_folders(entries, found)
    waiting = [index for index, entry in enumerate(entries)
               if found[index] is None and len(taken.get(_folder(entry), ())) >= _SONGS_NAME_ALBUM and _folder(entry)]
    if not waiting:
        return
    folders = {_folder(entries[index]) for index in waiting}
    album_of = {row["id"]: row["album_id"] for row in connection.execute(
        "select id, album_id from library.local_tracks where id = any(%s) and album_id is not null",
        (sorted({track_id for folder in folders for track_id in taken[folder]}),))}
    album_ids: dict[str, int] = {}
    for folder in folders:
        counted = Counter(album_of[track_id] for track_id in sorted(taken[folder]) if track_id in album_of)
        for album_id, count in counted.most_common(1):
            if count >= _SONGS_NAME_ALBUM:
                album_ids[folder] = album_id
    by_album: dict[int, list[LocalSong]] = defaultdict(list)
    rows = connection.execute(
        """select id, album_id, title, track_number, duration_seconds::float as duration
           from library.local_tracks where album_id = any(%s) order by id""", (sorted(set(album_ids.values())),)).fetchall()
    working = _playable(connection, [row["id"] for row in rows])
    for row in rows:
        if row["id"] in working:
            by_album[row["album_id"]].append(LocalSong(
                row["id"], row["album_id"], (), row["title"], number=row["track_number"], duration=row["duration"]))
    # Places say something only where the songs found have the same ones: a collection has its own order.
    numbers = {song.id: song.number for songs in by_album.values() for song in songs}
    placed: Counter[str] = Counter()
    for entry, track_id in zip(entries, found):
        if track_id in numbers and entry.number:
            placed[_folder(entry)] += 1 if numbers[track_id] == entry.number else -1
    for index in waiting:
        entry = entries[index]
        folder = _folder(entry)
        songs = by_album.get(album_ids.get(folder, 0), ())
        found[index] = _titled_alike(entry, [song for song in songs if _fits(entry, song)])
        if found[index] is None and placed[folder] >= 0:
            found[index] = _in_its_place(entry, [song for song in songs if _is_free(entry, song, taken)])


def _find_under_other_artists(connection: Any, library_id: int, entries: Sequence[PlaylistEntry],
                              found: list[int | None]) -> None:
    """A folder none of whose songs was found: its album may be kept under a longer or shorter name of its artist. It is
    that album where at least two and half of its songs have the same titles and lengths."""
    known = {_folder(entry) for entry, track_id in zip(entries, found) if track_id is not None}
    folders: dict[str, list[int]] = defaultdict(list)
    for index, entry in enumerate(entries):
        if found[index] is None and entry.title and entry.seconds and _folder(entry) not in known:
            folders[_folder(entry)].append(index)
    named: dict[str, set[str]] = defaultdict(set)
    for folder, indexes in folders.items():
        if len(indexes) >= _SONGS_NAME_ALBUM:
            for name in {*(entries[index].album for index in indexes), *_folders(entries[indexes[0]])[:1]}:
                if bare := _LEADING_NUMBER.sub("", name).strip():
                    named[bare].add(folder)
    albums: dict[str, dict[int, list[LocalSong]]] = defaultdict(lambda: defaultdict(list))
    names = sorted(named)
    for start in range(0, len(names), _NAMES_AT_ONCE):
        for row in connection.execute(
                """select sought.name, tracks.id, tracks.album_id, tracks.title, tracks.track_number,
                          tracks.duration_seconds::float as duration
                   from unnest(%s::text[]) as sought(name)
                   join library.local_albums albums on albums.library_id = %s
                     and library.duplicate_identity_text(albums.title) = library.duplicate_identity_text(sought.name)
                   join library.local_tracks tracks on tracks.album_id = albums.id""",
                (names[start:start + _NAMES_AT_ONCE], library_id)):
            song = LocalSong(row["id"], row["album_id"], (), row["title"], number=row["track_number"],
                             duration=row["duration"])
            for folder in named[row["name"]]:
                albums[folder][song.album_id].append(song)
    working = _playable(connection, sorted(
        {song.id for held in albums.values() for songs in held.values() for song in songs}))
    for folder, held in albums.items():
        indexes = folders[folder]
        same: dict[int, dict[int, int]] = {}
        for album_id, songs in held.items():
            held[album_id] = [song for song in songs if song.id in working]
            same[album_id] = {index: track_id for index in indexes if (track_id := _titled_alike(
                entries[index], [song for song in held[album_id] if _as_long(entries[index], song)]))}
        album_id = max(sorted(same), key=lambda album: len(set(same[album].values())))
        songs = same[album_id]
        if len(set(songs.values())) < _SONGS_NAME_ALBUM or len(songs) * 2 < len(indexes):
            continue
        # The album is known: its other songs are found by their places.
        rest = [song for song in held[album_id] if song.id not in songs.values()]
        for index in indexes:
            found[index] = songs.get(index) or _in_its_place(entries[index], rest)


def _artists_spelled(connection: Any, library_id: int, keys: set[str]) -> list[int]:
    """The library's artists whose names have one of these keys, by the keys kept in `local_artist_spellings`. New and
    renamed artists get theirs here first (all of them at the first import)."""
    # Both reads go by their index: counts from before the keys were written would have the table read whole.
    connection.execute("set local enable_seqscan = off")
    # No order is asked for: the planner would take it from the primary key, past every artist already spelled.
    waiting = sorted((row["artist_id"], row["name"]) for row in connection.execute(
        "select artist_id, name from library.local_artist_spellings where library_id = %s and spelled is null",
        (library_id,)))
    if waiting:
        # An artist renamed meanwhile keeps waiting.
        connection.execute(
            """update library.local_artist_spellings kept set spelled = sent.spelled
               from unnest(%s::bigint[], %s::text[], %s::text[]) as sent(artist_id, name, spelled)
               where kept.artist_id = sent.artist_id and kept.name = sent.name""",
            ([artist for artist, _name in waiting], [name for _artist, name in waiting],
             [artist_key(name) for _artist, name in waiting]))
    found = [row["artist_id"] for row in connection.execute(
        "select artist_id from library.local_artist_spellings where library_id = %s and spelled = any(%s)",
        (library_id, sorted(keys)))]
    connection.execute("reset enable_seqscan")
    return found


def _folders(entry: PlaylistEntry) -> list[str]:
    """The folders the file is in, the nearest first."""
    return [part for part in reversed(re.split(r"[\\\\/]", entry.path)[:-1]) if part][:_NAMING_FOLDERS]


def _artist_names(entry: PlaylistEntry) -> list[str]:
    return list(dict.fromkeys(name for name in (entry.artist, entry.album_artist, *_folders(entry)) if name))


def _plain(name: str) -> str:
    """An album's or a title's key without its number, its notes in brackets and a leading article."""
    bare = _LEADING_NUMBER.sub("", name)
    return artist_key(_BRACKETED.sub("", bare).strip() or bare)


def _folder(entry: PlaylistEntry) -> str:
    return entry.path.replace("/", "\\").rpartition("\\")[0].casefold()


def _named_albums(entry: PlaylistEntry, artists: Sequence[dict[str, list[LocalSong]]]) -> list[list[LocalSong]]:
    """The songs of the artists' albums that the entry's tags or folders name."""
    named = {_plain(name) for name in (entry.album, *_folders(entry)[:2]) if name} - {""}
    return [songs for albums in artists for album, songs in albums.items()
            if album and any(album == name or _spelled_alike(album, name) for name in named)]


def _titled_alike(entry: PlaylistEntry, songs: Sequence[LocalSong]) -> int | None:
    """The one song of the entry's album with a title much like the entry's. Without a title the file's name is one. A
    live, instrumental or other recording is never taken for the song, nor one of quite another length unless the
    titles are the same."""
    title = entry.title or _LEADING_NUMBER.sub("", PureWindowsPath(entry.path.replace("/", "\\")).stem)
    if not _plain(title):
        return None
    alike: dict[int, list[LocalSong]] = defaultdict(list)
    for song in songs:
        if (_is_other(title) == _is_other(song.title) and (rank := _likeness(title, song.title))
                and (rank == 4 or rank == 3 and entry.number and song.number == entry.number or _fits(entry, song))):
            alike[rank].append(song)
    best = alike[max(alike)] if alike else []
    # An album can have two songs of one title.
    best = [song for song in best if entry.number and song.number == entry.number] or best
    # Copies of the album hold the same song: the first of them, or the nearest in length, stands for it.
    if len({title_key(song.title) for song in best}) != 1:
        return None
    return min(best, key=lambda song: _apart(entry, song)).id


def _is_meant(entry: PlaylistEntry, song: LocalSong) -> bool:
    """Whether a song found by its names alone is the entry's by its length too. One of quite another length has the
    same title, or holds the entry's song as a part. A live or other recording is another song, unless the length or
    the place on the album says it is this one."""
    placed = bool(entry.number and song.number == entry.number and _plain(entry.album) == _plain(song.album))
    if _is_other(entry.title) != _is_other(song.title):
        return _as_long(entry, song) or _fits(entry, song) and placed
    if _fits(entry, song) or _likeness(entry.title, song.title) >= (1 if placed else 3):
        return True
    parts = _SONGS_IN_ONE.split(song.title)
    return song.duration > entry.seconds and (
        len(parts) > 1 and any(_likeness(entry.title, part) >= 2 for part in parts)
        or any(title_key(part) == title_key(song.title) for part in _NOTE.findall(entry.title)))


def _in_its_place(entry: PlaylistEntry, songs: Sequence[LocalSong],
                  within: float = _SAME_LENGTH_SECONDS) -> int | None:
    """The song with the entry's number on its album and just as long, whatever its title: it may be translated."""
    return next((song.id for song in songs if entry.number and song.number == entry.number
                 and _as_long(entry, song, within)), None)


def _as_long(entry: PlaylistEntry, song: LocalSong, within: float = _SAME_LENGTH_SECONDS) -> bool:
    return bool(entry.seconds and song.duration) and _apart(entry, song) <= within


def _fits(entry: PlaylistEntry, song: LocalSong) -> bool:
    return _apart(entry, song) <= _ALIKE_LENGTH * (entry.seconds or 1)


def _apart(entry: PlaylistEntry, song: LocalSong) -> float:
    """By how many seconds the two differ in length; 0 where one is not known."""
    return abs(entry.seconds - float(song.duration)) if entry.seconds and song.duration else 0


def _is_other(title: str) -> bool:
    return is_other_recording(title) or bool(_BACKING.search(title))


def _likeness(one: str, other: str) -> int:
    """How alike two titles are: 4 the same, 3 the same but for notes and articles, 2 one inside the other, 1 a typo apart, 0 not."""
    if title_key(one) == title_key(other):
        return 4
    if _plain(one) == _plain(other):
        return 3
    # Whole titles: a title may stand in the other's brackets, as a translation does.
    short, long = sorted((title_key(one), title_key(other)), key=len)
    if len(short) >= _INSIDE_LENGTH and f" {short} " in f" {long} ":
        return 2
    return int(_spelled_alike(_plain(one), _plain(other)))


def _spelled_alike(one: str, other: str) -> bool:
    numbers = [[word for word in name.split() if word.isdigit()] for name in (one, other)]
    return numbers[0] == numbers[1] and SequenceMatcher(None, one, other, autojunk=False).ratio() >= _ALIKE


def _playable(connection: Any, track_ids: Sequence[int]) -> set[int]:
    """Those with a working file, or a part of one by its cue sheet."""
    return {row["track_id"] for row in connection.execute(
        """select track_id from library.local_track_files where track_id = any(%(songs)s) and scan_cache_stale is false
           union
           select segments.track_id from library.cue_track_segments segments
           join library.cue_programs programs on programs.id = segments.program_id
           where segments.track_id = any(%(songs)s) and programs.is_active and programs.is_valid""",
        {"songs": list(track_ids)})}
