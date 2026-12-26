"""Finds the winters in which foobar2000 stored exact play times one hour early.

Its first and last play are always exact, so a play that is also a first or last play shows whether its own stored time
is early. Enough of them prove it for every play between the same two clock changes. Unproven times stay as stored.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

from music_app.services.foobar_statistics import FoobarSong

_HOUR = timedelta(hours=1)
# Text exports keep whole seconds only.
_SAME_TIME = timedelta(seconds=2)
MINIMUM_PROOFS = 3
MINIMUM_AGREEMENT = 0.9


@dataclass(frozen=True, slots=True)
class ClockPeriod:
    """The play times between two clock changes, and what the exact ones among them prove."""

    start: datetime
    end: datetime
    play_times: int
    checked: int
    early: int

    @property
    def hour_early(self) -> bool:
        return self.early >= MINIMUM_PROOFS and self.early >= self.checked * MINIMUM_AGREEMENT


@dataclass(frozen=True, slots=True)
class HourCorrection:
    periods: tuple[ClockPeriod, ...]

    def corrected(self, song: FoobarSong) -> tuple[datetime, ...]:
        """The song's play times in stored order. Its own first and last play outweigh the period."""
        return tuple(time + _HOUR if self._is_early(song, time) else time for time in song.play_times)

    def _is_early(self, song: FoobarSong, time: datetime) -> bool:
        own = _proof(song, time)
        if own is not None:
            return own
        return any(period.hour_early and period.start <= time <= period.end for period in self.periods)


def find_hour_correction(songs: Iterable[FoobarSong], zone: tzinfo) -> HourCorrection:
    """`zone` is the one the computer used; it only says when the clocks changed."""
    proofs = sorted(((time, _proof(song, time)) for song in songs for time in song.play_times), key=lambda item: item[0])
    return HourCorrection(tuple(
        ClockPeriod(
            start=part[0][0], end=part[-1][0], play_times=len(part),
            checked=sum(proof is not None for _, proof in part), early=sum(proof is True for _, proof in part))
        for part in _between_clock_changes(proofs, zone)))


def _proof(song: FoobarSong, time: datetime) -> bool | None:
    exact = [value for value in (song.first_played, song.last_played) if value]
    if any(abs(value - time) <= _SAME_TIME for value in exact):
        return False
    if any(abs(value - time - _HOUR) <= _SAME_TIME for value in exact):
        return True
    return None


def _between_clock_changes(proofs: list[tuple], zone: tzinfo) -> Iterator[list[tuple]]:
    part: list[tuple] = []
    for proof in proofs:
        if part and _clock_changed(part[-1][0], proof[0], zone):
            yield part
            part = []
        part.append(proof)
    if part:
        yield part


def _clock_changed(start: datetime, end: datetime, zone: tzinfo) -> bool:
    """Looks month by month, so two winters with no plays between them are still two periods."""
    offset = start.astimezone(zone).utcoffset()
    while start < end:
        start = min(start + timedelta(days=30), end)
        if start.astimezone(zone).utcoffset() != offset:
            return True
    return False
