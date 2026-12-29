"""File-name evidence for albums whose tags are empty or placeholders (every piece of
information available is collected, per file).

Pure and deterministic: a file name gives a track number and title, the album folder and its parent give an
album, a year and an artist hint. A folder artist is only a search hint: the parent folder is often a collection
("Live", "EP's", "New 2"), so it never becomes evidence unless a release credit agrees, and a collection-like
parent is no hint at all. A name without a number is still a title; a placeholder title ("Track 05",
"Untitled") is unknown for that file only, while its number still counts. Two shapes are deliberately not
parsed: disc and track run together ("201-Title") and a year without brackets after the album ("Album - 2016").

When every name is a placeholder, the disc's track lengths alone may name it (``identify_by_disc_toc``): the
one step here that asks MusicBrainz.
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
# "03 - Title", "03. Title", "03 Title", "03_Title", "(03) - Title", "[03] Title"
_TRACK = re.compile(rf"^(?:(\d{{1,3}})|\((\d{{1,3}})\)|\[(\d{{1,3}})\])(?:{_SEPARATOR})(.+)$")
# "03", "Track 03", "track1": a number and no title.
_NUMBER_ONLY = re.compile(r"^(?:(?:audio\s*)?track\s*)?(\d{1,3})$", re.IGNORECASE)
# A vinyl or cassette side place, "A1. Title": its number is no track number.
_SIDE_TRACK = re.compile(r"^[A-H]\d{1,2}\s*[-–._ ]\s*(.+)$")
# A recorder's or camera's own file name ("AUD-2003", "DSC_0001", "REC001"): no title.
_DEVICE_NAME = re.compile(r"^[a-z]{2,5}[-_]?\d{3,}$", re.IGNORECASE)
_LETTER = re.compile(r"[^\W\d_]")
# What ripping programs write where they know no name, in the languages they are used in: English, Spanish,
# Portuguese, French, German, Italian, Dutch, Swedish, Polish, Russian. One that names a track always numbers it.
TRACK_WORDS = r"track|trac|pista|faixa|piste|titel|spur|traccia|spår|utwór|ścieżka|дорожка|трек"
UNKNOWN_ARTISTS = (
    "unknown artist", "artista desconocido", "intérprete desconocido", "artista desconhecido", "artiste inconnu",
    "interprète inconnu", "unbekannter künstler", "unbekannter interpret", "artista sconosciuto", "onbekende artiest",
    "okänd artist", "nieznany wykonawca", "nieznany artysta", "неизвестный исполнитель", "неизвестный артист")
_UNKNOWN_ALBUMS = (
    "unknown", "unknown album", "álbum desconocido", "álbum desconhecido", "album inconnu", "unbekanntes album",
    "album sconosciuto", "onbekend album", "okänt album", "nieznany album", "неизвестный альбом")
# Question marks alone are a title no tag reader could read (matcher 12); "[29]" is the song's number.
_PLACEHOLDER_TITLE = re.compile(
    rf"^((?:{TRACK_WORDS})\s*\d+|untitled|unknown|audio\s*track\s*\d*|\[\d+\]|\?+)$", re.IGNORECASE)
_MAX_TRACK_NUMBER = 199
# A player adds the day and time it read the disc: "Unknown Album (3/15/2008 9:40:44 AM)".
_PLACEHOLDER_ALBUM = re.compile(
    rf"^\[?({'|'.join(_UNKNOWN_ALBUMS)}|untitled)\]?(\s*\(\d[\d./-]+ [\d:.]+(\s*[ap]\.?\s?m\.?)?\))?$", re.IGNORECASE)
_PLACEHOLDER_ARTIST = re.compile(rf"^\[?(unknown|{'|'.join(UNKNOWN_ARTISTS)})\]?$", re.IGNORECASE)

_DASH = "[-–—]"
# A year, also with a collection's ordering letter ("2008a").
_YEAR = r"((?:19|20)\d{2})[a-z]?"
_ARTIST_YEAR_ALBUM = re.compile(rf"^(.+?)\s+{_DASH}\s+{_YEAR}\s+{_DASH}\s+(.+)$")
_YEAR_ARTIST_ALBUM = re.compile(rf"^{_YEAR}\s+{_DASH}\s+(.+?)\s+{_DASH}\s+(.+)$")
# "1999 - Album", "[1999] Album", "1992 (2001 re-release) - Album"
_YEAR_ALBUM = re.compile(rf"^[\(\[]?{_YEAR}[\)\]]?(?:\s*\([^)]*\))?\s*(?:{_DASH}|\.)?\s+(.+)$")
_ARTIST_ALBUM = re.compile(rf"^(.+?)\s+{_DASH}\s+(.+)$")
_LEADING_YEAR = re.compile(rf"^[\(\[]?{_YEAR}[\)\]]?\s*{_DASH}\s*")
_BRACKETED_YEAR = re.compile(rf"\s*[\(\[]{_YEAR}[\)\]]\s*$")
# "CD1", "Disc 2 (Bonus)", "CD1_320" and a bitrate folder "CD_192".
_DISC_FOLDER = re.compile(r"^(?:(cd|disc|disk)[\s_]*\d{1,2}(?:\b|_).*|cd[\s_]+\d{3})$", re.IGNORECASE)
_GENERIC_FOLDERS = frozenset({
    "music", "albums", "complete", "downloads", "new arrivals", "mp3", "flac", "misc", "new",
    "unknown", "unknown artist", "unknown album", "eps", "ep's", "singles", "compilations", "soundtracks", "live",
    "compilation", "solo", "various", "bootlegs", "demos", "альбомы", "синглы", "сборники",
})
# A parent folder that gathers albums rather than naming their artist: "New 2", "!World 2018", "(1985) X",
# a year or number, a discography.
_COLLECTION_FOLDER = re.compile(
    r"^(?:new\b.*|[!\(\[].*|\d+|.*\b(?:19|20)\d{2}\b.*|.*(?:discograph|дискограф).*)$", re.IGNORECASE)

_TLD = r"(?:com|net|org|ru|info|biz|ua|de|co\.uk|to|tv|me|cc|fm|io)"
# Site names that downloads append to titles: "-www.site.com", " - www.site.ru", "(www.site.net)", "[site.org]".
_SITE_JUNK = re.compile(
    rf"(?:\s*[-–]?\s*[\(\[]?\s*www\.[^\s\)\]]+\s*[\)\]]?"
    rf"|\s*[\(\[]\s*[a-z0-9-]+(?:\.[a-z0-9-]+)*\.{_TLD}\s*[\)\]]"
    rf"|\s+[-–]\s+[a-z0-9-]+(?:\.[a-z0-9-]+)*\.{_TLD})\s*$",
    re.IGNORECASE,
)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("_", " ")).strip(" .-–—")


def is_placeholder(field: str, value: object) -> bool:
    """An empty tag, or "Unknown Album"/"Unknown Artist"-like, or a "Track 01"/"Untitled" title."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return True
    pattern = {"album": _PLACEHOLDER_ALBUM, "artist": _PLACEHOLDER_ARTIST, "title": _PLACEHOLDER_TITLE}[field]
    return bool(pattern.match(text))


def names_no_album(value: object) -> bool:
    """An empty album tag, or one a ripping program wrote ("Unknown Album"). One word alone ("Untitled", "Unknown") may
    well be an album's title."""
    text = str(value or "").strip()
    return not text or " " in text and is_placeholder("album", text)


def title_missing(title: object, file_name: str) -> bool:
    """A track title that is a placeholder, or the file name the scanner used for want of a title tag."""
    stem = PureWindowsPath(file_name).stem.strip() if file_name else ""
    return is_placeholder("title", title) or (bool(stem) and str(title or "").strip().casefold() == stem.casefold())


def comparable_title(title: str) -> str:
    """The title compared with MusicBrainz: site junk removed. The stored title keeps the original."""
    return _clean(_SITE_JUNK.sub("", title))


def parse_file_name(name: str, *, folder_artist: str | None = None) -> dict[str, object] | None:
    """{"disc", "number", "title", "artist"} from a file name; None when it gives neither a number nor a
    title. A name without a number is a title alone; a placeholder title ("Untitled", "Track 05", also after
    an artist) is None beside its number."""
    stem = PureWindowsPath(name).stem.strip() if name else ""
    if not stem or stem.startswith(".") or _DEVICE_NAME.match(stem):
        return None
    disc = artist = number = None
    if match := _DISC_TRACK.match(stem):
        disc, number, title = int(match.group(1) or match.group(2)), int(match.group(3)), match.group(4)
    elif match := _ARTIST_TRACK.match(stem):
        artist, number, title = _clean(match.group(1)) or None, int(match.group(2)), match.group(3)
    elif match := _TRACK.match(stem):
        number, title = int(next(group for group in match.groups()[:3] if group)), match.group(4)
    elif match := _NUMBER_ONLY.match(stem):
        number, title = int(match.group(1)), ""
    elif match := _SIDE_TRACK.match(stem):
        title = match.group(1)
    else:
        title = stem
    if number is not None and not 0 < number <= _MAX_TRACK_NUMBER:
        return None
    title = _clean(title)
    if folder_artist and " - " in title:
        head, tail = title.split(" - ", 1)
        if head.casefold() == folder_artist.strip().casefold():
            title = tail.strip()
    compared = comparable_title(title)
    if not _LETTER.search(compared) or any(
            _PLACEHOLDER_TITLE.match(reading) for reading, _artist in title_candidates(compared)):
        title = None
    if number is None and title is None:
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
    if parts and _DISC_FOLDER.match(parts[-1].strip()):
        parts = parts[:-1]
    if not parts:
        return {"artist_hint": None, "album": None, "year": None}
    folder = _clean(parts[-1])
    parent = _clean(parts[-2]) if len(parts) > 1 else None
    if parent and (parent.casefold() in _GENERIC_FOLDERS or _COLLECTION_FOLDER.match(parent)):
        parent = None
    year = None
    if match := _ARTIST_YEAR_ALBUM.match(folder):
        artist, year, album = match.groups()
        artist = _LEADING_YEAR.sub("", artist)
    elif (match := _YEAR_ARTIST_ALBUM.match(folder)) and (
            not parent or parent.casefold() == _clean(match[2]).casefold()):
        # "2025 - Artist - Album" under a collection, or under that artist's own folder.
        year, artist, album = match.groups()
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


# Folders that sort a library by kind of music, or gather it.
_GENRE_FOLDERS = frozenset({
    "alternative", "ambient", "blues", "chanson", "classic", "classical", "classics", "country", "dance", "disco",
    "electronic", "electronica", "folk", "funk", "hard rock", "heavy metal", "hip hop", "hip-hop", "house", "indie",
    "instrumental", "jazz", "k-pop", "j-pop", "latin", "metal", "new age", "opera", "operas", "oratorios", "other",
    "ost", "pop", "progressive", "progressive rock", "prog", "prog rock", "punk", "r&b", "rap", "reggae", "rock",
    "soul", "soundtrack", "spoken word", "symphonies", "techno", "trance", "various genres", "world", "world music",
    "collection", "collections", "my music", "songs", "library", "audio", "box sets", "boxsets", "коллекция", "сборник",
    "классика", "рок", "поп", "джаз", "блюз", "опера", "шансон", "народная", "разное", "саундтреки", "музыка",
})


def names_genre(name: str) -> bool:
    return " ".join(name.casefold().split()) in _GENRE_FOLDERS


def names_no_artist_folder(name: str) -> bool:
    """Whether a folder's name says nothing of an artist: empty, a placeholder, a number, a collection, a disc or a
    device's own name."""
    return not _LETTER.search(name) or is_placeholder("artist", name) or name.casefold() in _GENERIC_FOLDERS \
        or any(pattern.match(name) for pattern in (_COLLECTION_FOLDER, _DISC_FOLDER, _DEVICE_NAME))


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
    readings = {track_id: title_candidates(comparable_title(track["title"]))
                for track_id, track in parsed.items() if track.get("title")}
    split = bool(readings) and all(len(options) > 1 for options in readings.values())
    for track in out["tracks"]:
        found = parsed.get(track.get("id"))
        if not found:
            continue
        if track["id"] in readings and title_missing(track.get("title"), found.get("file_name") or ""):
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


# A disc TOC names a disc only from this many tracks up, every length within a few seconds.
_TOC_MIN_TRACKS = 5
_TOC_SECONDS = 3


def _name_unusable(title: object) -> bool:
    """A title that names nothing: a placeholder, or a file name that gives no title ("01. Track01")."""
    return is_placeholder("title", title) or not (parse_file_name(f"{title}.name") or {}).get("title")


def identify_by_disc_toc(album: dict[str, object], client) -> dict[str, object]:
    """The album with its track titles (and a placeholder album title) taken from the CD whose disc TOC
    its track lengths give, when no name says anything ("Track 01", "Untitled" throughout). Asked only
    for one disc of five or more tracks numbered 1..N; a hit counts only with as many tracks, each length
    within 3 s, and every such hit with one tracklist. Otherwise, or when MusicBrainz does not answer,
    the album is returned unchanged and stays undecided. Filled fields are flagged derived."""
    tracks = list(album.get("tracks") or [])
    if len(tracks) < _TOC_MIN_TRACKS or not all(_name_unusable(track.get("title")) for track in tracks) \
            or len({track.get("disc_number") or 1 for track in tracks}) > 1:
        return album
    ordered = sorted(tracks, key=lambda track: int(track.get("track_number") or 0))
    seconds = [float(track.get("duration_seconds") or 0) for track in ordered]
    if [int(track.get("track_number") or 0) for track in ordered] != list(range(1, len(ordered) + 1)) \
            or min(seconds) <= 0:
        return album
    found = client.lookup_disc_toc(seconds)
    if found.get("classification") != "complete":
        return album
    hits = [(release.get("title") or "", tuple(track.get("title") or "" for track in medium.get("tracks") or []))
            for release in found.get("releases") or [] for medium in release.get("media") or []
            if len(medium.get("tracks") or []) == len(seconds) and all(
                track.get("length") and abs(track["length"] / 1000 - local) <= _TOC_SECONDS
                for track, local in zip(medium["tracks"], seconds))]
    if len({titles for _album_title, titles in hits}) != 1:
        return album
    # A release may itself list "Track 01"s: those stay as they are.
    titles = {id(track): title for track, title in zip(ordered, hits[0][1]) if not _name_unusable(title)}
    out = {**album, "derived": list(album.get("derived") or []), "tracks": [
        {**track, "title": titles[id(track)], "derived": [*(track.get("derived") or []), "title"]}
        if id(track) in titles else track for track in tracks]}
    album_titles = {album_title for album_title, _titles in hits}
    if is_placeholder("album", album.get("title")) and len(album_titles) == 1 and all(album_titles):
        out["title"] = album_titles.pop()
        out["derived"].append("title")
    return out
