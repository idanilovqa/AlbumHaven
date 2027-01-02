"""What the disk says about covers the user chose: there, gone, or not known.

A missing answer is not a missing file: a drive that is off, a share that does not answer and a folder that
cannot be read all report "not found" or fail. A chosen cover counts as gone only when its folder answered.

A publication asks before it takes the inventory lock, which a user's save needs too: ChosenCoverDisk lists
folders and reads pictures there, compares each file's date and size once more at the end, and each answer is a
CoverProof. Under the lock a proof is compared with the album's stored choice alone, never with the disk. The date
and size stay with a choice that followed its file (``followed_cover``) until the next proof finds the same file
there, so a picture replaced in between is not kept.

So a save waits for the disk only when a watcher's pass has reserved its album's files: the pass keeps them while it
asks about that album's cover. A root that lists its folders but hangs on single files is not told apart from a slow
one.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
import stat
from typing import NamedTuple

from music_app.services.album_local_membership import physical_album_folder, physical_album_root

_FILE_NOT_FOUND = 2  # Windows: the folder answered and does not hold the file
_PATH_NOT_FOUND = 3  # Windows: a folder on the way is missing, or the drive is


def absent_cover_path(metadata: Mapping[str, object]) -> str:
    """Where the album's choice was when it was found gone; empty once another cover was chosen."""
    absent = metadata.get("absent_cover")
    if not isinstance(absent, Mapping) or absent.get("cover_revision") != str(metadata.get("cover_revision") or ""):
        return ""
    return str(absent.get("path") or "")


def followed_cover_stamp(album: Mapping[str, object]) -> Stamp | None:
    """The date and size of the file the shown choice followed, until a later proof has found that file again."""
    followed = album.get("followed_cover")
    if not isinstance(followed, Mapping) or (followed.get("path"), followed.get("cover_revision")) != (
            album.get("cover_path"), str(album.get("cover_revision") or "")):
        return None
    return int(followed["date"]), int(followed["size"])


def own_cover_places(name: str, track_paths: Iterable[str]) -> list[Path]:
    """Where a cover called ``name`` lies when it moved along with these tracks: beside them or their disc folders."""
    places: dict[str, Path] = {}
    for track_path in track_paths:
        folder = Path(track_path).parent
        in_disc_folder = physical_album_root(track_path) != physical_album_folder(track_path)
        for own in (folder, folder.parent) if in_disc_folder else (folder,):
            places.setdefault(os.path.normcase(own), own / name)
    return [places[key] for key in sorted(places)]


Stamp = tuple[int, int]  # a file's date (ns) and size


class PictureRead(NamedTuple):
    """A picture's content, and the file it was read from as it was then."""

    sha256: str
    file: tuple[int, int, int, int]


def picture_file(found: os.stat_result) -> tuple[int, int, int, int]:
    return found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns


def read_picture(path: str | Path, found: os.stat_result) -> PictureRead:
    """``found``: the file as it was before. An OSError when it cannot be read, or changed meanwhile."""
    from music_app.services import cover_workflow  # its image libraries load with the first read

    file = picture_file(found)
    revision, stamp = cover_workflow.cover_revision_and_stamp(Path(path))
    if stamp != file[:1:-1]:
        raise OSError("The picture changed while it was read.")
    return PictureRead(revision, file)


@dataclass(frozen=True)
class CoverProof:
    """What the disk said about one album's choice, for the state it was read in."""

    state: str
    change: dict[str, object] | None  # what must change on the album, or None: the choice stays as it is


def choice_state(album: Mapping[str, object]) -> str:
    """The album's stored choice; a proof counts only while it is unchanged."""
    return json.dumps([album.get(field) for field in ("cover_path", "cover_revision", "selected_covers", "absent_cover")],
                      sort_keys=True)


def file_stamp(path: str | Path) -> Stamp:
    stored = os.stat(path)
    return stored.st_mtime_ns, stored.st_size


def is_plainly_missing(path: str, *, folder_answered: bool = False) -> bool:
    """Without a proof, one question: the file is gone from a folder that answered."""
    try:
        return not stat.S_ISREG(os.stat(path).st_mode)
    except FileNotFoundError as error:
        return folder_answered or getattr(error, "winerror", None) == _FILE_NOT_FOUND
    except OSError:
        return False


class ChosenCoverDisk:
    """One publication's questions to the disk, asked before its lock. Each folder is listed at most once, and a
    library root that does not answer is asked once: nothing else in it is touched after that, and every choice
    there stays as it is. ``pictures`` holds what the publication has read already, and gets what is read here: no
    picture is read twice for one publication."""

    def __init__(
        self, load_library_roots: Callable[[], Iterable[str]], pictures: dict[str, PictureRead] | None = None,
    ) -> None:
        self._load_library_roots = load_library_roots
        self._pictures = {} if pictures is None else pictures
        self._library_roots: dict[str, Path] | None = None  # read at the first answer that needs them
        self._folders: dict[Path, bool | None] = {}  # listed, missing, or None: did not answer
        self._silent_roots: set[Path] = set()
        self.stamps: dict[str, Stamp | None] = {}  # the file each answer rests on; None: not there

    def is_gone(self, path: Path, revision: str) -> bool:
        """The stored file is gone, or, when ``revision`` is given, the file there holds other bytes."""
        if self._is_silent(path):
            return False
        try:
            stored = os.stat(path)
            self.stamps[str(path)] = (stored.st_mtime_ns, stored.st_size)
            if not stat.S_ISREG(stored.st_mode):
                return True
            return bool(revision) and self._revision(path, stored) != revision
        except OSError as error:
            self.stamps[str(path)] = None
            return self._proves_missing(path, error)

    def find(self, places: Iterable[str], revision: str) -> str | None:
        """The first of ``places`` that holds exactly the chosen bytes. Without a recorded revision nothing is proven."""
        for place in places if revision else ():
            path = Path(place)
            if self._is_silent(path):
                continue
            try:
                stored = os.stat(path)
                if stat.S_ISREG(stored.st_mode) and self._revision(path, stored) == revision:
                    return place
            except OSError as error:
                self._proves_missing(path, error)  # a root that does not answer is not asked again
        return None

    def ask_again(self) -> None:
        """The roots and folders answer anew: one of them may have gone silent since."""
        self._folders.clear()

    def holds(self, path: str, stamp: Stamp | None) -> bool:
        """The file still has this date and size, or, for None, is still not there."""
        place = Path(path)
        if self._is_silent(place):
            return False
        try:
            return file_stamp(place) == stamp
        except OSError as error:
            return self._proves_missing(place, error) and stamp is None

    def _revision(self, path: Path, stored: os.stat_result) -> str:
        read = self._pictures.get(str(path))
        if read is None or read.file != picture_file(stored):
            read = self._pictures[str(path)] = read_picture(path, stored)
        self.stamps[str(path)] = read.file[:1:-1]  # its date and size
        return read.sha256

    def _proves_missing(self, path: Path, error: OSError) -> bool:
        """Whether the failure is true of the file, and not of its folder, drive or share."""
        code = getattr(error, "winerror", None)
        if code == _FILE_NOT_FOUND:
            return True
        root, in_library = self._root(path)
        if not self._folder_answer(root, root):
            self._silent_roots.add(root)
            return False
        if not in_library or not isinstance(error, FileNotFoundError) or code not in (None, _PATH_NOT_FOUND):
            return False
        return self._folder_answer(path.parent, root) is not None

    def _folder_answer(self, folder: Path, root: Path) -> bool | None:
        if folder not in self._folders:
            above = True if folder == root else self._folder_answer(folder.parent, root)
            self._folders[folder] = _lists(folder, must_hold_something=folder == root) if above else above
        return self._folders[folder]

    def _root(self, path: Path) -> tuple[Path, bool]:
        """The library root that holds ``path``; outside every library its drive or share, which proves no absence."""
        if self._library_roots is None:
            self._library_roots = {os.path.normcase(Path(root)): Path(root) for root in self._load_library_roots()}
        for parent in path.parents:
            if os.path.normcase(parent) in self._library_roots:
                return parent, True
        return Path(path.anchor), False

    def _is_silent(self, path: Path) -> bool:
        return bool(self._silent_roots) and self._root(path)[0] in self._silent_roots


def _lists(folder: Path, *, must_hold_something: bool) -> bool | None:
    """True when the folder can be listed, False when it is missing, None when it did not answer.

    A sleeping drive can list empty, so a root that lists nothing, or is missing, did not answer."""
    try:
        with os.scandir(folder) as entries:
            return True if next(entries, None) is not None or not must_hold_something else None
    except FileNotFoundError:
        return None if must_hold_something else False
    except OSError:
        return None
