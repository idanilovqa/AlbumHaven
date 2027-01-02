"""The tags a save opened to note what its files hold, handed to the write so that it does not open each file again.

Kept in memory for one save only, up to `_KEPT_BYTES`: embedded pictures are part of the tags. A file past that is
opened again by its write.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
from threading import Lock
from time import time_ns
from typing import NamedTuple

from music_app.services.storage_devices import volume_has_this_computers_clock

_KEPT_BYTES = 64 * 1024 * 1024
_UNKNOWN_TAG_BYTES = 4 * 1024 * 1024
_CLOCK_STEP_NS = 100_000_000  # file clocks move in steps of up to 16 ms
_COARSE_CLOCK_STEP_NS = 2_100_000_000  # FAT keeps every other second


class OpenedTags(NamedTuple):
    audio: object
    stamp: tuple[int, ...]


_HANDED_OVER: ContextVar[dict[str, OpenedTags] | None] = ContextVar("album_haven_opened_tags", default=None)


def _look(path: str | Path) -> os.stat_result | None:
    try:
        return os.stat(path)
    except OSError:
        return None


def exact_stamp(found: os.stat_result) -> tuple[int, ...]:
    """What changes when a file is replaced or written. No proof: a tag editor set to keep a file's time changes none
    of it when its tags fit into the old tags' room."""
    return found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns


def stamp_before_opening(path: str | Path, found: os.stat_result | None = None) -> tuple[int, ...] | None:
    """The file's stamp when every later write changes it. None for a file written just now: another write in the same
    step of the clock could leave the stamp as it is. None too on a network drive: by its own clock the file may have
    been written just now.

    ``found``: what the save's check of the song saw there a moment ago; the file is then not looked at again. A write
    since then is in the tags about to be opened, or changed the stamp: the write then opens the file again."""
    now = time_ns()
    found = found or _look(path)
    if found is None:
        return None
    stamp = exact_stamp(found)
    modified = stamp[-1]
    step = _CLOCK_STEP_NS if modified % 1_000_000_000 else _COARSE_CLOCK_STEP_NS
    return stamp if now - modified > step and volume_has_this_computers_clock(path, stamp[0]) else None


def _tag_bytes(audio: object) -> int:
    size = getattr(getattr(audio, "tags", None), "size", None)  # ID3
    if isinstance(size, int):
        return size
    pictures = getattr(audio, "pictures", None)  # FLAC
    if pictures is not None:
        return sum(len(picture.data) for picture in pictures)
    return _UNKNOWN_TAG_BYTES


class OpenedTagsOfOneSave:
    """Filled by the save's reading threads, emptied file by file by its writes."""

    def __init__(self) -> None:
        self._opened: dict[str, OpenedTags] = {}
        self._left = _KEPT_BYTES
        self._lock = Lock()

    def keep(self, path: str, audio: object, stamp: tuple[int, ...] | None) -> None:
        """``stamp``: the file's `stamp_before_opening`."""
        if audio is None or stamp is None:
            return
        size = _tag_bytes(audio)
        with self._lock:
            if size <= self._left:
                self._left -= size
                self._opened[path] = OpenedTags(audio, stamp)

    @contextmanager
    def handed_over(self, path: str) -> Iterator[None]:
        """The write inside takes this file's opened tags."""
        with self._lock:
            opened = self._opened.pop(path, None)
        token = _HANDED_OVER.set({} if opened is None else {str(Path(path)): opened})
        try:
            yield
        finally:
            _HANDED_OVER.reset(token)


def take_opened_tags(path: Path) -> tuple[object, os.stat_result] | tuple[None, None]:
    """The file's tags as its save opened them, once, and the look at the file that confirmed them: a second try opens
    the file. None too when the file was written or replaced since, as saving the older tags would undo that."""
    opened = (_HANDED_OVER.get() or {}).pop(str(path), None)
    found = _look(path) if opened is not None else None
    return (opened.audio, found) if found is not None and exact_stamp(found) == opened.stamp else (None, None)
