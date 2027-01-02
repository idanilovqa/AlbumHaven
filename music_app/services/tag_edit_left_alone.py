"""Files a tag save leaves alone: ones whose write broke off, or may have. Their old tags would go over moved audio.

A save's record holds each file's size and time as the library last read them, so no save looks at a file for it.
Until the save has settled its files, another size or time says that the file's write began; the tags alone cannot, as
most formats move the audio before them.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
import os
from pathlib import Path

WRITE_BROKE_OFF = "the app could not finish writing the file"
WRITE_UNPROVEN = "the app was stopped while it wrote this file; check that it still plays"
ANOTHER_FILE_IN_ITS_PLACE = "another file has taken its place"
MAYBE_ANOTHER_FILE = "the app could not tell whether it is still the same song"
# These write the tags after everything else that moves; m4a and ogg still correct the rest of the file behind them.
_TAGS_WRITTEN_LAST = frozenset({".mp3", ".flac", ".wav", ".wv", ".tta"})


def stamp_of(found: os.stat_result) -> list[float]:
    return [found.st_size, found.st_mtime]


def file_stamp(path: str | Path) -> list[float] | None:
    try:
        return stamp_of(Path(path).stat())
    except OSError:
        return None


def known_stamp(entry: Mapping[str, object]) -> list[float] | None:
    """The file's size and time in its library entry, which a scan and the app's own saves keep."""
    size, modified = entry.get("size"), entry.get("mtime")
    return [size, modified] if size and modified else None


def same_file_stamp(stamp: Sequence[float] | None, other: Sequence[float]) -> bool:
    return stamp is not None and stamp[0] == other[0] and abs(stamp[1] - other[1]) < 0.001


def write_began(change: Mapping[str, object], status: str, path: Path) -> bool:
    """The save was stopped before it settled its files, and this one is no longer the file it found."""
    before = change.get("file_before")
    return bool(before) and status != "files_verified" and not same_file_stamp(file_stamp(path), before)


def reason_left_alone(path: str, tag_states: Collection[str]) -> str | None:
    """Why a file whose write began is left alone; None when its tags prove that the write was complete."""
    if set(tag_states) != {"requested"}:
        return WRITE_BROKE_OFF
    return None if Path(path).suffix.casefold() in _TAGS_WRITTEN_LAST else WRITE_UNPROVEN
