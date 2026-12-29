"""Reads local playlist files: foobar2000 (.fpl, .fplite), M3U, PLS, XSPF, Windows Media (.wpl, .zpl) and ASX.

Pure: bytes in, the entries in their written order out. An entry keeps what its file says about the song: the path,
and the names where the format has them.
"""
from __future__ import annotations

import html
import re
import struct
from collections.abc import Callable
from functools import lru_cache
from pathlib import PurePath
from typing import NamedTuple
from urllib.parse import unquote
from xml.etree import ElementTree

# The largest file accepted. A foobar2000 playlist of 60,000 songs is about 40 MB.
MAX_PLAYLIST_BYTES = 64 * 1024 * 1024
MAX_ENTRIES = 200_000

_FPL_SIGNATURE = bytes.fromhex("e1a09c91f83c7742852c3bcc1401d3f2")
_FPL_NAMES = {"artist": "artist", "album artist": "album_artist", "album": "album", "title": "title",
              "tracknumber": "number", "discnumber": "disc"}
_LEADING_NUMBER = re.compile(r"\s*(\d{1,4})(?!\d)")


class PlaylistFileError(ValueError):
    """The file cannot be read as a playlist; the message is for the page."""


class PlaylistEntry(NamedTuple):
    path: str
    artist: str = ""
    album_artist: str = ""
    album: str = ""
    title: str = ""
    number: int | None = None
    disc: int | None = None
    # A song inside a file (a cue sheet's track): its file alone does not name it.
    subsong: int = 0
    # The audio file such a song is a part of, where the playlist says it: the path may name the cue sheet.
    audio: str = ""
    seconds: float | None = None


def read_playlist(filename: str, data: bytes) -> list[PlaylistEntry]:
    reader = _READERS.get(PurePath(filename).suffix.lower())
    if reader is None:
        raise PlaylistFileError(f"This file type is not supported. Choose one of: {', '.join(SUPPORTED_EXTENSIONS)}.")
    if len(data) > MAX_PLAYLIST_BYTES:
        raise PlaylistFileError(f"This playlist is larger than {MAX_PLAYLIST_BYTES // (1024 * 1024)} MB.")
    try:
        entries = reader(data)
    except PlaylistFileError:
        raise
    except (struct.error, IndexError, ValueError, ElementTree.ParseError) as error:
        raise PlaylistFileError("This playlist file is damaged or not what its name says.") from error
    if len(entries) > MAX_ENTRIES:
        raise PlaylistFileError(f"This playlist holds more than {MAX_ENTRIES:,} entries.")
    return entries


def _read_fpl(data: bytes) -> list[PlaylistEntry]:
    """foobar2000's own format: a table of texts, then one record per entry that points into it."""
    if data[:16] != _FPL_SIGNATURE:
        raise PlaylistFileError("This is not a foobar2000 playlist of a known version.")
    [size] = struct.unpack_from("<I", data, 16)
    texts = data[20:20 + size]
    known: dict[int, str] = {}
    layouts: dict[tuple[int, ...], list[tuple[str, int]]] = {}

    def text(offset: int) -> str:
        if offset not in known:
            known[offset] = texts[offset:texts.index(b"\0", offset)].decode("utf-8", "replace")
        return known[offset]

    position = 20 + size
    [count] = struct.unpack_from("<I", data, position)
    position += 4
    entries = []
    for _ in range(count):
        flags, name, subsong = struct.unpack_from("<III", data, position)
        position += 12
        names: dict[str, str] = {}
        seconds = None
        if flags & 1:
            # File size, time, length, four gain values, then the number of the song's tag words.
            [seconds] = struct.unpack_from("<d", data, position + 16)
            [words_count] = struct.unpack_from("<I", data, position + 40)
            position += 44
            words = struct.unpack_from(f"<{words_count}I", data, position)
            position += 4 * words_count
            names = _fpl_names(words, text, layouts)
            if subsong:
                names["audio"] = _fpl_audio(words, text)
        entries.append(_entry(_local_path(text(name)), subsong=subsong, seconds=seconds, **names))
    return entries


def _fpl_names(words: tuple[int, ...], text: Callable[[int], str],
               layouts: dict[tuple[int, ...], list[tuple[str, int]]]) -> dict[str, str]:
    """A record's tags: the key count, two words about the technical fields, a pair (value index, name) per
    key, the number of values, then the values. `layouts` keeps where the names' values are, as most records have
    the same few sets of keys."""
    if not words:
        return {}
    pairs_end = 3 + 2 * words[0]
    pairs = words[3:pairs_end]
    if pairs not in layouts:
        places: dict[str, int] = {}
        for index, name in zip(pairs[::2], pairs[1::2]):
            if field := _FPL_NAMES.get(text(name).lower()):
                places.setdefault(field, pairs_end + 1 + index)
        layouts[pairs] = list(places.items())
    return {field: text(words[place]) for field, place in layouts[pairs]}


def _fpl_audio(words: tuple[int, ...], text: Callable[[int], str]) -> str:
    """The file a cue sheet's song plays from: one of the technical fields, whose (name, value) pairs end the record."""
    technical = words[len(words) - 2 * words[1]:] if words else ()
    return next((text(value) for name, value in zip(technical[::2], technical[1::2])
                 if text(name) == "referenced_file"), "")


def _read_fplite(data: bytes) -> list[PlaylistEntry]:
    return [_entry(_local_path(line)) for line in _lines(data)]


def _read_m3u(data: bytes) -> list[PlaylistEntry]:
    entries, names, seconds = [], {}, None
    for line in _lines(data):
        if not line.startswith("#"):
            entries.append(_entry(_local_path(line), seconds=seconds, **names))
            names, seconds = {}, None
        elif line[:8].upper() == "#EXTINF:":
            length, _comma, shown = line[8:].partition(",")
            names.update(_artist_and_title(shown))
            seconds = _number(length)
        elif line[:8].upper() == "#EXTALB:":
            names["album"] = line[8:]
        elif line[:8].upper() == "#EXTART:":
            names["album_artist"] = line[8:]
    return entries


def _read_pls(data: bytes) -> list[PlaylistEntry]:
    files: dict[int, str] = {}
    titles: dict[int, str] = {}
    for line in _lines(data):
        found = re.match(r"(file|title)(\d+)\s*=(.*)", line, re.I)
        if found:
            (files if found[1].lower() == "file" else titles)[int(found[2])] = found[3].strip()
    return [_entry(_local_path(files[number]), **_artist_and_title(titles.get(number, ""))) for number in sorted(files)]


def _read_xspf(data: bytes) -> list[PlaylistEntry]:
    entries = []
    for track in _xml(data).iter():
        if _tag(track) != "track":
            continue
        values = {_tag(child): (child.text or "").strip() for child in reversed(track)}
        entries.append(_entry(_local_path(values.get("location", "")), artist=values.get("creator", ""),
                              album=values.get("album", ""), title=values.get("title", ""),
                              number=values.get("tracknum", "")))
    return entries


def _read_wpl(data: bytes) -> list[PlaylistEntry]:
    """Windows Media Player's and Zune's playlists; Zune's also name the songs."""
    entries = []
    for media in _xml(data).iter():
        if _tag(media) == "media":
            values = {name.lower(): value for name, value in media.attrib.items()}
            entries.append(_entry(_local_path(values.get("src", "")), artist=values.get("trackartist", ""),
                                  album_artist=values.get("albumartist", ""), album=values.get("albumtitle", ""),
                                  title=values.get("tracktitle", "")))
    return entries


def _read_asx(data: bytes) -> list[PlaylistEntry]:
    """ASX is written by hand as often as not (unclosed tags, bare "&"), so it is read as text, not as XML."""
    entries = []
    for block in re.findall(r"<entry\b.*?(?=<entry\b|\Z)", _text(data), re.I | re.S):
        ref = re.search(r"<ref\b[^>]*?\bhref\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", block, re.I)
        if ref:
            named = {name: found[1] for name in ("title", "author")
                     if (found := re.search(rf"<{name}\s*>(.*?)</{name}\s*>", block, re.I | re.S))}
            entries.append(_entry(_local_path(html.unescape(ref[1] or ref[2] or "")),
                                  artist=html.unescape(named.get("author", "")),
                                  title=html.unescape(named.get("title", ""))))
    return entries


def _entry(path: str, *, number: object = None, disc: object = None, subsong: int = 0, seconds: float | None = None,
           **names: str) -> PlaylistEntry:
    return PlaylistEntry(path, number=_number(number), disc=_number(disc), subsong=subsong, seconds=seconds or None,
                         **{name: value.replace("\0", "").strip() for name, value in names.items()})


@lru_cache(maxsize=4096)
def _number(value: object) -> int | None:
    found = _LEADING_NUMBER.match(str(value)) if value else None
    return int(found[1]) if found else None


def _artist_and_title(shown: str) -> dict[str, str]:
    artist, dash, title = shown.partition(" - ")
    return {"artist": artist, "title": title} if dash else {"title": shown}


def _local_path(written: str) -> str:
    """The path an entry's address names. foobar2000 writes `file://D:\\Music` as is; a web address
    (`file:///D:/My%20Music`) is escaped."""
    path = written.replace("\0", "").strip()
    if path[:8].lower() == "file:///":
        path = unquote(path[8:])
        return path if re.match(r"[A-Za-z]:", path) else f"/{path}"
    if path[:17].lower() == "file://localhost/":
        return unquote(path[17:])
    return path[7:] if path[:7].lower() == "file://" else path


def _lines(data: bytes) -> list[str]:
    return [line for line in map(str.strip, _text(data).splitlines()) if line]


def _text(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Older players wrote the computer's own code page. Words of high bytes only are Cyrillic, single ones Latin.
        cyrillic = sum(map(len, re.findall(rb"[\xc0-\xff]{3,}", data))) * 2 > len(re.findall(rb"[\x80-\xff]", data))
        return data.decode("cp1251" if cyrillic else "cp1252", "replace")


def _xml(data: bytes) -> ElementTree.Element:
    text = _text(data)
    # A playlist declares no entities; one that does could expand without end.
    if re.search(r"<!(?:doctype|entity)\b", text, re.I):
        raise PlaylistFileError("This playlist file is damaged or not what its name says.")
    return ElementTree.fromstring(re.sub(r"^\s*(?:<\?.*?\?>\s*)+", "", text, flags=re.S))


def _tag(element: ElementTree.Element) -> str:
    return str(element.tag).rpartition("}")[2].lower()


_READERS: dict[str, Callable[[bytes], list[PlaylistEntry]]] = {
    ".fpl": _read_fpl, ".fplite": _read_fplite, ".m3u": _read_m3u, ".m3u8": _read_m3u, ".pls": _read_pls,
    ".xspf": _read_xspf, ".wpl": _read_wpl, ".zpl": _read_wpl, ".asx": _read_asx,
}
SUPPORTED_EXTENSIONS = tuple(_READERS)
