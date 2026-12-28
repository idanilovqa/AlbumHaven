"""Album separation, the folder rule: which folders of one tag album become separate albums.

Folders whose files carry the same album artist and album tags stay one album unless the same disc and track
number holds different songs in them and they share no song title (generic titles such as "Intro" and a
leading track number ignored). Two tracks at one position whose lengths agree within 2 seconds are the same
song, whatever their titles. They always stay together when one folder is inside the other, or when their
names differ only by a CD, Disc, Part, Volume or Bonus marker under the same parent, or both start with a
different CD / Disc / Vol / Part number there, or one is the other's Bonus folder, whatever subtitle follows
(the parts of one album folder). Interleaving numbers and
different discs stay one album; the same songs twice stay one album, which the duplicate check then reads. Two
folders of one parent whose names each name an edition ("Original Edition", "Extended Edition") separate when a
position holds different songs, even when they share song titles: each edition is matched by its own tracks.
So do two folders, under any parents, whose names differ only by a release note ("(2017, North Press)",
"(1994, Old Press)"): an album and the single named after it are two releases.

Decided from the given tracks alone (folder, disc, track number, title), never from stored choices; the caller
passes one tag album's tracks and its folder siblings, read by key. One pass over the tracks.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping

from music_app.services.folder_disc_names import name_different_discs
from music_app.services.shared_songs import share_a_song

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
# A folder name starting with a CD / Disc / Disk / Vol / Part number, whatever follows: "CD2 - Nine Nights After",
# "Disc 1", "vol.2 1836 - 1850".
_LEADING_DISC = re.compile(r"^(?:cd|disc|disk|volume|vol|part|pt)[\s_.\-]*(\d{1,2})(?!\d)", re.IGNORECASE)
# A Bonus folder, its marker anywhere in the name and any subtitle after it: "bonus disk (live at Tidal Hall)",
# "Harbor Lights - Bonus CD (Demos)". The text before the marker names the album it belongs to, or nothing.
_BONUS_FOLDER = re.compile(r"^(.*?)[\s\-_.,:]*[\(\[\{]?\s*\bbonus\b", re.IGNORECASE)
# A track number leading a title: "01.Prologue", "02 - Epsilon".
_LEADING_NUMBER = re.compile(r"^\s*\d{1,3}\s*[.\-_)]\s*")
# Two lengths within this many seconds at one position are the same song.
_SAME_LENGTH_SECONDS = 2.0
# A folder name that names an edition: "1996 - Original Edition", "Extended Version", "2011 Remaster".
_EDITION_FOLDER = re.compile(
    r"\b(?:edition|version|remaster(?:ed)?|deluxe|expanded|extended|original|reissue|anniversary)\b", re.IGNORECASE)

# A trailing release note in a folder name: "(2017, North Press)", "[1994, Old Press]".
_RELEASE_NOTE = re.compile(r"\s*[\(\[]\s*(?:19|20)\d{2}\s*,\s*[^)\]]+[)\]]\s*$")


def _title(value: object) -> str:
    return " ".join(_WORD.sub(" ", _LEADING_NUMBER.sub("", str(value or "")).casefold()).split())


def _seconds(track: Mapping[str, object]) -> float | None:
    try:
        seconds = float(track.get("duration_seconds") or 0)
    except (TypeError, ValueError):
        return None
    return seconds if seconds > 0 else None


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


def is_disc_folder_name(name: str) -> bool:
    """Whether a folder's name says a disc or part and nothing else ("CD2"): the folder above it names the album."""
    return bool(name) and not _unmarked_name(name)


def _nested(left: str, right: str) -> bool:
    a, b = left.replace("\\", "/").casefold().rstrip("/") + "/", right.replace("\\", "/").casefold().rstrip("/") + "/"
    return a.startswith(b) or b.startswith(a)


def folder_above_album(folder: str) -> str:
    """The folder that holds the album folder a file stands in: above the album folder, and so two above a disc or part
    folder of it ("CD 2"). "" for a path with none."""
    path = folder.rstrip("\\/")
    parent = path[:max(path.rfind("/"), path.rfind("\\"), 0)]
    return folder_above_album(parent) if path and not _unmarked_name(_parent_and_name(path)[1]) else parent


def _parts_of_one_folder(left: str, right: str) -> bool:
    (left_parent, left_name), (right_parent, right_name) = _parent_and_name(left), _parent_and_name(right)
    if left_parent != right_parent or left_name.casefold() == right_name.casefold():
        return False
    # The numbered disc folders of one album folder, each with its own subtitle.
    left_disc, right_disc = _LEADING_DISC.match(left_name), _LEADING_DISC.match(right_name)
    if left_disc and right_disc:
        return int(left_disc.group(1)) != int(right_disc.group(1))
    for bonus, other in ((left_name, right_name), (right_name, left_name)):
        if (marked := _BONUS_FOLDER.match(bonus)) and (
                not (album := _unmarked_name(marked.group(1))) or album == _unmarked_name(other)):
            return True
    marked = _FOLDER_MARKER.search(left_name) or _FOLDER_MARKER.search(right_name)
    return bool(marked) and _unmarked_name(left_name) == _unmarked_name(right_name)


class _Folder:
    __slots__ = ("path", "songs", "titles", "lengths")

    def __init__(self, path: str) -> None:
        self.path = path
        self.songs: dict[tuple[int, int], set[str]] = defaultdict(set)
        self.titles: set[str] = set()
        self.lengths: dict[tuple[int, int], list[float]] = defaultdict(list)


def _edition_siblings(left: str, right: str) -> bool:
    """Two folders of one parent whose different names each name an edition: the editions of one album."""
    (left_parent, left_name), (right_parent, right_name) = _parent_and_name(left), _parent_and_name(right)
    return (left_parent == right_parent and left_name.casefold() != right_name.casefold()
            and bool(_EDITION_FOLDER.search(left_name)) and bool(_EDITION_FOLDER.search(right_name)))


def _release_namesakes(left: str, right: str) -> bool:
    """Two folders whose names differ only by their release notes: two releases of one title."""
    (_, left_name), (_, right_name) = _parent_and_name(left), _parent_and_name(right)
    left_note, right_note = _RELEASE_NOTE.search(left_name), _RELEASE_NOTE.search(right_name)
    return (bool(left_note and right_note) and left_note.group().casefold() != right_note.group().casefold()
            and left_name[:left_note.start()].casefold() == right_name[:right_note.start()].casefold())


def _clash(left: list[_Folder], right: list[_Folder]) -> bool:
    """True when a position holds different songs and no specific song title is shared; for two edition folders
    of one parent, or two folders named for two releases, a shared song title doesn't keep them together. Other
    folders' tracks at one position whose lengths agree are the same song under other titles."""
    left_titles = set().union(*(folder.titles for folder in left))
    editions = any(_edition_siblings(a.path, b.path) or _release_namesakes(a.path, b.path)
                   for a in left for b in right)
    if not editions and any(left_titles & folder.titles for folder in right):
        return False
    left_songs: dict[tuple[int, int], set[str]] = defaultdict(set)
    left_lengths: dict[tuple[int, int], list[float]] = defaultdict(list)
    for folder in left:
        for position, titles in folder.songs.items():
            left_songs[position] |= titles
            left_lengths[position] += folder.lengths[position]

    def same_length(position, lengths):
        return not editions and any(abs(a - b) <= _SAME_LENGTH_SECONDS
                                    for a in left_lengths.get(position, ()) for b in lengths)

    return any(position in left_songs and titles != left_songs[position]
               and not same_length(position, folder.lengths[position])
               for folder in right for position, titles in folder.songs.items())


def _discs_of_one_folder(left: _Folder, right: _Folder) -> bool:
    """Two folders of one parent that are different discs of the one album they hold: by their names, or by the disc
    numbers of their songs. It says where that album's files are, never which albums there are (``_kept_together``)."""
    (left_parent, left_name), (right_parent, right_name) = _parent_and_name(left.path), _parent_and_name(right.path)
    if left_parent != right_parent:
        return False
    left_discs, right_discs = ({disc for disc, _number in folder.songs} for folder in (left, right))
    return (name_different_discs(left_name, right_name)
            or bool(left_discs and right_discs) and left_discs.isdisjoint(right_discs))


def _kept_together(left: list[_Folder], right: list[_Folder]) -> bool:
    return any(_nested(a.path, b.path) or _parts_of_one_folder(a.path, b.path) for a in left for b in right)


def folder_separation_parts(tracks: Iterable[Mapping[str, object]]) -> list[list[str]]:
    """The given tag album's folders grouped into the albums they make, each part's folders sorted, parts in
    order of their first folder. Folders are taken in path order; each joins the first part it is kept with,
    else the first part it doesn't clash with, else starts a new part."""
    folders = _by_path(tracks)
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


def album_folder_groups(tracks: Iterable[Mapping[str, object]]) -> list[list[str]]:
    """The album folders of a tag album the folder rule keeps one album: its folders grouped where one nests in
    another or they are the disc, part, act or bonus folders of one album folder, groups in path order. An album the
    rule separates has none (it is several albums, not one in several folders)."""
    tracks = list(tracks)
    parts = folder_separation_parts(tracks)
    if len(parts) != 1:
        return []
    folders = _by_path(tracks)
    groups: list[list[str]] = []
    for path in parts[0]:
        joined = [group for group in groups
                  if any(_nested(path, other) or _parts_of_one_folder(path, other)
                         or _discs_of_one_folder(folders[path], folders[other]) for other in group)]
        for group in joined:
            groups.remove(group)
        groups.append(sorted([path, *(other for group in joined for other in group)]))
    return sorted(groups, key=lambda group: group[0])


# Why a folder's files stay where they are, as the queue and Log History say it.
FOLDER_HOLDS_COPIES = "The album folder already has these songs, so nothing was moved. See Duplicate files."
FOLDER_IS_A_DISC = "This folder holds another disc of the album, so nothing was moved."
FOLDER_PLACE_TAKEN = "The album folder already has a song with the same disc and track number, so nothing was moved."


def holding_folder(group: Iterable[str]) -> str | None:
    """The folder of an album folder's group that holds the others; none for discs that stand side by side."""
    top = min(group, key=len)
    return top if all(path == top or _nested(path, top) for path in group) else None


def why_folder_stays(home: Iterable[Mapping[str, object]], outside: Iterable[Mapping[str, object]]) -> str | None:
    """Why the files of a folder outside the album folder are not to move into it, or None when they are the rest of its
    songs. A song both hold makes them copies, which are Duplicate files' (``shared_songs``); another disc, or two discs
    side by side, stays in its own folder; and no disc and track number may be held twice, or be unknown."""
    home, outside = list(home), list(outside)
    if share_a_song(*([(track.get("disc_number"), track.get("title")) for track in tracks] for tracks in (home, outside))):
        return FOLDER_HOLDS_COPIES
    ours, theirs = ({_position(track) for track in tracks} for tracks in (home, outside))
    if None in theirs:
        return FOLDER_PLACE_TAKEN
    if holding_folder({str(track["folder"]) for track in outside}) is None \
            or not {disc for disc, _number in theirs} <= {place[0] for place in ours if place}:
        return FOLDER_IS_A_DISC
    return FOLDER_PLACE_TAKEN if len(theirs) < len(outside) or ours & theirs else None


def album_in_multiple_folders(tracks: Iterable[Mapping[str, object]]) -> bool:
    """True when the folder rule keeps the given tag album one album but its folders are not one album folder
    (Problematic Files' "Album in multiple folders", which Combine joins). Copies of one album are the caller's
    to tell apart: they are "Duplicate files", not this."""
    return len(album_folder_groups(tracks)) > 1


def _by_path(tracks: Iterable[Mapping[str, object]]) -> dict[str, _Folder]:
    by_folder: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for track in tracks:
        if path := str(track.get("folder") or "").strip():
            by_folder[path].append(track)
    return {folder.path: folder for folder in _folders_of(by_folder, by_folder)}


def _folders_of(paths: Iterable[str], by_folder: Mapping[str, list[Mapping[str, object]]]) -> list[_Folder]:
    folders = []
    for path in paths:
        folder = _Folder(path)
        for track in by_folder[path]:
            title = _title(track.get("title"))
            if title and not _GENERIC_TITLE.match(title):
                folder.titles.add(title)
            if (position := _position(track)) is not None:
                folder.songs[position].add(title)
                if (seconds := _seconds(track)) is not None:
                    folder.lengths[position].append(seconds)
        folders.append(folder)
    return folders
