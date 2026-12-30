"""Is the file at a path still the song a tag edit was made for? Files are renamed while an editor is open and while
a save waits its turn, and then another song lies at the path the edit names.

A page shows each song with a mark of its file: a keyed digest of the path and the number the file system gave the
file, which says neither. A save sends the mark back. The app's own tag writer keeps a file's number, so an equal
number is the same song whatever its tags, size and time became. Another program may save a song as a new file: then
the file's length, title and track number decide, compared with what the page showed.
"""
from __future__ import annotations

import base64
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
import hmac
import os
from pathlib import Path
import stat
import unicodedata

from music_app.services.file_lock_keys import local_path_key
from music_app.services.filename_evidence import is_placeholder
from music_app.services.storage_devices import file_identity
from music_app.services.utils import repair_display_text

FileIdentity = tuple[int, int]
# What a page is told of a file that had no number when it was shown.
NO_NUMBER_MARK = "none"


def file_number(identity: FileIdentity | None) -> str:
    """As the browse queries read it: ``file_volume_id || ':' || file_object_id``."""
    return f"{identity[0]}:{identity[1]}" if identity is not None else ""


def file_mark(path: object, number: object) -> str | None:
    """None without a configured key: the save then goes by the number noted when it joined the queue."""
    if not number:
        return NO_NUMBER_MARK
    key = os.environ.get("ALBUM_HAVEN_AUTH_HMAC_SECRET", "").encode("utf-8")
    if len(key) < 32:
        return None
    value = f"album-haven/edited-song/v1\0{local_path_key(path)}\0{number}".encode("utf-8")
    return base64.urlsafe_b64encode(hmac.digest(key, value, "sha256")[:15]).decode("ascii")


def shown_file_mark(row: Mapping[str, object], path: object) -> dict[str, str]:
    """The track field a browse row's file is shown with; empty for a row that did not read the number."""
    if not path or "file_number" not in row:
        return {}
    mark = file_mark(path, row["file_number"])
    return {"file_mark": mark} if mark else {}


def _number(value: object) -> int | None:
    try:
        return round(float(str(value).partition("/")[0])) or None
    except (TypeError, ValueError, OverflowError):
        return None


def same_length(one: Mapping[str, object], other: Mapping[str, object]) -> bool | None:
    """Within a second; None when a length is not known."""
    lengths = _number(one.get("duration_seconds")), _number(other.get("duration_seconds"))
    return None if None in lengths else abs(lengths[0] - lengths[1]) <= 1


def _same_song(shown: Mapping[str, object], current: Mapping[str, object], *, numbered: bool) -> bool:
    """`numbered`: the file has another number than the song had, so everything must agree. Without a number to go by
    an ordinary retagging must pass: only another length, or another title and track number together, is another song."""
    length = same_length(shown, current)
    title = " ".join(str(shown.get("title") or "").split()) == " ".join(str(current.get("title") or "").split())
    track = _number(shown.get("track_number")) == _number(current.get("track_number"))
    if numbered:
        both_unknown = not _number(shown.get("duration_seconds")) and not _number(current.get("duration_seconds"))
        return (length is True or both_unknown) and title and track
    return length is not False and (title or track)


# The tags a page can show of a song that its file holds too.
_SHOWN_TAGS = ("title", "artist", "album", "album_artist", "genre", "year", "track_number", "disc_number",
               "total_discs", "disc_subtitle", "edition", "album_type")
_SHOWN_NUMBERS = frozenset({"year", "track_number", "disc_number", "total_discs"})


def _plain_text(value: object) -> str:
    """A list as a page shows it, and without what a library or a page may write differently than the file does:
    letter case, the Unicode form, the spaces, and the readable form of a misread text."""
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(part) for part in value)
    text = unicodedata.normalize("NFKC", repair_display_text(str(value or "")) or "")
    return " ".join(text.casefold().replace(";", " ; ").split())


def _shows_the_files_tags(shown: Mapping[str, object], current: Mapping[str, object]) -> bool:
    """No tag the page showed has another value in the file, so a save overwrites nothing its user did not see.
    A tag that either side does not hold cannot tell; a change of letter case or of the Unicode form alone is none.
    The title must tell: without one on both sides nothing says that this is the song."""
    if not _plain_text(shown.get("title")) or not _plain_text(current.get("title")):
        return False
    for field in _SHOWN_TAGS:
        if field in _SHOWN_NUMBERS:
            sides = _number(shown.get(field)), _number(current.get(field))
        else:
            sides = tuple(_plain_text(side.get(field)) for side in (shown, current))
        if all(sides) and sides[0] != sides[1]:
            return False
    return True


def tags_changed(current: Mapping[str, object], read: Mapping[str, object], written: Mapping[str, object]) -> bool:
    """Whether a file holds, in a field to be ``written``, another value than the library ``read`` there and than the
    one to write: another program changed it, and the change was approved over the old one. Compared as written, letter
    case included; a year also by its full date. A blank album is no change: the library names such a file by its folder;
    nor is the reader's own word for a missing artist."""
    def text(value: object) -> str:
        return "; ".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value or "").strip()

    def artist(value: object) -> str:
        return "" if is_placeholder("artist", value) else text(value)

    for field in written.keys() & read.keys():
        held, known, new = current.get(field), read[field], written[field]
        if field in _SHOWN_NUMBERS:
            changed = _number(held) not in (_number(known), _number(new))
        else:
            said = artist if field in ("artist", "album_artist") else text
            changed = said(held) not in (said(known), said(new)) and not (field == "album" and not text(held))
        if changed or (field == "year" and "release_date" in read
                       and text(current.get("release_date")) not in (text(read["release_date"]), text(new))):
            return True
    return False


def _shown_song(track: Mapping[str, object], entry: Mapping[str, object]) -> Mapping[str, object]:
    """What the page showed of the song; the library's entry for a caller that names a path alone."""
    if "title" not in track or "track_number" not in track:
        return entry
    # A track of a CUE sheet shows its own length, not its file's.
    if "duration_seconds" not in track or track.get("cue_segment_ref"):
        return {**track, "duration_seconds": entry.get("duration_seconds")}
    return track


def check_edited_songs(
    entries: Mapping[str, Mapping[str, object]],
    tracks: Mapping[str, Mapping[str, object]],
    noted_identity: Callable[[str], FileIdentity | None] | None,
    *,
    workers: int,
    stamps: dict[str, list[float]] | None = None,
) -> tuple[dict[str, FileIdentity | None], list[str], list[str]]:
    """The checked files with their numbers, the paths that hold another song than the one edited, and the checked
    paths whose stored length is wrong: the library is to read those again.

    A song without a number whose length differs from the stored one may be the same song with a wrongly stored
    length. Its file's tags decide: it is written when no tag the page showed has another value in the file.

    `entries`: the library's entry of each path to write; `tracks`: what the page showed there; `noted_identity`: the
    number stored for a path when the save joined the queue (None: only songs shown with a mark are compared). One
    look at each file; only a file with another number, or with none to compare, is read. A file that is not there,
    or a folder in its place, is in neither answer: its write reports it. `stamps` receives the size and time that one
    look found at each file.
    """
    from music_app.services.metadata import read_metadata_for_file

    def check(path: str) -> tuple[FileIdentity | None, bool, bool] | None:
        track = tracks.get(path) or {}
        mark = str(track.get("file_mark") or "")
        try:
            found = os.stat(path)
            identity = file_identity(path, found)
        except OSError:
            return None
        if not stat.S_ISREG(found.st_mode):
            return None
        if stamps is not None:
            stamps[path] = [found.st_size, found.st_mtime]
        if not mark and noted_identity is None:
            return identity, True, False  # nothing to compare with; the save's record still names the file
        shown = _shown_song(track, entries[path])
        noted = noted_identity(path) if noted_identity is not None and not mark else None
        if mark:
            same = identity is not None and mark == file_mark(path, file_number(identity))
        else:
            # A page without marks may be older than a rename the library knows: another length says so.
            same = noted is not None and noted == identity and same_length(shown, entries[path]) is not False
        if same:
            return identity, True, False
        numbered = identity is not None and (noted is not None or mark not in ("", NO_NUMBER_MARK))
        try:
            current = read_metadata_for_file(Path(path))
        except OSError:
            return (identity, False, False) if numbered else None
        if _same_song(shown, current, numbered=numbered):
            return identity, True, False
        stale = (
            not numbered  # so only its length differed, or its title and track number both
            and _same_song({**shown, "duration_seconds": None}, current, numbered=False)
            and _shows_the_files_tags(shown, current)
        )
        return identity, stale, stale

    paths = list(entries)
    if not paths:
        return {}, [], []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(paths)))) as pool:
        checked = {path: answer for path, answer in zip(paths, pool.map(check, paths)) if answer is not None}
    return (
        {path: identity for path, (identity, same, _stale) in checked.items() if same},
        sorted(path for path, (_identity, same, _stale) in checked.items() if not same),
        sorted(path for path, (_identity, _same, stale) in checked.items() if stale),
    )
