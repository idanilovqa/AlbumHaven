"""What the disk says about a cover the user chose: there, gone, or not known.

A missing answer is not a missing file: a drive that is off, a share that does not answer and a folder that
cannot be read all report "not found" or fail. A chosen cover counts as gone only when its folder answered.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
import os
from pathlib import Path
import stat

from music_app.services.album_local_membership import physical_album_folder, physical_album_root

_WINDOWS_FILE_NOT_FOUND = 2  # ERROR_FILE_NOT_FOUND: the folder answered and does not hold the file


def _revision(path: Path) -> str:
    from music_app.services.cover_workflow import cover_revision_for_path  # its image libraries load with the first read

    return cover_revision_for_path(path)


def _lists_something(folder: Path) -> bool:
    with os.scandir(folder) as entries:
        return next(entries, None) is not None


def _its_folder_answered(path: Path, error: FileNotFoundError, library_roots: Callable[[], Iterable[str]]) -> bool:
    """Whether "not found" is true of the file, and not of its folder, drive or share.

    Windows tells the two apart. Elsewhere, and when the folder is missing too, the library root must list
    something (a sleeping drive can list empty), and no folder between it and the file may fail to be read."""
    if getattr(error, "winerror", None) == _WINDOWS_FILE_NOT_FOUND:
        return True
    parents = {os.path.normcase(parent): parent for parent in path.parents}
    roots = [parents[key] for root in library_roots() if (key := os.path.normcase(Path(root))) in parents]
    if not roots:
        return False
    root = max(roots, key=lambda folder: len(folder.parts))
    try:
        if not _lists_something(root):
            return False
        for folder in path.parents:
            if folder == root:
                break
            try:
                _lists_something(folder)
                break
            except FileNotFoundError:
                continue  # this folder is gone as well: its own folder decides
    except OSError:
        return False
    return True


def chosen_cover_is_gone(path: Path, revision: str, library_roots: Callable[[], Iterable[str]]) -> bool:
    """The stored file is gone, or, when ``revision`` is given, the file there holds other bytes."""
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return True
        return bool(revision) and _revision(path) != revision
    except FileNotFoundError as error:
        return _its_folder_answered(path, error, library_roots)
    except OSError:
        return False  # an unreadable file proves nothing: the choice is left as it is


def find_chosen_cover(places: Iterable[str], revision: str) -> str | None:
    """The first of ``places`` that holds exactly the chosen bytes. Without a recorded revision nothing is proven."""
    for place in places if revision else ():
        try:
            if stat.S_ISREG(os.stat(place).st_mode) and _revision(Path(place)) == revision:
                return place
        except OSError:
            continue
    return None


def own_cover_places(name: str, track_paths: Iterable[str]) -> list[Path]:
    """Where a cover called ``name`` lies when it moved along with these tracks: beside them or their disc folders."""
    places: dict[str, Path] = {}
    for track_path in track_paths:
        folder = Path(track_path).parent
        in_disc_folder = physical_album_root(track_path) != physical_album_folder(track_path)
        for own in (folder, folder.parent) if in_disc_folder else (folder,):
            places.setdefault(os.path.normcase(own), own / name)
    return [places[key] for key in sorted(places)]
