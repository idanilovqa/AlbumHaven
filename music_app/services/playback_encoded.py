"""Stream encoded audio plus the exact samples a client must keep from it."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path
import subprocess
from typing import BinaryIO, Literal, Protocol, get_args

from music_app.services.child_process import ChildProcess, start_child_process
from music_app.services.ffmpeg_runtime import (
    hidden_subprocess_creation_flags,
    resolve_ffmpeg_executable,
)
from music_app.services.mp3_gapless import ignored_mp3_gapless_info, read_mp3_gapless_info
from music_app.services.mp3_stream_map import Mp3ByteWindow, mp3_stream_start
from music_app.services.playback_io import run_playback_io, run_playback_media_read
from music_app.services import playback_timing
from music_app.services.playback_own_audio import OwnAudio, read_own_audio
from music_app.services.playback_own_lossless import OWN_LOSSLESS_CODECS, ffmpeg_input_arguments, read_own_lossless
from music_app.services.playback_pcm_files import (
    PCM_FILE_SUFFIXES,
    WarmEncoders,
    plan_pcm_file_stream,
    playback_encoder_creation_flags,
    read_pcm_file_layout,
    start_pcm_file_encoder,
)
from music_app.services.playback_seek_table import SeekTable, mp3_seek_table
from music_app.services.playback_pcm import (
    PcmChunk,
    PcmOpenCommand,
    PcmRole,
    PcmStreamMetadata,
    SampleRateMismatch,
    read_native_audio,
    segment_end_filter,
    source_decode_arguments,
)


Codec = Literal["mp3", "flac", "opus", "vorbis", "aac", "wavpack", "tta"]
CODECS: tuple[Codec, ...] = get_args(Codec)
# Owner decision (2026-12-08): every format steps down original, 320k, 192k, 128k MP3 when the
# connection cannot carry the step it plays at.
Quality = Literal["original", "320", "192", "128"]
QUALITIES: tuple[Quality, ...] = get_args(Quality)
_MP3_STEP_BITS_PER_SECOND = {"320": 320_000, "192": 192_000, "128": 128_000}
# An MP3 is transcoded only to a step clearly below its own rate, so a step never sends more bytes.
_MP3_STEP_DOWN_MARGIN = 1.1
MAX_ENCODED_CHUNK_BYTES = 16 * 1024
# Sent with no request, so starts and seeks do not wait a round trip for first audio.
INITIAL_ENCODED_CREDIT_BYTES = 64 * 1024
MAX_ENCODED_CREDIT_BYTES = 1024 * 1024
# One disk read serves many frames: a slow library drive is read in large steps.
READ_AHEAD_BYTES = 256 * 1024
_LAME_ENCODER_START_SAMPLES = 1105
# An MP3 encoder starts cold: its first milliseconds miss the source by far more than the rest of the
# stream does. A step opened past the start is encoded from this many frames earlier, and the client
# skips them with the encoder delay, so the step switch's join is as close to the source as the rest.
_MP3_ENCODER_PREROLL_FRAMES = 2_304
_MP3_MAX_SAMPLE_RATE = 48_000
_FLAC_MAGIC = b"fLaC"
_FLAC_STREAMINFO_BYTES = 34
# FFmpeg's FLAC encoder refuses a stream of fewer samples than its smallest block, or one whose
# first block is smaller: a start in a file's last few samples encodes one block, padded with
# silence past them, and the client keeps `total_frames`.
_FLAC_MIN_ENCODED_FRAMES = 16
_FLAC_ONE_BLOCK = f"asetnsamples=n={_FLAC_MIN_ENCODED_FRAMES}:p=1"
# Owner decisions (2026-12-08; WavPack and TTA 2026-12-09): these stream as their own audio to a client
# that decodes them; any other file, lossless or not (ALAC, APE), streams as FLAC of its audio.
_OWN_AUDIO_CODECS = frozenset({"opus", "vorbis", "aac"}) | OWN_LOSSLESS_CODECS
# Owner decision (2026-12-08): raw, uncompressed audio is never sent. Every client decodes FLAC, so one
# that lists neither FLAC nor MP3 gets FLAC; one whose FLAC decoder failed gets the MP3 top step.
_TOP_MP3_STEP: Quality = "320"
_MEASURE_READ_BYTES = 1024 * 1024


class DecodedLengths(Protocol):
    """Stored decoded lengths, read and written per file."""

    def get(self, path: Path) -> tuple[int, int] | None: ...

    def put(self, path: Path, frame_count: int, sample_rate: int) -> None: ...


def measure_decoded_frames(path: Path, *, ffmpeg_executable: str) -> tuple[int, int]:
    """Decode the whole file once and count its samples: (frames, native rate)."""
    _codec, native_rate, _seconds = read_native_audio(path, ffmpeg_executable=ffmpeg_executable)
    process = subprocess.Popen(
        (
            ffmpeg_executable, "-hide_banner", "-loglevel", "error", *ffmpeg_input_arguments(path),
            "-map", "0:a:0", "-vn", "-ac", "1", "-c:a", "pcm_u8", "-f", "u8", "pipe:1",
        ),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        creationflags=hidden_subprocess_creation_flags(),
    )
    frames = 0
    with process.stdout:
        while chunk := process.stdout.read(_MEASURE_READ_BYTES):
            frames += len(chunk)
    if process.wait() != 0:
        raise RuntimeError(f"ffmpeg could not decode {path.name} to measure it")
    return frames, native_rate


def segment_sample_rate(path: Path, native_rate: int, *, codecs: frozenset[str], quality: Quality) -> int:
    """The rate a CUE segment of this file streams at."""
    transcodes = quality != "original" and "mp3" in codecs and path.suffix.lower() != ".mp3"
    return fallback_sample_rate(native_rate) if transcodes else native_rate


def _mp3_encoding(quality: Quality) -> tuple[str, ...]:
    bitrate = f"{_MP3_STEP_BITS_PER_SECOND[quality] // 1000}k"
    return ("-c:a", "libmp3lame", "-b:a", bitrate, "-write_xing", "0", "-id3v2_version", "0", "-f", "mp3")


def fallback_sample_rate(native_rate: int) -> int:
    """MP3 stops at 48 kHz, so higher rates fall to the nearest rate of their family."""
    if native_rate <= _MP3_MAX_SAMPLE_RATE:
        return native_rate
    return 44_100 if native_rate % 44_100 == 0 else _MP3_MAX_SAMPLE_RATE


class EncodedStream:
    """A stream of encoded bytes, read as the client grants credit (counted in bytes)."""

    max_outstanding_credit = MAX_ENCODED_CREDIT_BYTES

    def __init__(
        self,
        command: PcmOpenCommand,
        *,
        codec: Codec,
        skip_frames: int,
        total_frames: int,
    ) -> None:
        self.command = command
        self.codec = codec
        self.skip_frames = skip_frames
        self.total_frames = total_frames
        # Where a client may seek inside the bytes it received: known at once for an MP3 whose map
        # was known, else scanned in the background from ``mp3_layout`` (path, start, window sent)
        # or ``flac_layout`` (path, first audio byte, end byte).
        self.seek_table: SeekTable | None = None
        self.mp3_layout: tuple[Path, int, Mp3ByteWindow] | None = None
        self.flac_layout: tuple[Path, int, int] | None = None
        self.outstanding_credit_frames = 0
        self.metadata = PcmStreamMetadata(
            generation=command.generation,
            stream_id=command.stream_id,
            role=command.role,
            sample_rate=command.sample_rate,
            channels=2,
            provisional_total_frames=command.start_frame + total_frames,
            requested_start_frame=command.start_frame,
            timeline_start_frame=command.start_frame,
        )

    @property
    def emitted_frames(self) -> int:
        return self.total_frames

    def grant_credit(self, frame_count: int) -> None:
        self.outstanding_credit_frames += frame_count

    async def _read(self, byte_count: int) -> bytes:
        raise NotImplementedError

    async def read_credited_frames(
        self,
        *,
        max_frames: int,
        delivery_role: PcmRole | None = None,
    ) -> PcmChunk:
        data = await self._read(min(max_frames, MAX_ENCODED_CHUNK_BYTES))
        self.outstanding_credit_frames -= len(data)
        return PcmChunk(frame_count=len(data), pcm=data)

    async def finish(self) -> PcmStreamMetadata:
        self.metadata = replace(
            self.metadata,
            authoritative_total_frames=self.command.start_frame + self.total_frames,
        )
        return self.metadata

    async def cancel(self) -> None:
        raise NotImplementedError


class _FileByteStream(EncodedStream):
    def __init__(
        self,
        command: PcmOpenCommand,
        *,
        prefix: bytes = b"",
        start_byte: int,
        end_byte: int,
        buffered: bytes = b"",
        **stream: object,
    ) -> None:
        super().__init__(command, **stream)
        self._prefix = prefix
        self._end_byte = end_byte
        self._file: BinaryIO | None = None
        # Bytes read ahead of what was sent, so most frames leave without a disk read; an open may
        # hand over the first ones it read.
        self._buffered = buffered
        self._position = start_byte + len(buffered)

    def _read_file(self, byte_count: int) -> bytes:
        # Library drives can be slow, so even opening stays off the event loop.
        self._file = self._file or self.command.path.open("rb")
        self._file.seek(self._position)
        return self._file.read(min(byte_count, self._end_byte - self._position))

    async def _read(self, byte_count: int) -> bytes:
        if self._prefix:
            data, self._prefix = self._prefix[:byte_count], self._prefix[byte_count:]
            return data
        if not self._buffered:
            self._buffered = await run_playback_media_read(self._read_file, READ_AHEAD_BYTES)
            self._position += len(self._buffered)
        data, self._buffered = self._buffered[:byte_count], self._buffered[byte_count:]
        return data

    async def finish(self) -> PcmStreamMetadata:
        await self.cancel()
        return await super().finish()

    async def cancel(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


class _PieceStream(_FileByteStream):
    """A file's own frames, each sent after header bytes made here (AAC from MP4 travels as ADTS)."""

    def __init__(self, command: PcmOpenCommand, *, pieces: tuple[tuple[bytes, int, int], ...], **stream: object):
        super().__init__(command, start_byte=0, end_byte=0, **stream)
        self._pieces = pieces
        self._next_piece = 0
        self._block_start = 0
        self._block = b""

    def _file_bytes(self, start: int, end: int) -> bytes:
        if not self._block_start <= start or end > self._block_start + len(self._block):
            self._file = self._file or self.command.path.open("rb")
            self._file.seek(start)
            self._block_start = start
            self._block = self._file.read(max(READ_AHEAD_BYTES, end - start))
        return self._block[start - self._block_start:end - self._block_start]

    def _read_file(self, byte_count: int) -> bytes:
        output = bytearray()
        while self._next_piece < len(self._pieces) and len(output) < byte_count:
            header, start, end = self._pieces[self._next_piece]
            output += header
            output += self._file_bytes(start, end)
            self._next_piece += 1
        return bytes(output)

    async def _read(self, byte_count: int) -> bytes:
        if not self._buffered:
            self._buffered = await run_playback_media_read(self._read_file, READ_AHEAD_BYTES)
        data, self._buffered = self._buffered[:byte_count], self._buffered[byte_count:]
        return data


def _own_audio_stream(command: PcmOpenCommand, own: OwnAudio) -> EncodedStream:
    stream: dict[str, object] = {
        "codec": own.codec,
        "skip_frames": own.skip_frames,
        "total_frames": own.total_frames,
    }
    if len(own.pieces) == 1 and not own.pieces[0][0]:
        _header, start, end = own.pieces[0]
        return _FileByteStream(command, prefix=own.prefix, start_byte=start, end_byte=end, **stream)
    return _PieceStream(command, prefix=own.prefix, pieces=own.pieces, **stream)


class _ProcessByteStream(EncodedStream):
    def __init__(
        self,
        command: PcmOpenCommand,
        process: ChildProcess,
        **stream: object,
    ) -> None:
        super().__init__(command, **stream)
        self._process = process

    async def _read(self, byte_count: int) -> bytes:
        return await self._process.stdout.read(byte_count)

    async def finish(self) -> PcmStreamMetadata:
        if await self._process.wait() != 0:
            raise RuntimeError(f"ffmpeg exited with code {self._process.returncode}")
        return await super().finish()

    async def cancel(self) -> None:
        if self._process.returncode is None:
            self._process.terminate()
            while await self._process.stdout.read(MAX_ENCODED_CHUNK_BYTES):
                pass
        await self._process.wait()


def read_flac_layout(path: Path) -> tuple[bytes, int, int, int, int] | None:
    """Return (minimal header, first audio byte, end byte, sample rate, total samples)."""
    try:
        with path.open("rb") as source:
            if source.read(4) != _FLAC_MAGIC:
                return None
            streaminfo = None
            while True:
                header = source.read(4)
                if len(header) != 4:
                    return None
                block_type = header[0] & 0x7f
                block_bytes = int.from_bytes(header[1:], "big")
                if block_type == 0 and block_bytes == _FLAC_STREAMINFO_BYTES:
                    streaminfo = source.read(block_bytes)
                else:
                    source.seek(block_bytes, 1)
                if header[0] & 0x80:
                    break
            first_audio_byte = source.tell()
            end_byte = source.seek(0, 2)
    except OSError:
        return None
    if streaminfo is None or len(streaminfo) != _FLAC_STREAMINFO_BYTES:
        return None
    packed = int.from_bytes(streaminfo[10:18], "big")
    sample_rate = packed >> 44
    total_samples = packed & ((1 << 36) - 1)
    if not sample_rate or not total_samples:
        return None
    # Cover art never travels with the audio: only STREAMINFO precedes the first frame.
    header = _FLAC_MAGIC + b"\x80" + _FLAC_STREAMINFO_BYTES.to_bytes(3, "big") + streaminfo
    return header, first_audio_byte, end_byte, sample_rate, total_samples


async def _start_process(executable: str, *arguments: str) -> ChildProcess:
    return await start_child_process(
        executable,
        "-hide_banner",
        "-loglevel",
        "error",
        *arguments,
        "pipe:1",
        creationflags=playback_encoder_creation_flags(),
    )


def _frames_to_send(command: PcmOpenCommand, file_frames: int) -> int:
    end = file_frames if command.end_frame is None else min(command.end_frame, file_frames)
    return end - command.start_frame


async def _open_flac(command: PcmOpenCommand, quality: Quality) -> EncodedStream | None:
    layout = await run_playback_io(read_flac_layout, command.path)
    if layout is None:
        return None
    header, first_audio_byte, end_byte, native_rate, native_samples = layout
    executable = resolve_ffmpeg_executable()
    if quality != "original":
        output_rate = fallback_sample_rate(native_rate)
        if command.sample_rate != output_rate:
            raise ValueError("sample_rate does not match the MP3 stream rate")
        total_frames = _frames_to_send(command, round(native_samples * output_rate / native_rate))
        preroll = min(_MP3_ENCODER_PREROLL_FRAMES, command.start_frame)
        # The end counts output samples, so it is cut after the resampler.
        segment_end = (
            ("-af", f"aresample={output_rate},atrim=end_sample={preroll + total_frames}")
            if command.end_frame is not None else ()
        )
        process = await _start_process(
            executable,
            "-ss", f"{(command.start_frame - preroll) / output_rate:.9f}",
            "-i", str(command.path),
            *segment_end,
            "-vn", "-ac", "2", "-ar", str(output_rate),
            *_mp3_encoding(quality),
        )
        return _ProcessByteStream(
            command,
            process,
            codec="mp3",
            skip_frames=_LAME_ENCODER_START_SAMPLES + preroll,
            total_frames=total_frames,
        )
    if command.sample_rate != native_rate:
        raise SampleRateMismatch(native_rate)
    total_frames = _frames_to_send(command, native_samples)
    if command.start_frame == 0 and command.end_frame is None:
        stream = _FileByteStream(
            command,
            prefix=header,
            start_byte=first_audio_byte,
            end_byte=end_byte,
            codec="flac",
            skip_frames=0,
            total_frames=total_frames,
        )
        stream.flac_layout = (command.path, first_audio_byte, end_byte)
        return stream
    # FLAC is lossless, so re-framing from the exact sample keeps every source sample.
    if total_frames < _FLAC_MIN_ENCODED_FRAMES:
        segment_end = ("-af", f"apad,atrim=end_sample={_FLAC_MIN_ENCODED_FRAMES},{_FLAC_ONE_BLOCK}")
    elif command.end_frame is not None:
        segment_end = ("-af", f"atrim=end_sample={total_frames}")
    else:
        segment_end = ()
    process = await _start_process(
        executable,
        "-ss", f"{command.start_frame / native_rate:.9f}",
        "-i", str(command.path),
        *segment_end,
        "-vn", "-map_metadata", "-1", "-c:a", "flac", "-f", "flac",
    )
    return _ProcessByteStream(
        command,
        process,
        codec="flac",
        skip_frames=0,
        total_frames=total_frames,
    )


async def _open_transcoded(
    command: PcmOpenCommand, quality: Quality, executable: str | None = None
) -> EncodedStream:
    """Frames `start_frame` to `end_frame` of a file not streamed in its own form, encoded here: as
    FLAC at the original step, else as MP3 at the step's rate.

    `command.sample_rate` is the stream's rate, which the caller already matched to the file.
    """
    # Finding FFmpeg costs about 15 ms of a start, so a caller that already found it passes it.
    executable = executable or resolve_ffmpeg_executable()
    total_frames = command.end_frame - command.start_frame
    codec: Codec = "flac" if quality == "original" else "mp3"
    encoder_preroll = min(_MP3_ENCODER_PREROLL_FRAMES, command.start_frame) if codec == "mp3" else 0
    # The source is decoded from the encoder's pre-roll on; the stream still declares only its own frames.
    decoded = replace(command, start_frame=command.start_frame - encoder_preroll)
    input_seek, output_seek, preroll_frames, leading, _gapless = await source_decode_arguments(decoded, executable)
    # A sheet's last end (the file's length rounded to 1/75 s) or a header's length can fall short of
    # the decode: silence makes up a short tail, so the stream holds exactly the frames it declares
    # (a short one makes the player give up encoded streams).
    if codec == "flac" and total_frames < _FLAC_MIN_ENCODED_FRAMES:
        # The preroll is cut in the filters, so the output seek cannot split the one block.
        preroll_cut = (f"atrim=start_pts={preroll_frames}", "asetpts=PTS-STARTPTS") if preroll_frames else ()
        block_end = segment_end_filter(replace(command, end_frame=command.start_frame + _FLAC_MIN_ENCODED_FRAMES), 0)
        tail, output_seek = (*preroll_cut, block_end, _FLAC_ONE_BLOCK), ()
    else:
        tail = (segment_end_filter(decoded, preroll_frames),)
    filters = (leading, f"aresample={command.sample_rate}", "apad", *tail)
    encoding = ("-map_metadata", "-1", "-c:a", "flac", "-f", "flac") if codec == "flac" else _mp3_encoding(quality)
    process = await _start_process(
        executable,
        *input_seek,
        *ffmpeg_input_arguments(command.path),
        *output_seek,
        "-af", ",".join(filter(None, filters)),
        "-vn", "-ac", "2",
        *encoding,
    )
    return _ProcessByteStream(
        command,
        process,
        codec=codec,
        skip_frames=_LAME_ENCODER_START_SAMPLES + encoder_preroll if codec == "mp3" else 0,
        total_frames=total_frames,
    )


class _EmptyStream(EncodedStream):
    """A start at or past the end: no bytes and no frames."""

    async def _read(self, byte_count: int) -> bytes:
        return b""

    async def cancel(self) -> None:
        return None


async def _native_frames(
    path: Path, native_rate: int, seconds: float | None, executable: str, decoded_lengths: DecodedLengths | None
) -> int:
    """The file's length in native samples: from its header, else measured once and stored per file."""
    if seconds is not None:
        return round(seconds * native_rate)
    stored = await run_playback_io(decoded_lengths.get, path) if decoded_lengths is not None else None
    if stored is None:
        stored = await run_playback_io(partial(measure_decoded_frames, ffmpeg_executable=executable), path)
        if decoded_lengths is not None:
            await run_playback_io(decoded_lengths.put, path, *stored)
    frames, rate = stored
    return frames if rate == native_rate else round(frames * native_rate / rate)


async def _open_whole_file(
    command: PcmOpenCommand,
    step: Quality | None,
    codecs: frozenset[str],
    decoded_lengths: DecodedLengths | None,
) -> EncodedStream:
    """A whole file in neither streamed form (APE, WavPack, ALAC, WAV, AIFF, OGG, Opus, AAC, WMA...),
    or an MP3 or FLAC whose own form cannot be read.

    Owner decisions (2026-12-08, 2026-12-09): OGG, Opus, AAC, WavPack and TTA stream as their own audio
    to a client that decodes their codec; any other file, or a client without that decoder, gets FLAC of the decoded
    audio, exactly like a FLAC seek. A step down is MP3 at the step's rate, and a lossy file takes one
    only below its own rate: never re-encoded up. Raw audio is never sent.
    """
    executable = resolve_ffmpeg_executable()
    codec, native_rate, seconds = await run_playback_io(
        partial(read_native_audio, ffmpeg_executable=executable), command.path
    )
    # An MP3's gapless tag bounds its samples exactly, as FFmpeg decodes them (a header's length counts
    # padding FFmpeg keeps); a tag FFmpeg ignores bounds them too, FFmpeg's length including the padding.
    gapless = await ignored_mp3_gapless_info(command.path, executable) or await run_playback_io(
        partial(read_mp3_gapless_info, any_encoder=True), command.path
    )
    native_frames = (
        gapless.end_sample - gapless.first_sample if gapless is not None
        else await _native_frames(command.path, native_rate, seconds, executable, decoded_lengths)
    )
    own_audio = codec in _OWN_AUDIO_CODECS and codec in codecs
    # Only its own audio can be lighter than a step: FLAC of the audio never is.
    if step is not None and own_audio:
        size_bytes = await run_playback_io(lambda: command.path.stat().st_size)
        if _MP3_STEP_BITS_PER_SECOND[step] * _MP3_STEP_DOWN_MARGIN * native_frames >= size_bytes * 8 * native_rate:
            step = None
    if step is None and own_audio:
        read_own = read_own_lossless if codec in OWN_LOSSLESS_CODECS else read_own_audio
        own = await run_playback_io(read_own, command.path, codec, command.start_frame)
        if own is not None:
            if command.sample_rate != own.sample_rate:
                raise SampleRateMismatch(own.sample_rate)
            return _own_audio_stream(command, own)
    if step is None and "flac" not in codecs:
        step = _TOP_MP3_STEP
    output_rate = fallback_sample_rate(native_rate) if step else native_rate
    if command.sample_rate != output_rate:
        raise SampleRateMismatch(native_rate)
    end_frame = native_frames if output_rate == native_rate else round(native_frames * output_rate / native_rate)
    if command.start_frame >= end_frame:
        return _EmptyStream(command, codec="mp3" if step else "flac", skip_frames=0, total_frames=0)
    return await _open_transcoded(replace(command, end_frame=end_frame), step or "original", executable)


async def _open_pcm_file(
    command: PcmOpenCommand, step: Quality | None, encoders: WarmEncoders
) -> EncodedStream | None:
    """A WAV or AIFF file, whole or a CUE track of it, encoded by a warm encoder from its exact frame."""
    layout = await run_playback_io(read_pcm_file_layout, command.path)
    if layout is None:
        return None
    output_rate = fallback_sample_rate(layout.sample_rate) if step else layout.sample_rate
    if command.sample_rate != output_rate:
        raise SampleRateMismatch(layout.sample_rate)
    plan = plan_pcm_file_stream(
        layout,
        start_frame=command.start_frame,
        end_frame=command.end_frame,
        output_rate=output_rate,
        mp3_bitrate=f"{_MP3_STEP_BITS_PER_SECOND[step] // 1000}k" if step else None,
        lame_start_samples=_LAME_ENCODER_START_SAMPLES,
    )
    if plan is None:
        return None
    process = await start_pcm_file_encoder(encoders, command.path, layout, plan)
    if process is None:
        return None
    return _ProcessByteStream(
        command, process, codec=plan.codec, skip_frames=plan.skip_frames, total_frames=plan.total_frames
    )


def _client_codecs(codecs: frozenset[str]) -> frozenset[str]:
    """What a client decodes: FLAC at least, since raw audio is never sent."""
    return codecs if codecs & {"flac", "mp3"} else codecs | {"flac"}


def _mp3_bits_per_second(window: Mp3ByteWindow, sample_rate: int) -> float:
    frames = max(1, window.skip_frames + window.total_frames)
    return (window.end_byte - window.start_byte) * 8 * sample_rate / frames


async def open_encoded_stream(
    command: PcmOpenCommand,
    *,
    codecs: frozenset[str],
    quality: Quality,
    encoders: WarmEncoders | None = None,
    decoded_lengths: DecodedLengths | None = None,
) -> EncodedStream:
    """Open the file's own encoded form or one encoded here. Owner decision (2026-12-08): raw,
    uncompressed audio is never sent, under any circumstances."""
    codecs = _client_codecs(codecs)
    suffix = command.path.suffix.lower()
    step = quality if quality != "original" and "mp3" in codecs else None
    if encoders is not None and suffix in PCM_FILE_SUFFIXES and (step is not None or "flac" in codecs):
        stream = await _open_pcm_file(command, step, encoders)
        if stream is not None:
            return stream

    async def encoded_here() -> EncodedStream:
        if command.end_frame is None:
            return await _open_whole_file(command, step, codecs, decoded_lengths)
        # Owner rule (2026-11-22): a CUE track streams compressed at the chosen quality.
        return await _open_transcoded(command, step or ("original" if "flac" in codecs else _TOP_MP3_STEP))

    if suffix == ".flac" and (step is not None or "flac" in codecs):
        return await _open_flac(command, step or "original") or await encoded_here()
    if suffix != ".mp3" or "mp3" not in codecs:
        return await encoded_here()
    # Timed as `mp3_scan`, the step's name since before a start could read the head alone.
    start = await run_playback_io(
        playback_timing.timed_work("mp3_scan", mp3_stream_start),
        command.path, command.start_frame, command.end_frame,
    )
    if start is None:
        return await encoded_here()
    if command.sample_rate != start.sample_rate:
        raise SampleRateMismatch(start.sample_rate)
    window = start.window
    if step is not None and (
        _MP3_STEP_BITS_PER_SECOND[step] * _MP3_STEP_DOWN_MARGIN < _mp3_bits_per_second(window, start.sample_rate)
    ):
        # An MP3 steps down only to a rate below its own, never up: its own bytes at every other step.
        return await _open_transcoded(replace(command, end_frame=command.start_frame + window.total_frames), step)
    stream = _FileByteStream(
        command,
        start_byte=window.start_byte,
        end_byte=window.end_byte,
        buffered=start.first_bytes,
        codec="mp3",
        skip_frames=window.skip_frames,
        total_frames=window.total_frames,
    )
    if start.stream_map is None:
        stream.mp3_layout = (command.path, command.start_frame, window)
    else:
        stream.seek_table = mp3_seek_table(start.stream_map, window)
    return stream
