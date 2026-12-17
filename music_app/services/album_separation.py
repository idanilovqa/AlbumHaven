"""Album separation, the folder rule: which folders of one tag album become separate albums.

Folders whose files carry the same album artist and album tags stay one album unless the same disc and track
number holds different songs in them and they share no song title (generic titles such as "Intro" ignored).
They always stay together when one folder is inside the other, or when their names differ only by a CD, Disc,
Part, Volume or Bonus marker under the same parent (the parts of one album folder). Interleaving numbers and
different discs stay one album; the same songs twice stay one album, which the duplicate check then reads.

Decided from the given tracks alone (folder, disc, track number, title), never from stored choices; the caller
passes one tag album's tracks and its folder siblings, read by key. One pass over the tracks.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping

_WORD = re.compile(r"[^\w]+", re.UNICODE)
# Titles too common to show two folders hold the same song.
_GENERIC_TITLE = re.compile(
    r"^(?:intro|outro|interlude|prelude|untitled|hidden track|bonus track|bonus|track|silence|skit)(?: \d+)?$")
# A trailing CD / Disc / Part / Volume / Bonus marker in a folder name, bracketed or not: "CD1", "Disc 2",
# "Part II", "(Bonus)", "- Bonus Tracks".
_FOLDER_MARKER = re.compile(
    r"[\s\-_.,:]*[\(\[\{]?\s*(?:(?:cd|disc|disk|part|pt|vol|volume)\s*\.?\s*(?:\d+|[ivx]+)"
    r"|bonus(?:\s+(?:cd|disc|disk|tracks?))?)\s*[\)\]\}]?\s*$",
    re.IGNORECASE)


def _title(value: object) -> str:
    return " ".join(_WORD.sub(" ", str(value or "").casefold()).split())


def _position(track: Mapping[str, object]) -> tuple[int, int] | None:
    try:
        number = int(track.get("track_number") or 0)
        disc = int(track.get("disc_number") or 1)
    except (TypeError, ValueError):
        return None
    return (disc or 1, number) if number > 0 else None


def _parent_and_name(folder: str) -> tuple[str, str]:
    parent, _, name = folder.replace("\\", "/").rstrip("/").rpartition("/")
    return parent.casefold(), name


def _unmarked_name(name: str) -> str:
    previous = None
    while previous != name:
        previous, name = name, _FOLDER_MARKER.sub("", name)
    return " ".join(_WORD.sub(" ", name.casefold()).split())


def _nested(left: str, right: str) -> bool:
    a, b = left.replace("\\", "/").casefold().rstrip("/") + "/", right.replace("\\", "/").casefold().rstrip("/") + "/"
    return a.startswith(b) or b.startswith(a)


def _parts_of_one_folder(left: str, right: str) -> bool:
    (left_parent, left_name), (right_parent, right_name) = _parent_and_name(left), _parent_and_name(right)
    if left_parent != right_parent or left_name.casefold() == right_name.casefold():
        return False
    marked = _FOLDER_MARKER.search(left_name) or _FOLDER_MARKER.search(right_name)
    return bool(marked) and _unmarked_name(left_name) == _unmarked_name(right_name)


class _Folder:
    __slots__ = ("path", "songs", "titles")

    def __init__(self, path: str) -> None:
        self.path = path
        self.songs: dict[tuple[int, int], set[str]] = defaultdict(set)
        self.titles: set[str] = set()


def _clash(left: list[_Folder], right: list[_Folder]) -> bool:
    """True when a position holds different songs and no specific song title is shared."""
    left_titles = set().union(*(folder.titles for folder in left))
    if any(left_titles & folder.titles for folder in right):
        return False
    left_songs: dict[tuple[int, int], set[str]] = defaultdict(set)
    for folder in left:
        for position, titles in folder.songs.items():
            left_songs[position] |= titles
    return any(position in left_songs and titles != left_songs[position]
               for folder in right for position, titles in folder.songs.items())


def _kept_together(left: list[_Folder], right: list[_Folder]) -> bool:
    return any(_nested(a.path, b.path) or _parts_of_one_folder(a.path, b.path) for a in left for b in right)


def folder_separation_parts(tracks: Iterable[Mapping[str, object]]) -> list[list[str]]:
    """The given tag album's folders grouped into the albums they make, each part's folders sorted, parts in
    order of their first folder. Folders are taken in path order; each joins the first part it is kept with,
    else the first part it doesn't clash with, else starts a new part."""
    folders: dict[str, _Folder] = {}
    for track in tracks:
        path = str(track.get("folder") or "").strip()
        if not path:
            continue
        folder = folders.get(path) or folders.setdefault(path, _Folder(path))
        title = _title(track.get("title"))
        if title and not _GENERIC_TITLE.match(title):
            folder.titles.add(title)
        if (position := _position(track)) is not None:
            folder.songs[position].add(title)
    parts: list[list[_Folder]] = []
    for path in sorted(folders):
        candidate = [folders[path]]
        home = next((part for part in parts if _kept_together(part, candidate)), None)
        home = home or next((part for part in parts if not _clash(part, candidate)), None)
        if home is None:
            parts.append(candidate)
        else:
            home.extend(candidate)
    return sorted((sorted(folder.path for folder in part) for part in parts), key=lambda part: part[0])
