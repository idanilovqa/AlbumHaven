"""foobar2000 stored some play times an hour early; its own first and last plays prove where."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from music_app.services.foobar_play_times import find_hour_correction
from music_app.services.foobar_statistics import FoobarSong

DENVER = ZoneInfo("America/Denver")
HOUR = timedelta(hours=1)


def at(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


def song(*stored, first=None, last=None):
    return FoobarSong(play_count=len(stored), first_played=first, last_played=last, play_times=stored)


def early(day):
    """A song whose only play is stored an hour before foobar's own exact first and last play."""
    return song(day, first=day + HOUR, last=day + HOUR)


def right(day):
    return song(day, first=day, last=day)


WINTER = [at(2025, 1, day, 18) for day in range(5, 15)]
SUMMER = [at(2025, 7, day, 18) for day in range(5, 15)]


def test_proven_winter_is_moved_and_summer_is_not():
    unproven_winter, unproven_summer = at(2025, 2, 2, 12), at(2025, 8, 2, 12)
    middle = song(WINTER[0], unproven_winter, unproven_summer, SUMMER[0], first=WINTER[0] + HOUR, last=SUMMER[0])
    correction = find_hour_correction([*map(early, WINTER), *map(right, SUMMER), middle], DENVER)
    assert correction.corrected(middle) == (WINTER[0] + HOUR, unproven_winter + HOUR, unproven_summer, SUMMER[0])
    assert middle.play_times[1] == unproven_winter


def test_each_winter_needs_its_own_proof():
    later = at(2026, 1, 20, 18)
    correction = find_hour_correction([*map(early, WINTER), song(later)], DENVER)
    assert correction.corrected(song(later)) == (later,)
    assert [(period.hour_early, period.checked, period.play_times) for period in correction.periods] == [
        (True, 10, 10), (False, 0, 1)]


def test_a_repaired_winter_stays_as_stored():
    repaired = [at(2026, 12, day, 18) for day in range(1, 11)]
    correction = find_hour_correction([*map(early, WINTER), *map(right, repaired)], DENVER)
    assert correction.corrected(song(at(2026, 12, 20, 18))) == (at(2026, 12, 20, 18),)


def test_a_source_that_needs_no_correction_is_unchanged():
    correction = find_hour_correction(map(right, WINTER + SUMMER), DENVER)
    assert not any(period.hour_early for period in correction.periods)
    assert correction.corrected(right(WINTER[0])) == (WINTER[0],)


def test_too_little_or_mixed_proof_moves_only_the_proven_plays():
    other = song(at(2025, 1, 30, 18))
    for songs in ([early(WINTER[0]), early(WINTER[1])], [*map(early, WINTER[:5]), *map(right, WINTER[5:])]):
        correction = find_hour_correction([*songs, other], DENVER)
        assert correction.corrected(other) == other.play_times
        assert correction.corrected(songs[0]) == (WINTER[0] + HOUR,)


def test_a_play_that_equals_the_first_or_last_is_never_moved():
    exact = right(WINTER[0])
    correction = find_hour_correction([*map(early, WINTER[1:]), *map(early, SUMMER), exact], DENVER)
    assert correction.corrected(exact) == (WINTER[0],)


def test_two_real_plays_an_hour_apart_stay_apart():
    twice = song(WINTER[0], WINTER[0] + HOUR, first=WINTER[0], last=WINTER[0] + HOUR)
    correction = find_hour_correction([twice], DENVER)
    assert correction.corrected(twice) == twice.play_times


def test_both_clock_changes_split_the_periods():
    # Clocks moved on March 9 and November 2, 2025, at 09:00 and 08:00 UTC.
    times = [at(2025, 3, 9, 8, 59), at(2025, 3, 9, 9), at(2025, 11, 2, 7, 59), at(2025, 11, 2, 8)]
    correction = find_hour_correction([song(*times)], DENVER)
    assert [(period.start, period.end) for period in correction.periods] == [
        (times[0], times[0]), (times[1], times[2]), (times[3], times[3])]


def test_no_play_times_need_no_correction():
    empty = song(first=WINTER[0], last=WINTER[0])
    correction = find_hour_correction([empty], DENVER)
    assert correction.periods == () and correction.corrected(empty) == ()
