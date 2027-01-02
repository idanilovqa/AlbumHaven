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
import json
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


_ALBUMS_OF_TRACKS_SQL = "select distinct album_id from library.local_tracks where id = any(%(track_ids)s::bigint[])"
_SHOWN_SQL = "select cover_path, metadata from library.local_albums where id = %(album_id)s"
_KEEP_BEFORE_JOIN_SQL = """update library.local_albums
    set metadata = jsonb_set(metadata, '{cover_before_join}', %(before)s::jsonb)
    where id = %(album_id)s and metadata ? 'cover_before_join'"""


def read_moved_covers(connection, moves: Iterable[Mapping[str, object]]) -> dict[str, object] | None:
    """Before the publication of a folder moved whole (its pictures went with its music): the albums of its tracks
    and the pictures whose content decides whether a chosen cover moved (moved_track_files). The caller holds no
    lock. None for a list that moved no file without a track."""
    from music_app.services.moved_track_files import _mapping, pictures_of

    moves = list(moves)
    track_ids = sorted({int(move["track_id"]) for move in moves if move.get("track_id") is not None})
    if not track_ids or all(move.get("track_id") is not None for move in moves):
        return None
    album_ids = [int(_mapping(row)["album_id"]) for row in connection.execute(
        _ALBUMS_OF_TRACKS_SQL, {"track_ids": track_ids}).fetchall()]
    moved = [{"old_path": str(move["source"]), "new_path": str(move["target"]), "album_id": album_id}
             for album_id in album_ids for move in moves]
    return {"album_ids": album_ids, "moved": moved, "pictures": pictures_of(connection, moved)}


def _shown(connection, album_id: int) -> tuple[list[object], object]:
    from music_app.services.moved_track_files import _mapping

    row = connection.execute(_SHOWN_SQL, {"album_id": album_id}).fetchone()
    if row is None:
        return [None, None, None], None
    row = _mapping(row)
    metadata = row["metadata"] if isinstance(row["metadata"], Mapping) else {}
    return ([row["cover_path"], metadata.get("remote_cover_url"), metadata.get("selected_covers")],
            metadata.get("cover_before_join"))


def carry_moved_covers(connection, carried: Mapping[str, object]) -> None:
    """In the publication of a folder moved whole: each album's chosen cover and ordered covers that lay in it take
    their new paths (moved_track_files.move_chosen_covers), and what the album remembers of the cover it showed
    before a join follows: the cover the join shows (``shown``) stays what the row shows now, and the paths it had
    before take the new place of a file this move carried."""
    from music_app.services.moved_track_files import move_chosen_covers

    before = {album_id: _shown(connection, album_id) for album_id in carried["album_ids"]}
    move_chosen_covers(connection, carried["moved"], carried["pictures"])
    places = {os.path.normcase(str(move["old_path"])): str(move["new_path"]) for move in carried["moved"]}

    def placed(path: object) -> object:
        return places.get(os.path.normcase(path), path) if isinstance(path, str) else path

    for album_id, (shown, kept) in before.items():
        if not isinstance(kept, Mapping):
            continue
        changed = dict(kept)
        if kept.get("shown") == shown:
            changed["shown"] = _shown(connection, album_id)[0]
        changed["cover_path"] = placed(kept.get("cover_path"))
        if isinstance(fields := kept.get("fields"), Mapping):
            fields = dict(fields)
            if "selected_local_cover_source_path" in fields:
                fields["selected_local_cover_source_path"] = placed(fields["selected_local_cover_source_path"])
            if isinstance(fields.get("selected_covers"), list):
                fields["selected_covers"] = [
                    {**cover, "path": placed(cover.get("path"))} if isinstance(cover, Mapping) else cover
                    for cover in fields["selected_covers"]]
            changed["fields"] = fields
        if changed != dict(kept):
            connection.execute(_KEEP_BEFORE_JOIN_SQL, {"album_id": album_id, "before": json.dumps(changed)})


def remove_left_disc_folders(paths: Iterable[str]) -> None:
    """After the files at ``paths`` went back where they came from: the disc folder ("CD<n>") each stood in, and the
    album folder above it, are removed where they are empty. Any other folder stays. No folder is listed: only the
    folders the files themselves stood in are tried, the deepest first."""
    left: set[str] = set()
    for folder in {_above(str(path)) for path in paths}:
        inside = []
        for _level in range(3):
            inside.append(folder)
            if _PLACED.fullmatch(_base(folder)):
                left.update(inside, [_above(folder)])
                break
            folder = _above(folder)
    for folder in sorted(left, key=len, reverse=True):
        with contextlib.suppress(OSError):
            os.rmdir(folder)  # Only an empty folder goes.


def remove_emptied(folder: str, *, walk=os.walk) -> None:
    """Remove the folder a disc left, and the folders inside it, where they are empty. One that still holds a file
    stays."""
    for path, _folders, _names in sorted(walk(folder), key=lambda entry: len(entry[0]), reverse=True):
        with contextlib.suppress(OSError):
            os.rmdir(path)
