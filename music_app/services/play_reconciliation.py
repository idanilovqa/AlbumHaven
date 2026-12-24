"""Decides which plays seen by foobar2000, Last.fm and Album Haven are the same play, so each is counted once.

Pure: the caller reads the plays of some recordings and stores the answers. A recording is one song with all its
copies. Times are seconds; foobar2000's are already corrected for its early hours.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

# The same play, seen by two players, differs by less than this.
SAME_PLAY_SECONDS = 120
# Two starts of one song closer than this part of its length are one play: the first could not have finished.
SAME_START_PART = 0.6
# Up to this part of its length it may still be one play; it is counted once and marked.
UNCERTAIN_PART = 0.9
# A whole-hour difference is believed only when this many different songs of one sitting show it, in order.
HOUR_SHIFT_SONGS = 3
HOUR_SHIFT_LIMIT = 14
SITTING_GAP_SECONDS = 30 * 60
# First and last played are compared with a little room, for a play counted a minute after its start.
RANGE_SLACK_SECONDS = 300


@dataclass(frozen=True, slots=True)
class OtherPlay:
    """A play another source saw. `key` is that source's own name for it."""
    key: Hashable
    time: int


@dataclass(frozen=True, slots=True)
class RecordingPlays:
    """Everything known about one recording's plays.

    foobar: its exact times, by the caller's key. echoes: the keys of plays Album Haven itself wrote into
    foobar2000. foobar_count: foobar2000's own counter, which may exceed its exact times. unplaced: Last.fm
    plays of this title that Last.fm's history could not place on one song. counted_listens: the Album Haven
    listens that are part of the song's total on their own. kept: the Last.fm play each foobar2000 play was
    paired with before, given when the recording is compared without the songs played around it.
    """
    duration: float | None = None
    foobar: Mapping[Hashable, int] = field(default_factory=dict)
    echoes: frozenset = frozenset()
    foobar_count: int = 0
    first_played: int | None = None
    last_played: int | None = None
    lastfm: Sequence[OtherPlay] = ()
    unplaced: Sequence[OtherPlay] = ()
    listens: Sequence[OtherPlay] = ()
    counted_listens: frozenset = frozenset()
    kept: Mapping[Hashable, Hashable] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Pair:
    other: Hashable
    uncertain: bool = False


@dataclass(frozen=True, slots=True)
class RecordingResult:
    """lastfm and listens: the other play each foobar2000 play is the same as. The numbers are the recording's."""
    lastfm: Mapping[Hashable, Pair]
    listens: Mapping[Hashable, Pair]
    foobar_plays: int
    undated: int
    only_foobar: int
    shared: int
    uncertain: int


def reconcile(recordings: Mapping[Hashable, RecordingPlays]) -> dict[Hashable, RecordingResult]:
    """Pairs every recording's plays. Recordings are given together so a wrong hour can be proven by a sitting."""
    lastfm: dict[Hashable, dict[Hashable, Pair]] = {}
    listens: dict[Hashable, dict[Hashable, Pair]] = {}
    for recording, plays in recordings.items():
        own = {key: time for key, time in plays.foobar.items() if key not in plays.echoes}
        lastfm[recording] = _pair(own, (*plays.lastfm, *plays.unplaced), plays.duration)
        # A pair a sitting proved stays while both plays are still there and free: the sitting is not given again.
        free = {other.key for other in (*plays.lastfm, *plays.unplaced)} - {
            pair.other for pair in lastfm[recording].values()}
        for key, other in plays.kept.items():
            if key in own and key not in lastfm[recording] and other in free:
                lastfm[recording][key] = Pair(other)
                free.discard(other)
        left = {key: time for key, time in own.items() if key not in lastfm[recording]}
        listens[recording] = _pair(left, plays.listens, plays.duration)
    for recording, pairs in _pair_by_hour_shift(recordings, lastfm, listens).items():
        lastfm[recording].update(pairs)
    return {recording: _count(plays, lastfm[recording], listens[recording])
            for recording, plays in recordings.items()}


def _pair(own: Mapping[Hashable, int], others: Sequence[OtherPlay], duration: float | None) -> dict[Hashable, Pair]:
    """Closest first and one to one: within two minutes, then starts too close to be two plays."""
    certain = max(SAME_PLAY_SECONDS, (duration or 0) * SAME_START_PART)
    limit = max(certain, (duration or 0) * UNCERTAIN_PART)
    times = sorted((other.time, index) for index, other in enumerate(others))
    candidates = []
    for key, time in own.items():
        start = bisect_left(times, (time - limit, -1))
        for other_time, index in times[start:]:
            if other_time - time > limit:
                break
            candidates.append((abs(other_time - time), time, index, key))
    pairs: dict[Hashable, Pair] = {}
    taken: set[int] = set()
    for difference, _time, index, key in sorted(candidates, key=lambda item: item[:3]):
        if key not in pairs and index not in taken:
            taken.add(index)
            pairs[key] = Pair(others[index].key, uncertain=difference > certain)
    return pairs


def _pair_by_hour_shift(recordings: Mapping[Hashable, RecordingPlays], lastfm: Mapping[Hashable, Mapping],
                        listens: Mapping[Hashable, Mapping]) -> dict[Hashable, dict[Hashable, Pair]]:
    """Plays left alone on both sides that differ by whole hours, where a sitting of several songs agrees."""
    by_shift: dict[int, list[tuple[int, int, Hashable, Hashable, Hashable]]] = defaultdict(list)
    for recording, plays in recordings.items():
        paired = {pair.other for pair in lastfm[recording].values()}
        free = sorted(((other.time, other.key) for other in (*plays.lastfm, *plays.unplaced)
                       if other.key not in paired), key=lambda item: item[0])
        if not free:
            continue
        free_times = [time for time, _key in free]
        for key, time in plays.foobar.items():
            if key in plays.echoes or key in lastfm[recording] or key in listens[recording]:
                continue
            for hours in range(-HOUR_SHIFT_LIMIT, HOUR_SHIFT_LIMIT + 1):
                if not hours:
                    continue
                wanted = time + hours * 3600
                at = bisect_left(free_times, wanted - SAME_PLAY_SECONDS)
                near = [item for item in free[at:at + 3] if abs(item[0] - wanted) <= SAME_PLAY_SECONDS]
                if near:
                    other_time, other_key = min(near, key=lambda item: abs(item[0] - wanted))
                    by_shift[hours].append((time, other_time, recording, key, other_key))
    found: dict[Hashable, dict[Hashable, Pair]] = defaultdict(dict)
    used: set[Hashable] = set()
    # The most common shift first: a sitting is believed under one shift only.
    for _hours, plays in sorted(by_shift.items(), key=lambda item: -len(item[1])):
        for sitting in _sittings(sorted(plays)):
            sitting = [play for play in sitting if play[3] not in used and play[4] not in used]
            in_order = all(earlier[1] <= later[1] for earlier, later in zip(sitting, sitting[1:]))
            if in_order and len({play[2] for play in sitting}) >= HOUR_SHIFT_SONGS:
                for _time, _other_time, recording, key, other_key in sitting:
                    if other_key not in used:
                        found[recording][key] = Pair(other_key)
                        used.update((key, other_key))
    return found


def _sittings(plays: Sequence[tuple]) -> Iterable[list[tuple]]:
    sitting: list[tuple] = []
    for play in plays:
        if sitting and play[0] - sitting[-1][0] > SITTING_GAP_SECONDS:
            yield sitting
            sitting = []
        sitting.append(play)
    if sitting:
        yield sitting


def _count(plays: RecordingPlays, lastfm: Mapping[Hashable, Pair], listens: Mapping[Hashable, Pair]) -> RecordingResult:
    echoes = sum(key in plays.echoes for key in plays.foobar)
    dated = len(plays.foobar) - echoes
    # foobar2000's counter includes the plays Album Haven wrote; exact times it has beyond its counter still count.
    foobar_plays = max(plays.foobar_count - echoes, dated)
    undated = foobar_plays - dated
    shared = len(lastfm) + len(listens)
    return RecordingResult(
        lastfm=lastfm, listens=listens, foobar_plays=foobar_plays, undated=undated,
        only_foobar=dated - shared + _undated_only_foobar(plays, undated, lastfm, listens), shared=shared,
        uncertain=sum(pair.uncertain for pair in (*lastfm.values(), *listens.values())))


def _undated_only_foobar(plays: RecordingPlays, undated: int, lastfm: Mapping[Hashable, Pair],
                         listens: Mapping[Hashable, Pair]) -> int:
    """Plays without a time may be the ones another source saw between the first and last play: the larger
    number counts, not the sum."""
    if not undated:
        return 0
    start = (plays.first_played if plays.first_played is not None else float("-inf")) - RANGE_SLACK_SECONDS
    end = (plays.last_played if plays.last_played is not None else float("inf")) + RANGE_SLACK_SECONDS
    paired = {pair.other for pair in (*lastfm.values(), *listens.values())}
    seen_elsewhere = sum(
        start <= other.time <= end and other.key not in paired
        for other in (*plays.lastfm, *(listen for listen in plays.listens if listen.key in plays.counted_listens)))
    return max(0, undated - seen_elsewhere)
