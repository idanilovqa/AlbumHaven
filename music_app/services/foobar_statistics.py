"""What foobar2000 knows about listening, in one shape for its databases and its exports."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo

# foobar2000's own names for its two statistics components, as its tables and exports spell them.
STATISTICS_ID = "C653739F-14B3-4EF2-819B-A3E2883230AE"
PLAY_TIMES_ID = "0C1BD000-43E7-4078-B885-48EE4249DEC3"

_FILETIME_START = datetime(1601, 1, 1, tzinfo=timezone.utc)
_STARS = {63: 1, 106: 2, 149: 3, 191: 4, 234: 5}


class FoobarFormatError(ValueError):
    """The file is damaged, or of a version Album Haven does not know."""


class FoobarBusyError(RuntimeError):
    """foobar2000 is saving. Reading again later works."""


@dataclass(frozen=True, slots=True)
class FoobarFile:
    path: str
    subsong: int = 0


@dataclass(frozen=True, slots=True)
class FoobarLove:
    artist: str
    album: str
    title: str


@dataclass(frozen=True, slots=True)
class FoobarSong:
    """One statistics record. Copies and moved files share a record, so it can name several files.

    Every time is the stored one; `foobar_play_times` corrects `play_times`. `lastfm_times` are scrobbles foobar2000
    downloaded, never its own plays.
    """

    play_count: int
    first_played: datetime | None = None
    last_played: datetime | None = None
    rating: int | None = None
    play_times: tuple[datetime, ...] = ()
    lastfm_times: tuple[datetime, ...] = ()
    record_id: str | None = None
    files: tuple[FoobarFile, ...] = ()
    tags: Mapping[str, str] = field(default_factory=dict)
    loved: bool = False


@dataclass(frozen=True, slots=True)
class FoobarSource:
    songs: tuple[FoobarSong, ...]
    loves: tuple[FoobarLove, ...] = ()
    unreadable_loves: int = 0
    # Exact times whose record names no single song.
    unassigned_play_times: int = 0
    # How a text export's local times were read.
    clock: tzinfo | None = None


def filetime_to_datetime(value: int) -> datetime | None:
    try:
        return _FILETIME_START + timedelta(microseconds=value // 10) if value else None
    except OverflowError as error:
        raise FoobarFormatError(f"foobar2000 time {value} is not a date.") from error


def stars(stored: int) -> int:
    if stored not in _STARS:
        raise FoobarFormatError(f"foobar2000 rating {stored} is not known.")
    return _STARS[stored]
