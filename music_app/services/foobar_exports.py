"""Reads the statistics files foobar2000 exports: Playback Statistics XML and Text Tools text."""
from __future__ import annotations

import codecs
import csv
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path

from music_app.services.foobar_statistics import (
    STATISTICS_ID, FoobarFile, FoobarFormatError, FoobarSong, FoobarSource, filetime_to_datetime, stars)

_MISSING = {"", "?", "N/A"}
_LOVE_COLUMNS = ("favorite", "favorites", "liked", "like", "loved", "love")
# Anything else, such as a formula foobar2000 could not run, is no love.
_LOVED = {"1", "♥", "❤"}
_TAG_COLUMNS = ("artist", "album_artist", "album", "date", "discnumber", "tracknumber", "title")
_RECORD_ID = re.compile(r"[0-9a-f]{16}")
# Only a file written with quoted fields starts a list of times this way.
_QUOTED_TIMES = '\t"[""'
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def read_xml_export(path: Path) -> FoobarSource:
    """Songs by record ID only; `foobar_database.read_song_files` finds their files."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as error:
        raise FoobarFormatError(f"The Playback Statistics file is damaged: {error}.") from error
    if root.tag != "PlaybackStatistics" or root.get("Version") != "3.0" or root.get("Mapping") != STATISTICS_ID:
        raise FoobarFormatError("This is not a Playback Statistics 3.0 file.")
    songs = (_xml_song(entry.attrib) for entry in root.iter("Entry"))
    return FoobarSource(tuple(song for song in songs if song.play_count or song.rating))


def _xml_song(entry: Mapping[str, str]) -> FoobarSong:
    record_id = entry.get("ID", "")
    if not _RECORD_ID.fullmatch(record_id):
        raise FoobarFormatError(f"Playback Statistics entry {record_id!r} has no valid ID.")
    try:
        count, first, last, rating = (
            int(entry.get(name, "0")) for name in ("Count", "FirstPlayed", "LastPlayed", "Rating"))
    except ValueError as error:
        raise FoobarFormatError(f"Playback Statistics entry {record_id} is damaged.") from error
    return FoobarSong(
        record_id=record_id, play_count=count, rating=stars(rating) if "Rating" in entry else None,
        first_played=filetime_to_datetime(first), last_played=filetime_to_datetime(last))


def read_text_export(path: Path, zone: tzinfo) -> FoobarSource:
    """A standard or enhanced Text Tools export. `zone` is where its local times were written."""
    rows = _text_rows(path)
    clock = _written_clock(rows, zone)
    songs = (_text_song(row, clock) for row in rows)
    return FoobarSource(
        tuple(song for song in songs if song.play_count or song.rating or song.play_times or song.loved), clock=clock)


class _Row:
    """One line, whose damaged values are reported by line and column."""

    def __init__(self, number: int, values: Mapping[str, str]) -> None:
        self.number = number
        self.values = values

    def text(self, column: str) -> str:
        value = self.values.get(column, "").strip()
        return "" if value in _MISSING else value

    def error(self, column: str) -> FoobarFormatError:
        return FoobarFormatError(f"Text export row {self.number}: {column} is damaged.")

    def number_in(self, column: str, allowed: range) -> int | None:
        value = self.text(column)
        if not value:
            return None
        if not value.isdecimal() or int(value) not in allowed:
            raise self.error(column)
        return int(value)

    def local_time(self, column: str) -> datetime | None:
        value = self.text(column)
        return self._parse_local(column, value) if value else None

    def local_times(self, column: str) -> list[datetime]:
        return [self._parse_local(column, value) for value in self._list(column)]

    def exact_times(self, column: str) -> list[datetime]:
        try:
            return [_EPOCH + timedelta(milliseconds=value) for value in self._list(column)]
        except (TypeError, OverflowError) as error:
            raise self.error(column) from error

    def _parse_local(self, column: str, value: object) -> datetime:
        try:
            if len(value) != len("2024-07-01 12:00:05"):
                raise ValueError(value)
            return datetime.fromisoformat(value)
        except (TypeError, ValueError) as error:
            raise self.error(column) from error

    def _list(self, column: str) -> list:
        text = self.text(column)
        if text in ("", "[]"):  # Most songs, so worth not parsing.
            return []
        try:
            values = json.loads(text)
        except ValueError as error:
            raise self.error(column) from error
        if not isinstance(values, list):
            raise self.error(column)
        return values


def _text_rows(path: Path) -> list[_Row]:
    data = path.read_bytes()
    encoding = "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as error:
        raise FoobarFormatError("The text export is not saved as Unicode text.") from error
    quoting = csv.QUOTE_MINIMAL if _QUOTED_TIMES in text else csv.QUOTE_NONE
    # Only line feeds end a row: a title may hold any other line separator.
    lines = csv.reader((line + "\n" for line in text.split("\n")), delimiter="\t", quoting=quoting)
    try:
        (_, header), *table = [(lines.line_num, values) for values in lines]
    except csv.Error as error:
        raise FoobarFormatError(f"Text export row {lines.line_num} is damaged: {error}.") from error
    if not {"path", "play_count"} <= set(header) or len(set(header)) != len(header):
        raise FoobarFormatError("The text export needs one path and one play_count column.")
    rows = []
    for number, values in table:
        if not values:
            continue
        if len(values) != len(header):
            raise FoobarFormatError(f"Text export row {number}: expected {len(header)} columns, found {len(values)}.")
        rows.append(_Row(number, dict(zip(header, values))))
    return rows


def _written_clock(rows: Iterable[_Row], zone: tzinfo) -> tzinfo:
    """The zone, unless the file's own exact times prove its local times use one fixed offset all year."""
    pairs = {
        (local, exact)
        for row in rows
        for prefix in ("played_times", "lastfm_played_times")
        for local, exact in zip(row.local_times(prefix), row.exact_times(f"{prefix}_js"))
    }
    if all(exact.astimezone(zone).replace(tzinfo=None) == local for local, exact in pairs):
        return zone
    offsets = {local - exact.replace(tzinfo=None) for local, exact in pairs}
    return timezone(offsets.pop()) if len(offsets) == 1 else zone


def _text_song(row: _Row, clock: tzinfo) -> FoobarSong:
    def exact(local: datetime | None) -> datetime | None:
        return local and local.replace(tzinfo=clock).astimezone(timezone.utc)

    def times(prefix: str) -> tuple[datetime, ...]:
        return tuple(row.exact_times(f"{prefix}_js") or map(exact, row.local_times(prefix)))

    return FoobarSong(
        files=(FoobarFile(row.values["path"]),),
        tags={column: row.values[column] for column in _TAG_COLUMNS if column in row.values},
        play_count=row.number_in("play_count", range(2**32)) or 0,
        rating=row.number_in("rating", range(1, 6)),
        first_played=exact(row.local_time("first_played")), last_played=exact(row.local_time("last_played")),
        play_times=times("played_times"), lastfm_times=times("lastfm_played_times"),
        loved=any(row.text(column) in _LOVED for column in _LOVE_COLUMNS))
