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

Each FFmpeg run decodes a source once for its parts, its audio split at sample-exact boundaries (a CUE frame is
round(frame * rate / 75) samples), so neighbouring parts share their boundary and the joined parts are the source. A
source's parts hold all of it: they start at its beginning and the last runs to its end, or the call refuses. Free
disk space is checked first, per drive; a final path that exists refuses, and so does a source whose size or
modification time is no longer the approved one, and any error FFmpeg reports while it decodes. Tags are written by
mutagen after the audio (every value of a tag kept, nothing on the command line); parts past one command line's length
are written in further runs of the same source. Every FFmpeg run is below normal priority, its messages drained beside
its audio, under one time limit. The parts are flushed to disk before success is reported. Any failure removes every
part this call wrote.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shutil
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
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
# Windows' command line holds 32,767 characters; the parts of one FFmpeg run stay well under it.
_COMMAND_LIMIT = 30_000
# FLAC's rates end at 655,350 Hz: DSD128's 352.8 kHz PCM is the fastest DSD it holds at the DSD's own half rate.
_FLAC_DSD_RATE_LIMIT = 352_800
_CHUNK = 1 << 20
_BLOCK_SAMPLES = 4096
_LOG = logging.getLogger(__name__)
# Lines FFmpeg reports when a source's audio itself is bad (its demuxer or decoder), whatever its exit code.
_DECODE_ERROR = re.compile(rb"\[(?:dec|in#)|Error during demuxing|Invalid data found|Decoding error")
# FFmpeg's DSD decoders give PCM at a DSD stream's bit rate / 8 (352.8 kHz for DSD64); its 24-bit PCM is at half that.
_DSD_CODEC = re.compile(r"^dsd_")
_FLOAT_FORMATS = ("flt", "fltp", "dbl", "dblp")
_AUDIO_LINE = re.compile(r"Audio: (?P<codec>\w+)[^\n]*?, (?P<rate>\d+) Hz, (?P<layout>[^,\n]+), (?P<format>\w+)"
                         r"(?: \((?P<bits>\d+) bit\))?")

NOT_ENOUGH_SPACE = "There is not enough free disk space to convert this album."
# The code of a source changed since its approval (the Edits Queue clears that approval); its sentence names the file.
SOURCE_CHANGED = "source_changed"
SOURCE_CHANGED_TEXT = "{name} changed after it was approved, so nothing was written. Approve it again."
FLOAT_AUDIO = "This album's audio is floating-point, which FLAC and MP3 cannot hold unchanged, so it was not converted."
NOT_PROVEN = "The converted files did not match the original audio, so nothing was kept."
NOT_READ = "This album's audio could not be read, so nothing was converted."
UNCOVERED_AUDIO = ("Part of this album's audio is in none of its songs (before the first or after the last), so "
                   "nothing was converted.")
DAMAGED_AUDIO = "Part of this album's audio is damaged and could not be decoded cleanly, so nothing was converted."
DSD_TOO_FAST = ("This album's DSD audio is faster than DSD128, which FLAC cannot hold at its own rate, so it was not "
                "converted.")
TAGS_NOT_KEPT = "The converted files could not keep this album's tags, so nothing was kept."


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
    # Tag name (mutagen's easy names for MP3) to its value, or to all its values (two artists stay two).
    tags: Mapping[str, str | Sequence[str]] = field(default_factory=dict)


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
    reason: str | None  # the sentence for the Edits Queue row
    parts: tuple[WrittenPart, ...] = ()
    # A refusal's stable code, to act on without comparing sentences: source_changed, final_path_taken, float_audio,
    # depth_not_flac, dsd_too_fast, uncovered_audio, not_enough_space, not_read, damaged_audio, tags_not_kept or
    # not_proven.
    code: str | None = None


class ConversionRefused(Exception):
    """Why nothing was kept: a stable code and the sentence for the Edits Queue row."""

    def __init__(self, code: str, reason: str) -> None:
        super().__init__(reason)
        self.code = code


@dataclass(frozen=True)
class _Audio:
    codec: str
    rate: int  # the decoded PCM's
    channels: int
    sample_format: str
    bits: int
    seconds: float  # FFmpeg's reported duration; 0 when it reports none
    # DSD by its codec (dsf, dff), or a WavPack stream that holds DSD, which FFmpeg decodes under "wavpack" as
    # floating-point PCM at the DSD's byte rate.
    dsd: bool = False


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
        return ConversionResult(False, str(refusal), (), refusal.code)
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
            raise ConversionRefused("final_path_taken",
                                    f"A file named {part.final_path.name} is already there, so nothing was converted.")
    _check_unchanged(plan)
    audio = [_probe(ffmpeg, source.path) for source in plan.sources]
    for found in audio:
        if not found.dsd and found.sample_format in _FLOAT_FORMATS:
            raise ConversionRefused("float_audio", FLOAT_AUDIO)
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
    _check_unchanged(plan)
    return [results[number] for number in sorted(results)]


def _check_unchanged(plan: ConversionPlan) -> None:
    for source in plan.sources:
        if not unchanged_since(source.path, source.identity):
            raise ConversionRefused(SOURCE_CHANGED, SOURCE_CHANGED_TEXT.format(name=source.path.name))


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
            if left.end_frame <= left.start_frame:
                raise ValueError("a part ends after it starts")
        # No audio is left in no part: none before the first part, none after the last.
        if numbered[0][1].start_frame != 0 or numbered[-1][1].end_frame is not None:
            raise ConversionRefused("uncovered_audio", UNCOVERED_AUDIO)
    return found


def _probe(ffmpeg: str, path: Path) -> _Audio:
    from music_app.services.ffmpeg_runtime import background_command
    from music_app.services.playback_own_lossless import ffmpeg_input_arguments, wavpack_holds_dsd

    try:
        command, flags = background_command([ffmpeg, "-hide_banner", "-nostdin", *ffmpeg_input_arguments(path)])
        report = subprocess.run(command, check=False, capture_output=True, stdin=subprocess.DEVNULL,
                                timeout=_TIMEOUT_SECONDS, creationflags=flags)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        raise ConversionRefused("not_read", NOT_READ) from None
    found = _AUDIO_LINE.search(report.stderr.decode(errors="replace"))
    if found is None:
        raise ConversionRefused("not_read", NOT_READ)
    layout = found["layout"].strip()
    channels = {"mono": 1, "stereo": 2}.get(layout) or _channels_of(layout)
    fmt = found["format"]
    bits = int(found["bits"]) if found["bits"] else (16 if fmt.startswith("s16") else 32 if fmt.startswith("s32")
                                                     else 8 if fmt.startswith("u8") else 0)
    duration = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", report.stderr.decode(errors="replace"))
    seconds = (int(duration[1]) * 3600 + int(duration[2]) * 60 + float(duration[3])) if duration else 0.0
    try:
        dsd = bool(_DSD_CODEC.match(found["codec"])) or (found["codec"] == "wavpack" and wavpack_holds_dsd(path))
    except OSError:
        raise ConversionRefused("not_read", NOT_READ) from None
    return _Audio(found["codec"], int(found["rate"]), channels, fmt, bits, seconds, dsd)


def _channels_of(layout: str) -> int:
    counted = re.match(r"(\d+) channels", layout)
    if counted:
        return int(counted.group(1))
    named = re.match(r"(\d+)\.(\d+)", layout)
    if named:
        return int(named.group(1)) + int(named.group(2))
    raise ConversionRefused("not_read", NOT_READ)


def _output(plan: ConversionPlan, audio: _Audio) -> tuple[int, int | None, list[str], list[str]]:
    """The parts' sample rate and depth, the filters before the split and the encoder's arguments."""
    if plan.target == FLAC:
        if audio.dsd:
            rate, bits = audio.rate // 2, 24
            if rate > _FLAC_DSD_RATE_LIMIT:
                raise ConversionRefused("dsd_too_fast", DSD_TOO_FAST)
            # FFmpeg's own resampler: the bundled FFmpeg (an "essentials" build) has no soxr.
            return rate, bits, [f"aresample={rate}:filter_size=64:cutoff=0.97:osf=s32"], [
                "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24"]
        if audio.bits == 16 and audio.sample_format.startswith("s16"):
            return audio.rate, 16, [], ["-c:a", "flac", "-sample_fmt", "s16"]
        if audio.bits in (24, 32) and audio.sample_format.startswith("s32"):
            return audio.rate, audio.bits, [], [
                "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", str(audio.bits),
                *(["-strict", "experimental"] if audio.bits == 32 else [])]
        depth = audio.bits or audio.sample_format
        raise ConversionRefused("depth_not_flac", f"This album's {depth}-bit audio cannot be written as FLAC "
                                                  "unchanged, so it was not converted.")
    rate = audio.rate // 2 if audio.dsd else audio.rate
    target = rate if rate in (32000, 44100, 48000) else 44100 if rate % 11025 == 0 else 48000
    filters = [*(["lowpass=f=20000"] if audio.dsd else []), *([f"aresample={target}"] if target != audio.rate else [])]
    return target, None, filters, ["-c:a", "libmp3lame", "-b:a", MP3_BITRATE, "-ac", "2", "-write_xing", "1",
                                   "-id3v2_version", "4"]


def _check_space(plan: ConversionPlan, audio: Sequence[_Audio], disk_usage: Callable[[str], object]) -> None:
    """The parts' size at most (FLAC: the PCM it holds; MP3: 320 kbps) against each target folder's free space."""
    needed: dict[object, int] = {}
    folders: dict[object, str] = {}
    for part in plan.parts:
        found = audio[part.source_index]
        rate, bits, _filters, _codec = _output(plan, found)
        if part.end_frame is not None:
            seconds = (part.end_frame - part.start_frame) / FRAMES_PER_SECOND
        elif found.seconds:
            seconds = max(0.0, found.seconds - part.start_frame / FRAMES_PER_SECOND)
        else:
            raise ConversionRefused("not_read", NOT_READ)
        size = seconds * (320_000 / 8 if bits is None else rate * found.channels * (2 if bits == 16 else 4))
        # Added up per drive: "Disc 1" and "Disc 2" on one drive share its free space.
        drive = _drive(part.final_path.parent)
        folders.setdefault(drive, str(part.final_path.parent))
        needed[drive] = needed.get(drive, 0) + int(size) + len(plan.cover or b"")
    for drive, size in needed.items():
        free = int(getattr(disk_usage(folders[drive]), "free"))
        if free < size + _SPACE_MARGIN_BYTES:
            raise ConversionRefused("not_enough_space", NOT_ENOUGH_SPACE)


def _drive(folder: Path) -> object:
    """The volume ``folder`` is on (its nearest existing folder's device)."""
    for place in (folder, *folder.parents):
        try:
            return os.stat(place).st_dev
        except OSError:
            continue
    return str(folder)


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
    """The source decoded once per run for its parts, split at sample-exact boundaries; as many runs as one command
    line's length needs. Then their tags, their proof and their flush to disk."""
    from music_app.services.playback_own_lossless import ffmpeg_input_arguments

    source = plan.sources[index]
    rate, bits, filters, codec = _output(plan, audio)
    try:
        inputs = list(ffmpeg_input_arguments(source.path))
    except RuntimeError:
        raise ConversionRefused("not_read", NOT_READ) from None
    head = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *inputs,
            *(["-i", str(cover)] if cover is not None else [])]
    pictures = ["-map", "1:v", "-c:v", "copy", "-disposition:v", "attached_pic"] if cover is not None else []
    batch: list[tuple[int, Part]] = []
    for item in numbered:
        if batch and len(subprocess.list2cmdline(_command(head, [*batch, item], filters, rate, codec, pictures, plan,
                                                              written=None))) > _COMMAND_LIMIT:
            _run(_command(head, batch, filters, rate, codec, pictures, plan, written))
            batch = []
        batch.append(item)
    command = _command(head, batch, filters, rate, codec, pictures, plan, written)
    if len(subprocess.list2cmdline(command)) > _COMMAND_LIMIT:
        raise ConversionRefused("not_read", NOT_READ)
    _run(command)
    for number, part in numbered:
        write_tags(temp_path(plan.step_id, number, part.final_path), part.tags)
    if plan.target == FLAC:
        lengths = _prove_flac(ffmpeg, inputs, filters, bits or 16, audio.channels, numbered, plan)
    else:
        lengths = [_decoded_samples(ffmpeg, temp_path(plan.step_id, number, part.final_path), rate, 2)
                   for number, part in numbered]
        _prove_mp3(ffmpeg, inputs, filters, rate, numbered, lengths)
    results = []
    for (number, part), samples in zip(numbered, lengths):
        path = temp_path(plan.step_id, number, part.final_path)
        flush(path)
        identity = file_identity(path)
        results.append(WrittenPart(path, part.final_path, plan.target, rate, bits, round(samples * 1000 / rate),
                                   int(identity["file_size_bytes"]), identity, index, part.start_frame,
                                   part.end_frame))
    return results


def _command(head: list[str], batch: list[tuple[int, Part]], filters: list[str], rate: int, codec: list[str],
             pictures: list[str], plan: ConversionPlan, written: list[Path] | None) -> list[str]:
    """One FFmpeg run writing ``batch``'s parts from one decode; their temporary paths are added to ``written``."""
    graph = [f"[0:a]{','.join([*filters, f'asplit={len(batch)}'])}" + "".join(f"[s{n}]" for n, _p in batch)]
    outputs: list[str] = []
    for number, part in batch:
        end = f":end_sample={_samples(part.end_frame, rate)}" if part.end_frame is not None else ""
        # Whole blocks from the part's first sample: a cut inside a decoded frame would start it with a few samples,
        # which FLAC's encoder cannot take as its first block.
        graph.append(f"[s{number}]atrim=start_sample={_samples(part.start_frame, rate)}{end},"
                     f"asetpts=PTS-STARTPTS,asetnsamples=n={_BLOCK_SAMPLES}:p=0[o{number}]")
        target = temp_path(plan.step_id, number, part.final_path)
        if written is not None:
            written.append(target)
        outputs += ["-map", f"[o{number}]", *pictures, *codec, "-map_metadata", "-1", "-f", plan.target, "-y",
                    str(target)]
    return [*head, "-filter_complex", ";".join(graph), *outputs]


def write_tags(path: Path, tags: Mapping[str, str | Sequence[str]]) -> None:
    """A part's tags (mutagen's easy names, lower case), every value of each kept, read back to be sure; a tag it cannot
    keep refuses (tags_not_kept). Shared with the split step's MP3 cut, so every part is tagged alike; frames already
    there (a copied cover) stay. An MP3 takes any name: one EasyID3 does not know becomes a TXXX frame of that name. A
    FLAC name is a Vorbis comment's (_vorbis_name)."""
    from mutagen import File

    mp3 = path.suffix.casefold() == f".{MP3}"
    wanted: dict[str, list[str]] = {}
    for name, value in tags.items():
        # Two names that become one ("a=b" and "a_b") keep the values of both.
        values = wanted.setdefault(name.casefold() if mp3 else _vorbis_name(name), [])
        values += [item for item in ([value] if isinstance(value, str) else map(str, value)) if item not in values]
    if not wanted:
        return
    try:
        if mp3:
            wanted = _id3_numbers(wanted)
        audio = _part_mp3()(path) if mp3 else File(path, easy=True)
        if audio.tags is None:
            audio.add_tags()
        for name, values in wanted.items():
            audio[name] = values
        audio.save()
        kept = _part_mp3()(path) if mp3 else File(path, easy=True)
        same = all([str(value) for value in kept.get(name, [])] == values for name, values in wanted.items())
    except Exception:
        same = False
    if not same:
        raise ConversionRefused("tags_not_kept", TAGS_NOT_KEPT)


def _vorbis_name(name: str) -> str:
    """The nearest name a Vorbis comment holds (ASCII from space to "}", no "="): accents (combining marks) fall away,
    every other character it cannot hold becomes "_", one per letter, so a name in another script is never empty."""
    import unicodedata

    letters = [character for character in unicodedata.normalize("NFKD", name.casefold())
               if not unicodedata.combining(character)]
    return "".join(character if " " <= character <= "}" and character != "=" else "_" for character in letters) or "_"


def _id3_numbers(wanted: dict[str, list[str]]) -> dict[str, list[str]]:
    """ID3 holds a track's and a disc's total beside its number ("1/12"), not in a tag of its own."""
    numbers = dict(wanted)
    for number, total in (("tracknumber", "tracktotal"), ("discnumber", "disctotal")):
        counted = numbers.pop(total, None)
        if counted and numbers.get(number) and "/" not in numbers[number][0]:
            numbers[number] = [f"{numbers[number][0]}/{counted[0]}"]
        elif counted:
            raise ValueError(f"{total} without its {number}")
    return numbers


@cache
def _part_mp3():
    """MP3 with EasyID3 that also knows a comment, lyrics and any other name (a TXXX frame of that name), for the parts
    alone: the app's own EasyID3 keys stay as they are."""
    from mutagen.easyid3 import EasyID3
    from mutagen.id3 import COMM, TXXX, USLT
    from mutagen.mp3 import MP3

    class PartID3(EasyID3):
        Get, Set, Delete, List = dict(EasyID3.Get), dict(EasyID3.Set), dict(EasyID3.Delete), dict(EasyID3.List)

    def write_comment(id3, _key, value):
        id3.delall("COMM")
        id3.add(COMM(encoding=3, lang="eng", desc="", text=list(value)))

    def write_lyrics(id3, _key, value):
        id3.delall("USLT")
        id3.add(USLT(encoding=3, lang="eng", desc="", text="\n".join(value)))

    PartID3.RegisterKey("comment", lambda id3, _key: [text for frame in id3.getall("COMM") if not frame.desc
                                                      for text in frame.text],
                        write_comment, lambda id3, _key: id3.delall("COMM"))
    PartID3.RegisterKey("lyrics", lambda id3, _key: [frame.text for frame in id3.getall("USLT")], write_lyrics,
                        lambda id3, _key: id3.delall("USLT"))

    def read_custom(id3, key):
        frame = id3.get(f"TXXX:{key}")
        if frame is None:
            raise KeyError(key)
        return list(frame.text)

    def write_custom(id3, key, value):
        id3.delall(f"TXXX:{key}")
        id3.add(TXXX(encoding=3, desc=key, text=list(value)))

    PartID3.GetFallback, PartID3.SetFallback = staticmethod(read_custom), staticmethod(write_custom)
    PartID3.DeleteFallback = staticmethod(lambda id3, key: id3.delall(f"TXXX:{key}"))
    return type("PartMP3", (MP3,), {"ID3": PartID3})


def flush(path: Path) -> None:
    """``path`` on the disk itself, so a power cut after the originals go never leaves an empty part. Shared with the
    split step's MP3 cut."""
    with open(path, "r+b") as handle:
        os.fsync(handle.fileno())
    if os.name != "nt":
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def _prove_flac(ffmpeg: str, inputs: list[str], filters: list[str], bits: int, channels: int,
                numbered: list[tuple[int, Part]], plan: ConversionPlan) -> list[int]:
    """The whole source, decoded as the parts were made, against all its parts decoded and joined: one checksum. The
    samples each part decoded to."""
    raw = "s16le" if bits == 16 else "s32le"
    shaped = ["-af", ",".join(filters)] if filters else []
    source = hashlib.sha256()
    _digest([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *inputs, "-map", "0:a:0", *shaped,
             "-f", raw, "-"], bits, source)
    joined = hashlib.sha256()
    lengths = []
    for number, part in numbered:
        read = _digest([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i",
                        str(temp_path(plan.step_id, number, part.final_path)), "-map", "0:a:0", "-f", raw, "-"], bits,
                       joined)
        lengths.append(read // (channels * (2 if bits == 16 else 4)))
    if source.digest() != joined.digest():
        raise ConversionRefused("not_proven", NOT_PROVEN)
    return lengths


def _prove_mp3(ffmpeg: str, inputs: list[str], filters: list[str], rate: int, numbered: list[tuple[int, Part]],
               lengths: list[int]) -> None:
    """Each MP3 part as long as its segment, and all of them as long as the whole source, within one frame per part."""
    shaped = ["-af", ",".join(filters)] if filters else []
    counted = _count([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *inputs, "-map", "0:a:0", *shaped,
                      "-ar", str(rate), "-ac", "2", "-f", "s16le", "-"]) // 4
    for (_number, part), samples in zip(numbered, lengths):
        if part.end_frame is not None:
            expected = _samples(part.end_frame, rate) - _samples(part.start_frame, rate)
            if abs(samples - expected) > _MP3_FRAME_SAMPLES:
                raise ConversionRefused("not_proven", NOT_PROVEN)
    if abs(sum(lengths) - counted) > _MP3_FRAME_SAMPLES * len(numbered):
        raise ConversionRefused("not_proven", NOT_PROVEN)


def _decoded_samples(ffmpeg: str, path: Path, rate: int, channels: int) -> int:
    """The samples a written part decodes to; any decode error refuses."""
    return _count([ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a:0",
                   "-ar", str(rate), "-ac", str(channels), "-f", "s16le", "-"]) // (2 * channels)


def _digest(command: list[str], bits: int, digest) -> int:
    """``command``'s raw output added to ``digest``; the bytes it read."""
    read = [0]

    def feed(chunk: bytes) -> None:
        read[0] += len(chunk)
        if bits == 24:
            # 24-bit audio decodes as 32-bit samples whose low byte FLAC does not keep: compare what it holds.
            chunk = bytearray(chunk)
            chunk[0::4] = bytes(len(chunk[0::4]))
        digest.update(chunk)

    _stream(command, feed)
    return read[0]


def _count(command: list[str]) -> int:
    total = [0]
    _stream(command, lambda chunk: total.__setitem__(0, total[0] + len(chunk)))
    return total[0]


def _stream(command: list[str], feed: Callable[[bytes], None]) -> None:
    """``command``'s raw output fed in chunks (a whole album's PCM never sits in memory); any error refuses."""
    code, errors, expired = _execute(command, feed)
    if expired or code != 0 or errors:
        raise ConversionRefused("not_proven", NOT_PROVEN)


def _run(command: list[str]) -> None:
    """A writing run: it fails to start or ends badly (not read), or reports any error while it decodes (damaged)."""
    try:
        code, errors, expired = _execute(command, None)
    except OSError:
        raise ConversionRefused("not_read", NOT_READ) from None
    if not expired and errors and (code == 0 or any(_DECODE_ERROR.search(line) for line in errors)):
        _log_refusal("damaged_audio", command, code, errors)
        raise ConversionRefused("damaged_audio", DAMAGED_AUDIO)
    if expired or code != 0:
        _log_refusal("not_read", command, "time limit" if expired else code, errors)
        raise ConversionRefused("not_read", NOT_READ)


_ANY_PATH = re.compile(r"(?:[A-Za-z]:|\\\\|/)[\\/]?[^\s'\"]*[\\/][^\s'\"]*")


def _log_refusal(kind: str, command: list[str], code: object, errors: list[bytes]) -> None:
    """FFmpeg's own first lines for a refused run, every file path in them replaced."""
    lines = []
    for line in errors:
        text = line.decode(errors="replace")
        for argument in command:
            if os.sep in argument or "/" in argument:
                text = text.replace(argument, "<file>")
        lines.append(_ANY_PATH.sub("<file>", text))
    _LOG.warning("Conversion refused (%s, FFmpeg exit %s): %s", kind, code, " | ".join(lines) or "no message")


def _execute(command: list[str], feed: Callable[[bytes], None] | None) -> tuple[int, list[bytes], bool]:
    """One FFmpeg run below normal priority: its exit code, its first error lines (drained beside its audio, so a
    damaged file's many messages never stall it) and whether its time limit ended it."""
    from music_app.services.ffmpeg_runtime import background_command

    command, flags = background_command(command)
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE if feed is not None else subprocess.DEVNULL,
                               stderr=subprocess.PIPE, creationflags=flags)
    assert process.stderr is not None
    errors: list[bytes] = []
    expired = threading.Event()

    def drain() -> None:
        for line in iter(lambda: process.stderr.readline(4096), b""):
            if line.strip() and len(errors) < 5:
                errors.append(line.strip()[:500])

    def end() -> None:
        expired.set()
        process.kill()

    draining = threading.Thread(target=drain, daemon=True)
    limit = threading.Timer(_TIMEOUT_SECONDS, end)
    draining.start()
    limit.start()
    try:
        if feed is not None:
            assert process.stdout is not None
            # Each 4-byte sample stays whole across chunks: reads are a multiple of 4 bytes.
            pending = b""
            while chunk := process.stdout.read(_CHUNK):
                data = pending + chunk
                cut = len(data) - len(data) % 4
                feed(data[:cut])
                pending = data[cut:]
            if pending:
                feed(pending)
        code = process.wait()
    finally:
        limit.cancel()
        if process.poll() is None:
            process.kill()
            process.wait()
        draining.join()
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()
    return code, list(errors), expired.is_set()


def _remove(paths: Sequence[Path]) -> None:
    for path in paths:
        with contextlib.suppress(OSError):
            os.remove(path)
