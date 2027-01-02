"""A joined album's disc folder moves under one album folder (the Edits Queue's folder row of such a disc).

The row (musicbrainz_correction_kinds.disc_folder_rows) names "<year> - <album>/CD<n>". That album folder stands in
the folder the user named on the row, else the one named on another disc's row of the album, else the folder that
holds the album folder of a disc already in its place, else the folder that holds the first disc's own album folder
(``folder_above_album``: the artist's folder where the library is laid out so; the code knows no more of it). Where
none can be told the row has no folder until the user names one.

``disc_folder_plans`` is pure: from the album's rows and tracks. ``folder_file_moves`` lists the one folder it is
given: every file in it moves with its disc, its music with its track and any other file (a cover, a booklet, a log)
without one, each keeping its name and its place inside the folder. CUE sheets are left to the file step, which
carries a sheet with the files it plays. A folder that also holds another album's music moves nothing.
"""
from __future__ import annotations

import contextlib
import ntpath
import os
import posixpath
import re
from collections.abc import Callable, Iterable, Mapping

from music_app.services.album_separation import folder_above_album
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
from music_app.services.musicbrainz_file_steps import FileStepFailed

OTHER_ALBUM = "This folder also holds another album's files, so the disc stays where it is."
_PLACED = re.compile(r"CD\d{1,2}$")
_SHEET_ENDINGS = (".cue", ".cue.inactive")


def _paths(path: str):
    return ntpath if "\\" in path else posixpath


def _base(path: str) -> str:
    return path.replace("\\", "/").rstrip("/").rpartition("/")[2]


def _above(path: str) -> str:
    return _paths(path).dirname(path.rstrip("\\/"))


def disc_folder_plans(album: Mapping[str, object],
                      picked: Iterable[Mapping[str, object]] | None = None) -> list[dict[str, object]]:
    """The album's disc folder rows (the picked ones, when given), each with the folder its disc is in now
    (``source``), the folder that holds the album folder (``holder``; ``home`` is the one it has while the user names
    none on the row), the disc's new folder (``target``) and the disc's tracks. A row whose track has no file is left
    out; one whose holder cannot be told has an empty holder and no target."""
    from music_app.services.musicbrainz_correction_kinds import disc_folder_place
    from music_app.services.musicbrainz_corrections_write import row_identity, with_folders

    rows = sorted(((place[1], row, place[0]) for row in album.get("rows") or () if (place := disc_folder_place(row))),
                  key=lambda entry: entry[0])
    if not rows:
        return []
    tracks = with_folders(album.get("tracks") or ())
    folder_of = {int(track["track_id"]): str(track["folder"]) for track in tracks if track.get("track_id") is not None}
    name = rows[0][2]

    def source_of(row: Mapping[str, object]) -> str | None:
        return folder_of.get(int(row.get("local_track_id") or 0))

    placed = next((folder for folder in sorted(set(folder_of.values()))
                   if _PLACED.fullmatch(_base(folder)) and _base(_above(folder)) == name), None)
    first = next((source for _disc, row, _name in rows if (source := source_of(row))), None)
    usual = _above(_above(placed)) if placed else folder_above_album(first) if first else ""
    wanted = None if picked is None else {row_identity(row) for row in picked}
    plans = []
    for disc, row, _name in rows:
        source = source_of(row)
        if source is None or (wanted is not None and row_identity(row) not in wanted):
            continue
        home = next((str(other["move_parent"]) for _disc, other, _name in rows
                     if other is not row and other.get("move_parent")), usual)
        holder = str(row.get("move_parent") or home)
        plans.append({"row": row, "source": source, "holder": holder, "home": home,
                      "target": _paths(holder).join(holder, name, f"CD{disc}") if holder else "",
                      "tracks": [track for track in tracks if str(track["folder"]) == source]})
    return plans


def folder_file_moves(plan: Mapping[str, object], known: Iterable[str], *,
                      walk: Callable[[str], Iterable[tuple[str, list[str], list[str]]]] = os.walk,
                      ) -> list[dict[str, object]]:
    """The moves ({source, target, track_id or None}) of everything in the plan's folder into its new one. ``known``
    holds the paths of the album's own music. Raises FileStepFailed when the folder holds music that is not the
    album's."""
    source, target = str(plan["source"]), str(plan["target"])
    paths = _paths(source)
    own = {os.path.normcase(str(path)) for path in known}
    track_of = {os.path.normcase(str(track["path"])): int(track["track_id"]) for track in plan["tracks"]}
    moves: list[dict[str, object]] = []
    for folder, _folders, names in walk(source):
        for name in sorted(names):
            path = paths.join(folder, name)
            key = os.path.normcase(path)
            if name.casefold().endswith(_SHEET_ENDINGS):
                continue
            if paths.splitext(name)[1].casefold() in LIBRARY_AUDIO_EXTENSIONS and key not in own:
                raise FileStepFailed(OTHER_ALBUM)
            inside = path[len(source.rstrip("\\/")):].lstrip("\\/")
            moves.append({"source": path, "target": _paths(target).join(target, inside), "track_id": track_of.get(key)})
    return moves


def remove_left_disc_folders(paths: Iterable[str]) -> None:
    """After the files at ``paths`` went back where they came from: the disc folder ("CD<n>") each stood in, and the
    album folder above it, are removed where they are empty. Any other folder stays."""
    for folder in sorted({_above(str(path)) for path in paths}):
        for _level in range(3):
            if _PLACED.fullmatch(_base(folder)):
                remove_emptied(folder)
                with contextlib.suppress(OSError):
                    os.rmdir(_above(folder))
                break
            folder = _above(folder)


def remove_emptied(folder: str, *, walk=os.walk) -> None:
    """Remove the folder a disc left, and the folders inside it, where they are empty. One that still holds a file
    stays."""
    for path, _folders, _names in sorted(walk(folder), key=lambda entry: len(entry[0]), reverse=True):
        with contextlib.suppress(OSError):
            os.rmdir(path)
