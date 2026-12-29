"""Reads play counts, exact play times, ratings and loves from a foobar2000 folder that may be in use.

Nothing is ever written. foobar2000 cannot save while a query runs, so every query is one short batch.
"""
from __future__ import annotations

import sqlite3
import struct
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing
from datetime import datetime, tzinfo
from pathlib import Path
from urllib.parse import quote

from music_app.services.foobar_statistics import (
    PLAY_TIMES_ID, STATISTICS_ID, FoobarBusyError, FoobarFile, FoobarFormatError, FoobarLove, FoobarSong,
    FoobarSource, filetime_to_datetime, stars)

BATCH_ROWS = 5000
BUSY_SECONDS = 2.0
_LOOKUP_ROWS = 500

STATISTICS_TABLE = f"metadb_index_{STATISTICS_ID.replace('-', '_')}"
PLAY_TIMES_TABLE = f"metadb_index_{PLAY_TIMES_ID.replace('-', '_')}"
# Count, unused, first played, last played, added, rating, unused.
STATISTICS_VALUE = struct.Struct("<IIQQQii")
# Version, own times, Last.fm times, unused. The times follow in that order.
PLAY_TIMES_HEADER = struct.Struct("<IIII")
# A foobar2000 1.x index file: value length, key and a time before each value.
_INDEX_ENTRY = struct.Struct("<IqQ")
# Says how many of how many records are read.
Progress = Callable[[int, int], None]
_KEY_START, _KEY_END = -(2**63), 2**63 - 1


def read_foobar_folder(folder: Path, zone: tzinfo, progress: Progress = lambda done, total: None) -> FoobarSource:
    """Every song with a play, an exact play time or a rating, and what foo_customdb beside it knows."""
    with closing(open_read_only(folder / "metadb.sqlite")) as connection:
        _require_version(connection, "SELECT value FROM config WHERE key = 'version'", "metadb.sqlite")
        [(total,)] = _rows(connection, f"SELECT count(*) FROM {STATISTICS_TABLE}_data")
        values = {}
        for key, value in _batches(connection, STATISTICS_TABLE):
            values[key] = _song_values(value)
            if len(values) % BATCH_ROWS == 0 or len(values) == total:
                progress(len(values), total)
        times, unassigned = _times_by_song(connection, _stored_play_times(connection))
        kept = [key for key, (count, _, _, rating) in values.items() if count or rating or key in times]
        files = _files_by_key(connection, kept)
    songs = []
    for key in kept:
        count, first, last, rating = values[key]
        own, lastfm = times.get(key, ((), ()))
        songs.append(FoobarSong(
            record_id=record_id_of(key), files=files.get(key, ()), play_count=count, first_played=first,
            last_played=last, rating=rating, play_times=own, lastfm_times=lastfm))
    named = read_custom_database(folder / "customdb_sqlite.db", zone)
    return FoobarSource((*songs, *named.songs), named.loves, named.unreadable_loves, unassigned)


def read_song_files(folder: Path, record_ids: Iterable[str]) -> dict[str, tuple[FoobarFile, ...]]:
    """The files behind the record IDs of an XML export. IDs foobar2000 no longer knows are left out."""
    keys = [key_of(record_id) for record_id in record_ids]
    with closing(open_read_only(folder / "metadb.sqlite")) as connection:
        return {record_id_of(key): files for key, files in _files_by_key(connection, keys).items()}


def read_index_file(path: Path, database: Path | None) -> FoobarSource:
    """foobar2000 1.x keeps each statistics component's records in one file of its index-data folder. They name songs
    by number only, like an XML export; `database` is the foobar2000 folder that knows their files."""
    entries = _index_entries(path.read_bytes())
    if path.name.upper() == PLAY_TIMES_ID:
        if database is None:
            return FoobarSource(())
        with closing(open_read_only(database / "metadb.sqlite")) as connection:
            times, unassigned = _times_by_song(connection, {key: _play_times(value) for key, value in entries.items()})
            files = _files_by_key(connection, times)
        return FoobarSource(tuple(FoobarSong(
            record_id=record_id_of(key), files=files.get(key, ()), play_count=len(own), play_times=own,
            first_played=min(own), last_played=max(own), lastfm_times=lastfm)
            for key, (own, lastfm) in times.items()), (), 0, unassigned)
    songs = []
    for key, value in entries.items():
        count, first, last, rating = _song_values(value)
        if count or rating:
            songs.append(FoobarSong(record_id=record_id_of(key), play_count=count, first_played=first,
                                    last_played=last, rating=rating))
    return FoobarSource(tuple(songs))


def _index_entries(data: bytes) -> dict[int, bytes]:
    entries, at = {}, 0
    while at + 4 <= len(data) and (size := int.from_bytes(data[at:at + 4], "little")):
        start = at + _INDEX_ENTRY.size
        if start + size > len(data):
            raise FoobarFormatError("This foobar2000 statistics file is damaged or of an unknown version.")
        _size, key, _time = _INDEX_ENTRY.unpack_from(data, at)
        entries[key] = data[start:start + size]
        at = start + size
    if not entries or len(data) - at > 4:
        raise FoobarFormatError("This foobar2000 statistics file is damaged or of an unknown version.")
    return entries


def read_custom_database(path: Path, zone: tzinfo) -> FoobarSource:
    """foo_customdb's loved songs and its play counts. It counts by song names, so it still knows the plays of a song
    whose file was renamed, retagged or replaced, which foobar2000's own statistics lose. Those are the same plays
    the statistics count, never further ones. `zone` is where its local times were written."""
    if not path.is_file():
        return FoobarSource(())
    with closing(open_read_only(path)) as connection:
        _require_version(connection, "SELECT ver FROM database_version", path.name)
        rows = _rows(connection, "SELECT url, fieldname, value FROM quicktag WHERE fieldname IN"
                                 " ('FAVORITE_DB', 'PLAY_COUNT_DB', 'FIRST_PLAYED_DB', 'LAST_PLAYED_DB')")
    fields: dict[str, dict[str, str]] = {}
    for url, name, value in rows:
        fields.setdefault(url, {})[name] = value

    def time(value: str | None) -> datetime | None:
        try:
            return datetime.strptime(value or "", "%Y-%m-%d %H:%M:%S").replace(tzinfo=zone)
        except ValueError:
            return None

    songs, loves, unreadable = [], [], 0
    for url, values in fields.items():
        names = url.rsplit(";;", 3)[-3:]
        named = len(names) == 3 and all(names)
        if values.get("FAVORITE_DB") == "1":
            if named:
                loves.append(FoobarLove(*names))
            else:
                unreadable += 1
        count = values.get("PLAY_COUNT_DB") or ""
        if named and "?" not in (names[0], names[2]) and count.isdecimal() and int(count):
            songs.append(FoobarSong(
                play_count=int(count), first_played=time(values.get("FIRST_PLAYED_DB")),
                last_played=time(values.get("LAST_PLAYED_DB")),
                tags=dict(zip(("artist", "album", "title"), (names[0], names[1].strip("?"), names[2])))))
    return FoobarSource(tuple(songs), tuple(loves), unreadable)


def open_read_only(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FoobarFormatError(f"{path.name} was not found.")
    address = path.resolve().as_posix()
    # Exactly three slashes before a drive letter, and four before a network computer's name.
    root = "file://" if address.startswith("/") else "file:///"
    try:
        return sqlite3.connect(f"{root}{quote(address)}?mode=ro", uri=True, timeout=BUSY_SECONDS)
    except sqlite3.OperationalError as error:
        raise FoobarFormatError(f"{path.name} could not be opened: {error}.") from error


def _rows(connection: sqlite3.Connection, query: str, parameters: Iterable[object] = ()) -> list[tuple]:
    try:
        return connection.execute(query, tuple(parameters)).fetchall()
    except sqlite3.DatabaseError as error:
        # This connection only reads. "readonly" means a save that foobar2000 itself still has to undo.
        if any(sign in str(error) for sign in ("locked", "busy", "readonly")):
            raise FoobarBusyError("foobar2000 is saving its database.") from error
        raise FoobarFormatError(f"The foobar2000 database could not be read: {error}.") from error


def _require_version(connection: sqlite3.Connection, query: str, name: str) -> None:
    versions = [str(version) for version, in _rows(connection, query)]
    if versions != ["1"]:
        raise FoobarFormatError(f"{name} has an unknown version: {', '.join(versions) or 'none'}.")


def _batches(connection: sqlite3.Connection, table: str) -> Iterator[tuple[int, bytes]]:
    start = _KEY_START
    while rows := _rows(
            connection, f"SELECT key, value FROM {table}_data WHERE key >= ? ORDER BY key LIMIT ?", (start, BATCH_ROWS)):
        yield from rows
        if rows[-1][0] == _KEY_END:
            return
        start = rows[-1][0] + 1


def _lookup(connection: sqlite3.Connection, query: str, values: Iterable[object]) -> Iterator[tuple]:
    values = list(values)
    for start in range(0, len(values), _LOOKUP_ROWS):
        part = values[start:start + _LOOKUP_ROWS]
        yield from _rows(connection, query.format(", ".join("?" * len(part))), part)


def _song_values(value: bytes) -> tuple[int, datetime | None, datetime | None, int | None]:
    if value is None or len(value) != STATISTICS_VALUE.size:
        raise FoobarFormatError("Playback Statistics uses an unknown layout.")
    count, _, first, last, _, rating, _ = STATISTICS_VALUE.unpack(value)
    return count, filetime_to_datetime(first), filetime_to_datetime(last), None if rating == -1 else stars(rating)


def _play_times(value: bytes) -> tuple[tuple[datetime, ...], tuple[datetime, ...]]:
    if value is None or len(value) < PLAY_TIMES_HEADER.size:
        raise FoobarFormatError("Enhanced Playback Statistics uses an unknown layout.")
    version, own, lastfm, _ = PLAY_TIMES_HEADER.unpack_from(value)
    if version != 1 or len(value) != PLAY_TIMES_HEADER.size + 8 * (own + lastfm):
        raise FoobarFormatError("Enhanced Playback Statistics uses an unknown layout.")
    times = [filetime_to_datetime(time) for time in struct.unpack_from(f"<{own + lastfm}Q", value, PLAY_TIMES_HEADER.size)]
    return tuple(filter(None, times[:own])), tuple(filter(None, times[own:]))


def _stored_play_times(connection: sqlite3.Connection) -> dict[int, tuple]:
    if not _rows(connection, "SELECT 1 FROM sqlite_master WHERE name = ?", (f"{PLAY_TIMES_TABLE}_data",)):
        return {}
    return {key: _play_times(value) for key, value in _batches(connection, PLAY_TIMES_TABLE)}


def _times_by_song(connection: sqlite3.Connection, stored: Mapping[int, tuple]) -> tuple[dict[int, tuple], int]:
    """Exact times by statistics key. The two components number songs differently and meet at the file."""
    # Scrobbles alone are no foobar2000 play.
    times = {key: (own, lastfm) for key, (own, lastfm) in stored.items() if own}
    if not times:
        return {}, 0
    key_by_file = {filename: key for key, filename in _lookup(
        connection, f"SELECT key, filename FROM {PLAY_TIMES_TABLE} WHERE key IN ({{}})", times)}
    songs: dict[int, set[int]] = {key: set() for key in times}
    for song, filename in _lookup(
            connection, f"SELECT key, filename FROM {STATISTICS_TABLE} WHERE filename IN ({{}})", key_by_file):
        songs[key_by_file[filename]].add(song)
    found: dict[int, tuple] = {}
    unassigned = 0
    for key, (own, lastfm) in times.items():
        if len(songs[key]) != 1:
            unassigned += len(own)
            continue
        [song] = songs[key]
        earlier_own, earlier_lastfm = found.get(song, ((), ()))
        found[song] = tuple(sorted({*earlier_own, *own})), tuple(sorted({*earlier_lastfm, *lastfm}))
    return found, unassigned


def _files_by_key(connection: sqlite3.Connection, keys: Iterable[int]) -> dict[int, tuple[FoobarFile, ...]]:
    files: dict[int, tuple[FoobarFile, ...]] = {}
    for key, filename in _lookup(connection, f"SELECT key, filename FROM {STATISTICS_TABLE} WHERE key IN ({{}})", keys):
        subsong, _, address = filename.partition("+")
        if not subsong.isdecimal() or not address:
            raise FoobarFormatError("metadb.sqlite names its files in an unknown way.")
        files[key] = (*files.get(key, ()), FoobarFile(address.removeprefix("file://"), int(subsong)))
    return files


def record_id_of(key: int) -> str:
    return f"{key % 2**64:016x}"


def key_of(record_id: str) -> int:
    value = int(record_id, 16)
    return value - 2**64 if value > _KEY_END else value
