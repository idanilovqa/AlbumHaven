"""An approved album's audio written again in another format, and proven: one call, all or nothing.

``convert_album`` turns its sources (.wv, .iso.wv, .ape, .tta, .dsf, .mdf or any file FFmpeg decodes) into the plan's
parts, FLAC or MP3, under temporary names next to their final paths, and checks them. It never renames, never
deletes or recycles an original and never decides to convert: the Edits Queue's step runs it for an approved row,
records each temporary-to-final move, commits the library change through Album grouping's shared call and only then
sends the originals away. Its result carries what that call needs per part, so the library never reads the new files
again to know them.

- FLAC keeps the source's rate and depth (16, 24 or 32 bit). It is proven by a checksum of the decoded audio: the
  sources' segments against all parts, sample for sample.
- MP3 is libmp3lame at 320 kbps, stereo, with its Xing/LAME header (each part decodes to its exact length). Each part
  is decoded; the parts' summed length matches the source within one MP3 frame per part.
- DSD becomes 24-bit PCM at 176.4 kHz (DSD64) or 352.8 kHz (DSD128): FFmpeg's DSD decoder, then a resample to half its
  rate, whose filter sits far above the audible range; no volume change. An MP3 of DSD is low-passed at 20 kHz.
- Floating-point PCM is refused with a readable reason: neither format holds it without changing it.

Each source is decoded once for all its parts (one FFmpeg run, its audio split at sample-exact boundaries: a CUE
frame is round(frame * rate / 75) samples), so neighbouring parts share their boundary and the joined parts are the
source. Free disk space is checked first, a final path that exists refuses, and so does a source whose size or
modification time is no longer the approved one. Any failure removes every part this call wrote.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from music_app.services.one_file_gaps import FRAMES_PER_SECOND
from music_app.services.one_file_levels_postgres import file_identity, unchanged_since

FLAC = "flac"
MP3 = "mp3"
MP3_BITRATE = "320k"
TEMP_PREFIX = ".album-haven-convert-"
_MP3_FRAME_SAMPLES = 1152
# Beside the parts' own estimate: their tags, covers and the file system's own needs.
_SPACE_MARGIN_BYTES = 64 * 1024 * 1024
_TIMEOUT_SECONDS = 3600
_CHUNK = 1 << 20
# FFmpeg's DSD decoders give PCM at a DSD stream's bit rate / 8 (352.8 kHz for DSD64); its 24-bit PCM is at half that.
_DSD_CODEC = re.compile(r"^dsd_")
_FLOAT_FORMATS = ("flt", "fltp", "dbl", "dblp")
_AUDIO_LINE = re.compile(r"Audio: (?P<codec>\w+)[^\n]*?, (?P<rate>\d+) Hz, (?P<layout>[^,\n]+), (?P<format>\w+)"
                         r"(?: \((?P<bits>\d+) bit\))?")

NOT_ENOUGH_SPACE = "There is not enough free disk space to convert this album."
SOURCE_CHANGED = "A file of this album changed since it was approved, so nothing was converted."
FLOAT_AUDIO = "This album's audio is floating-point, which FLAC and MP3 cannot hold unchanged, so it was not converted."
NOT_PROVEN = "The converted files did not match the original audio, so nothing was kept."
NOT_READ = "This album's audio could not be read, so nothing was converted."


@dataclass(frozen=True)
class SourceFile:
    path: Path
    # one_file_levels_postgres.file_identity as approved: {"file_size_bytes", "modified_at_ns"}.
    identity: Mapping[str, int]


@dataclass(frozen=True)
class Part:
    source_index: int
    start_frame: int
    end_frame: int | None  # None: to the source's end
    final_path: Path
    tags: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ConversionPlan:
    step_id: str
    target: str  # FLAC or MP3
    sources: Sequence[SourceFile]
    parts: Sequence[Part]
    cover: bytes | None = None  # embedded on every part


@dataclass(frozen=True)
class WrittenPart:
    temp_path: Path
    final_path: Path
    format: str
    sample_rate: int
    bit_depth: int | None  # None for MP3
    duration_ms: int
    size_bytes: int
    identity: Mapping[str, int]  # the temporary file's; a rename keeps it
    source_index: int
    start_frame: int
    end_frame: int | None


@dataclass(frozen=True)
class ConversionResult:
    ok: bool
    reason: str | None
    parts: tuple[WrittenPart, ...] = ()


class ConversionRefused(Exception):
    """Why nothing was kept, in words for the Edits Queue row."""


@dataclass(frozen=True)
class _Audio:
    codec: str
    rate: int  # the decoded PCM's
    channels: int
    sample_format: str
    bits: int
    seconds: float  # FFmpeg's reported duration; 0 when it reports none

    @property
    def dsd(self) -> bool:
        return bool(_DSD_CODEC.match(self.codec))


def temp_path(step_id: str, number: int, final_path: Path) -> Path:
    """Part ``number``'s temporary file: hidden, next to its final path, named by the step so its recovery finds it."""
    return final_path.with_name(f"{TEMP_PREFIX}{step_id}-{number}{final_path.suffix}")


def convert_album(plan: ConversionPlan, *, ffmpeg_executable: str,
                  disk_usage: Callable[[str], object] = shutil.disk_usage) -> ConversionResult:
    """Write ``plan``'s parts to their temporary names and prove them; on any refusal or failure nothing is kept."""
    written: list[Path] = []
    try:
        return ConversionResult(True, None, tuple(_convert(plan, ffmpeg_executable, disk_usage, written)))
    except ConversionRefused as refusal:
        _remove(written)
        return ConversionResult(False, str(refusal))
    except BaseException:
        _remove(written)
        raise


def _convert(plan: ConversionPlan, ffmpeg: str, disk_usage: Callable[[str], object],
             written: list[Path]) -> list[WrittenPart]:
    if plan.target not in (FLAC, MP3):
        raise ValueError(f"unknown target format {plan.target!r}")
    if not plan.parts or any(not 0 <= part.source_index < len(plan.sources) for part in plan.parts):
        raise ValueError("every part names one of the plan's sources")
    for part in plan.parts:
        if part.final_path.suffix.casefold() != f".{plan.target}":
            raise ValueError(f"a {plan.target} part's final path ends in .{plan.target}")
        if part.final_path.exists():
            raise ConversionRefused(f"A file named {part.final_path.name} is already there, so nothing was converted.")
    if not all(unchanged_since(source.path, source.identity) for source in plan.sources):
        raise ConversionRefused(SOURCE_CHANGED)
    audio = [_probe(ffmpeg, source.path) for source in plan.sources]
    for found in audio:
        if not found.dsd and found.sample_format in _FLOAT_FORMATS:
            raise ConversionRefused(FLOAT_AUDIO)
    by_source = _parts_by_source(plan)
    _check_space(plan, audio, disk_usage)
    cover = _cover_file(plan, written)
    results: dict[int, WrittenPart] = {}
    for index, numbered in by_source.items():
        made = _write_source(plan, index, numbered, audio[index], cover, ffmpeg, written)
        results.update(zip((number for number, _part in numbered), made))
    if cover is not None:
        _remove([cover])
        written.remove(cover)
    # The originals must still be the approved ones once the parts exist.
    if not all(unchanged_since(source.path, source.identity) for source in plan.sources):
        raise ConversionRefused(SOURCE_CHANGED)
    return [results[number] for number in sorted(results)]


def _parts_by_source(plan: ConversionPlan) -> dict[int, list[tuple[int, Part]]]:
    """Each source's parts, numbered in the plan's order; one source's parts follow each other without a gap."""
    found: dict[int, list[tuple[int, Part]]] = {}
    for number, part in enumerate(plan.parts, start=1):
        found.setdefault(part.source_index, []).append((number, part))
    for numbered in found.values():
        numbered.sort(key=lambda item: item[1].start_frame)
        for (_n, left), (_m, right) in zip(numbered, numbered[1:]):
            if left.end_frame != right.start_frame:
                raise ValueError("a source's parts follow each other: each ends where the next one starts")
        if numbered[-1][1].end_frame is not None and numbered[-1][1].end_frame <= numbered[-1][1].start_frame:
            raise ValueError("a part ends after it starts")
    return found


def _probe(ffmpeg: str, path: Path) -> _Audio:
    from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags
    from music_app.services.playback_own_lossless import ffmpeg_input_arguments

    try:
        report = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", *ffmpeg_input_arguments(path)],
                                check=False, capture_output=True, timeout=_TIMEOUT_SECONDS,
                                creationflags=hidden_subprocess_creation_flags())
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        raise ConversionRefused(NOT_READ) from None
    found = _AUDIO_LINE.search(report.stderr.decode(errors="replace"))
    if found is None:
        raise ConversionRefused(NOT_READ)
    layout = found["layout"].strip()
    channels = {"mono": 1, "stereo": 2}.get(layout) or _channels_of(layout)
    fmt = found["format"]
    bits = int(found["bits"]) if found["bits"] else (16 if fmt.startswith("s16") else 32 if fmt.startswith("s32")
                                                     else 8 if fmt.startswith("u8") else 0)
    duration = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", report.stderr.decode(errors="replace"))
    seconds = (int(duration[1]) * 3600 + int(duration[2]) * 60 + float(duration[3])) if duration else 0.0
    return _Audio(found["codec"], int(found["rate"]), channels, fmt, bits, seconds)


def _channels_of(layout: str) -> int:
    counted = re.match(r"(\d+) channels", layout)
    if counted:
        return int(counted.group(1))
    named = re.match(r"(\d+)\.(\d+)", layout)
    if named:
        return int(named.group(1)) + int(named.group(2))
    raise ConversionRefused(NOT_READ)


def _output(plan: ConversionPlan, audio: _Audio) -> tuple[int, int | None, list[str], list[str]]:
    """The parts' sample rate and depth, the filters before the split and the encoder's arguments."""
    if plan.target == FLAC:
        if audio.dsd:
            rate, bits = audio.rate // 2, 24
            return rate, bits, [f"aresample={rate}:resampler=soxr:precision=28:osf=s32"], [
                "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
        if audio.bits == 16 and audio.sample_format.startswith("s16"):
            return audio.rate, 16, [], ["-c:a", "flac", "-sample_fmt", "s16"]
        if audio.bits in (24, 32) and audio.sample_format.startswith("s32"):
            return audio.rate, audio.bits, [], [
                "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", str(audio.bits),
                *(["-strict", "experimental"] if audio.bits == 32 else [])]
        raise ConversionRefused(f"This album's {audio.bits or audio.sample_format}-bit audio cannot be written as FLAC "
                                "unchanged, so it was not converted.")
    rate = audio.rate // 2 if audio.dsd else audio.rate
    target = rate if rate in (32000, 44100, 48000) else 44100 if rate % 11025 == 0 else 48000
    filters = [*(["lowpass=f=20000"] if audio.dsd else []), *([f"aresample={target}"] if target != audio.rate else [])]
    return target, None, filters, ["-c:a", "libmp3lame", "-b:a", MP3_BITRATE, "-ac", "2", "-write_xing", "1",
                                   "-id3v2_version", "4"]


def _check_space(plan: ConversionPlan, audio: Sequence[_Audio], disk_usage: Callable[[str], object]) -> None:
    """The parts' size at most (FLAC: the PCM it holds; MP3: 320 kbps) against each target folder's free space."""
    needed: dict[str, int] = {}
    for part in plan.parts:
        found = audio[part.source_index]
        rate, bits, _filters, _codec = _output(plan, found)
        if part.end_frame is not None:
            seconds = (part.end_frame - part.start_frame) / FRAMES_PER_SECOND
        elif found.seconds:
            seconds = max(0.0, found.seconds - part.start_frame / FRAMES_PER_SECOND)
        else:
            raise ConversionRefused(NOT_READ)
        size = seconds * (320_000 / 8 if bits is None else rate * found.channels * (2 if bits == 16 else 4))
        folder = str(part.final_path.parent)
        needed[folder] = needed.get(folder, 0) + int(size)
    for folder, size in needed.items():
        free = int(getattr(disk_usage(folder), "free"))
        if free < size + len(plan.cover or b"") * len(plan.parts) + _SPACE_MARGIN_BYTES:
            raise ConversionRefused(NOT_ENOUGH_SPACE)


def _cover_file(plan: ConversionPlan, written: list[Path]) -> Path | None:
    if not plan.cover:
        return None
    extension = ".png" if plan.cover.startswith(b"\x89PNG") else ".jpg"
    path = temp_path(plan.step_id, 0, plan.parts[0].final_path.with_suffix(extension))
    written.append(path)
    path.write_bytes(plan.cover)
    return path


def _samples(frame: int, rate: int) -> int:
    return round(frame * rate / FRAMES_PER_SECOND)


def _write_source(plan: ConversionPlan, index: int, numbered: list[tuple[int, Part]], audio: _Audio,
                  cover: Path | None, ffmpeg: str, written: list[Path]) -> list[WrittenPart]:
    """One FFmpeg run decoding the source once: its audio split into every part at sample-exact boundaries."""
    from music_app.services.playback_own_lossless import ffmpeg_input_arguments

    source = plan.sources[index]
    rate, bits, filters, codec = _output(plan, audio)
    try:
        inputs = list(ffmpeg_input_arguments(source.path))
    except RuntimeError:
        raise ConversionRefused(NOT_READ) from None
    graph = [f"[0:a]{','.join([*filters, f'asplit={len(numbered)}'])}" + "".join(f"[s{n}]" for n, _p in numbered)]
    outputs: list[str] = []
    for number, part in numbered:
        start = _samples(part.start_frame, rate)
        end = f":end_sample={_samples(part.end_frame, rate)}" if part.end_frame is not None else ""
        graph.append(f"[s{number}]atrim=start_sample={start}{end},asetpts=PTS-STARTPTS[o{number}]")
        target = temp_path(plan.step_id, number, part.final_path)
        written.append(target)
        tags = [argument for key, value in part.tags.items() for argument in ("-metadata", f"{key}={value}")]
        pictures = (["-map", "1:v", "-c:v", "copy", "-disposition:v", "attached_pic"] if cover is not None else [])
        outputs += ["-map", f"[o{number}]", *pictures, *codec, "-map_metadata", "-1", *tags, "-f", plan.target, "-y",
                    str(target)]
    command = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *inputs,
               *(["-i", str(cover)] if cover is not None else []),
               "-filter_complex", ";".join(graph), *outputs]
    _run(command)
    if plan.target == FLAC:
        _prove_flac(ffmpeg, inputs, filters, rate, bits or 16, audio.channels, numbered, plan, index)
    lengths = [_decoded_samples(ffmpeg, temp_path(plan.step_id, number, part.final_path), rate, audio.channels
                                if plan.target == FLAC else 2) for number, part in numbered]
    if plan.target == MP3:
        _prove_mp3(ffmpeg, inputs, filters, rate, numbered, lengths)
    results = []
    for (number, part), samples in zip(numbered, lengths):
        path = temp_path(plan.step_id, number, part.final_path)
        identity = file_identity(path)
        results.append(WrittenPart(path, part.final_path, plan.target, rate, bits, round(samples * 1000 / rate),
                                   int(identity["file_size_bytes"]), identity, index, part.start_frame,
                                   part.end_frame))
    return results


def _prove_flac(ffmpeg: str, inputs: list[str], filters: list[str], rate: int, bits: int, channels: int,
                numbered: list[tuple[int, Part]], plan: ConversionPlan, index: int) -> None:
    """The source's segment, decoded as the parts were made, against all its parts decoded and joined: one checksum."""
    first, last = numbered[0][1], numbered[-1][1]
    end = f":end_sample={_samples(last.end_frame, rate)}" if last.end_frame is not None else ""
    raw = "s16le" if bits == 16 else "s32le"
    trim = f"atrim=start_sample={_samples(first.start_frame, rate)}{end}"
    source = _digest([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *inputs, "-map", "0:a:0",
                      "-af", ",".join([*filters, trim]), "-f", raw, "-"], bits)
    joined = hashlib.sha256()
    for number, part in numbered:
        _digest([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i",
                 str(temp_path(plan.step_id, number, part.final_path)), "-map", "0:a:0", "-f", raw, "-"], bits, joined)
    if source.digest() != joined.digest() or not channels:
        raise ConversionRefused(NOT_PROVEN)


def _prove_mp3(ffmpeg: str, inputs: list[str], filters: list[str], rate: int, numbered: list[tuple[int, Part]],
               lengths: list[int]) -> None:
    """Each MP3 part as long as its segment, and all of them as long as the source's, within one frame per part."""
    first, last = numbered[0][1], numbered[-1][1]
    if last.end_frame is None:
        end = f":end_sample={_samples(last.end_frame, rate)}" if last.end_frame is not None else ""
        trim = f"atrim=start_sample={_samples(first.start_frame, rate)}{end}"
        counted = _count([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *inputs, "-map", "0:a:0", "-af",
                          ",".join([*filters, trim]), "-ac", "2", "-f", "s16le", "-"]) // 4
    else:
        counted = _samples(last.end_frame, rate) - _samples(first.start_frame, rate)
    for (_number, part), samples in zip(numbered, lengths):
        if part.end_frame is not None:
            expected = _samples(part.end_frame, rate) - _samples(part.start_frame, rate)
            if abs(samples - expected) > _MP3_FRAME_SAMPLES:
                raise ConversionRefused(NOT_PROVEN)
    if abs(sum(lengths) - counted) > _MP3_FRAME_SAMPLES * len(numbered):
        raise ConversionRefused(NOT_PROVEN)


def _decoded_samples(ffmpeg: str, path: Path, rate: int, channels: int) -> int:
    """The samples a written part decodes to; any decode error refuses."""
    return _count([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0",
                   "-ar", str(rate), "-ac", str(channels), "-f", "s16le", "-"]) // (2 * channels)


def _digest(command: list[str], bits: int, into=None):
    digest = into if into is not None else hashlib.sha256()

    def feed(chunk: bytes) -> None:
        if bits == 24:
            # 24-bit audio decodes as 32-bit samples whose low byte FLAC does not keep: compare what it holds.
            chunk = bytearray(chunk)
            chunk[0::4] = bytes(len(chunk[0::4]))
        digest.update(chunk)

    _stream(command, feed)
    return digest


def _count(command: list[str]) -> int:
    total = [0]
    _stream(command, lambda chunk: total.__setitem__(0, total[0] + len(chunk)))
    return total[0]


def _stream(command: list[str], feed: Callable[[bytes], None]) -> None:
    """``command``'s raw output fed in chunks (a whole album's PCM never sits in memory); any error refuses."""
    from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags

    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=hidden_subprocess_creation_flags())
    assert process.stdout is not None and process.stderr is not None
    with process:
        # Each 4-byte sample stays whole across chunks: reads are a multiple of 4 bytes.
        pending = b""
        while chunk := process.stdout.read(_CHUNK):
            data = pending + chunk
            cut = len(data) - len(data) % 4
            feed(data[:cut])
            pending = data[cut:]
        if pending:
            feed(pending)
        errors = process.stderr.read()
        process.wait(timeout=_TIMEOUT_SECONDS)
    if process.returncode != 0 or errors.strip():
        raise ConversionRefused(NOT_PROVEN)


def _run(command: list[str]) -> None:
    from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags

    try:
        report = subprocess.run(command, check=False, capture_output=True, timeout=_TIMEOUT_SECONDS,
                                creationflags=hidden_subprocess_creation_flags())
    except (OSError, subprocess.TimeoutExpired):
        raise ConversionRefused(NOT_READ) from None
    if report.returncode != 0:
        raise ConversionRefused(NOT_READ)


def _remove(paths: Sequence[Path]) -> None:
    for path in paths:
        with contextlib.suppress(OSError):
            os.remove(path)
