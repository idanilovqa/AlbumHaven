"""Where a WavPack or TTA file's own audio starts for a stream.

Owner decision (2026-12-09): WavPack and TTA stream as their original bytes at the top step when the
client decodes their codec. Each is cut into blocks (WavPack) or frames (TTA) that decode on their
own, so a stream from a later sample starts at the one holding it and the client drops the samples
before the start, keeping every source sample.
"""

from __future__ import annotations

from pathlib import Path
from typing import BinaryIO
import struct
import zlib

from music_app.services.playback_own_audio import OwnAudio

OWN_LOSSLESS_CODECS = frozenset({"wavpack", "tta"})

_PROBE_BYTES = 64 * 1024
# No real WavPack block comes near this; a probe that finds no header widens up to it.
_MAX_PROBE_BYTES = 4 * 1024 * 1024
_ID3V1_BYTES = 128
_APE_FOOTER_BYTES = 32
_APE_HAS_HEADER = 0x80000000

_WAVPACK_HEADER = struct.Struct("<4sIHBBIIIII")
_WAVPACK_MIN_VERSION, _WAVPACK_MAX_VERSION = 0x402, 0x410
_WAVPACK_MONO = 0x4
_WAVPACK_INITIAL = 0x800
_WAVPACK_FINAL = 0x1000
_WAVPACK_DSD = 0x80000000
_WAVPACK_RATE_SHIFT = 23
_WAVPACK_RATES = (6000, 8000, 9600, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000, 192000)
_WAVPACK_UNKNOWN_LENGTH = 0xFFFFFFFF

_TTA_HEADER = struct.Struct("<4sHHHII")
_TTA_PCM = 1


def _read_block(source: BinaryIO, offset: int, length: int) -> bytes:
    source.seek(offset)
    return source.read(length)


def read_own_lossless(path: Path, codec: str, start_frame: int) -> OwnAudio | None:
    """The stream of `path` from `start_frame` in its own codec, or None when it cannot be described."""
    reader = _read_wavpack if codec == "wavpack" else _read_tta
    try:
        with path.open("rb") as source:
            return reader(source, source.seek(0, 2), start_frame)
    except (OSError, ValueError, struct.error):
        return None


def _audio_end(source: BinaryIO, size: int) -> int:
    """The end of the audio, before an ID3v1 tag and an APEv2 tag (which may hold cover art)."""
    end = size
    if end >= _ID3V1_BYTES and _read_block(source, end - _ID3V1_BYTES, 3) == b"TAG":
        end -= _ID3V1_BYTES
    if end >= _APE_FOOTER_BYTES:
        footer = _read_block(source, end - _APE_FOOTER_BYTES, _APE_FOOTER_BYTES)
        if footer[:8] == b"APETAGEX":
            tag_bytes, flags = struct.unpack_from("<I4xI", footer, 12)
            end -= tag_bytes + (_APE_FOOTER_BYTES if flags & _APE_HAS_HEADER else 0)
    return end


def _id3v2_end(source: BinaryIO) -> int:
    head = _read_block(source, 0, 10)
    if len(head) < 10 or head[:3] != b"ID3":
        return 0
    size = (head[6] & 0x7F) << 21 | (head[7] & 0x7F) << 14 | (head[8] & 0x7F) << 7 | head[9] & 0x7F
    return 10 + size + (10 if head[5] & 0x10 else 0)


# WavPack (https://www.wavpack.com/WavPack5FileFormat.pdf) ----------------------------------------


class _WavpackBlock:
    __slots__ = ("offset", "length", "index", "samples", "flags", "total")

    def __init__(self, offset: int, data: bytes, at: int) -> None:
        (_magic, size, _version, index_high, total_high, total, index, samples, flags, _crc) = (
            _WAVPACK_HEADER.unpack_from(data, at)
        )
        self.offset = offset
        self.length = size + 8
        self.index = index + (index_high << 32)
        self.samples = samples
        self.flags = flags
        self.total = None if total == _WAVPACK_UNKNOWN_LENGTH else total + (total_high << 32) - total_high


def _wavpack_block_at(data: bytes, at: int, base: int) -> _WavpackBlock | None:
    if at + _WAVPACK_HEADER.size > len(data) or data[at:at + 4] != b"wvpk":
        return None
    size, version = struct.unpack_from("<IH", data, at + 4)
    if size < _WAVPACK_HEADER.size - 8 or not _WAVPACK_MIN_VERSION <= version <= _WAVPACK_MAX_VERSION:
        return None
    return _WavpackBlock(base + at, data, at)


def _first_wavpack_block(data: bytes, base: int, audio_end: int) -> _WavpackBlock | None:
    """The first audio block starting a block group in `data`, checked by the header after it."""
    at = data.find(b"wvpk")
    while at >= 0:
        block = _wavpack_block_at(data, at, base)
        if block is not None and block.samples and block.flags & _WAVPACK_INITIAL:
            follows = at + block.length
            if block.offset + block.length >= audio_end or follows + 4 > len(data) or data[follows:follows + 4] == b"wvpk":
                return block
        at = data.find(b"wvpk", at + 1)
    return None


def _probe_wavpack(source: BinaryIO, offset: int, audio_end: int) -> _WavpackBlock | None:
    length = _PROBE_BYTES
    while True:
        data = _read_block(source, offset, min(length, audio_end - offset))
        block = _first_wavpack_block(data, offset, audio_end)
        if block is not None or length >= _MAX_PROBE_BYTES or offset + len(data) >= audio_end:
            return block
        length *= 4


def _next_wavpack_block(source: BinaryIO, block: _WavpackBlock) -> _WavpackBlock | None:
    offset = block.offset + block.length
    return _wavpack_block_at(_read_block(source, offset, _WAVPACK_HEADER.size), 0, offset)


def _wavpack_stream_offset(path: Path) -> int:
    """Where a WavPack file's stream starts. A file that begins with a block header starts at 0 (one 4-byte
    read); a disc image wrapping the stream (an ".iso.wv" rip) starts at its first block, found by the bounded
    search; a file with no block is left at 0."""
    with path.open("rb") as source:
        if source.read(4) == b"wvpk":
            return 0
        first = _probe_wavpack(source, 0, _audio_end(source, source.seek(0, 2)))
    return first.offset if first is not None else 0


def ffmpeg_input(path: Path, *, name: str | None = None) -> str:
    """The FFmpeg input naming a library file: its path, or for a WavPack stream inside a disc image the file
    from its first block (FFmpeg's subfile protocol), since FFmpeg reads WavPack only from byte 0. Only a
    ``.wv`` file is read, and a plain one only for its first 4 bytes. ``name`` spells the path (default
    ``str(path)``)."""
    name = str(path) if name is None else name
    if path.suffix.casefold() != ".wv":
        return name
    try:
        offset = _wavpack_stream_offset(path)
    except OSError:
        return name
    return f"subfile,,start,{offset},end,0,,:{name}" if offset else name


def ffmpeg_input_arguments(path: Path) -> tuple[str, ...]:
    """FFmpeg's "-i" naming a library file (``ffmpeg_input``), after the options its input needs: a CD image's
    raw audio (``cd_image``) is read as what it is, 16-bit stereo at 44.1 kHz, from its first audio sector to the
    end of its last audio track. An image that cannot be read raises RuntimeError with its reason: FFmpeg would
    guess raw sectors as some other codec and play noise."""
    if path.suffix.casefold() != ".mdf":
        return ("-i", ffmpeg_input(path))
    from music_app.services.cd_image import CD_SAMPLE_RATE, CdImageError, read_cd_image

    try:
        start, end = read_cd_image(path).audio_bytes
    except CdImageError as error:
        raise RuntimeError(f"CD image is not readable: {error}") from None
    return ("-f", "s16le", "-ar", str(CD_SAMPLE_RATE), "-ac", "2", "-i", f"subfile,,start,{start},end,{end},,:{path}")


def wavpack_length_seconds(path: Path) -> float | None:
    """A WavPack file's length from its first block, wherever the stream starts in the file (``_wavpack_rate``)."""
    try:
        with path.open("rb") as source:
            first = _probe_wavpack(source, 0, _audio_end(source, source.seek(0, 2)))
    except (OSError, ValueError, struct.error):
        return None
    rate = _wavpack_rate(first)
    return first.total / rate if rate else None


def wavpack_holds_dsd(path: Path) -> bool:
    """Whether a WavPack file's stream (wherever it starts in the file) is DSD audio, by its first block's flag."""
    with path.open("rb") as source:
        first = _probe_wavpack(source, 0, _audio_end(source, source.seek(0, 2)))
    return bool(first is not None and first.flags & _WAVPACK_DSD)


def _wavpack_rate(first: _WavpackBlock | None) -> int | None:
    """The sample rate of a stream that starts at ``first`` with its stored total, at a rate WavPack's table
    names (never DSD); None for any other."""
    if first is None or first.index != 0 or first.total is None:
        return None
    rate_index = (first.flags >> _WAVPACK_RATE_SHIFT) & 0xF
    if first.flags & _WAVPACK_DSD or rate_index >= len(_WAVPACK_RATES):
        return None
    return _WAVPACK_RATES[rate_index]


def _read_wavpack(source: BinaryIO, size: int, start_frame: int) -> OwnAudio | None:
    audio_end = _audio_end(source, size)
    first = _probe_wavpack(source, 0, audio_end)
    rate = _wavpack_rate(first)
    # Only mono or stereo in one block per group, at a rate the header names, and never DSD.
    if rate is None or not first.flags & _WAVPACK_FINAL:
        return None
    if not 0 <= start_frame < first.total:
        return None
    block = _wavpack_seek(source, first, audio_end, start_frame)
    if block is None or not block.flags & _WAVPACK_FINAL:
        return None
    return OwnAudio(
        "wavpack",
        rate,
        b"",
        ((b"", block.offset, audio_end),),
        start_frame - block.index,
        first.total - start_frame,
    )


def _wavpack_seek(source: BinaryIO, first: _WavpackBlock, audio_end: int, target: int) -> _WavpackBlock | None:
    """The block holding `target`. Blocks are found by bisection, so a seek reads a few probes."""
    low, high = first, audio_end
    while high - low.offset > _PROBE_BYTES and low.index + low.samples <= target:
        middle = (low.offset + high) // 2
        found = _probe_wavpack(source, middle, audio_end)
        if found is not None and found.offset < high and found.index <= target:
            low = found
        else:
            high = middle
    block = low
    while block is not None and block.index + block.samples <= target:
        block = _next_wavpack_block(source, block)
        while block is not None and not block.samples:
            block = _next_wavpack_block(source, block)
    return block


# TTA (https://tausoft.org/wiki/True_Audio_Codec_Format) ------------------------------------------


def _read_tta(source: BinaryIO, size: int, start_frame: int) -> OwnAudio | None:
    header_at = _id3v2_end(source)
    header = _read_block(source, header_at, _TTA_HEADER.size + 4)
    if len(header) != _TTA_HEADER.size + 4:
        return None
    magic, audio_format, channels, bits, rate, length = _TTA_HEADER.unpack_from(header)
    (header_crc,) = struct.unpack_from("<I", header, _TTA_HEADER.size)
    valid = magic == b"TTA1" and audio_format == _TTA_PCM and 1 <= channels <= 2 and bits in (8, 16, 24)
    if not valid or not rate or zlib.crc32(header[:_TTA_HEADER.size]) != header_crc:
        return None
    if not 0 <= start_frame < length:
        return None
    frame_frames = rate * 256 // 245
    frame_count = -(-length // frame_frames)
    table_at = header_at + len(header)
    table = _read_block(source, table_at, 4 * frame_count + 4)
    if len(table) != 4 * frame_count + 4 or zlib.crc32(table[:-4]) != int.from_bytes(table[-4:], "little"):
        return None
    sizes = struct.unpack(f"<{frame_count}I", table[:-4])
    first_frame = start_frame // frame_frames
    offset = table_at + len(table) + sum(sizes[:first_frame])
    audio_end = offset + sum(sizes[first_frame:])
    if audio_end > size:
        return None
    # The client reads a stream from its own header and seek table: those of the frames it is sent.
    remaining = length - first_frame * frame_frames
    stream_header = _TTA_HEADER.pack(magic, audio_format, channels, bits, rate, remaining)
    stream_table = table[4 * first_frame:-4]
    prefix = (
        stream_header + zlib.crc32(stream_header).to_bytes(4, "little")
        + stream_table + zlib.crc32(stream_table).to_bytes(4, "little")
    )
    return OwnAudio(
        "tta", rate, prefix, ((b"", offset, audio_end),), start_frame - first_frame * frame_frames, length - start_frame
    )
