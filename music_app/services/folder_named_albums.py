"""The album a folder of songs without artist and album tags is by its own names: its folders and its files' names.

Pure and deterministic, and cautious: a folder that does not name both an artist and an album stays loose tracks. The
folder's own name may give both ("Artist - 1999 - Album"). A parent folder is the artist where the album's folder has a
year ("Artist/1999 - Album"), and otherwise only where every file name says so too: a parent is as often a genre or a
collection. The names are shown, never written into a file, and a tag of the song's own always comes before them
(untagged_folder_albums).
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import PurePosixPath

from music_app.services.filename_evidence import (
    comparable_title,
    is_placeholder,
    names_no_artist_folder,
    parse_album_folder,
    parse_file_name,
    title_candidates,
    title_missing,
)

VARIOUS = "Various Artists"
# A lone file is a whole album only when it is this long; a shorter one is a single song.
ONE_FILE_ALBUM_SECONDS = 20 * 60
_VARIOUS_NAMES = frozenset({
    "va", "v.a", "v/a", "various", "various artists", "разные", "разные исполнители"})
_DISC_FOLDER = re.compile(r"^(?:cd|disc|disk)[\s_-]*(\d{1,2})(?!\d)", re.IGNORECASE)
# "201-Title": disc 2, track 1.
_DISC_AND_TRACK = re.compile(r"^([1-9])(\d{2})\s*[-–. ]\s*(?=\D)")
# "Album CD2", "Album (Disc 2)"
_DISC_SUFFIX = re.compile(r"[\s,_-]*[\(\[]?\b(?:cd|disc|disk)[\s_-]*(\d{1,2})[\)\]]?$", re.IGNORECASE)


@lru_cache(maxsize=4096)
def album_folder(folder: str) -> str:
    """The folder whose songs stand together: the one around a disc folder, else the folder itself."""
    parent, _, name = folder.rpartition("/")
    return parent if parent and _DISC_FOLDER.match(name) else folder


def folder_named_songs(folder: str, songs: Sequence[Mapping[str, object]]) -> dict[str, dict[str, object]]:
    """{path: {"album", "album_artist", "artist", and "title", "track_number", "disc_number", "year" where the song has
    none}} for the untagged ``songs`` of ``folder``, its path under the library root; {} where it is no album.
    ``songs`` are scan entries, each with its length known."""
    if not songs or len(songs) == 1 and float(songs[0].get("duration_seconds") or 0) < ONE_FILE_ALBUM_SECONDS:
        return {}
    # The disc and the number run together in every file's name, or in none.
    together = [_DISC_AND_TRACK.match(PurePosixPath(_path(song)).name) for song in songs]
    names = [_named_by_its_file(song, match if all(together) else None) for song, match in zip(songs, together)]
    artists = [artist for _title, artist, _number, _disc in names]
    found = _album_names(folder, artists)
    if not found:
        return {}
    album, disc, album_artist, artist_in_titles, year = found
    held = {}
    for song, (title, artist, number, own_disc) in zip(songs, names):
        folder_disc = _DISC_FOLDER.match(PurePosixPath(_path(song)).parent.name)
        own_disc = own_disc or (int(folder_disc.group(1)) if folder_disc else disc)
        shown = title if artist_in_titles else " - ".join(filter(None, (artist, title)))
        filled = {"title": shown if title_missing(song.get("title"), _path(song)) else None,
                  "track_number": number, "disc_number": own_disc, "year": year}
        held[str(song["path"])] = {
            "album": album, "album_artist": album_artist,
            "artist": artist if artist_in_titles else album_artist,
            **{field: value for field, value in filled.items() if value and (field == "title" or not song.get(field))}}
    return held


def _album_names(folder: str, artists: Sequence[str | None]) -> tuple[str, int | None, str, bool, int | None] | None:
    """(album, disc, album artist, whether each file name starts with its song's artist, year)."""
    hints = parse_album_folder(folder)
    own = parse_album_folder(PurePosixPath(folder).name)
    title, artist, year = str(hints["album"] or ""), str(hints["artist_hint"] or ""), hints["year"]
    disc = _DISC_SUFFIX.search(title)
    title = title[:disc.start()].rstrip(" -") if disc else title
    if not title or is_placeholder("album", title):
        return None
    if _key(artist) in _VARIOUS_NAMES:
        artist = VARIOUS
    elif names_no_artist_folder(artist):
        artist = ""
    keys = {_key(name) for name in artists}
    each_named = all(artists)
    # A folder's own artist stands; a parent's gives way to file names that name one artist after another.
    several = (each_named and not own["artist_hint"] and _key(artist) not in keys
               and len(keys) > 2 and len(keys) * 2 > len(artists))
    artists_own = each_named and bool(artist) and all(
        key == _key(artist) or key.startswith((f"{_key(artist)} feat", f"{_key(artist)} ft")) for key in keys)
    if not artist or not (_key(own["artist_hint"]) in (_key(artist), *(_VARIOUS_NAMES if artist == VARIOUS else ()))
                          or year or artists_own):
        return None
    return (title, int(disc.group(1)) if disc else None, VARIOUS if several else artist,
            several or artists_own or each_named and artist == VARIOUS, year)


def _named_by_its_file(song: Mapping[str, object], together: re.Match | None,
                       ) -> tuple[str, str | None, int | None, int | None]:
    """(title, artist, number, disc) as the file is named; ``together``: its disc and number where they are one."""
    name = PurePosixPath(_path(song)).name
    parsed = parse_file_name(f"{together[1]}-{together[2]} {name[together.end():]}" if together else name) or {}
    title = comparable_title(str(parsed.get("title") or ""))
    artist = parsed.get("artist")
    if not artist and len(readings := title_candidates(title)) > 1:
        title, artist = readings[1]
    return title, artist, parsed.get("number"), parsed.get("disc")


def _path(song: Mapping[str, object]) -> str:
    return str(song["path"]).replace("\\", "/")


def _key(name: object) -> str:
    return " ".join(str(name or "").casefold().split()).strip(" .")
