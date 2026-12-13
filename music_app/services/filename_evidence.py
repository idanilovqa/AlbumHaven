"""File-name evidence for albums whose tags are empty or placeholders (Delivery 2, owner decision 2026-12-13).

Pure and deterministic: a file name gives a track number and title, the album folder and its parent give an
album, a year and an artist hint. A folder artist is only a search hint: the parent folder is often a collection
("Live", "EP's"), so it never becomes evidence unless a release credit agrees. Names with no clear pattern give
nothing, and so do placeholder titles ("Track 05", "Untitled"). Two shapes are deliberately not parsed: disc and
track run together ("201-Title") and a year without brackets after the album ("Album - 2016").
"""
from __future__ import annotations

import re
from pathlib import PureWindowsPath

_SEPARATOR = r"\s*[-–._]\s*|\s+"
# "CD1-03 Title", "Disc 2 - 05 - Title", "1-03 Title"
_DISC_TRACK = re.compile(
    rf"^(?:(?:cd|disc|disk)\s*(\d{{1,2}})\s*[-–._ ]\s*|(\d)-)(\d{{1,3}})(?:{_SEPARATOR})(.+)$", re.IGNORECASE)
# "Artist - 03 - Title"
_ARTIST_TRACK = re.compile(r"^(.+?)\s+[-–]\s+(\d{1,3})\s+[-–]\s+(.+)$")
# "03 - Title", "03. Title", "03 Title", "03_Title"
_TRACK = re.compile(rf"^(\d{{1,3}})(?:{_SEPARATOR})(.+)$")
_LETTER = re.compile(r"[^\W\d_]")
_PLACEHOLDER_TITLE = re.compile(r"^(track\s*\d+|untitled|unknown|audio\s*track\s*\d*)$", re.IGNORECASE)
_MAX_TRACK_NUMBER = 199
_PLACEHOLDER_ALBUM = re.compile(r"^\[?(unknown(\s+album)?|untitled)\]?$", re.IGNORECASE)
_PLACEHOLDER_ARTIST = re.compile(r"^\[?unknown(\s+artist)?\]?$", re.IGNORECASE)

_YEAR = r"((?:19|20)\d{2})"
_ARTIST_YEAR_ALBUM = re.compile(rf"^(.+?)\s+[-–]\s+{_YEAR}\s+[-–]\s+(.+)$")
_YEAR_ALBUM = re.compile(rf"^[\(\[]?{_YEAR}[\)\]]?\s*[-–.]?\s+(.+)$")
_ARTIST_ALBUM = re.compile(r"^(.+?)\s+[-–]\s+(.+)$")
_BRACKETED_YEAR = re.compile(rf"\s*[\(\[]{_YEAR}[\)\]]\s*$")
_DISC_FOLDER = re.compile(r"^(cd|disc|disk)\s*\d{1,2}\b.*$", re.IGNORECASE)
_GENERIC_FOLDERS = frozenset({
    "music", "albums", "complete", "downloads", "new arrivals", "mp3", "flac", "misc", "new",
    "unknown", "unknown artist", "unknown album", "eps", "ep's", "singles", "compilations", "soundtracks", "live",
})

_TLD = r"(?:com|net|org|ru|info|biz|ua|de|co\.uk|to|tv|me|cc|fm|io)"
# Site names that downloads append to titles: "-www.site.com", " - www.site.ru", "(www.site.net)", "[site.org]".
_SITE_JUNK = re.compile(
    rf"(?:\s*[-–]?\s*[\(\[]?\s*www\.[^\s\)\]]+\s*[\)\]]?"
    rf"|\s*[\(\[]\s*[a-z0-9-]+(?:\.[a-z0-9-]+)*\.{_TLD}\s*[\)\]]"
    rf"|\s+[-–]\s+[a-z0-9-]+(?:\.[a-z0-9-]+)*\.{_TLD})\s*$",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("_", " ")).strip(" .-–")


def is_placeholder(field: str, value: object) -> bool:
    """An empty tag, or "Unknown Album"/"Unknown Artist"-like, or a "Track 01"/"Untitled" title."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return True
    pattern = {"album": _PLACEHOLDER_ALBUM, "artist": _PLACEHOLDER_ARTIST, "title": _PLACEHOLDER_TITLE}[field]
    return bool(pattern.match(text))


def title_missing(title: object, file_name: str) -> bool:
    """A track title that is a placeholder, or the file name the scanner used for want of a title tag."""
    stem = PureWindowsPath(file_name).stem.strip() if file_name else ""
    return is_placeholder("title", title) or (bool(stem) and str(title or "").strip().casefold() == stem.casefold())


def comparable_title(title: str) -> str:
    """The title compared with MusicBrainz: site junk removed. The stored title keeps the original."""
    return _clean(_SITE_JUNK.sub("", title))


def parse_file_name(name: str, *, folder_artist: str | None = None) -> dict[str, object] | None:
    """{"disc", "number", "title", "artist"} from a file name, or None when it has no clear pattern."""
    stem = PureWindowsPath(name).stem.strip() if name else ""
    disc = artist = None
    if match := _DISC_TRACK.match(stem):
        disc, number, title = int(match.group(1) or match.group(2)), int(match.group(3)), match.group(4)
    elif match := _ARTIST_TRACK.match(stem):
        artist, number, title = _clean(match.group(1)) or None, int(match.group(2)), match.group(3)
    elif match := _TRACK.match(stem):
        number, title = int(match.group(1)), match.group(2)
    else:
        return None
    title = _clean(title)
    if folder_artist and " - " in title:
        head, tail = title.split(" - ", 1)
        if head.casefold() == folder_artist.strip().casefold():
            title = tail.strip()
    compared = comparable_title(title)
    if not 0 < number <= _MAX_TRACK_NUMBER or not _LETTER.search(compared) or _PLACEHOLDER_TITLE.match(compared):
        return None
    return {"disc": disc, "number": number, "title": title, "artist": artist}


def title_candidates(title: str) -> tuple[tuple[str, str | None], ...]:
    """(title, track artist) readings to try: the whole title, then "Artist - Title" split at its first dash."""
    readings = [(title, None)]
    if " - " in title:
        head, tail = (part.strip() for part in title.split(" - ", 1))
        if head and tail:
            readings.append((tail, head))
    return tuple(readings)


def parse_album_folder(relative_folder: str) -> dict[str, object]:
    """{"artist_hint", "album", "year"} from the album folder and its parent; parts not found are None."""
    parts = [part for part in PureWindowsPath(relative_folder or "").parts if part.strip("\\/")]
    if parts and _DISC_FOLDER.match(parts[-1]):
        parts = parts[:-1]
    if not parts:
        return {"artist_hint": None, "album": None, "year": None}
    folder = _clean(parts[-1])
    parent = _clean(parts[-2]) if len(parts) > 1 else None
    if parent and parent.casefold() in _GENERIC_FOLDERS:
        parent = None
    year = None
    if match := _ARTIST_YEAR_ALBUM.match(folder):
        artist, year, album = match.groups()
    elif match := _YEAR_ALBUM.match(folder):
        (year, album), artist = match.groups(), parent
    elif match := _ARTIST_ALBUM.match(folder):
        artist, album = match.groups()
    else:
        artist, album = parent, folder
    if bracketed := _BRACKETED_YEAR.search(album):
        year, album = year or bracketed.group(1), album[:bracketed.start()]
    artist, album = (_clean(value) if value else None for value in (artist, album))
    if album and album.casefold() in _GENERIC_FOLDERS:
        album = None
    return {"artist_hint": artist or None, "album": album or None, "year": int(year) if year else None}


def overlay_filename_evidence(album: dict[str, object], evidence: dict[str, object] | None) -> dict[str, object]:
    """The album as the matcher reads it: placeholder tags filled from file-name evidence, each filled field
    listed in "derived". Real tags are never replaced, and the folder artist hint is never used in place of a
    tag. Titles are filled in their comparable form (site junk removed); the stored evidence keeps the original.
    When every parsed title reads "Artist - Title", the shared form is split off as the track artist."""
    evidence = evidence or {}
    out = {**album, "derived": [], "tracks": [{**track, "derived": []} for track in album.get("tracks") or []]}
    if is_placeholder("album", out.get("title")) and evidence.get("parsed_album"):
        out["title"] = evidence["parsed_album"]
        out["derived"].append("title")
    if not out.get("year") and evidence.get("parsed_year"):
        out["year"] = evidence["parsed_year"]
        out["derived"].append("year")
    parsed = {track["track_id"]: track for track in evidence.get("tracks") or []
              if evidence.get("state") == "parsed"}
    readings = {track_id: title_candidates(comparable_title(track["title"])) for track_id, track in parsed.items()}
    split = bool(readings) and all(len(options) > 1 for options in readings.values())
    for track in out["tracks"]:
        found = parsed.get(track.get("id"))
        if not found or not title_missing(track.get("title"), found.get("file_name") or ""):
            continue
        title, artist = readings[track["id"]][1 if split else 0]
        artist = artist or found.get("artist")
        track["title"] = title
        track["derived"].append("title")
        if artist and is_placeholder("artist", track.get("artist")):
            track["artist"] = artist
            track["derived"].append("artist")
        if not track.get("track_number") and found.get("number"):
            track["track_number"] = found["number"]
            track["derived"].append("track_number")
    return out
