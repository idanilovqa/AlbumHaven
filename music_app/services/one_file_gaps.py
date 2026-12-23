"""Where the songs of an album held as one file really begin, so a cut never lands inside the music.

The release's track lengths only say roughly where each song starts. The file is decoded once (``measure_levels``)
into its loudness, one value per CUE frame (1/75 s). ``find_cuts`` then places every cut in the real gap near its
expected place.

- Each channel is measured on its own and the louder one counts, so music partly out of phase never cancels into a
  gap that is not there.
- Silence is relative to the file: a frame is silent when it sits at the local noise floor and at least 35 dB under
  the local music, so an old recording's hiss counts as silence, and quiet music or a long decay, which make the
  local floor themselves, do not.
- All cuts are fitted together, each song's place expected from the last real start found before it (a real gap, or
  a dip deep under the music), so a length that is off moves only the songs up to the next real start: one wrong gap
  cannot pull the rest along. A pause inside a song makes two songs' lengths wrong, so it loses to the real gap.
- A cut goes shortly before the next song's first sound. The silence and any extra seconds stay with the song before,
  so the parts always add up to the whole file. Track 1 starts at 0, so a hidden gap before it stays with track 1.
- Songs that run into each other are cut at the quietest moment near the expected place, or at the expected place
  itself, and that cut is marked uncertain: no gap is claimed that is not there. Between two real starts (or the
  last one and the end of the sound, when they agree with the lengths within 1 %) the difference is shared by the
  songs in proportion to their lengths.

Nothing here writes; ``measure_levels`` only reads the file.
"""
from __future__ import annotations

import bisect
import math
import re
import subprocess
import threading
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from itertools import accumulate
from operator import mul
from pathlib import Path
from statistics import median

FRAMES_PER_SECOND = 75
# A quarter of 44.1 kHz: a CUE frame is exactly 147 samples per channel, and silence is found as well as at full rate.
LEVEL_SAMPLE_RATE = 11_025
SAMPLES_PER_FRAME = LEVEL_SAMPLE_RATE // FRAMES_PER_SECOND
# The stored measurement's version: a change to how levels are measured measures every file again.
ANALYZER_VERSION = "1"
# A cut sits this far (0.25 s) before the next song's first sound, or in the middle of a shorter gap.
CUT_LEAD_FRAMES = 19
SILENT_DB = -100.0
# The dialog's plain texts: an uncertain cut on its track's line, a plan that does not fit, a file being measured.
UNCERTAIN_TEXT = "Best guess: no silence between these songs"
NOT_PLACED = "The songs could not be found in this file, so it stays whole."
MEASURING_TEXT = "Finding the gaps between songs\u2026"
NOT_DECODED = "The file could not be decoded"

# A guess moves to the quietest moment only this close to where the release's lengths put it; farther off, it stays
# at that place.
GUESS_REACH_FRAMES = 2 * FRAMES_PER_SECOND
# A dip this far under the music is taken as where the next song starts: like a real gap it moves the songs after
# it, yet it stays a guess.
STRONG_DIP_DB = 20.0
_MIN_SILENCE_FRAMES = 23  # 0.3 s
_FLOOR_MARGIN_DB = 6.0
# A floor quieter than this is digital silence: dither or a decoder's ringing under it is no sound.
_LOWEST_FLOOR_DB = -80.0
_SILENCE_BELOW_MUSIC_DB = 35.0
_DIP_BELOW_MUSIC_DB = 10.0
_DIP_SMOOTHING_FRAMES = 15  # 0.2 s
_FLOOR_BLOCKS = 20  # seconds either side
_MUSIC_BLOCKS = 10
_WINDOW_FRAMES = 5 * FRAMES_PER_SECOND
_WINDOW_SHARE = 0.03
_MIN_SONG_FRAMES = FRAMES_PER_SECOND
# A file this close to the release's total, max(1 %, 10 s), is placed by the release's lengths when its songs cannot be
# followed: "no CUE sheet when the songs cannot be placed" holds only when the lengths differ.
_SAME_TOTAL_SHARE = 0.01
_SAME_TOTAL_FRAMES = 10 * FRAMES_PER_SECOND
# A boundary without a real gap costs more than a real gap at its window's edge (distance there costs 1), so a real
# gap in reach always wins.
_GUESS_COST = 1.2
# A strong dip costs this beside its distance, so a real gap in reach still wins.
_DIP_COST = 0.6
# The file's end closes the last stretch, spread over its songs, when the stretch and the release's lengths for it
# agree this closely; silence longer than _END_SILENCE_FRAMES at the end is not counted.
_CLOSING_SHARE = 0.01
_END_SILENCE_FRAMES = 2 * FRAMES_PER_SECOND
_MAX_STATES = 64
_PCM_CHUNK = 1 << 16


@dataclass(frozen=True)
class Levels:
    """A file's loudness, one byte per CUE frame: 0 is silence (-100 dB), each step 0.5 dB up to 200 (full scale)."""

    values: bytes

    @property
    def frame_count(self) -> int:
        return len(self.values)

    def db(self, frame: int) -> float:
        return self.values[frame] / 2 + SILENT_DB


@dataclass(frozen=True)
class Cut:
    """Where one track starts (CUE frames), how that place was found ("start" for track 1, "silence", "quietest" or
    "expected"), whether it is a guess, and how far its song's first sound is from where the release's length of the
    song before expects it (``expected_frame``; positive is later)."""

    start_frame: int
    method: str
    uncertain: bool
    offset_frames: int
    expected_frame: int


@dataclass(frozen=True)
class CutPlan:
    fits: bool
    reason: str | None
    cuts: list[Cut]


def starts(plan: CutPlan) -> list[int]:
    """Each track's start in CUE frames, as ``track_starts`` gives them; empty when the plan does not fit."""
    return [cut.start_frame for cut in plan.cuts] if plan.fits else []


# Sound before a song that adds up to less than this is a click or a breath, not music (1 s, in CUE frames).
_SOUND_FRAMES = FRAMES_PER_SECOND


def sounds_before(levels: Levels, frame: int) -> bool:
    """Whether the file holds sound before ``frame`` that adds up to 1 s or more: frames that are not silence as
    ``find_cuts`` reads silence (the local floor, at least 35 dB under the local music). A click is not."""
    return _Shape(levels).silent[:frame].count(b"\x00") >= _SOUND_FRAMES


def _frame_value(mean_square: float) -> int:
    if mean_square <= 0:
        return 0
    db = 10 * math.log10(mean_square / (32768.0 * 32768.0))
    return max(0, min(200, round((db - SILENT_DB) * 2)))


def _louder_channel(samples, channels: int) -> int:
    """A frame's value: the louder of its interleaved channels' mean squares."""
    loudest = 0.0
    for channel in range(channels):
        own = samples[channel::channels]
        if own:
            loudest = max(loudest, sum(map(mul, own, own)) / len(own))
    return _frame_value(loudest)


def levels_from_pcm(chunks: Iterable[bytes], *, channels: int = 1) -> Levels:
    """The loudness of interleaved signed 16-bit little-endian PCM at LEVEL_SAMPLE_RATE, each frame the louder of its
    channels, read chunk by chunk: never more than one chunk is held. A last part frame counts as a frame."""
    from array import array

    values = bytearray()
    pending = b""
    step = SAMPLES_PER_FRAME * channels
    for chunk in chunks:
        data = pending + chunk
        whole = len(data) - len(data) % (2 * step)
        samples = array("h")
        samples.frombytes(data[:whole])
        for start in range(0, len(samples), step):
            values.append(_louder_channel(samples[start:start + step], channels))
        pending = data[whole:]
    if len(pending) >= 2 * channels:
        samples = array("h")
        samples.frombytes(pending[:len(pending) - len(pending) % (2 * channels)])
        values.append(_louder_channel(samples, channels))
    return Levels(bytes(values))


def _wave_channels(read) -> int:
    """Read FFmpeg's streamed WAVE header up to its audio and return its channel count."""
    import struct

    header = read(12)
    if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        return 0
    channels = 0
    while len(chunk := read(8)) == 8:
        name, size = chunk[:4], struct.unpack("<I", chunk[4:])[0]
        if name == b"data":
            return channels
        body = read(size + size % 2)
        if name == b"fmt " and len(body) >= 4:
            channels = struct.unpack("<H", body[2:4])[0]
    return 0


def measure_levels(path: Path, *, ffmpeg_executable: str) -> Levels:
    """Decode ``path`` once with FFmpeg into its loudness (``levels_from_pcm``), streamed: the album is never held in
    memory. Blocking, seconds to minutes: for a background worker only, never a request. RuntimeError names why a
    file could not be decoded."""
    from music_app.services.ffmpeg_runtime import background_command
    from music_app.services.playback_own_lossless import ffmpeg_input_arguments

    # Every channel kept, so none cancels another; a streamed WAVE header says how many there are.
    command = [ffmpeg_executable, "-hide_banner", "-nostdin", "-v", "error", *ffmpeg_input_arguments(Path(path)),
               "-map", "0:a:0", "-map_metadata", "-1", "-ar", str(LEVEL_SAMPLE_RATE), "-c:a", "pcm_s16le",
               "-bitexact", "-f", "wav", "-"]
    command, flags = background_command(command)
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                               creationflags=flags)
    # A damaged file can report an error per frame: its messages are drained beside the audio, the last few kept,
    # so a full error pipe never stalls the decode.
    errors: deque[bytes] = deque(maxlen=5)
    drain = threading.Thread(target=lambda: errors.extend(iter(process.stderr.readline, b"")), daemon=True)
    drain.start()
    try:
        channels = _wave_channels(process.stdout.read)
        levels = (levels_from_pcm(iter(lambda: process.stdout.read(_PCM_CHUNK), b""), channels=channels)
                  if channels else Levels(b""))
        code = process.wait()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        drain.join()
        process.stdout.close()
        process.stderr.close()
    if code != 0 or not levels.frame_count:
        detail = errors[-1].decode("utf-8", "replace").strip() if errors else f"FFmpeg exited with {code}"
        raise RuntimeError(f"{NOT_DECODED}: {detail}")
    return levels


# Each level byte's power (relative to full scale), so a dip is averaged as sound, not as decibels.
_POWER = tuple(10 ** ((value / 2 + SILENT_DB) / 10) for value in range(256))


@cache
def _silence_table(limit: int) -> bytes:
    """A translate table marking each level byte at or under ``limit`` as 1 (silent), every other as 0."""
    return bytes(int(value <= limit) for value in range(256))


class _Shape:
    """The file's silences and its local music level, worked out once in passes over its levels."""

    def __init__(self, levels: Levels) -> None:
        self.levels = levels
        count = levels.frame_count
        blocks = [levels.values[start:start + FRAMES_PER_SECOND] for start in range(0, count, FRAMES_PER_SECOND)]
        block_min = [min(block) / 2 + SILENT_DB for block in blocks]
        block_median = [median(block) / 2 + SILENT_DB for block in blocks]
        self.floor = [max(_LOWEST_FLOOR_DB, min(block_min[max(0, index - _FLOOR_BLOCKS):index + _FLOOR_BLOCKS + 1]))
                      for index in range(len(blocks))]
        self.music = []
        for index in range(len(blocks)):
            loud = [value for value in block_median[max(0, index - _MUSIC_BLOCKS):index + _MUSIC_BLOCKS + 1]
                    if value > self.floor[index] + _FLOOR_MARGIN_DB]
            # No music nearby: only the floor itself is silence.
            self.music.append(median(loud) if loud else 0.0)
        # Silent frames as one byte each (1 silent), marked a block at a time by a table per threshold.
        silent = bytearray()
        for index, block in enumerate(blocks):
            limit = min(self.floor[index] + _FLOOR_MARGIN_DB, self.music[index] - _SILENCE_BELOW_MUSIC_DB)
            # Digital silence (0) is silent however quiet the music around it is.
            silent += block.translate(_silence_table(max(0, math.floor((limit - SILENT_DB) * 2))))
        self.silent = bytes(silent)
        # Each silent run as (start, end): its end is the next sound's first frame.
        self.runs = [match.span() for match in re.finditer(rb"\x01{%d,}" % _MIN_SILENCE_FRAMES, self.silent)]
        first = self.silent.find(b"\x00")
        self.first_sound = first if first >= 0 else None
        self.run_ends = [end for _start, end in self.runs]
        last_start, last_end = self.runs[-1] if self.runs else (count, count)
        self.sound_end = last_start if last_end == count and count - last_start > _END_SILENCE_FRAMES else count
        self._dips: dict[tuple[int, int], tuple[int, float] | None] = {}

    def gaps_between(self, low: int, high: int) -> list[tuple[int, int]]:
        """The silent runs whose next sound starts in [low, high], none running to the file's end."""
        first = bisect.bisect_left(self.run_ends, low)
        last = bisect.bisect_right(self.run_ends, high)
        return [run for run in self.runs[first:last] if run[1] < self.levels.frame_count]

    def dip(self, low: int, high: int) -> tuple[int, float] | None:
        """The quietest moment in [low, high] and how far under the music around it (dB), when it is a real dip."""
        low, high = max(0, low), min(self.levels.frame_count - 1, high)
        if (low, high) not in self._dips:
            self._dips[low, high] = self._quietest(low, high)
        found = self._dips[low, high]
        return found if found is not None and found[1] >= _DIP_BELOW_MUSIC_DB else None

    def quietest(self, low: int, high: int, under_music_db: float = _DIP_BELOW_MUSIC_DB) -> int | None:
        """The quietest moment in [low, high] when it is a dip at least ``under_music_db`` under the music around it."""
        found = self.dip(low, high)
        return found[0] if found is not None and found[1] >= under_music_db else None

    def _quietest(self, low: int, high: int) -> tuple[int, float] | None:
        """The quietest moment in [low, high] and how far under the music around it, in dB."""
        if high - low < _DIP_SMOOTHING_FRAMES:
            return None
        half = _DIP_SMOOTHING_FRAMES // 2
        offset = max(0, low - half)
        power = [_POWER[value] for value in self.levels.values[offset:min(self.levels.frame_count, high + half + 1)]]
        best, best_frame = math.inf, None
        running = sum(power[:_DIP_SMOOTHING_FRAMES])
        for index in range(len(power) - _DIP_SMOOTHING_FRAMES + 1):
            if index:
                running += power[index + _DIP_SMOOTHING_FRAMES - 1] - power[index - 1]
            centre = offset + index + half
            if low <= centre <= high and running < best:
                best, best_frame = running, centre
        if best_frame is None:
            return None
        music = self.music[best_frame // FRAMES_PER_SECOND]
        # Without a music level nearby (music never rises over its floor) no moment is quieter than the music.
        if not music:
            return None
        return best_frame, music - 10 * math.log10(max(best / _DIP_SMOOTHING_FRAMES, 1e-12))


@dataclass(frozen=True)
class _Gap:
    """Where a boundary's next song was found: its first sound, the cut, where the lengths expected that sound, and
    where its silence begins (the sound itself for a dip). ``dip`` marks a strong dip instead of a real gap: a guess."""

    sound: int
    cut_frame: int
    expected: int
    silence_start: int
    dip: bool = False


@dataclass(frozen=True)
class _State:
    anchor: int  # the first sound after the last real gap or strong dip, or the file's first sound
    anchor_song: int  # the song that sound starts
    last: int  # where the last boundary lies: its real gap's sound, or its length place
    gap: _Gap | None  # this boundary's real gap or strong dip; None when it has neither
    cost: float
    previous: _State | None


def _window(length: int) -> int:
    return max(_WINDOW_FRAMES, round(length * _WINDOW_SHARE))


def find_cuts(levels: Levels, lengths_ms: Sequence[int]) -> CutPlan:
    """Fit the release's songs (their lengths in ms, in order) to the file's levels. It reads only the stored
    levels (about 70 ms for a 75-minute album), so a request may run it against whatever release is decided now.

    It only adds a refusal to the album's own fit (every length known, the summed starts inside the file). Only a
    real start moves the songs after it: a real gap, or a dip STRONG_DIP_DB under the music where no gap is in reach
    (a guess). Each song is expected where the release's lengths sum to from the last real start (the file's first
    sound before any), and its gap is looked for within max(5 s, 3 % of that sum) of that place. The plan does not
    fit only when an expected start falls past the file's end, or the last song is shorter than the lengths after the
    last real start by more than their window. A file longer than the release gives the rest to the last song. A
    file as long as the release, within max(1 %, 10 s), is not refused for that: where its songs cannot be followed,
    its gaps are looked for where the release's lengths sum to from the file's start (_summed_gaps). The boundaries
    without a real gap are then placed as guesses (_placed)."""
    lengths = [round(int(length) * FRAMES_PER_SECOND / 1000) for length in lengths_ms]
    if not lengths or min(lengths) <= 0 or not levels.frame_count:
        return CutPlan(False, NOT_PLACED, [])
    shape = _Shape(levels)
    if shape.first_sound is None:
        return CutPlan(False, NOT_PLACED, [])
    count = levels.frame_count
    ends = [0, *accumulate(lengths)]
    gaps = _followed_gaps(shape, ends, count)
    if gaps is not None and (cuts := _placed(shape, ends, shape.first_sound, gaps, count)) is not None:
        # However many cuts are guesses, the plan fits.
        return CutPlan(True, None, cuts)
    if abs(count - ends[-1]) <= max(_SAME_TOTAL_FRAMES, round(ends[-1] * _SAME_TOTAL_SHARE)):
        if (cuts := _placed(shape, ends, 0, _summed_gaps(shape, ends), count)) is not None:
            return CutPlan(True, None, cuts)
    return CutPlan(False, NOT_PLACED, [])


def _followed_gaps(shape: "_Shape", ends: Sequence[int], count: int) -> list[_Gap | None] | None:
    """Each boundary's real gap, strong dip or None, followed from the first sound (Viterbi over the boundaries), or
    None when the songs cannot be followed. ``ends`` are the release's lengths summed, from 0."""
    states = [_State(shape.first_sound, 0, shape.first_sound, None, 0.0, None)]
    for song in range(1, len(ends) - 1):
        found: dict[tuple[int, int], _State] = {}
        for state in states:
            span = ends[song] - ends[state.anchor_song]
            expected, window = state.anchor + span, _window(span)
            low, high = max(expected - window, state.last + _MIN_SONG_FRAMES), expected + window
            options = [(_State(end, song, end, _Gap(end, end - min(CUT_LEAD_FRAMES, (end - start) // 2), expected, start),
                               state.cost + ((end - expected) / window) ** 2, state))
                       for start, end in shape.gaps_between(low, high)]
            if not options and (dip := shape.quietest(low, high, STRONG_DIP_DB)) is not None:
                options.append(_State(dip, song, dip, _Gap(dip, dip, expected, dip, dip=True),
                                      state.cost + ((dip - expected) / window) ** 2 + _DIP_COST, state))
            if low <= expected < count:
                options.append(_State(state.anchor, state.anchor_song, expected, None, state.cost + _GUESS_COST,
                                      state))
            for option in options:
                # Paths from the same real start expect the same songs after it: the cheaper one is kept.
                key = (option.anchor, option.anchor_song)
                if key not in found or option.cost < found[key].cost:
                    found[key] = option
        states = sorted(found.values(), key=lambda state: state.cost)[:_MAX_STATES]
        if not states:
            return None
    # The last song runs to the file's end: shorter than the lengths after the last real start costs as any song;
    # longer is a file holding more than the release, its extra seconds given to the last song at no more than a
    # window's cost.
    best, best_cost = None, math.inf
    for state in states:
        span = ends[-1] - ends[state.anchor_song]
        extra, window = count - state.anchor - span, _window(span)
        if extra < -window:
            continue
        cost = state.cost + min((extra / window) ** 2, 1.0 if extra > 0 else math.inf)
        if cost < best_cost:
            best, best_cost = state, cost
    if best is None:
        return None
    gaps: list[_Gap | None] = []
    state: _State | None = best
    while state is not None and state.previous is not None:
        gaps.append(state.gap)
        state = state.previous
    gaps.reverse()
    return gaps


def _summed_gaps(shape: "_Shape", ends: Sequence[int]) -> list[_Gap | None]:
    """Each boundary's real gap or None, looked for where the release's lengths sum to from the file's start: the
    gap nearest that place within its window."""
    gaps: list[_Gap | None] = []
    previous = 0
    for song in range(1, len(ends) - 1):
        summed, window = ends[song], _window(ends[song] - ends[song - 1])
        low, high = max(summed - window, previous + _MIN_SONG_FRAMES), summed + window
        near = [(abs(end - summed), end, end - min(CUT_LEAD_FRAMES, (end - start) // 2), start)
                for start, end in shape.gaps_between(low, high)]
        if near:
            _distance, sound, cut_frame, start = min(near)
            gaps.append(_Gap(sound, cut_frame, summed, start))
            previous = sound
        else:
            gaps.append(None)
            previous = summed
    return gaps


def _placed(shape: "_Shape", ends: Sequence[int], origin: int, gaps: Sequence[_Gap | None],
            count: int) -> list[Cut] | None:
    """Every cut: a real gap where one was found; else a guess, marked uncertain (a strong dip, or where the release's
    lengths put it from the last real start, ``origin`` before any). Between two real starts the difference between
    the found and the release's length is shared by the songs in proportion to their lengths. After the last one the
    end of the sound closes the stretch the same way when the two agree within _CLOSING_SHARE; otherwise nothing is
    spread and the last song takes the rest. A guess moves to the quietest moment within GUESS_REACH_FRAMES of its
    place; where the end of the sound spread it, of its length place too, the deeper dip of the two winning. A guess
    stays before the next real start's silence and at least _MIN_SONG_FRAMES before its cut. None when a guess falls
    outside the file."""
    cuts = [Cut(0, "start", False, 0, 0)]
    anchor, anchor_song = origin, 0
    for song, gap in enumerate(gaps, start=1):
        if gap is not None:
            cuts.append(Cut(gap.cut_frame, "quietest" if gap.dip else "silence", gap.dip, gap.sound - gap.expected,
                            gap.expected))
            anchor, anchor_song = gap.sound, song
            continue
        span = ends[song] - ends[anchor_song]
        places = [anchor + span]  # the first one is the guess's place, any other only looked at for a dip
        following = next(((index, later) for index, later in enumerate(gaps[song:], start=song + 1) if later), None)
        if following is not None:
            closing_song, next_start = following
            places[0] = anchor + round(span * (next_start.sound - anchor) / (ends[closing_song] - ends[anchor_song]))
            # Before the next real start's silence, and a song's minimum before its cut.
            limit = min(next_start.silence_start - 1, next_start.cut_frame - _MIN_SONG_FRAMES)
        else:
            limit = count - _MIN_SONG_FRAMES
            rest = ends[-1] - ends[anchor_song]
            if abs(shape.sound_end - anchor - rest) <= rest * _CLOSING_SHARE:
                # After the last real start the end of the sound closes the stretch, when it agrees with the lengths.
                places.insert(0, anchor + round(span * (shape.sound_end - anchor) / rest))
            if places[0] > limit:
                return None
        earliest = cuts[-1].start_frame + _MIN_SONG_FRAMES
        place = min(places[0], limit)
        if place < earliest:
            return None
        dips = [dip for spot in places
                if (dip := shape.dip(max(earliest, spot - GUESS_REACH_FRAMES), min(limit, spot + GUESS_REACH_FRAMES)))]
        frame, method = (max(dips, key=lambda dip: dip[1])[0], "quietest") if dips else (place, "expected")
        cuts.append(Cut(frame, method, True, frame - place, place))
    return cuts
