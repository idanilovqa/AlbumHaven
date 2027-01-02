"""The acoustic fingerprint of a song, and how alike two of them are.

The fingerprint is Chromaprint's (its default algorithm), computed here because the bundled ffmpeg is built
without it: that one only decodes. Every eighth of a second becomes one 32-bit number that describes which notes
sound and how they change, so loudness, format and bit rate leave it as it is, while another take, mix or
arrangement of the song changes it. No numpy: it is not a dependency of the app."""
from __future__ import annotations

import cmath
import math
import statistics
import struct
import subprocess
import sys
from array import array
from collections.abc import Callable, Sequence
from functools import lru_cache
from itertools import accumulate

from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags

# Changing anything that alters the numbers needs a new version: stored fingerprints of another one are remade.
FINGERPRINT_VERSION = 1
SAMPLE_RATE = 11025
# Of each song's beginning; ends differ by fades and by how a disc was cut.
FINGERPRINT_SECONDS = 120
_FRAME = 4096
_HOP = _FRAME // 3
_NOTES = 12
_LOWEST_HZ, _HIGHEST_HZ = 28, 3520
_SMOOTHING = (0.25, 0.75, 1.0, 0.75, 0.25)
_SILENCE = 0.01
_SPAN = 16
DECODE_TIMEOUT_SECONDS = 60
# Chromaprint's trained classifiers: shape, first note, notes, frames, and the three steps of the answer.
_CLASSIFIERS = (
    (0, 4, 3, 15, (1.98215, 2.35817, 2.63523)), (4, 4, 6, 15, (-1.03809, -0.651211, -0.282167)),
    (1, 0, 4, 16, (-0.298702, 0.119262, 0.558497)), (3, 8, 2, 12, (-0.105439, 0.0153946, 0.135898)),
    (3, 4, 4, 8, (-0.142891, 0.0258736, 0.200632)), (4, 0, 3, 5, (-0.826319, -0.590612, -0.368214)),
    (1, 2, 2, 9, (-0.557409, -0.233035, 0.0534525)), (2, 7, 3, 4, (-0.0646826, 0.00620476, 0.0784847)),
    (2, 6, 2, 16, (-0.192387, -0.029699, 0.215855)), (2, 1, 3, 2, (-0.0397818, -0.00568076, 0.0292026)),
    (5, 10, 1, 15, (-0.53823, -0.369934, -0.190235)), (3, 6, 2, 10, (-0.124877, 0.0296483, 0.139239)),
    (2, 1, 1, 14, (-0.101475, 0.0225617, 0.231971)), (3, 5, 6, 4, (-0.0799915, -0.00729616, 0.063262)),
    (1, 9, 2, 12, (-0.272556, 0.019424, 0.302559)), (3, 4, 2, 14, (-0.164292, -0.0321188, 0.0846339)),
)

# Two recordings are compared at every start difference up to this many numbers (about 30 seconds of intro).
MAX_SHIFT = 240
# Fewer numbers in common than this (about 20 seconds) prove nothing.
MIN_OVERLAP = 160
MIN_DISTINCT = 80
# Measured on 15,000 pairs of a real library: copies of one recording 0.88 to 1.0, a remix or the song without its
# singer 0.78 to 0.92, unrelated songs about 0.55.
SAME_RECORDING_LIKENESS = 0.92
OTHER_RECORDING_LIKENESS = 0.86
# Below the first limit the songs are compared in sections of about 15 seconds, each where it fits best nearby. A
# transfer that runs a little faster is alike in every section; without its singer, a song is alike only in some.
SECTION = 120
SECTION_SHIFT = 16
SAME_SECTIONS_LIKENESS = 0.90
SAME_WORST_SECTION_LIKENESS = 0.88
# Less alike than this as a whole, no two songs were one recording in sections.
_SECTIONS_FROM = 0.70


class FingerprintUnavailable(RuntimeError):
    """The file could not be decoded."""


def _note_bins() -> tuple[tuple[int, ...], ...]:
    """The spectrum's lines that belong to each of the twelve notes."""
    bins: list[list[int]] = [[] for _ in range(_NOTES)]
    for line in range(round(_LOWEST_HZ * _FRAME / SAMPLE_RATE), round(_HIGHEST_HZ * _FRAME / SAMPLE_RATE)):
        octave = math.log2(line * SAMPLE_RATE / _FRAME / (440 / 16))
        bins[int(_NOTES * (octave - math.floor(octave)))].append(line)
    return tuple(map(tuple, bins))


_NOTE_BINS = _note_bins()
_WINDOW = tuple(0.54 - 0.46 * math.cos(2 * math.pi * place / (_FRAME - 1)) for place in range(_FRAME))
_TWIDDLES = {size: tuple(cmath.exp(-2j * math.pi * place / size) for place in range(size // 2))
             for size in (2 ** power for power in range(3, _FRAME.bit_length()))}


def _transform(values: list[complex]) -> list[complex]:
    """The discrete Fourier transform of a power of two of values."""
    size = len(values)
    if size == 4:
        a, b, c, d = values
        even, odd, low, high = a + c, b + d, a - c, (b - d) * -1j
        return [even + odd, low + high, even - odd, low - high]
    even = _transform(values[::2])
    odd = [value * turn for value, turn in zip(_transform(values[1::2]), _TWIDDLES[size])]
    return [a + b for a, b in zip(even, odd)] + [a - b for a, b in zip(even, odd)]


def _notes(first: Sequence[int], second: Sequence[int]) -> tuple[list[float], list[float]]:
    """How strongly each note sounds in two frames, from one transform."""
    spectrum = _transform([complex(a * window, b * window) for a, b, window in zip(first, second, _WINDOW)])
    both: tuple[list[float], list[float]] = ([], [])
    for lines in _NOTE_BINS:
        in_first = in_second = 0.0
        for line in lines:
            value, mirrored = spectrum[line], spectrum[-line].conjugate()
            a, b = value + mirrored, value - mirrored
            in_first += a.real * a.real + a.imag * a.imag
            in_second += b.real * b.real + b.imag * b.imag
        both[0].append(in_first)
        both[1].append(in_second)
    return both


def fingerprint_samples(samples: Sequence[int], checkpoint: Callable[[], None] = lambda: None) -> bytes:
    """The fingerprint of 16-bit mono sound at SAMPLE_RATE; empty when it is too short for one."""
    starts = range(0, len(samples) - _FRAME + 1, _HOP)
    frames: list[list[float]] = []
    for place in range(0, len(starts), 2):
        checkpoint()
        pair = [samples[start:start + _FRAME] for start in starts[place:place + 2]]
        frames += _notes(pair[0], pair[-1])[:len(pair)]
    return _from_notes(frames)


def _from_notes(frames: Sequence[Sequence[float]]) -> bytes:
    rows = [[0.0] * (_NOTES + 1)]
    for place in range(len(frames) - len(_SMOOTHING) + 1):
        smooth = [sum(part * frame[note] for part, frame in zip(_SMOOTHING, frames[place:place + len(_SMOOTHING)]))
                  for note in range(_NOTES)]
        # Samples are 16-bit and each frame holds twice its true amplitude; Chromaprint's silence is on a 1.0 scale.
        size = math.sqrt(sum(value * value for value in smooth))
        level = [value / size for value in smooth] if size / (2 * 32767) ** 2 >= _SILENCE else [0.0] * _NOTES
        # Sums of everything before and below, so any rectangle is four look-ups.
        rows.append([a + b for a, b in zip(rows[-1], accumulate(level, initial=0.0))])
    return b"".join(_number(rows, place).to_bytes(4, "little") for place in range(len(rows) - _SPAN))


def _number(rows: Sequence[Sequence[float]], place: int) -> int:
    def area(left: int, low: int, right: int, high: int) -> float:
        before, after = rows[place + left], rows[place + right]
        return after[high] - before[high] - after[low] + before[low]

    number = 0
    for shape, low, height, width, steps in _CLASSIFIERS:
        high, half, middle = low + height, width // 2, low + height // 2
        whole = area(0, low, width, high)
        if shape == 0:
            part, rest = whole, 0.0
        elif shape == 1:
            part = area(0, middle, width, high)
        elif shape == 2:
            part = area(half, low, width, high)
        elif shape == 3:
            part = area(0, middle, half, high) + area(half, low, width, middle)
        elif shape == 4:
            part = area(0, low + height // 3, width, low + 2 * (height // 3))
        else:
            part = area(width // 3, low, 2 * (width // 3), high)
        if shape:
            rest = whole - part
        value = math.log((1.0 + part) / (1.0 + rest))
        step = sum(value >= limit for limit in steps)
        number = number << 2 | (step ^ step >> 1)
    return number


# What a stretch of silence reads as.
_SILENT_NUMBER = _number([[0.0] * (_NOTES + 1)] * (_SPAN + 1), 0)


@lru_cache(maxsize=4)
def _has_chromaprint(executable: str) -> bool:
    listed = subprocess.run([executable, "-hide_banner", "-muxers"], capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, timeout=30, creationflags=_quiet())
    return " chromaprint " in listed.stdout


def _quiet() -> int:
    """No window, and behind everything else the computer does."""
    return hidden_subprocess_creation_flags() | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def fingerprint_file(path: str, executable: str, checkpoint: Callable[[], None] = lambda: None) -> bytes:
    """The fingerprint of an audio file's beginning. An ffmpeg built with Chromaprint computes the same numbers
    many times faster, so it does when it can."""
    direct = _has_chromaprint(executable)
    output = ["-f", "chromaprint", "-algorithm", "1", "-fp_format", "raw"] if direct else ["-f", "s16le"]
    command = [executable, "-nostdin", "-v", "error", "-threads", "1", "-t", str(FINGERPRINT_SECONDS), "-i", path,
               "-map", "0:a:0", "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", *output, "-"]
    try:
        done = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=DECODE_TIMEOUT_SECONDS,
                              creationflags=_quiet())
    except subprocess.TimeoutExpired as error:
        raise FingerprintUnavailable("decoding took too long") from error
    if done.returncode or not done.stdout:
        # Never ffmpeg's own words: they hold the file's path.
        raise FingerprintUnavailable("the file could not be decoded")
    if direct:
        return done.stdout
    samples = array("h", done.stdout[:len(done.stdout) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    return fingerprint_samples(samples, checkpoint)


@lru_cache(maxsize=2048)
def _sounding(fingerprint: bytes) -> tuple[int, int]:
    """The numbers between the silence before and after the song as one integer, and how many they are; none when
    so few differ that they describe a tone or a hum, not a song."""
    numbers = [number for number, in struct.iter_unpack("<I", fingerprint)]
    first, last = 0, len(numbers)
    while first < last and numbers[first] == _SILENT_NUMBER:
        first += 1
    while last > first and numbers[last - 1] == _SILENT_NUMBER:
        last -= 1
    if len(set(numbers[first:last])) < MIN_DISTINCT:
        return 0, 0
    return int.from_bytes(fingerprint[4 * first:4 * last], "little"), last - first


def likeness(first: bytes, second: bytes) -> float | None:
    """The part of two fingerprints' bits that agree where they line up best: 1.0 for the same sound, about a half
    for unrelated songs. None when there is too little to compare. The nearest starts are tried first, and the first
    that shows one recording ends the search."""
    return _lined_up(first, second)[0]


def _lined_up(first: bytes, second: bytes) -> tuple[float | None, int]:
    """The likeness, and how many numbers later the first song starts where they line up best."""
    (a, a_count), (b, b_count) = _sounding(first), _sounding(second)
    best, best_shift = None, 0
    for shift in sorted(range(-MAX_SHIFT, MAX_SHIFT + 1), key=abs):
        a_from, b_from = max(0, shift), max(0, -shift)
        shared = min(a_count - a_from, b_count - b_from)
        if shared < MIN_OVERLAP:
            continue
        alike = _alike(a, a_from, b, b_from, shared)
        if best is None or alike > best:
            best, best_shift = alike, shift
        if best >= SAME_RECORDING_LIKENESS:
            break
    return best, best_shift


def _alike(a: int, a_from: int, b: int, b_from: int, count: int) -> float:
    differing = ((a >> 32 * a_from ^ b >> 32 * b_from) & (1 << 32 * count) - 1).bit_count()
    return 1 - differing / (32 * count)


def _sections(first: bytes, second: bytes, shift: int) -> list[float]:
    """How alike each section of the first song is to the second one, near where the whole songs line up."""
    (a, a_count), (b, b_count) = _sounding(first), _sounding(second)
    found = []
    for start in range(max(0, shift), a_count - SECTION + 1, SECTION):
        nearby = [_alike(a, start, b, other, SECTION)
                  for other in range(start - shift - SECTION_SHIFT, start - shift + SECTION_SHIFT + 1)
                  if 0 <= other <= b_count - SECTION]
        if nearby:
            found.append(max(nearby))
    return found


def same_recording(first: bytes, second: bytes) -> bool | None:
    """Whether two fingerprints are of one recording; None when they do not tell."""
    alike, shift = _lined_up(first, second) if first and second else (None, 0)
    if alike is None:
        return None
    if alike >= SAME_RECORDING_LIKENESS:
        return True
    if alike < _SECTIONS_FROM:
        return False
    sections = _sections(first, second, shift) or [alike]
    middle = statistics.median(sections)
    if middle >= SAME_SECTIONS_LIKENESS and min(sections) >= SAME_WORST_SECTION_LIKENESS:
        return True
    return False if middle <= OTHER_RECORDING_LIKENESS else None
