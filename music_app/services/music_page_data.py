"""What a web page's source says of its album for programs: structured data (JSON-LD, schema.org's MusicAlbum and
MusicRelease) and, for its names and its day alone, Open Graph.

It is the page's own word, so it counts as its text does and is never run. Where a source describes several albums, as a
shop's front page does, only the one of the page's address is the page's.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping, Sequence
from html import unescape
from urllib.parse import urlsplit

_SCRIPT = re.compile(r"<script\b[^>]{0,500}\bapplication/ld\+json\b[^>]{0,500}>", re.IGNORECASE)
_SCRIPT_END = re.compile(r"</script\b", re.IGNORECASE)
_META = re.compile(r"<meta\b[^>]{1,4000}>", re.IGNORECASE)
_ATTRIBUTE = re.compile(r"""\b(property|name|content)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.IGNORECASE)
# ISO 8601, and as Bandcamp writes it, without the T.
_DURATION = re.compile(r"^P(?:\d+D)?T?(?:(\d{1,3})H)?(?:(\d{1,4})M)?(?:(\d{1,5})(?:\.\d+)?S)?$", re.IGNORECASE)
_ISO_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2})T.*$")
_BY = (re.compile(r"^(?P<title>.+), by (?P<artist>.+)$"), re.compile(r"^(?P<title>.+) by (?P<artist>.+) on Apple Music$"))
_ALBUM, _RELEASE = "MusicAlbum", "MusicRelease"
_SCRIPT_LIMIT, _TRACK_LIMIT, _GENRE_LIMIT = 20, 200, 8


def page_data(url: str, source: str) -> dict[str, object] | None:
    """``{title, artist, tracks: [{disc, title, length in milliseconds or None}], label, catalogue_number, date, genres}`` of the
    one album the source of the page at ``url`` describes, each empty where it does not say; None for no such album."""
    albums = [album for item in _entities(source) if (album := _album(item))]
    if len(albums) > 1:
        albums = [album for album in albums if album["address"] == _address(url)]
    album = albums[0] if len(albums) == 1 else None if albums else _open_graph(source)
    return album and {name: value for name, value in album.items() if name != "address"}


def _entities(source: str) -> Iterator[Mapping[str, object]]:
    """Every album or release the structured data has at its top: not what stands within another one."""
    for place, script in enumerate(_SCRIPT.finditer(source)):
        end = _SCRIPT_END.search(source, script.end())
        if place >= _SCRIPT_LIMIT or end is None:
            return
        try:
            waiting = [json.loads(source[script.end():end.start()])]
        except (ValueError, RecursionError):
            continue
        while waiting:
            item = waiting.pop(0)
            if isinstance(item, list):
                waiting.extend(item[:_TRACK_LIMIT])
            elif isinstance(item, dict):
                if _kinds(item) & {_ALBUM, _RELEASE}:
                    yield item
                else:
                    waiting.extend(item[name] for name in ("@graph", "mainEntity") if name in item)


def _kinds(item: Mapping[str, object]) -> set[str]:
    return {kind.rsplit("/", 1)[-1] for kind in _list(item.get("@type")) if isinstance(kind, str)}


def _album(item: Mapping[str, object]) -> dict[str, object] | None:
    # A release says some of it of itself and the rest of the album it is of; an album has its releases.
    above = [part for part in _list(item.get("releaseOf")) if isinstance(part, dict)][:1]
    releases = [part for part in _list(item.get("albumRelease")) if isinstance(part, dict)]
    title = next((name for part in (item, *above) if (name := _name(part.get("name")))), None)
    if title is None:
        return None
    artists = next((names for part in (item, *above) if (names := _names(part.get("byArtist")))), [])
    labels, numbers = (list(dict.fromkeys(name for part in (item, *releases) for name in _names(part.get(field))))
                       for field in ("recordLabel", "catalogNumber"))
    return {"address": _address(item.get("@id") or item.get("url")), "title": title, "artist": ", ".join(artists) or None,
            "tracks": next((tracks for part in (item, *above) if (tracks := _tracks(part.get("track") or part.get("tracks")))), []),
            # Several are of several editions, of which nothing says which the files are.
            "label": labels[0] if len(labels) == 1 else None, "catalogue_number": numbers[0] if len(numbers) == 1 else None,
            "date": next((_ISO_TIME.sub(r"\1", day) for part in (item, *above) if (day := _name(part.get("datePublished")))), None),
            "genres": [name for name in _names(item.get("genre")) if "://" not in name][:_GENRE_LIMIT]}


def _tracks(value: object) -> list[dict[str, object]]:
    """All of them, or none where one has no name."""
    entries = _list(value.get("itemListElement") if isinstance(value, dict) and "itemListElement" in value else value)
    songs = [entry.get("item") if isinstance(entry, dict) and isinstance(entry.get("item"), dict) else entry for entry in entries]
    tracks = [{"disc": 1, "title": _name(song.get("name")), "length": _milliseconds(song.get("duration"))} for song in songs if isinstance(song, dict)]
    return tracks if len(tracks) == len(songs) <= _TRACK_LIMIT and all(track["title"] for track in tracks) else []


def _milliseconds(value: object) -> int | None:
    found = _DURATION.match(value.strip()) if isinstance(value, str) else None
    hours, minutes, seconds = (int(part or 0) for part in found.groups()) if found else (0, 0, 0)
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 or None


def _open_graph(source: str) -> dict[str, object] | None:
    said: dict[str, str] = {}
    for tag in _META.finditer(source):
        values = {name.casefold(): first or second for name, first, second in _ATTRIBUTE.findall(tag[0])}
        if name := values.get("property") or values.get("name"):
            said.setdefault(name.casefold(), unescape(values.get("content") or ""))
    title = _name(said.get("og:title"))
    if said.get("og:type", "").casefold() not in ("album", "music.album") or title is None:
        return None
    both = next((found for form in _BY if (found := form.match(title))), None)
    return {"title": both["title"] if both else title, "artist": both["artist"] if both else None, "tracks": [], "label": None,
            "catalogue_number": None, "date": _ISO_TIME.sub(r"\1", said.get("music:release_date", "")) or None, "genres": []}


def _list(value: object) -> Sequence[object]:
    return value if isinstance(value, list) else [] if value is None else [value]


def _names(value: object) -> list[str]:
    return [name for part in _list(value) if (name := _name(part.get("name") if isinstance(part, dict) else part))]


def _name(value: object) -> str | None:
    return " ".join(unescape(value).split())[:512] or None if isinstance(value, str) else None


def _address(value: object) -> str | None:
    try:
        parts = urlsplit(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return f"{(parts.hostname or '').removeprefix('www.')}{parts.path.rstrip('/')}" if parts else None


__all__ = ["page_data"]
