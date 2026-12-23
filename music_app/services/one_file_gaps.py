"""Where the songs of an album held as one file really begin, so a cut never lands inside the music.

The release's track lengths only say roughly where each song starts. The file is decoded once (``measure_levels``)
into its loudness, one value per CUE frame (1/75 s). ``find_cuts`` then places every cut in the real gap near its
expected place.

- Each channel is measured on its own and the louder one counts, so music partly out of phase never cancels into a
  gap that is not there.
- Silence is relative to the file: a frame is silent when it sits at the local noise floor and at least 35 dB under
  the local music, so an old recording's hiss counts as silence, and quiet music or a long decay, which make the
  local floor themselves, do not.
- All cuts are fitted together, each song's place expected from the previous song's real start, so a length that is
  off moves only its own song: differences never add up, and one wrong gap cannot pull the rest along. A pause
  inside a song makes two songs' lengths wrong, so it loses to the real gap.
- A cut goes shortly before the next song's first sound. The silence and any extra seconds stay with the song before,
  so the parts always add up to the whole file. Track 1 starts at 0, so a hidden gap before it stays with track 1.
- Songs that run into each other are cut at the quietest moment near the expected place, or at the expected place
  itself, and that cut is marked uncertain: no gap is claimed that is not there.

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
# What each way of finding a cut costs beside its distance from the expected place (distance at the window's edge
# costs 1): a real gap first, then the quietest moment, then the expected place.
_WEAKNESS = {"silence": 0.0, "quietest": 0.6, "expected": 1.2}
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
        self._dips: dict[tuple[int, int], int | None] = {}

    def gaps_between(self, low: int, high: int) -> list[tuple[int, int]]:
        """The silent runs whose next sound starts in [low, high], none running to the file's end."""
        first = bisect.bisect_left(self.run_ends, low)
        last = bisect.bisect_right(self.run_ends, high)
        return [run for run in self.runs[first:last] if run[1] < self.levels.frame_count]

    def quietest(self, low: int, high: int) -> int | None:
        """The quietest moment in [low, high] when it is a real dip under the music around it."""
        low, high = max(0, low), min(self.levels.frame_count - 1, high)
        if (low, high) not in self._dips:
            self._dips[low, high] = self._quietest(low, high)
        return self._dips[low, high]

    def _quietest(self, low: int, high: int) -> int | None:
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
        smoothed = 10 * math.log10(max(best / _DIP_SMOOTHING_FRAMES, 1e-12))
        return best_frame if smoothed <= self.music[best_frame // FRAMES_PER_SECOND] - _DIP_BELOW_MUSIC_DB else None


@dataclass(frozen=True)
class _State:
    sound: int  # the song's first sound, or its cut when no sound was found
    cut: Cut
    cost: float
    previous: _State | None


def _window(length: int) -> int:
    return max(_WINDOW_FRAMES, round(length * _WINDOW_SHARE))


def find_cuts(levels: Levels, lengths_ms: Sequence[int]) -> CutPlan:
    """Fit the release's songs (their lengths in ms, in order) to the file's levels. It reads only the stored
    levels (about 70 ms for a 75-minute album), so a request may run it against whatever release is decided now.

    It only adds a refusal to the album's own fit (every length known, the summed starts inside the file). Each
    song's next start is looked for within max(5 s, 3 % of its length) of where its length puts it, counted from its
    own real start. The plan does not fit only when a song's expected start falls past the file's end, or the last
    song is shorter than its length by more than that window. A file longer than the release gives the rest to the
    last song. A file as long as the release, within max(1 %, 10 s), is not refused for that: where its songs cannot
    be followed, its cuts go where the release's lengths sum to from the file's start (_summed_cuts)."""
    lengths = [round(int(length) * FRAMES_PER_SECOND / 1000) for length in lengths_ms]
    if not lengths or min(lengths) <= 0 or not levels.frame_count:
        return CutPlan(False, NOT_PLACED, [])
    shape = _Shape(levels)
    if shape.first_sound is None:
        return CutPlan(False, NOT_PLACED, [])
    if (followed := _followed_cuts(shape, lengths, levels.frame_count)) is not None:
        # However many cuts are guesses, the plan fits.
        return CutPlan(True, None, followed)
    total = sum(lengths)
    if abs(levels.frame_count - total) <= max(_SAME_TOTAL_FRAMES, round(total * _SAME_TOTAL_SHARE)):
        if (summed := _summed_cuts(shape, lengths, levels.frame_count)) is not None:
            return CutPlan(True, None, summed)
    return CutPlan(False, NOT_PLACED, [])


def _followed_cuts(shape: "_Shape", lengths: Sequence[int], count: int) -> list[Cut] | None:
    """Each song followed from the real start of the one before it (Viterbi over the boundaries), or None."""
    states = [_State(shape.first_sound, Cut(0, "start", False, 0, 0), 0.0, None)]
    for length in lengths[:-1]:
        window = _window(length)
        found: dict[int, _State] = {}
        for state in states:
            expected = state.sound + length
            low, high = max(expected - window, state.sound + _MIN_SONG_FRAMES), expected + window
            options = [(end, end - min(CUT_LEAD_FRAMES, (end - start) // 2), "silence")
                       for start, end in shape.gaps_between(low, high)]
            # Songs that run into each other: a real gap in reach always wins, so a dip is looked for only without one.
            if not options and (dip := shape.quietest(low, high)) is not None:
                options.append((dip, dip, "quietest"))
            if low <= expected < count:
                options.append((expected, expected, "expected"))
            for sound, cut_frame, method in options:
                cost = state.cost + ((sound - expected) / window) ** 2 + _WEAKNESS[method]
                current = found.get(sound)
                if current is None or cost < current.cost:
                    cut = Cut(cut_frame, method, method != "silence", sound - expected, expected)
                    found[sound] = _State(sound, cut, cost, state)
        states = sorted(found.values(), key=lambda state: state.cost)[:_MAX_STATES]
        if not states:
            return None
    # The last song runs to the file's end: shorter than its length costs as any song; longer is a file holding more
    # than the release, its extra seconds given to the last song at no more than a window's cost.
    best, best_cost = None, math.inf
    window = _window(lengths[-1])
    for state in states:
        extra = count - state.sound - lengths[-1]
        if extra < -window:
            continue
        cost = state.cost + min((extra / window) ** 2, 1.0 if extra > 0 else math.inf)
        if cost < best_cost:
            best, best_cost = state, cost
    if best is None:
        return None
    cuts = []
    state: _State | None = best
    while state is not None:
        cuts.append(state.cut)
        state = state.previous
    cuts.reverse()
    return cuts


def _summed_cuts(shape: "_Shape", lengths: Sequence[int], count: int) -> list[Cut] | None:
    """Each cut where the release's lengths sum to from the file's start: a real gap within its window wins (the one
    nearest), else the quietest moment or the place itself, a best guess. None when the songs do not fit in order."""
    cuts, previous, summed = [Cut(0, "start", False, 0, 0)], 0, 0
    for length in lengths[:-1]:
        summed += length
        window = _window(length)
        low, high = max(summed - window, previous + _MIN_SONG_FRAMES), summed + window
        gaps = [(abs(end - summed), end, end - min(CUT_LEAD_FRAMES, (end - start) // 2))
                for start, end in shape.gaps_between(low, high)]
        if gaps:
            _distance, sound, cut_frame = min(gaps)
            cut = Cut(cut_frame, "silence", False, sound - summed, summed)
        elif (dip := shape.quietest(low, high)) is not None:
            cut = Cut(dip, "quietest", True, dip - summed, summed)
        elif low <= summed:
            cut = Cut(summed, "expected", True, 0, summed)
        else:
            return None
        if cut.start_frame >= count - _MIN_SONG_FRAMES:
            return None
        cuts.append(cut)
        previous = cut.start_frame
    return cuts
