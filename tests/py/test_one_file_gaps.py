"""Where the songs of a one-file album really end: the cut goes into the real gap near each expected start.

The audio is generated: tones for songs, digital silence or noise for gaps. Positions are asserted in CUE frames
(1/75 s): a cut in a gap sits shortly before the next song's first sound, and every part adds up to the file.
"""
from __future__ import annotations

import math
import random
import shutil
import subprocess
from array import array
import pytest

from music_app.services.one_file_gaps import (
    CUT_LEAD_FRAMES,
    FRAMES_PER_SECOND,
    GUESS_REACH_FRAMES,
    STRONG_DIP_DB,
    LEVEL_SAMPLE_RATE,
    NOT_PLACED,
    Levels,
    find_cuts,
    levels_from_pcm,
    measure_levels,
    starts,
)

RATE = LEVEL_SAMPLE_RATE
FRAME = RATE // FRAMES_PER_SECOND


def _song(seconds: float, *, level: float = 0.3, frequency: float = 330.0, pauses=(), dips=(), dip_gain=0.12):
    """A tone whose loudness moves (so a song is never one flat level), with optional silent pauses and quiet dips,
    each (start second, length seconds) inside the song."""
    count = round(seconds * RATE)
    samples = array("h", bytes(2 * count))
    step = 2 * math.pi * frequency / RATE
    for index in range(count):
        t = index / RATE
        swell = 0.75 + 0.25 * math.sin(2 * math.pi * t / 3.7)
        samples[index] = int(32767 * level * swell * math.sin(step * index))
    for start, length, gain in [*((s, l, 0.0) for s, l in pauses), *((s, l, dip_gain) for s, l in dips)]:
        for index in range(round(start * RATE), min(count, round((start + length) * RATE))):
            samples[index] = int(samples[index] * gain)
    return samples


def _gap(seconds: float, *, noise: float = 0.0, seed: int = 7):
    count = round(seconds * RATE)
    if not noise:
        return array("h", bytes(2 * count))
    generator = random.Random(seed)
    return array("h", (int(32767 * noise * generator.uniform(-1, 1)) for _ in range(count)))


def _album(parts):
    """The PCM of ``parts`` (arrays) played in order, and each part's first frame."""
    pcm, firsts, at = array("h"), [], 0
    for part in parts:
        firsts.append(at // FRAME)
        pcm.extend(part)
        at += len(part)
    return pcm, firsts


def _levels(pcm):
    return levels_from_pcm([pcm.tobytes()[i:i + 65536] for i in range(0, len(pcm) * 2, 65536)])


def _ms(seconds):
    return [round(value * 1000) for value in seconds]


def _assert_parts_fill_the_file(plan, levels):
    found = starts(plan)
    assert found[0] == 0
    assert all(left < right for left, right in zip(found, found[1:]))
    assert found[-1] < levels.frame_count


def test_a_cut_goes_shortly_before_each_song_in_its_real_gap_and_the_silence_stays_with_the_song_before():
    songs = [30, 25, 35, 28, 32]
    pcm, firsts = _album([part for seconds in songs for part in (_song(seconds), _gap(2))])
    levels = _levels(pcm)

    plan = find_cuts(levels, _ms([seconds + 2 for seconds in songs]))

    assert plan.fits, plan.reason
    onsets = firsts[0::2]
    assert starts(plan) == [0, *(onset - CUT_LEAD_FRAMES for onset in onsets[1:])]
    assert [(cut.method, cut.uncertain) for cut in plan.cuts[1:]] == [("silence", False)] * 4
    assert [cut.offset_frames for cut in plan.cuts] == [0] * 5
    _assert_parts_fill_the_file(plan, levels)


def test_release_lengths_off_by_seconds_both_ways_never_add_up_into_a_cut_inside_a_song():
    songs = [30, 25, 35, 28, 32, 26]
    pcm, firsts = _album([part for seconds in songs for part in (_song(seconds), _gap(2))])
    # The release is off by +3, +3, +3, -4, +2 seconds: summed, the fifth start would be 8 s late.
    errors = [3, 3, 3, -4, 2, 0]
    plan = find_cuts(_levels(pcm), _ms([seconds + 2 + error for seconds, error in zip(songs, errors)]))

    assert plan.fits, plan.reason
    onsets = firsts[0::2]
    assert starts(plan) == [0, *(onset - CUT_LEAD_FRAMES for onset in onsets[1:])]
    # Each cut is measured from the place its own song's length expects, so no difference carries over.
    assert [cut.offset_frames for cut in plan.cuts] == [0, *(-75 * error for error in errors[:-1])]
    assert [cut.expected_frame for cut in plan.cuts[1:]] == [
        onset + 75 * (seconds + 2 + error) for onset, seconds, error in zip(onsets, songs, errors)][:-1]


def test_a_long_pause_inside_a_song_never_wins_over_the_real_gap():
    # The first song's release length is 3 s short, so its summed lengths expect the third song at 61 s: the 3 s
    # pause inside the second song ends at 59 s, nearer than the real gap's 64 s. Measured from the second song's
    # real start, the real gap is where its own length expects it.
    parts = [_song(30), _gap(2), _song(30, pauses=[(24, 3)]), _gap(2), _song(30), _gap(2)]
    pcm, firsts = _album(parts)

    plan = find_cuts(_levels(pcm), _ms([29, 32, 32]))

    assert plan.fits, plan.reason
    assert starts(plan) == [0, firsts[2] - CUT_LEAD_FRAMES, firsts[4] - CUT_LEAD_FRAMES]
    assert plan.cuts[2].method == "silence"


def test_an_old_recordings_hiss_between_songs_is_its_silence():
    hiss = 0.003  # about -55 dB, some 40 dB under the songs, and under the songs too
    parts = []
    for index, seconds in enumerate([30, 25, 35]):
        song = _song(seconds)
        noise = _gap(seconds, noise=hiss, seed=index)
        parts += [array("h", (max(-32768, min(32767, a + b)) for a, b in zip(song, noise))),
                  _gap(2, noise=hiss, seed=10 + index)]
    pcm, firsts = _album(parts)

    plan = find_cuts(_levels(pcm), _ms([32, 27, 37]))

    assert plan.fits, plan.reason
    assert starts(plan) == [0, firsts[2] - CUT_LEAD_FRAMES, firsts[4] - CUT_LEAD_FRAMES]
    assert {cut.method for cut in plan.cuts[1:]} == {"silence"}


def test_songs_that_run_together_are_cut_at_the_quietest_moment_near_the_expected_place_marked_uncertain():
    # No silence: the second song begins right where the first ends, through a quiet moment that is no gap.
    first = _song(30, dips=[(29.5, 0.5)])
    pcm, _firsts = _album([first, _song(30, frequency=440), _song(30, frequency=262)])

    plan = find_cuts(_levels(pcm), _ms([31, 30, 30]))

    assert plan.fits, plan.reason
    cut = plan.cuts[1]
    assert (cut.method, cut.uncertain) == ("quietest", True)
    # The dip runs from 29.5 s to 30 s: the cut lands in it, never claimed as a gap.
    assert 29.5 * 75 - 2 <= cut.start_frame <= 30 * 75 + 2
    assert plan.cuts[2].uncertain is True


def test_a_weak_guess_never_moves_the_songs_after_it():
    # One continuous piece: a quiet moment (14 dB under the music) 1 s into the second song is taken for the first cut, a guess. The third
    # song is still expected where the release's lengths sum to from the first sound, not 1 s later.
    reach = GUESS_REACH_FRAMES / FRAMES_PER_SECOND
    pcm, firsts = _album([_song(30, frequency=330), _song(30, frequency=440, dips=[(reach / 2, 0.4)], dip_gain=0.2),
                          _song(30, frequency=262), _song(30, frequency=200)])

    plan = find_cuts(_levels(pcm), _ms([30, 30, 30, 30]))

    assert plan.fits, plan.reason
    assert plan.cuts[1].method == "quietest" and plan.cuts[1].start_frame > firsts[1]
    assert [(cut.method, cut.uncertain) for cut in plan.cuts[2:]] == [("expected", True)] * 2
    assert [abs(cut.start_frame - first) <= 2 for cut, first in zip(plan.cuts[2:], firsts[2:])] == [True, True]


def test_a_dip_deep_under_the_music_moves_the_songs_after_it_and_stays_a_guess():
    # Songs that run together through a dip 34 dB under the music: the release puts the first song 4 s long, so the
    # dip 4 s later is where the second song really starts, and the third is expected from it, not from the lengths.
    # The last song runs 10 s past its length, so the end of the sound spreads nothing.
    assert STRONG_DIP_DB == 20
    pcm, firsts = _album([_song(34, frequency=330, dips=[(33.6, 0.4)], dip_gain=0.02), _song(30, frequency=440),
                          _song(40, frequency=262)])

    plan = find_cuts(_levels(pcm), _ms([30, 30, 30]))

    assert plan.fits, plan.reason
    assert [(cut.method, cut.uncertain) for cut in plan.cuts[1:]] == [("quietest", True), ("expected", True)]
    assert 33.6 * FRAMES_PER_SECOND - 2 <= plan.cuts[1].start_frame <= 34 * FRAMES_PER_SECOND + 2
    assert abs(plan.cuts[2].start_frame - (plan.cuts[1].start_frame + 30 * FRAMES_PER_SECOND)) <= 1


def test_the_files_end_spreads_the_last_stretch_only_when_it_agrees_with_the_lengths_within_one_percent():
    # Four songs that run together, without any dip: the file plays 0.8 % slower than the release lists them, so the
    # last stretch is spread to the file's end; 3 % off is past that, and the last song takes the difference.
    pcm, firsts = _album([_song(30.24, frequency=f) for f in (330, 440, 262, 200)])
    levels = _levels(pcm)

    slower = find_cuts(levels, _ms([30, 30, 30, 30]))
    far = find_cuts(levels, _ms([29.4, 29.4, 29.4, 29.4]))

    assert slower.fits and far.fits
    assert [(cut.method, cut.uncertain) for cut in slower.cuts[1:]] == [("expected", True)] * 3
    assert [abs(cut.start_frame - first) <= 2 for cut, first in zip(slower.cuts[1:], firsts[1:])] == [True] * 3
    assert [abs(cut.start_frame - round(29.4 * n * FRAMES_PER_SECOND)) <= 2 for n, cut in enumerate(far.cuts[1:], 1)] \
        == [True] * 3


def test_silence_of_more_than_two_seconds_at_the_files_end_is_not_counted_in_the_last_stretch():
    pcm, firsts = _album([*(_song(30.24, frequency=f) for f in (330, 440, 262, 200)), _gap(5)])

    plan = find_cuts(_levels(pcm), _ms([30, 30, 30, 30]))

    assert plan.fits, plan.reason
    assert [abs(cut.start_frame - first) <= 2 for cut, first in zip(plan.cuts[1:], firsts[1:4])] == [True] * 3


def _music_levels(seconds: float, dips=()):
    """Levels straight from frames, so long albums are cheap to build: music swelling 4 dB around -14 dB with a
    breath of 4 frames at -30 dB every 3 s (too short to be a dip), and dips (second, dB under the music) of 0.4 s."""
    values = bytearray(172 + round(4 * math.sin(2 * math.pi * frame / (3.7 * FRAMES_PER_SECOND)))
                       for frame in range(round(seconds * FRAMES_PER_SECOND)))
    for start in range(0, len(values), 3 * FRAMES_PER_SECOND):
        values[start + 100:start + 104] = bytes([140]) * 4
    for second, under_db in dips:
        start = round(second * FRAMES_PER_SECOND) - 15
        values[start:start + 30] = bytes([172 - round(2 * under_db)]) * 30
    return Levels(bytes(values))


# Four 150 s songs played 0.95 % slower: after the last real start (none here) the end spreads every place, the third
# boundary from its length place at 450 s to about 454.3 s, more than twice the reach apart.
_SLOWER = 600 * 1.0095
_PURE, _SPREAD = 450.0, 450 * 1.0095


@pytest.mark.parametrize("dips, near", [
    ([(_PURE, 12)], _PURE),
    ([(_SPREAD, 12)], _SPREAD),
    ([(_PURE, 12), (_SPREAD, 16)], _SPREAD),
    ([(_PURE, 16), (_SPREAD, 12)], _PURE),
], ids=["dip at the length place", "dip at the spread place", "deeper at the spread place",
        "deeper at the length place"])
def test_a_spread_guess_after_the_last_real_start_takes_the_deeper_dip_near_its_spread_or_its_length_place(dips, near):
    assert GUESS_REACH_FRAMES * 2 < (_SPREAD - _PURE) * FRAMES_PER_SECOND
    plan = find_cuts(_music_levels(_SLOWER, dips), _ms([150, 150, 150, 150]))

    assert plan.fits, plan.reason
    cut = plan.cuts[3]
    assert (cut.method, cut.uncertain) == ("quietest", True)
    assert abs(cut.start_frame - near * FRAMES_PER_SECOND) <= 15, cut
    # Without a dip at either place the spread place stays.
    plain = find_cuts(_music_levels(_SLOWER), _ms([150, 150, 150, 150])).cuts[3]
    assert plain.method == "expected" and abs(plain.start_frame - _SPREAD * FRAMES_PER_SECOND) <= 1


def test_a_guess_never_reaches_into_the_silence_of_the_next_real_gap():
    # A short song (3 s) runs on from the first and ends in a 2.5 s gap. The release puts the first boundary 1 s
    # into it, within reach of that silence: the guess stays before the silence and at least a second before the
    # gap's cut, so the short song keeps its sound.
    pcm, firsts = _album([_song(30, frequency=330), _song(3, frequency=440), _gap(2.5), _song(30, frequency=262)])

    plan = find_cuts(_levels(pcm), _ms([32, 3.5, 30]))

    assert plan.fits, plan.reason
    guess, gap = plan.cuts[1], plan.cuts[2]
    assert gap.method == "silence" and gap.start_frame == firsts[3] - CUT_LEAD_FRAMES
    assert guess.uncertain and guess.start_frame < firsts[2]
    assert guess.start_frame <= gap.start_frame - FRAMES_PER_SECOND


def test_a_quiet_moment_beyond_the_guess_reach_of_its_length_place_is_never_taken():
    reach = GUESS_REACH_FRAMES / FRAMES_PER_SECOND
    pcm, firsts = _album([_song(30, frequency=330), _song(30, frequency=440, dips=[(reach + 1, 0.4)]),
                          _song(30, frequency=262)])

    plan = find_cuts(_levels(pcm), _ms([30, 30, 30]))

    assert plan.fits, plan.reason
    assert [(cut.method, cut.uncertain) for cut in plan.cuts[1:]] == [("expected", True)] * 2
    assert [abs(cut.start_frame - first) <= 2 for cut, first in zip(plan.cuts[1:], firsts[1:])] == [True, True]


def test_guesses_between_two_real_gaps_share_the_difference_in_proportion_and_after_the_last_gap_none_is_spread():
    # Three songs run together, then a gap, then two more that run together. The release puts the gap 4 s early:
    # the two guesses before it share those 4 s by their lengths. After the last gap nothing is spread, and the
    # last song takes the file's rest.
    pcm, firsts = _album([_song(30, frequency=330), _song(30, frequency=440), _song(30, frequency=262), _gap(2),
                          _song(30, frequency=200), _song(40, frequency=500)])
    levels = _levels(pcm)

    plan = find_cuts(levels, _ms([27, 27, 34, 30, 30]))

    assert plan.fits, plan.reason
    gap_sound = firsts[4]
    scale = gap_sound / (88 * FRAMES_PER_SECOND)
    assert [(cut.method, cut.uncertain) for cut in plan.cuts[1:]] == [
        ("expected", True), ("expected", True), ("silence", False), ("expected", True)]
    assert [abs(cut.start_frame - round(seconds * FRAMES_PER_SECOND * scale)) <= 1
            for cut, seconds in zip(plan.cuts[1:3], (27, 54))] == [True, True]
    assert plan.cuts[3].start_frame == gap_sound - CUT_LEAD_FRAMES
    assert abs(plan.cuts[4].start_frame - (gap_sound + 30 * FRAMES_PER_SECOND)) <= 1
    _assert_parts_fill_the_file(plan, levels)


def test_songs_without_any_quiet_moment_are_cut_at_the_expected_place_marked_uncertain():
    pcm, _firsts = _album([_song(30, frequency=330), _song(30, frequency=440), _song(30, frequency=262)])

    plan = find_cuts(_levels(pcm), _ms([30, 30, 30]))

    assert plan.fits, plan.reason
    assert all(cut.uncertain for cut in plan.cuts[1:])
    for cut in plan.cuts[1:]:
        assert abs(cut.start_frame - cut.expected_frame) <= 75, cut


def test_a_hidden_gap_before_the_first_song_stays_with_track_one_and_moves_every_later_cut():
    songs = [30, 25, 35]
    pcm, firsts = _album([_gap(20), *(part for seconds in songs for part in (_song(seconds), _gap(2)))])

    plan = find_cuts(_levels(pcm), _ms([seconds + 2 for seconds in songs]))

    assert plan.fits, plan.reason
    assert starts(plan) == [0, firsts[3] - CUT_LEAD_FRAMES, firsts[5] - CUT_LEAD_FRAMES]


def test_a_file_longer_than_the_release_gives_its_extra_seconds_to_the_last_song():
    songs = [30, 25, 35]
    parts = [part for seconds in songs for part in (_song(seconds), _gap(2))]
    pcm, firsts = _album([*parts, _gap(20), _song(40, frequency=200)])
    levels = _levels(pcm)

    plan = find_cuts(levels, _ms([seconds + 2 for seconds in songs]))

    assert plan.fits, plan.reason
    assert starts(plan) == [0, firsts[2] - CUT_LEAD_FRAMES, firsts[4] - CUT_LEAD_FRAMES]
    _assert_parts_fill_the_file(plan, levels)


def test_a_release_whose_songs_cannot_be_placed_in_the_file_does_not_fit():
    pcm, _firsts = _album([part for seconds in (20, 20, 20) for part in (_song(seconds), _gap(2))])
    levels = _levels(pcm)

    # The third song would start at 120 s of a 66 s file; the last song would be 24 s short of its 40 s, and the
    # release 18 s longer than the file, past the 10 s its total may differ by.
    past_the_end = find_cuts(levels, _ms([60, 60, 60]))
    last_too_short = find_cuts(levels, _ms([22, 22, 40]))

    assert (past_the_end.fits, past_the_end.reason, past_the_end.cuts) == (False, NOT_PLACED, [])
    assert (last_too_short.fits, last_too_short.reason) == (False, NOT_PLACED)
    assert NOT_PLACED == "The songs could not be found in this file, so it stays whole."


def test_lengths_that_miss_the_files_gaps_but_fit_its_length_are_placed_as_guesses_for_the_user_to_decide():
    pcm, _firsts = _album([part for seconds in (20, 20, 20) for part in (_song(seconds), _gap(2))])

    plan = find_cuts(_levels(pcm), _ms([10, 40, 16]))

    # The gaps at 22 s and 44 s are 12 s and 6 s from where 10 s and 40 s put the cuts: out of reach, so each cut is
    # the expected place, marked a guess, and the plan still fits.
    assert plan.fits, plan.reason
    assert [(cut.start_frame, cut.method, cut.uncertain) for cut in plan.cuts] == [
        (0, "start", False), (750, "expected", True), (3750, "expected", True)]


def test_songs_of_a_file_as_long_as_the_release_without_any_silence_are_placed_by_its_lengths_as_guesses():
    pcm, _firsts = _album([_song(25, frequency=330), _song(35, frequency=440), _song(30, frequency=262)])

    plan = find_cuts(_levels(pcm), _ms([25, 35, 30]))

    assert plan.fits, plan.reason
    assert all(cut.uncertain for cut in plan.cuts[1:]), "every cut a best guess"
    assert [abs(cut.start_frame - expected) <= 5 * FRAMES_PER_SECOND
            for cut, expected in zip(plan.cuts[1:], (25 * FRAMES_PER_SECOND, 60 * FRAMES_PER_SECOND))] == [True, True]


def test_a_release_as_long_as_the_file_with_one_badly_wrong_length_keeps_every_real_gap_it_reaches():
    pcm, firsts = _album([part for seconds in (20, 20, 20, 20) for part in (_song(seconds), _gap(2))])

    # The third song is listed as 2 s instead of 22 s and the last as 42 s: the total is still the file's 88 s.
    plan = find_cuts(_levels(pcm), _ms([22, 22, 2, 42]))

    assert plan.fits, plan.reason
    assert [(cut.start_frame, cut.uncertain) for cut in plan.cuts[:3]] == [
        (0, False), (firsts[2] - CUT_LEAD_FRAMES, False), (firsts[4] - CUT_LEAD_FRAMES, False)]
    assert plan.cuts[3].uncertain, "the wrong length's cut is a best guess"


def test_songs_that_cannot_be_followed_from_the_first_sound_are_placed_by_the_releases_lengths_when_totals_agree():
    # The release counts the file's 20 s of leading silence in its first song, so counting from the first sound
    # puts the last song 20 s short; the totals agree, so the songs are placed from the file's start.
    songs = [30, 25, 35]
    pcm, firsts = _album([_gap(20), *(part for seconds in songs for part in (_song(seconds), _gap(2)))])
    levels = _levels(pcm)

    plan = find_cuts(levels, _ms([52, 27, 37]))

    assert plan.fits, plan.reason
    assert starts(plan) == [0, firsts[3] - CUT_LEAD_FRAMES, firsts[5] - CUT_LEAD_FRAMES]
    assert [cut.uncertain for cut in plan.cuts] == [False, False, False], "real gaps win where they are found"
    # Without a gap in reach each cut is the summed place, a best guess.
    guessed = find_cuts(levels, _ms([45, 40, 31]))
    assert guessed.fits and [cut.uncertain for cut in guessed.cuts[1:]] == [True, True]
    assert [abs(cut.start_frame - summed * FRAMES_PER_SECOND) <= 5 * FRAMES_PER_SECOND
            for cut, summed in zip(guessed.cuts[1:], (45, 85))] == [True, True]


def test_a_release_whose_total_is_outside_the_tolerance_is_never_placed_by_its_lengths():
    pcm, _firsts = _album([_gap(20), *(part for seconds in (30, 25, 35) for part in (_song(seconds), _gap(2)))])
    levels = _levels(pcm)  # 116 s

    # 11 s more than the file: past max(1 %, 10 s).
    assert (find_cuts(levels, _ms([52, 38, 37])).fits, find_cuts(levels, _ms([52, 38, 37])).reason) == (
        False, NOT_PLACED)
    # A length not known is never summed.
    assert find_cuts(levels, [52000, 0, 64000]).reason == NOT_PLACED


def test_a_short_gap_keeps_half_of_itself_before_the_cut():
    # A gap of 0.4 s (30 frames) is shorter than twice the lead: the cut goes in its middle.
    pcm, firsts = _album([_song(30), _gap(0.4), _song(30), _gap(2)])

    plan = find_cuts(_levels(pcm), _ms([30.4, 32]))

    assert plan.fits, plan.reason
    assert starts(plan) == [0, firsts[2] - 15]


def test_a_gap_too_short_to_count_as_silence_is_still_the_quietest_moment_and_the_cut_lands_in_it():
    # 0.2 s of silence (15 frames): shorter than a gap, so the cut is a guess, but it lands in that silence.
    pcm, firsts = _album([_song(30), _gap(0.2), _song(30, frequency=440)])

    plan = find_cuts(_levels(pcm), _ms([30.2, 30]))

    assert plan.fits, plan.reason
    cut = plan.cuts[1]
    assert (cut.method, cut.uncertain) == ("quietest", True)
    assert firsts[1] <= cut.start_frame < firsts[2]


def test_steady_quiet_music_is_never_silence():
    # Four seconds of music 26 dB under the songs, where the next song begins: the quietest moment, a guess.
    pcm, firsts = _album([_song(30), _song(4, level=0.015, frequency=262), _song(30, frequency=440)])

    plan = find_cuts(_levels(pcm), _ms([34, 30]))

    assert plan.fits, plan.reason
    cut = plan.cuts[1]
    assert (cut.method, cut.uncertain) == ("quietest", True)
    assert firsts[1] <= cut.start_frame <= firsts[2]


def test_a_decay_that_never_becomes_silent_is_the_quietest_moment_never_a_gap():
    # The song ends on a note dying away over 3 s to 30 dB under its level, and the next song starts on its tail.
    song = _song(27)
    tail_count = 3 * RATE
    step = 2 * math.pi * 262 / RATE
    tail = array("h", (int(32767 * 0.3 * 10 ** (-1.5 * index / tail_count) * math.sin(step * index))
                       for index in range(tail_count)))
    pcm, firsts = _album([song, tail, _song(30, frequency=440)])

    plan = find_cuts(_levels(pcm), _ms([30, 30]))

    assert plan.fits, plan.reason
    cut = plan.cuts[1]
    assert (cut.method, cut.uncertain) == ("quietest", True)
    # In the tail's quietest part, before the next song.
    assert firsts[2] - 75 <= cut.start_frame <= firsts[2]


def test_a_channel_out_of_phase_with_the_other_is_still_music_never_a_gap():
    # Left and right exactly opposite: a mono mix would be silence; measured per channel, it is the song.
    song = _song(2)
    stereo = array("h")
    for sample in song:
        stereo.extend((sample, -sample))
    four = array("h")
    for sample in song:
        four.extend((0, 0, 0, sample))

    two_channels = levels_from_pcm([stereo.tobytes()], channels=2)
    four_channels = levels_from_pcm([four.tobytes()], channels=4)

    assert two_channels.frame_count == four_channels.frame_count == 150
    assert min(two_channels.db(frame) for frame in range(150)) > -25
    assert two_channels.values == four_channels.values == _levels(song).values


def _ffmpeg():
    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

    executable = resolve_ffmpeg_executable() or shutil.which("ffmpeg")
    if not executable:
        pytest.skip("ffmpeg is not available")
    return executable


def test_a_flac_file_is_decoded_once_into_its_levels_and_its_gaps_are_found(tmp_path):
    ffmpeg = _ffmpeg()
    path = tmp_path / "Hollow Pines - Vanishing Lines.flac"
    # 20 s of tone, 2 s of silence, 15 s of tone, 2 s of silence, stereo 44.1 kHz.
    graph = ("sine=f=330:r=44100:d=20[a];anullsrc=r=44100:cl=mono,atrim=0:2[b];sine=f=440:r=44100:d=15[c];"
             "anullsrc=r=44100:cl=mono,atrim=0:2[d];[a][b][c][d]concat=n=4:v=0:a=1,pan=stereo|c0=c0|c1=c0[out]")
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-filter_complex", graph, "-map", "[out]",
                    str(path)], check=True)

    levels = measure_levels(path, ffmpeg_executable=ffmpeg)

    assert levels.frame_count == 39 * 75
    plan = find_cuts(levels, _ms([22, 17]))
    assert plan.fits, plan.reason
    assert starts(plan) == [0, 22 * 75 - CUT_LEAD_FRAMES]


def test_a_file_whose_channels_are_opposite_is_decoded_as_music(tmp_path):
    ffmpeg = _ffmpeg()
    path = tmp_path / "Steel Gate - Ironvale.flac"
    graph = ("sine=f=330:r=44100:d=10[a];anullsrc=r=44100:cl=mono,atrim=0:2[b];sine=f=440:r=44100:d=10[c];"
             "[a][b][c]concat=n=3:v=0:a=1,pan=stereo|c0=c0|c1=-1*c0[out]")
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-filter_complex", graph, "-map", "[out]",
                    str(path)], check=True)

    levels = measure_levels(path, ffmpeg_executable=ffmpeg)

    assert levels.frame_count == 22 * 75
    assert min(levels.db(frame) for frame in range(10, 740)) > -25
    assert starts(find_cuts(levels, _ms([12, 10]))) == [0, 12 * 75 - CUT_LEAD_FRAMES]


def test_a_cd_image_is_measured_through_its_own_input_arguments(tmp_path):
    from tests.py.lossless_formats_testing import ImageTrack, write_cd_image

    ffmpeg = _ffmpeg()
    image = write_cd_image(tmp_path, "Amberline", [ImageTrack(150), ImageTrack(75)])

    levels = measure_levels(image, ffmpeg_executable=ffmpeg)

    assert levels.frame_count == 225


def test_an_unreadable_file_names_why_and_measures_nothing(tmp_path):
    path = tmp_path / "broken.flac"
    path.write_bytes(b"not audio")

    with pytest.raises(RuntimeError, match="could not be decoded"):
        measure_levels(path, ffmpeg_executable=_ffmpeg())


def test_levels_are_one_byte_per_cue_frame_from_the_loudest_to_silence():
    full = array("h", [32767, -32767] * (FRAME // 2) + [32767])
    silent = array("h", bytes(2 * FRAME))

    levels = levels_from_pcm([full.tobytes(), silent.tobytes()])

    assert levels.frame_count == 2
    assert levels.db(0) == pytest.approx(0, abs=0.5)
    assert levels.db(1) == -100
    assert len(levels.values) == 2


def test_the_trial_tool_compares_found_cuts_with_a_sheets_starts_per_boundary(tmp_path, capsys):
    import importlib.util
    import json

    spec = importlib.util.spec_from_file_location("against_cue", "scripts/one_file_gaps_against_cue.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)

    assert tool.boundary_differences([0, 100, 210, 300], [0, 98, 215, 300]) == [2, -5, 0]
    assert tool.boundary_differences([0, 100], [0, 100, 200]) == []
    assert tool.summary([2, -5, 0, 1]) == {
        "boundaries": 4, "median_frames": 1.5, "p95_frames": 5, "worst_frames": 5,
        "median_seconds": 0.02, "p95_seconds": 0.07, "worst_seconds": 0.07}
    assert tool.summary([]) == {"boundaries": 0}
    from music_app.services.one_file_gaps import Cut

    cuts = [Cut(0, "start", False, 0, 0), Cut(100, "silence", False, -40, 140), Cut(400, "silence", False, 3, 397),
            Cut(700, "expected", True, 0, 700)]
    assert tool.far_silence_cuts(cuts, [151, 150, -400]) == [{"boundary": 2, "from_sheet": 151, "from_expected": -40}]

    # A real file and its sheet: the found cuts sit the lead before the sheet's starts at each song's first sound.
    ffmpeg = _ffmpeg()
    audio = tmp_path / "Rhys Calloway - Hedgehog.flac"
    graph = ("sine=f=330:r=44100:d=12[a];anullsrc=r=44100:cl=mono,atrim=0:2[b];sine=f=440:r=44100:d=10[c];"
             "anullsrc=r=44100:cl=mono,atrim=0:1[d];sine=f=262:r=44100:d=8[e];"
             "[a][b][c][d][e]concat=n=5:v=0:a=1,pan=stereo|c0=c0|c1=c0[out]")
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-filter_complex", graph, "-map", "[out]",
                    str(audio)], check=True)
    cue = tmp_path / "Rhys Calloway - Hedgehog.cue"
    cue.write_text(f'FILE "{audio.name}" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n'
                   '  TRACK 02 AUDIO\n    INDEX 01 00:14:00\n  TRACK 03 AUDIO\n    INDEX 01 00:25:00\n',
                   encoding="utf-8")
    albums = tmp_path / "albums.jsonl"
    albums.write_text(json.dumps({"audio": str(audio), "cue": str(cue), "lengths_ms": [15000, 10000, 8000]}) + "\n",
                      encoding="utf-8")

    assert tool.sheet_starts(cue) == [0, 14 * 75, 25 * 75]
    assert tool.main([str(albums)]) == 0
    out = capsys.readouterr().out
    assert f"album 1: methods silence,silence; uncertain 0; differences [{-CUT_LEAD_FRAMES}, {-CUT_LEAD_FRAMES}];" in out
    assert '"boundaries": 2' in out.splitlines()[-3]
    assert out.splitlines()[-2:] == ["silence cuts over 2 s from the sheet: 0; from their expected place (frames): []",
                                     "albums with at least one uncertain cut: 0 of 1 that fit"]
    assert audio.name not in out and "Hedgehog" not in out


def test_an_approval_keeps_the_files_identity_and_a_changed_or_missing_file_is_no_longer_the_one_approved(tmp_path):
    import os

    from music_app.services.one_file_levels_postgres import file_identity, unchanged_since

    path = tmp_path / "Fen Ash - Murmel.flac"
    path.write_bytes(b"approved")
    approved = file_identity(path)

    assert unchanged_since(path, approved)
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert not unchanged_since(path, approved)
    assert not unchanged_since(tmp_path / "gone.flac", approved)
    assert not unchanged_since(path, {})


def test_levels_measured_while_the_file_changed_are_never_stored_as_the_changed_file(tmp_path):
    import os

    from music_app.services.one_file_gaps import Levels
    from music_app.services.one_file_levels_postgres import PostgresOneFileLevels, file_identity

    path = tmp_path / "Vanishing Lines.flac"
    path.write_bytes(b"before")
    measured = file_identity(path)
    # The file is rewritten while it is decoded.
    path.write_bytes(b"rewritten during the decode")
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, measured["modified_at_ns"] + 1_000_000_000))

    def no_database(_url):
        raise AssertionError("nothing is stored")

    store = PostgresOneFileLevels({}, connect=no_database)

    assert store.put(path, Levels(b"\x01\x02"), measured) is False


def test_digital_silence_between_very_quiet_songs_is_still_a_gap():
    # Songs near -68 dB: 35 dB under them is below -100 dB, yet a gap of pure zeros is silence.
    quiet = 0.0006
    pcm, firsts = _album([_song(30, level=quiet), _gap(2), _song(30, level=quiet, frequency=440), _gap(2)])
    levels = _levels(pcm)
    assert -74 < sorted(levels.db(frame) for frame in range(30 * 75))[15 * 75] < -64

    plan = find_cuts(levels, _ms([32, 32]))

    assert plan.fits, plan.reason
    assert [(cut.start_frame, cut.method) for cut in plan.cuts] == [(0, "start"), (firsts[2] - CUT_LEAD_FRAMES,
                                                                                  "silence")]
