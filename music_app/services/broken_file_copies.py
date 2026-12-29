"""The good copy of a broken file: the one playable file of the same song beside it in its folder.

A broken file (0 bytes, or no sound found in it, migration 0954) often has no tag to compare, so the song is read from
the two file names: the same track number and the same title, a misread name also by its repaired form ("Ð¯" is "Я").
Every other file of that number must name the same song, and exactly one of them must be a good file: anything else
leaves open which one is the copy.

Read per folder of the broken files among the rows being evaluated, never for the library. Migration 0968 has the
folder's entry evaluated again when a file of it comes, goes, moves or breaks.
"""
from __future__ import annotations

import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import PureWindowsPath
from typing import Any

from music_app.services.filename_evidence import comparable_title, parse_file_name
from music_app.services.utils import repair_display_text

# Names only: a folder can hold thousands of files, and few of them share a broken file's number. The folder is
# written as 0088's index holds it.
_FOLDER_NAMES_SQL = """
    select files.library_root_id as root_id, files.scan_physical_parent as folder, files.private_path as path
    from (select distinct broken.library_root_id, broken.scan_physical_parent
          from library.local_track_files broken
          where broken.private_path = any(%(paths)s) and broken.scan_cache_stale is false) folders
    join library.local_track_files files
      on files.library_root_id = folders.library_root_id
     and library.local_file_folder_key(files.private_path) = folders.scan_physical_parent
     and files.scan_cache_stale is false
"""
_COPIES_SQL = """
    select files.private_path as path, files.metadata #> '{scan_cache,file_entry}' as entry,
           files.file_size_bytes is distinct from 0
             and jsonb_typeof(files.metadata #> '{scan_cache,file_entry,audio_read_problem}') is distinct from 'object'
             as good,
           tracks.title, tracks.duration_seconds
    from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    where files.private_path = any(%(paths)s) and files.scan_cache_stale is false
"""
_SHOWN_TAGS = ("artist", "album", "year", "codec", "bitrate", "sample_rate", "bit_depth")


def _name_readings(stem: str) -> set[str]:
    """The name as it is, and as it read before its letters were misread."""
    readings = {stem, repair_display_text(stem) or stem}
    try:
        readings.add(stem.encode("latin-1").decode("utf-8"))
    except UnicodeError:
        pass
    return readings


def _songs(path: str) -> dict[tuple[int | None, int], set[str]]:
    """{(disc, track number): titles} a file's name gives; empty for a name without both a number and a title."""
    songs: dict[tuple[int | None, int], set[str]] = defaultdict(set)
    for reading in _name_readings(PureWindowsPath(path).stem):
        found = parse_file_name(f"{reading}.name") or {}
        if found.get("number") and found.get("title"):
            title = unicodedata.normalize("NFC", comparable_title(str(found["title"])))
            songs[found["disc"], found["number"]].add(" ".join(title.casefold().split()))
    return dict(songs)


def _number_of(songs: Mapping[tuple[int | None, int], set[str]]) -> tuple[int | None, int] | None:
    return next(iter(songs)) if len(songs) == 1 else None


def _same_number(left: tuple[int | None, int] | None, right: tuple[int | None, int] | None) -> bool:
    return bool(left and right) and left[1] == right[1] and (None in (left[0], right[0]) or left[0] == right[0])


def files_of_the_same_song(broken_paths: Iterable[str], folder_paths: Iterable[str]) -> dict[str, list[str]]:
    """{broken file: the folder's other files of its number}, where every one of them names its song. A name does not
    tell whether a file is good."""
    songs = {path: _songs(path) for path in folder_paths}
    by_number: dict[int, list[str]] = defaultdict(list)
    for path, named in songs.items():
        if number := _number_of(named):
            by_number[number[1]].append(path)
    found = {}
    for path in broken_paths:
        named = songs.get(path) or _songs(path)
        number = _number_of(named)
        others = [other for other in by_number.get(number[1], ())
                  if other != path and _same_number(number, _number_of(songs[other]))] if number else []
        if others and all(named[number] & songs[other][_number_of(songs[other])] for other in others):
            found[path] = others
    return found


def load_good_copies(connection: Any, broken_paths: Iterable[str]) -> dict[str, dict[str, object]]:
    """{broken file: its good copy as an open entry shows it}. Nothing is read when no file is broken."""
    broken = sorted({path for path in broken_paths if path})
    if not broken:
        return {}
    folders: dict[tuple[object, object], list[str]] = defaultdict(list)
    for row in connection.execute(_FOLDER_NAMES_SQL, {"paths": broken}).fetchall():
        folders[row["root_id"], row["folder"]].append(str(row["path"]))
    songs: dict[str, list[str]] = {}
    asked = set(broken)
    for paths in folders.values():
        songs.update(files_of_the_same_song([path for path in paths if path in asked], paths))
    if not songs:
        return {}
    copies = {}
    for row in connection.execute(_COPIES_SQL, {"paths": sorted({other for others in songs.values() for other in others})}).fetchall():
        if row["good"]:
            entry = row["entry"] if isinstance(row["entry"], Mapping) else {}
            copies[str(row["path"])] = {
                "path": str(row["path"]), "title": str(entry.get("title") or row["title"] or ""),
                "duration_seconds": row["duration_seconds"], **{field: entry.get(field) for field in _SHOWN_TAGS},
            }
    good = {}
    for path, others in songs.items():
        playable = [other for other in others if other in copies]
        if len(playable) == 1:
            disc, number = _number_of(_songs(playable[0]))
            good[path] = {**copies[playable[0]], "disc_number": disc, "track_number": number}
    return good


def copy_sources(pairs: Iterable[tuple[str, Mapping[str, object]]]) -> list[dict[str, object]]:
    """The "Duplicate copies" an open entry shows for its broken files: the broken ones, then the good ones by album.
    Both name the song alike, which is how a row finds its other copy. No copy offers to delete a folder: the two
    share theirs."""
    broken: dict[str, list[dict[str, object]]] = defaultdict(list)
    good: dict[tuple[str, str], list[dict[str, object]]] = defaultdict(list)
    for path, copy in pairs:
        folder = str(PureWindowsPath(path).parent) if "\\" in path else path.replace("\\", "/").rpartition("/")[0]
        song = {field: copy.get(field) for field in ("title", "disc_number", "track_number")}
        broken[folder].append({"path": path, **song})
        if copy not in good[folder, str(copy.get("album") or "")]:
            good[folder, str(copy.get("album") or "")].append(dict(copy))
    return [{"folder_path": folder, "tracks": tracks, "deletable": False}
            for folder, tracks in [*broken.items(), *((key[0], tracks) for key, tracks in good.items())]]
