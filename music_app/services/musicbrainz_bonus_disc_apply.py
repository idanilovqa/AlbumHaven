"""The Edits Queue's bonus-disc item as the writer applies it (album_bonus_discs.bonus_disc_plan).

The main album's tracks become disc 1 and the bonus album's tracks take the main album's tags with their disc;
both albums' files move into subtitled disc folders under the main album's folder. Nothing is written when a
track has no file of its own, a folder holds a CUE sheet, the main album's folder holds another album's music,
or a move would replace another file. Pure: the caller lists the albums' own folders and checks names on disk.
"""
from __future__ import annotations

import ntpath
import posixpath
from collections.abc import Callable, Iterable, Mapping

from music_app.services.album_bonus_discs import bonus_disc_plan
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
from music_app.services.musicbrainz_corrections_write import AlbumNotWritable


def _native(path: str, like: str) -> str:
    """``path`` (the plan writes "/") with the separators of ``like``, a path as the library stores it."""
    return path.replace("/", "\\") if "\\" in like else path


def _folder(path: str) -> str:
    return (ntpath if "\\" in path else posixpath).dirname(path)


def _has_audio_extension(name: str) -> bool:
    return posixpath.splitext(name)[1].casefold() in LIBRARY_AUDIO_EXTENSIONS


def bonus_disc_writes(item: Mapping[str, object], *, exists: Callable[[str], bool],
                      folder_names: Callable[[str], Iterable[str]]) -> dict[str, object]:
    """The tag updates of each album by file path, the (from, to) moves, and the bonus album's folders to remove once
    empty. ``item`` holds ``main`` and ``bonus`` (title, folder, tracks with track_id and path; the main album also
    album_artist, year, genres), the edition's ``media`` and the bonus album's ``disc_position``."""
    main, bonus = item["main"], item["bonus"]
    albums = {"main": list(main["tracks"]), "bonus": list(bonus["tracks"])}
    if any(not track.get("path") for tracks in albums.values() for track in tracks):
        raise AlbumNotWritable("A CUE sheet's track has no file of its own to move.")
    folders = {side: sorted({_folder(str(track["path"])) for track in tracks}) for side, tracks in albums.items()}
    known = {str(track["path"]) for tracks in albums.values() for track in tracks}
    for side, side_folders in folders.items():
        for folder in side_folders:
            names = list(folder_names(folder))
            if any(name.casefold().endswith(".cue") for name in names):
                raise AlbumNotWritable("A folder holds a CUE sheet; move its disc by hand.")
            separator = "\\" if "\\" in folder else "/"
            if side == "main" and any(_has_audio_extension(name) and f"{folder}{separator}{name}" not in known
                                      for name in names):
                raise AlbumNotWritable("The album's folder holds another album's files; move its disc by hand.")
    plan = bonus_disc_plan(main, bonus, media=list(item["media"]), disc_position=int(item["disc_position"]))
    by_slashes = {str(path).replace("\\", "/"): str(path) for path in known}
    moves = [(by_slashes[source], _native(target, by_slashes[source])) for source, target in plan["moves"]]
    sources, targets = {source for source, _target in moves}, set()
    for source, target in moves:
        if target in targets or (target not in sources and exists(target)):
            raise AlbumNotWritable(f"Moving {posixpath.basename(source.replace(chr(92), '/'))} into its disc folder "
                                   "would replace another file.")
        targets.add(target)
    updates: dict[str, dict[str, dict[str, object]]] = {"main": {}, "bonus": {}}
    for side, tracks in albums.items():
        for track in tracks:
            tags = dict(plan["tags"][int(track["track_id"])])
            if isinstance(tags.get("genre"), list):
                tags["genre"] = "; ".join(str(genre) for genre in tags["genre"])
            updates[side][str(track["path"])] = tags
    return {"main_updates": updates["main"], "bonus_updates": updates["bonus"], "moves": moves,
            "bonus_folders": folders["bonus"]}
