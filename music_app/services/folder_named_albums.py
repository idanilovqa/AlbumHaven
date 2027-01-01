"""The album a folder of songs without artist and album tags is by its own names: its folders and its files' names.

Pure and deterministic. A folder that names both an artist and an album ("Artist - 1999 - Album", "Artist/1999 - Album")
is that album. So is a whole folder, whatever is known of its artist: its songs are one numbered row, or their file
names repeat its name. Its artist is then the nearest folder around it that can be one, or the one above for a numbered
work, whose parent is the cycle ("Composer/Cycle/01-Work"); with none, the album is shown without a guessed artist.
A mixed folder, a single song and a folder with a generic name are no album: their songs stay loose tracks. The names
are shown, never written into a file, and a tag of the song's own always comes before them (untagged_folder_albums).
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import PurePosixPath

from music_app.services.filename_evidence import (
    comparable_title,
    is_placeholder,
    names_genre,
    names_no_artist_folder,
    parse_album_folder,
    parse_file_name,
    title_missing,
)

VARIOUS = "Various Artists"
# A lone file is a whole album only when it is this long; a shorter one is a single song.
ONE_FILE_ALBUM_SECONDS = 20 * 60
_VARIOUS_NAMES = frozenset({
    "va", "v.a", "v/a", "various", "various artists", "разные", "разные исполнители"})
_PARTS = re.compile(r"\s+[-–—]\s+")
# "01-Quiet Opera", "01 Quiet Opera": its place among the works beside it.
_WORK_NUMBER = re.compile(r"^(?:\d{1,3}\s*[-–—._]\s*|0\d{1,2}\s+)(?=[^\W\d])")
_COLLECTION_NAME = re.compile(r"^new\s*\d*$", re.IGNORECASE)
_DISC_FOLDER = re.compile(r"^(?:cd|disc|disk)[\s_-]*(\d{1,2})(?!\d)", re.IGNORECASE)
_DISC_NAME = re.compile(r"(?:cd|disc|disk)[\s_]*(\d{1,2})", re.IGNORECASE)
# One song in so many may be missing from a numbered row.
_ROW_SONGS_A_GAP = 5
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
    """{path: {"album", and "album_artist" and "artist" where they are known, and "title", "track_number",
    "disc_number", "year" where the song has none}} for the ``songs`` of ``folder``, its path under the library root; {}
    where it is no album. ``songs`` are the scan entries of all its files, tagged or not."""
    if not songs or len(songs) == 1 and float(songs[0].get("duration_seconds") or 0) < ONE_FILE_ALBUM_SECONDS:
        return {}
    title, artist, artist_named, disc, year = _folder_names(folder)
    if not title:
        return {}
    # The disc and the number run together in every file's name, or in none.
    together = [_DISC_AND_TRACK.match(PurePosixPath(_path(song)).name) for song in songs]
    read = [_read_file_name(song, match if all(together) else None) for song, match in zip(songs, together)]
    shared, shared_discs, parts = shared_start([names for names, _number, _disc in read]) if len(songs) > 1 \
        else ([], None, [names for names, _number, _disc in read])
    discs = [own or _folder_disc(song) or (shared_discs[place] if shared_discs else disc)
             for place, (song, (_names, _number, own)) in enumerate(zip(songs, read))]
    repeats_title = any(_key(name) == _key(title) for name in (shared if len(songs) > 1 else parts[0]))
    whole = repeats_title or _one_row([
        (held, number or song.get("track_number")) for held, song, (_names, number, _own) in zip(discs, songs, read)])
    ahead = [name for name in shared if _key(name) not in (_key(title), _key(artist))]
    if not artist and ahead:
        artist = ahead.pop(0)  # "Artist - Title" throughout.
    all_name_it = bool(artist) and any(_key(name) == _key(artist) for name in shared)
    # What is left of each name may start with its song's own artist.
    singers = [_key(names[0]) if len(names) > 1 else "" for names in parts]
    each_named = all(singers) and not ahead
    several = (each_named and not artist_named and _key(artist) not in singers
               and len(set(singers)) > 2 and len(set(singers)) * 2 > len(singers))
    own_singer = each_named and bool(artist) and all(
        key == _key(artist) or key.startswith((f"{_key(artist)} feat", f"{_key(artist)} ft")) for key in singers)
    if not (artist and (artist_named or year or own_singer or all_name_it and artist == _path_artist(folder))) \
            and not (whole and _titled(parts) and not _names_no_album(title)):
        return {}
    split = several or own_singer or each_named and artist == VARIOUS
    album_artist = VARIOUS if several else artist
    held = {}
    for song, names, own_disc, (_names, number, _own) in zip(songs, parts, discs, read):
        shown = " - ".join(names[1:] if split else [*ahead, *names])
        singer = names[0] if split else album_artist
        filled = {"title": shown if title_missing(song.get("title"), _path(song)) else None,
                  "track_number": number, "disc_number": own_disc, "year": year}
        held[str(song["path"])] = {
            "album": title, **({"album_artist": album_artist, "artist": singer} if album_artist else {}),
            **{field: value for field, value in filled.items() if value and (field == "title" or not song.get(field))}}
    return held


def shared_start(names: Sequence[Sequence[str]]) -> tuple[list[str], list[int] | None, list[list[str]]]:
    """What every one of ``names``, each split at its dashes, starts with: the artist and the work, or the work alone;
    the disc "Disk 1" among it gives each; and what is left of each, never nothing."""
    shared, discs, left = [], None, [list(parts) for parts in names]
    while left and all(len(parts) > 1 for parts in left):
        first = [parts[0] for parts in left]
        named = [_DISC_NAME.fullmatch(name) for name in first]
        if all(named):
            discs = discs or [int(disc.group(1)) for disc in named]
        elif len({_key(name) for name in first}) == 1:
            shared.append(first[0])
        else:
            break
        left = [parts[1:] for parts in left]
    return shared, discs, left


def _folder_names(folder: str) -> tuple[str, str, bool, int | None, int | None]:
    """(album, artist, whether the folder's own name gives that artist, disc, year); "" for one not known."""
    path = PurePosixPath(folder)
    name = _WORK_NUMBER.sub("", path.name)
    hints = parse_album_folder(str(path.with_name(name)))
    own = parse_album_folder(name)["artist_hint"]
    title, artist, year = str(hints["album"] or ""), str(hints["artist_hint"] or ""), hints["year"]
    disc = _DISC_SUFFIX.search(title)
    title = title[:disc.start()].rstrip(" -") if disc else title
    if is_placeholder("album", title):
        title = ""
    named = bool(own) and _key(own) == _key(artist)
    if named and _key(artist) in _VARIOUS_NAMES:
        artist = VARIOUS
    elif not named or names_no_artist_folder(artist):
        # A year beside the number is an artist's album, not a work of a cycle.
        named, artist = False, _path_artist(folder)
    return title, artist, named, int(disc.group(1)) if disc else None, year


def folder_artist(folder: str) -> str:
    """The artist the folders around an album's folder name, "" for none."""
    return _path_artist(folder)


def _path_artist(folder: str) -> str:
    """The nearest folder around the album's that can be an artist, "" for none. The one right around a numbered work is
    its cycle, and the artist only where nothing further out is."""
    *around, name = PurePosixPath(folder).parts
    outward = [_WORK_NUMBER.sub("", part.replace("_", " ")).strip() for part in reversed(around)]
    usable = [part for part in outward if len(part) > 1 and not names_no_artist_folder(part) and not names_genre(part)]
    work = _WORK_NUMBER.match(name) and not parse_album_folder(_WORK_NUMBER.sub("", name))["year"]
    if work and usable and usable[0] == outward[0] and len(usable) > 1:
        usable = usable[1:]
    if outward and _key(outward[0]) in _VARIOUS_NAMES:
        return VARIOUS
    return usable[0] if usable else ""


def _names_no_album(title: str) -> bool:
    """Whether a folder's name alone is too little for an album: a genre, a disc, a device's own or "New 2"."""
    return names_genre(title) or bool(_COLLECTION_NAME.match(title) or _DISC_FOLDER.match(title)) \
        or parse_file_name(f"{title}.name") is None


def _one_row(places: Sequence[tuple[int | None, object]]) -> bool:
    """Whether the songs' numbers are one row on each disc: every song has one, none twice, and few are missing."""
    if len(places) < 2 or not all(str(number or "").isdigit() for _disc, number in places):
        return False
    rows: dict[int, list[int]] = {}
    for disc, number in places:
        rows.setdefault(disc or 1, []).append(int(str(number)))
    return all(len(set(row)) == len(row) and max(row) - len(row) <= max(1, len(row) // _ROW_SONGS_A_GAP)
               for row in rows.values())


def _titled(parts: Sequence[Sequence[str]]) -> bool:
    """Whether most files are named by a song: "Track 05" throughout names nothing."""
    return sum(bool(names) for names in parts) * 2 > len(parts)


def _folder_disc(song: Mapping[str, object]) -> int | None:
    disc = _DISC_FOLDER.match(PurePosixPath(_path(song)).parent.name)
    return int(disc.group(1)) if disc else None


def _read_file_name(song: Mapping[str, object], together: re.Match | None) -> tuple[list[str], int | None, int | None]:
    """(what the file is named, split at its dashes, number, disc); ``together``: its disc and number where they are
    one."""
    name = PurePosixPath(_path(song)).name
    parsed = parse_file_name(f"{together[1]}-{together[2]} {name[together.end():]}" if together else name) or {}
    title = comparable_title(str(parsed.get("title") or ""))
    names = [*_PARTS.split(str(parsed.get("artist") or "")), *_PARTS.split(title)] if title else []
    return [name for name in names if name], parsed.get("number"), parsed.get("disc")


def _path(song: Mapping[str, object]) -> str:
    return str(song["path"]).replace("\\", "/")


def _key(name: object) -> str:
    return " ".join(str(name or "").casefold().split()).strip(" .")
