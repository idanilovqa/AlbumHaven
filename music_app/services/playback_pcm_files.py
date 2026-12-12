"""WAV and AIFF stream as FLAC (or a step's MP3) from an encoder that was started before the press.

Sandbox1, 2026-12-09: a CUE track of a WAV image took 3.3-5.6 s to its first sound, and the next track of
the CUE album started late at every boundary. Each start ran FFmpeg twice: once to probe the file and
once to encode it, and on a loaded host one FFmpeg start alone took 0.5-3 s. A WAV or AIFF file holds
its samples at a fixed place, so here its header is read in Python, its samples are read from the exact
frame, and they are written into an encoder already running: a press starts no process. The encoder
receives the samples over a local pipe; what is sent to the client is always compressed.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import math
from pathlib import Path
import struct
import subprocess
import sys
from typing import Iterator

from music_app.services.child_process import ChildProcess, start_child_process
from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags, resolve_ffmpeg_executable
from music_app.services.playback_io import run_playback_io

PCM_FILE_SUFFIXES = frozenset({".wav", ".wave", ".aif", ".aiff", ".aifc"})
_FEED_CHUNK_FRAMES = 16 * 1024
# A step's MP3 reads past the end, so the resampler and encoder never run short of the frames the
# stream declares; the client keeps only the declared frames.
_MP3_TAIL_FRAMES = 4096
# FFmpeg's FLAC encoder refuses a stream shorter than its smallest block.
_FLAC_MIN_FRAMES = 16
_HEADER_SCAN_BYTES = 1024 * 1024
# One started encoder is kept per encoding: the current song's and the next one's both start at once.
_MAX_WARM_ENCODINGS = 4
_WAVE_FORMAT_PCM = 1
_WAVE_FORMAT_FLOAT = 3
_WAVE_FORMAT_EXTENSIBLE = 0xFFFE


def playback_encoder_creation_flags() -> int:
    """Encoders of the audio being played keep pace on a host whose CPU is at 100%."""
    flags = hidden_subprocess_creation_flags()
    if sys.platform.startswith("win"):
        flags |= int(getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0))
    return flags


@dataclass(frozen=True, slots=True)
class PcmFileLayout:
    """Where a WAV or AIFF file keeps its samples and how they are stored."""

    data_start: int
    frame_count: int
    sample_rate: int
    channels: int
    sample_bytes: int
    float_samples: bool
    big_endian: bool
    # AIFF's 8-bit samples are signed; WAV's are not.
    signed_bytes: bool = False

    @property
    def block_align(self) -> int:
        return self.channels * self.sample_bytes


def _wav_layout(source, file_size: int) -> PcmFileLayout | None:
    if source.read(4) != b"WAVE":
        return None
    fmt = None
    while source.tell() < min(file_size, _HEADER_SCAN_BYTES):
        header = source.read(8)
        if len(header) != 8:
            return None
        chunk_id, size = header[:4], struct.unpack("<I", header[4:])[0]
        if chunk_id == b"fmt ":
            fmt = source.read(size)
            if size % 2:
                source.read(1)
        elif chunk_id == b"data":
            if fmt is None or len(fmt) < 16:
                return None
            tag, channels, rate, _byte_rate, block_align, bits = struct.unpack("<HHIIHH", fmt[:16])
            if tag == _WAVE_FORMAT_EXTENSIBLE and len(fmt) >= 26:
                tag = struct.unpack("<H", fmt[24:26])[0]
            sample_bytes = bits // 8
            if (
                tag not in (_WAVE_FORMAT_PCM, _WAVE_FORMAT_FLOAT) or bits % 8 or not 1 <= sample_bytes <= 4
                or (tag == _WAVE_FORMAT_FLOAT and sample_bytes != 4)
                or not 1 <= channels <= 8 or not rate or block_align != channels * sample_bytes
            ):
                return None
            data_start = source.tell()
            # A WAV written while streaming may say its data never ends: the file's end does.
            frame_count = min(size, file_size - data_start) // block_align
            return PcmFileLayout(data_start, frame_count, rate, channels, sample_bytes,
                                 tag == _WAVE_FORMAT_FLOAT, False)
        else:
            source.seek(size + size % 2, 1)
    return None


def _extended_rate(value: bytes) -> int:
    exponent = ((value[0] & 0x7F) << 8) | value[1]
    mantissa = int.from_bytes(value[2:10], "big")
    return round(mantissa * 2.0 ** (exponent - 16383 - 63)) if exponent else 0


def _aiff_layout(source, file_size: int) -> PcmFileLayout | None:
    kind = source.read(4)
    if kind not in (b"AIFF", b"AIFC"):
        return None
    comm = None
    while source.tell() < min(file_size, _HEADER_SCAN_BYTES):
        header = source.read(8)
        if len(header) != 8:
            return None
        chunk_id, size = header[:4], struct.unpack(">I", header[4:])[0]
        if chunk_id == b"COMM":
            comm = source.read(size)
            if size % 2:
                source.read(1)
        elif chunk_id == b"SSND":
            if comm is None or len(comm) < 18:
                return None
            channels, frames, bits = struct.unpack(">hIh", comm[:8])
            rate = _extended_rate(comm[8:18])
            compression = comm[18:22] if kind == b"AIFC" else b"NONE"
            if compression not in (b"NONE", b"sowt", b"fl32", b"FL32"):
                return None
            float_samples = compression in (b"fl32", b"FL32")
            sample_bytes = 4 if float_samples else (bits + 7) // 8
            offset = struct.unpack(">I", source.read(8)[:4])[0]
            data_start = source.tell() + offset
            if not 1 <= channels <= 8 or not rate or not 1 <= sample_bytes <= 4:
                return None
            block_align = channels * sample_bytes
            frame_count = min(frames, (file_size - data_start) // block_align)
            return PcmFileLayout(data_start, max(0, frame_count), rate, channels, sample_bytes,
                                 float_samples, compression != b"sowt", signed_bytes=True)
        else:
            source.seek(size + size % 2, 1)
    return None


def read_pcm_file_layout(path: Path) -> PcmFileLayout | None:
    """The layout of an uncompressed WAV or AIFF file, from its header alone; None for anything else."""
    if path.suffix.lower() not in PCM_FILE_SUFFIXES:
        return None
    try:
        with path.open("rb") as source:
            file_size = source.seek(0, 2)
            source.seek(0)
            magic = source.read(8)
            if magic[:4] == b"RIFF":
                return _wav_layout(source, file_size)
            if magic[:4] == b"FORM":
                return _aiff_layout(source, file_size)
    except (OSError, struct.error):
        return None
    return None


def _wav_header(layout: PcmFileLayout, frames: int) -> bytes:
    data_bytes = min(frames * layout.block_align, 0xFFFFFFFF - 36)
    bits = layout.sample_bytes * 8
    tag = _WAVE_FORMAT_FLOAT if layout.float_samples else _WAVE_FORMAT_PCM
    fmt = struct.pack("<HHIIHH", tag, layout.channels, layout.sample_rate,
                      layout.sample_rate * layout.block_align, layout.block_align, bits)
    return (b"RIFF" + struct.pack("<I", 36 + data_bytes) + b"WAVE" + b"fmt " + struct.pack("<I", 16) + fmt
            + b"data" + struct.pack("<I", data_bytes))


def _as_wav_samples(layout: PcmFileLayout, data: bytes) -> bytes:
    """WAV keeps little-endian samples, unsigned at 8 bits; AIFF keeps signed ones, mostly big-endian."""
    width = layout.sample_bytes
    if width == 1:
        return data.translate(_SIGNED_TO_UNSIGNED) if layout.signed_bytes else data
    if not layout.big_endian:
        return data
    swapped = bytearray(len(data))
    for index in range(width):
        swapped[index::width] = data[width - 1 - index::width]
    return bytes(swapped)


_SIGNED_TO_UNSIGNED = bytes((value + 128) % 256 for value in range(256))


def pcm_feed(
    path: Path, layout: PcmFileLayout, start_frame: int, frame_count: int, *, min_frames: int = 0,
) -> Iterator[bytes]:
    """A WAV of `frame_count` frames from `start_frame` (at least `min_frames`): the file's own samples,
    then silence past its end."""
    frames = max(frame_count, min_frames)
    yield _wav_header(layout, frames)
    block = layout.block_align
    from_file = max(0, min(frames, layout.frame_count - start_frame))
    sent = 0
    if from_file:
        with path.open("rb") as source:
            source.seek(layout.data_start + start_frame * block)
            while sent < from_file:
                data = source.read(min(from_file - sent, _FEED_CHUNK_FRAMES) * block)
                data = data[:len(data) - len(data) % block]
                if not data:
                    break
                sent += len(data) // block
                yield _as_wav_samples(layout, data)
    silence = b"\x80" if layout.sample_bytes == 1 else b"\x00"
    while sent < frames:
        count = min(frames - sent, _FEED_CHUNK_FRAMES)
        sent += count
        yield silence * (count * block)


def flac_encoding() -> tuple[str, ...]:
    return ("-vn", "-map_metadata", "-1", "-ac", "2", "-c:a", "flac", "-f", "flac")


def mp3_encoding(bitrate: str, sample_rate: int) -> tuple[str, ...]:
    return ("-vn", "-ac", "2", "-ar", str(sample_rate), "-c:a", "libmp3lame", "-b:a", bitrate,
            "-write_xing", "0", "-id3v2_version", "0", "-f", "mp3")


class WarmEncoders:
    """Encoders started ahead of the press, one per encoding, each waiting for a WAV on its stdin.

    Each takes one stream and is replaced at once, in the background, so the next start (the next track
    of an album, a seek, a CUE boundary) finds one ready. The playback registry owns them and stops them
    at shutdown.
    """

    def __init__(self) -> None:
        self._ready: OrderedDict[tuple[str, ...], asyncio.Task[ChildProcess | None]] = OrderedDict()
        self._executable: str | None = None
        self.started = 0

    async def _ffmpeg(self) -> str | None:
        if self._executable is None:
            self._executable = await run_playback_io(resolve_ffmpeg_executable)
        return self._executable

    async def _start(self, encoding: tuple[str, ...]) -> ChildProcess | None:
        executable = await self._ffmpeg()
        if not executable:
            return None
        self.started += 1
        return await start_child_process(
            executable, "-hide_banner", "-loglevel", "error", "-f", "wav", "-i", "pipe:0", *encoding, "pipe:1",
            stdin=subprocess.PIPE, creationflags=playback_encoder_creation_flags(),
        )

    def warm(self, encoding: tuple[str, ...] = flac_encoding()) -> None:
        """Start an encoder for `encoding` unless one is ready or starting."""
        loop = asyncio.get_running_loop()
        task = self._ready.get(encoding)
        if task is not None and task.get_loop() is loop and not _spent(task):
            self._ready.move_to_end(encoding)
            return
        if task is not None:
            _stop(task)
        self._ready[encoding] = loop.create_task(self._start(encoding))
        while len(self._ready) > _MAX_WARM_ENCODINGS:
            _stop(self._ready.popitem(last=False)[1])

    async def take(self, encoding: tuple[str, ...]) -> ChildProcess | None:
        """A started encoder for `encoding`: the warm one, or one started now when none is ready."""
        task = self._ready.pop(encoding, None)
        process = None
        if task is not None and task.get_loop() is asyncio.get_running_loop():
            try:
                process = await asyncio.shield(task)
            except asyncio.CancelledError:
                _stop(task)
                raise
            except Exception:
                process = None
            if process is not None and process.returncode is not None:
                process = None
        elif task is not None:
            _stop(task)
        if process is None:
            process = await self._start(encoding)
        if process is not None:
            self.warm(encoding)
        return process

    async def close(self) -> None:
        """Stop every warm encoder and return once each has exited, so none outlives the pool."""
        tasks = list(self._ready.values())
        self._ready.clear()
        for task in tasks:
            _stop(task)
        loop = asyncio.get_running_loop()
        started = await asyncio.gather(*(task for task in tasks if task.get_loop() is loop), return_exceptions=True)
        await asyncio.gather(*(process.wait() for process in started if isinstance(process, ChildProcess)))


def _spent(task: asyncio.Task[ChildProcess | None]) -> bool:
    if not task.done():
        return False
    if task.cancelled() or task.exception() is not None:
        return True
    process = task.result()
    return process is None or process.returncode is not None


def _stop(task: asyncio.Task[ChildProcess | None]) -> None:
    def kill(done: asyncio.Task[ChildProcess | None]) -> None:
        if not done.cancelled() and done.exception() is None and done.result() is not None:
            process = done.result()
            if process.returncode is None:
                process.kill()

    if task.done():
        kill(task)
    else:
        task.add_done_callback(kill)


@dataclass(frozen=True, slots=True)
class PcmFileEncoding:
    """What a WAV or AIFF stream sends: its codec, frames to skip and keep, and the encoder's input."""

    codec: str
    skip_frames: int
    total_frames: int
    encoding: tuple[str, ...]
    native_start: int
    native_frames: int
    min_frames: int


def plan_pcm_file_stream(
    layout: PcmFileLayout,
    *,
    start_frame: int,
    end_frame: int | None,
    output_rate: int,
    mp3_bitrate: str | None,
    lame_start_samples: int,
) -> PcmFileEncoding | None:
    """Frames `start_frame` to `end_frame` at `output_rate` (the whole file when `end_frame` is None)."""
    native = layout.sample_rate
    same_rate = output_rate == native
    end = end_frame if end_frame is not None else (
        layout.frame_count if same_rate else round(layout.frame_count * output_rate / native))
    if start_frame >= end:
        return None
    total = end - start_frame
    if mp3_bitrate is None:
        return PcmFileEncoding("flac", 0, total, flac_encoding(), start_frame, total, _FLAC_MIN_FRAMES)
    native_start = start_frame if same_rate else round(start_frame * native / output_rate)
    native_frames = (total if same_rate else math.ceil(total * native / output_rate)) + _MP3_TAIL_FRAMES
    return PcmFileEncoding("mp3", lame_start_samples, total, mp3_encoding(mp3_bitrate, output_rate),
                           native_start, native_frames, 0)


async def start_pcm_file_encoder(
    encoders: WarmEncoders, path: Path, layout: PcmFileLayout, plan: PcmFileEncoding,
) -> ChildProcess | None:
    process = await encoders.take(plan.encoding)
    if process is not None:
        process.feed_stdin(pcm_feed(path, layout, plan.native_start, plan.native_frames, min_frames=plan.min_frames))
    return process
