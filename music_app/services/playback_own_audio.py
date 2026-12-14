"""Where a lossy file's own audio starts for a stream: Opus and Vorbis in Ogg, AAC in MP4.

Owner decision (2026-12-08): OGG, Opus and AAC stream as their original bytes at the top step when
the client decodes their codec. A stream from a later sample is a byte seek: the client decodes from
a packet before it and keeps the declared samples, exactly as it does for MP3 and FLAC.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
import struct
from typing import BinaryIO

_OGG_CAPTURE = b"OggS"
_OGG_HEADER_BYTES = 27
_OGG_MAX_PAGE_BYTES = _OGG_HEADER_BYTES + 255 + 255 * 255
_OGG_CONTINUED = 0x01
_OPUS_RATE = 48_000
# RFC 7845 section 4.6: decode at least 80 ms before a seek target so the decoder converges.
_OPUS_PREROLL = 3_840
_SEEK_BLOCK_BYTES = 256 * 1024
_AAC_FRAME = 1024
# An AAC frame overlaps the one before it: two frames before the target decode it whole.
_AAC_PREROLL_FRAMES = 2
_AAC_LC = 2
_AAC_RATES = (96_000, 88_200, 64_000, 48_000, 44_100, 32_000, 24_000, 22_050, 16_000, 12_000, 11_025, 8_000, 7_350)
_MAX_MOOV_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class OwnAudio:
    """The bytes of a stream from `start_frame`: `prefix`, then `pieces` (header bytes, file range)."""

    codec: str
    sample_rate: int
    prefix: bytes
    pieces: Sequence[tuple[bytes, int, int]]
    skip_frames: int
    total_frames: int


def read_own_audio(path: Path, codec: str, start_frame: int) -> OwnAudio | None:
    """The stream of `path` from `start_frame` in its own codec, or None when it cannot be described."""
    try:
        with path.open("rb") as source:
            size = source.seek(0, 2)
            if codec in ("opus", "vorbis"):
                return _read_ogg(source, size, codec, start_frame)
            if codec == "aac":
                return _read_mp4_aac(source, size, start_frame)
    except (OSError, ValueError, IndexError):
        return None
    return None


# Ogg (RFC 3533) ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Page:
    offset: int
    flags: int
    granule: int
    serial: int
    lacing: bytes
    body: int
    end: int


def _parse_page(data: bytes, index: int, base: int) -> _Page | None:
    """The page whose capture pattern is at `data[index]`, when all of it lies in `data`."""
    if data[index:index + 4] != _OGG_CAPTURE or index + _OGG_HEADER_BYTES > len(data) or data[index + 4] != 0:
        return None
    count = data[index + 26]
    lacing = data[index + _OGG_HEADER_BYTES:index + _OGG_HEADER_BYTES + count]
    body = index + _OGG_HEADER_BYTES + count
    end = body + sum(lacing)
    if len(lacing) != count or end > len(data):
        return None
    return _Page(
        offset=base + index,
        flags=data[index + 5],
        granule=int.from_bytes(data[index + 6:index + 14], "little", signed=True),
        serial=int.from_bytes(data[index + 14:index + 18], "little"),
        lacing=lacing,
        body=base + body,
        end=base + end,
    )


def _pages_in(data: bytes, base: int, size: int) -> list[_Page]:
    """The whole pages of a block read at `base`, from its first page that a next page confirms."""
    index = data.find(_OGG_CAPTURE)
    while index >= 0:
        page = _parse_page(data, index, base)
        if page is not None and (page.end == size or data[page.end - base:page.end - base + 4] == _OGG_CAPTURE):
            break
        index = data.find(_OGG_CAPTURE, index + 1)
    pages: list[_Page] = []
    while index >= 0:
        page = _parse_page(data, index, base)
        if page is None:
            break
        pages.append(page)
        index = page.end - base
    return pages


def _packet_starts(page: _Page) -> list[int]:
    """Body offsets of the packets that start on the page."""
    starts: list[int] = []
    cursor = 0
    new_packet = not page.flags & _OGG_CONTINUED
    for value in page.lacing:
        if new_packet:
            starts.append(cursor)
        cursor += value
        new_packet = value < 255
    return starts


def _read_block(source: BinaryIO, offset: int, length: int) -> bytes:
    source.seek(offset)
    return source.read(length)


@dataclass(frozen=True)
class _OggStream:
    codec: str
    sample_rate: int
    channels: int
    serial: int
    # The header pages, sent before any audio page.
    headers: bytes
    # Granule positions count from here: the Opus pre-skip; zero for Vorbis.
    granule_offset: int
    vorbis_blocksizes: tuple[int, int] = (0, 0)
    vorbis_long_modes: tuple[bool, ...] = ()


def _read_ogg_headers(source: BinaryIO, size: int, codec: str) -> _OggStream | None:
    data = _read_block(source, 0, min(size, _SEEK_BLOCK_BYTES))
    packets: list[bytearray] = [bytearray()]
    wanted = 2 if codec == "opus" else 3
    serial = None
    for page in _pages_in(data, 0, size):
        if page.offset != 0 and serial is None:
            return None
        serial = page.serial if serial is None else serial
        if page.serial != serial:
            return None
        cursor = page.body
        for value in page.lacing:
            packets[-1] += data[cursor:cursor + value]
            cursor += value
            if value < 255:
                packets.append(bytearray())
        if len(packets) > wanted:
            # Audio starts on a fresh page after the last header (RFC 7845 section 3, Vorbis I 4.3.1).
            if len(packets) != wanted + 1 or packets[-1]:
                return None
            return _ogg_stream(codec, serial, bytes(data[:page.end]), [bytes(packet) for packet in packets[:wanted]])
    return None


def _ogg_stream(codec: str, serial: int, headers: bytes, packets: list[bytes]) -> _OggStream | None:
    identification = packets[0]
    if codec == "opus":
        if not identification.startswith(b"OpusHead") or len(identification) < 19:
            return None
        return _OggStream(
            codec=codec,
            sample_rate=_OPUS_RATE,
            channels=identification[9],
            serial=serial,
            headers=headers,
            granule_offset=int.from_bytes(identification[10:12], "little"),
        )
    if not identification.startswith(b"\x01vorbis") or len(identification) < 30:
        return None
    modes = _vorbis_long_modes(packets[2])
    if modes is None:
        return None
    return _OggStream(
        codec=codec,
        sample_rate=int.from_bytes(identification[12:16], "little"),
        channels=identification[11],
        serial=serial,
        headers=headers,
        granule_offset=0,
        vorbis_blocksizes=(1 << (identification[28] & 0x0F), 1 << (identification[28] >> 4)),
        vorbis_long_modes=modes,
    )


def _vorbis_long_modes(setup: bytes) -> tuple[bool, ...] | None:
    """Each mode's block flag, read backwards from the setup header's framing bit (as FFmpeg does):
    the modes close the header and each is a flag, two zero 16-bit fields and an 8-bit mapping."""
    if not setup.startswith(b"\x05vorbis"):
        return None
    end = len(setup.rstrip(b"\x00"))
    if not end:
        return None
    framing = (end - 1) * 8 + setup[end - 1].bit_length() - 1

    def bits(start: int, width: int) -> int:
        value = 0
        for index in range(width):
            position = start + index
            value |= ((setup[position >> 3] >> (position & 7)) & 1) << index
        return value

    flags: list[bool] = []
    count = None
    position = framing
    while position - 41 - 6 >= 7 * 8:
        if bits(position - 40, 16) or bits(position - 24, 16) or bits(position - 8, 8) > 63:
            break
        flags.append(bool(bits(position - 41, 1)))
        position -= 41
        if bits(position - 6, 6) + 1 == len(flags):
            count = len(flags)
    if count is None:
        return None
    return tuple(reversed(flags[:count]))


def _vorbis_blocksize(stream: _OggStream, first_byte: int) -> int | None:
    modes = stream.vorbis_long_modes
    mode = (first_byte >> 1) & ((1 << (len(modes) - 1).bit_length()) - 1)
    if first_byte & 1 or mode >= len(modes):
        return None
    return stream.vorbis_blocksizes[modes[mode]]


def _last_page(source: BinaryIO, size: int) -> _Page | None:
    base = max(0, size - _OGG_MAX_PAGE_BYTES)
    data = _read_block(source, base, size - base)
    index = data.rfind(_OGG_CAPTURE)
    while index >= 0:
        page = _parse_page(data, index, base)
        if page is not None and page.end == size:
            return page
        index = data.rfind(_OGG_CAPTURE, 0, index)
    return None


def _read_ogg(source: BinaryIO, size: int, codec: str, start_frame: int) -> OwnAudio | None:
    stream = _read_ogg_headers(source, size, codec)
    last = _last_page(source, size)
    if stream is None or last is None or last.serial != stream.serial or not 1 <= stream.channels <= 2:
        return None
    total = last.granule - stream.granule_offset
    if not 0 <= start_frame < total:
        return None
    if start_frame == 0:
        return OwnAudio(codec, stream.sample_rate, b"", ((b"", 0, size),), 0, total)
    found = _ogg_seek(source, size, stream, start_frame)
    if found is None:
        return None
    offset, first_sample = found
    return OwnAudio(
        codec,
        stream.sample_rate,
        stream.headers,
        ((b"", offset, size),),
        start_frame - first_sample,
        total - start_frame,
    )


def _ogg_seek(source: BinaryIO, size: int, stream: _OggStream, target: int) -> tuple[int, int] | None:
    """(first byte, first sample the client decodes) of the last page that starts a packet early
    enough to decode `target` whole. Pages are found by bisection, so a seek reads a few blocks."""
    preroll = _OPUS_PREROLL if stream.codec == "opus" else stream.vorbis_blocksizes[1]
    goal = target - preroll
    low, high = len(stream.headers), size
    while high - low > _SEEK_BLOCK_BYTES:
        middle = (low + high) // 2
        pages = [page for page in _pages_in(_read_block(source, middle, _SEEK_BLOCK_BYTES), middle, size)
                 if page.granule >= 0]
        if pages and pages[0].granule - stream.granule_offset < goal:
            low = pages[0].offset
        else:
            high = middle
    data = _read_block(source, low, high - low + _OGG_MAX_PAGE_BYTES)
    pages = _pages_in(data, low, size)
    best = None
    for previous, page in zip(pages, pages[1:]):
        if page.serial != stream.serial or page.flags & _OGG_CONTINUED or previous.granule < 0:
            continue
        first = _first_decoded_sample(data, low, stream, previous, page)
        if first is None:
            continue
        if first > (target if stream.codec == "vorbis" else goal):
            break
        best = (page.offset, first)
    if best is None and low == len(stream.headers):
        # The target lies in the first page: decode from the stream's first audio.
        return low, 0
    return best


def _first_decoded_sample(data: bytes, base: int, stream: _OggStream, previous: _Page, page: _Page) -> int | None:
    """The sample the client's first decoded output holds when decoding starts at `page`.

    Opus: the decoder drops the pre-skip from its first output, so it starts at the previous page's
    granule less nothing (granule minus pre-skip, plus the pre-skip dropped). Vorbis: the first
    packet only primes the decoder; output starts halfway into its overlap with the packet before.
    """
    if stream.codec == "opus":
        return previous.granule
    starts = _packet_starts(previous)
    if not starts or not page.lacing:
        return None
    before = _vorbis_blocksize(stream, data[previous.body - base + starts[-1]])
    first = _vorbis_blocksize(stream, data[page.body - base])
    if before is None or first is None:
        return None
    return previous.granule + before // 4 + first // 4


# AAC in MP4 (ISO/IEC 14496-12, -14) --------------------------------------------------------------


def _boxes(data: bytes, start: int, end: int):
    position = start
    while position + 8 <= end:
        size = int.from_bytes(data[position:position + 4], "big")
        kind = bytes(data[position + 4:position + 8])
        header = 8
        if size == 1:
            size = int.from_bytes(data[position + 8:position + 16], "big")
            header = 16
        elif size == 0:
            size = end - position
        if size < header or position + size > end:
            return
        yield kind, position + header, position + size
        position += size


def _child(data: bytes, span: tuple[int, int] | None, *path: bytes) -> tuple[int, int] | None:
    for kind in path:
        if span is None:
            return None
        span = next(((start, end) for box, start, end in _boxes(data, *span) if box == kind), None)
    return span


def _read_moov(source: BinaryIO, size: int) -> bytes | None:
    position = 0
    while position + 8 <= size:
        header = _read_block(source, position, 16)
        box_size = int.from_bytes(header[:4], "big")
        kind = header[4:8]
        if box_size == 1:
            box_size = int.from_bytes(header[8:16], "big")
        elif box_size == 0:
            box_size = size - position
        if box_size < 8:
            return None
        if kind == b"moov":
            return _read_block(source, position, box_size) if box_size <= _MAX_MOOV_BYTES else None
        position += box_size
    return None


def _full_box(data: bytes, span: tuple[int, int]) -> tuple[int, int]:
    """(version, first byte after the version and flags)."""
    return data[span[0]], span[0] + 4


def _u32(data: bytes, position: int) -> int:
    return int.from_bytes(data[position:position + 4], "big")


def _descriptor(data: bytes, position: int) -> tuple[int, int, int]:
    """(tag, body start, body end) of an MPEG-4 descriptor."""
    tag = data[position]
    position += 1
    length = 0
    for _ in range(4):
        byte = data[position]
        position += 1
        length = (length << 7) | (byte & 0x7F)
        if not byte & 0x80:
            break
    return tag, position, position + length


def _audio_specific_config(data: bytes, esds: tuple[int, int]) -> bytes | None:
    _version, position = _full_box(data, esds)
    tag, position, _end = _descriptor(data, position)
    if tag != 0x03:
        return None
    flags = data[position + 2]
    position += 3
    if flags & 0x80:
        position += 2
    if flags & 0x40:
        position += 1 + data[position]
    if flags & 0x20:
        position += 2
    tag, position, _end = _descriptor(data, position)
    if tag != 0x04 or data[position] != 0x40:
        return None
    tag, position, end = _descriptor(data, position + 13)
    return bytes(data[position:end]) if tag == 0x05 else None


def _adts_header(profile: int, rate_index: int, channels: int, frame_bytes: int) -> bytes:
    length = frame_bytes + 7
    return bytes((
        0xFF,
        0xF1,
        ((profile - 1) << 6) | (rate_index << 2) | (channels >> 2),
        ((channels & 3) << 6) | (length >> 11),
        (length >> 3) & 0xFF,
        ((length & 7) << 5) | 0x1F,
        0xFC,
    ))


class _AdtsFrames(Sequence):
    """The frames from `first` on, each as (its ADTS header, file range), made as they are sent."""

    def __init__(self, header: tuple[int, int, int], offsets: list[int], sizes: list[int], first: int) -> None:
        self._header = header
        self._offsets = offsets
        self._sizes = sizes
        self._first = first

    def __len__(self) -> int:
        return len(self._sizes) - self._first

    def __getitem__(self, index):  # type: ignore[override]
        if isinstance(index, slice):
            return [self[position] for position in range(*index.indices(len(self)))]
        if not 0 <= index < len(self):
            raise IndexError(index)
        frame = self._first + index
        start = self._offsets[frame]
        return _adts_header(*self._header, self._sizes[frame]), start, start + self._sizes[frame]


def _sound_track(data: bytes, moov: tuple[int, int]):
    for kind, start, end in _boxes(data, *moov):
        if kind == b"trak" and data[slice(*(_child(data, (start, end), b"mdia", b"hdlr") or (0, 0)))][8:12] == b"soun":
            return start, end
    return None


def _read_mp4_aac(source: BinaryIO, size: int, start_frame: int) -> OwnAudio | None:
    data = _read_moov(source, size)
    if data is None:
        return None
    moov = (8, len(data))
    if _child(data, moov, b"mvex") is not None:
        return None
    trak = _sound_track(data, moov)
    if trak is None:
        return None
    mvhd = _child(data, moov, b"mvhd")
    mdhd = _child(data, trak, b"mdia", b"mdhd")
    stbl = _child(data, trak, b"mdia", b"minf", b"stbl")
    if mvhd is None or mdhd is None or stbl is None:
        return None
    version, position = _full_box(data, mvhd)
    movie_scale = _u32(data, position + (16 if version else 8))
    version, position = _full_box(data, mdhd)
    media_scale = _u32(data, position + (16 if version else 8))
    media_duration = int.from_bytes(
        data[position + 20:position + 28] if version else data[position + 12:position + 16], "big"
    )

    stsd = _child(data, stbl, b"stsd")
    if stsd is None:
        return None
    entry = next(iter(_boxes(data, stsd[0] + 8, stsd[1])), None)
    if entry is None or entry[0] != b"mp4a":
        return None
    sound_version = int.from_bytes(data[entry[1] + 8:entry[1] + 10], "big")
    children = entry[1] + 28 + {0: 0, 1: 16, 2: 36}.get(sound_version, 0)
    esds = _child(data, (children, entry[2]), b"esds")
    config = _audio_specific_config(data, esds) if esds else None
    if config is None or len(config) < 2:
        return None
    profile = config[0] >> 3
    rate_index = ((config[0] & 7) << 1) | (config[1] >> 7)
    channels = (config[1] >> 3) & 0x0F
    if profile != _AAC_LC or rate_index >= len(_AAC_RATES) or channels not in (1, 2):
        return None
    sample_rate = _AAC_RATES[rate_index]
    if media_scale != sample_rate:
        return None

    priming, segment = _edit(data, trak, movie_scale, media_scale)
    offsets, sizes = _sample_layout(data, stbl)
    if offsets is None or not sizes:
        return None
    total = media_duration - priming
    if segment is not None:
        total = min(total, segment)
    total = min(total, len(sizes) * _AAC_FRAME - priming)
    if not 0 <= start_frame < total:
        return None
    if max(offset + frame for offset, frame in zip(offsets, sizes)) > size:
        return None
    decoded = start_frame + priming
    first = max(0, decoded // _AAC_FRAME - _AAC_PREROLL_FRAMES)
    return OwnAudio(
        "aac",
        sample_rate,
        b"",
        _AdtsFrames((profile, rate_index, channels), offsets, sizes, first),
        decoded - first * _AAC_FRAME,
        total - start_frame,
    )


def _edit(data: bytes, trak: tuple[int, int], movie_scale: int, media_scale: int) -> tuple[int, int | None]:
    """(encoder priming in samples, playable length in samples or None) from the edit list."""
    elst = _child(data, trak, b"edts", b"elst")
    if elst is None:
        return 0, None
    version, position = _full_box(data, elst)
    count = _u32(data, position)
    position += 4
    width = 8 if version else 4
    edits = []
    for _ in range(count):
        duration = int.from_bytes(data[position:position + width], "big")
        media_time = int.from_bytes(data[position + width:position + 2 * width], "big", signed=True)
        position += 2 * width + 4
        if media_time != -1:
            edits.append((duration, media_time))
    if len(edits) != 1:
        if edits:
            raise ValueError("more than one edit")
        return 0, None
    duration, media_time = edits[0]
    if not movie_scale:
        return media_time, None
    return media_time, (duration * media_scale // movie_scale) if duration else None


def _sample_layout(data: bytes, stbl: tuple[int, int]) -> tuple[list[int] | None, list[int]]:
    stsz = _child(data, stbl, b"stsz")
    stsc = _child(data, stbl, b"stsc")
    stco = _child(data, stbl, b"stco")
    co64 = _child(data, stbl, b"co64")
    stts = _child(data, stbl, b"stts")
    if stsz is None or stsc is None or (stco or co64) is None or stts is None:
        return None, []
    _version, position = _full_box(data, stts)
    entries = [
        (_u32(data, position + 4 + 8 * index), _u32(data, position + 8 + 8 * index))
        for index in range(_u32(data, position))
    ]
    # Every frame but the last holds 1024 samples, so a sample's frame is its decoded position.
    if any(delta != _AAC_FRAME for _count, delta in entries[:-1]) or (
        entries and entries[-1][0] > 1 and entries[-1][1] != _AAC_FRAME
    ):
        return None, []
    _version, position = _full_box(data, stsz)
    constant = _u32(data, position)
    count = _u32(data, position + 4)
    sizes = [constant] * count if constant else list(struct.unpack_from(f">{count}I", data, position + 8))
    _version, position = _full_box(data, stco or co64)
    width = 4 if stco else 8
    chunks = struct.unpack_from(f">{_u32(data, position)}{'I' if stco else 'Q'}", data, position + 4)
    _version, position = _full_box(data, stsc)
    runs = [
        (_u32(data, position + 4 + 12 * index), _u32(data, position + 8 + 12 * index))
        for index in range(_u32(data, position))
    ]
    offsets: list[int] = []
    for run, (first_chunk, per_chunk) in enumerate(runs):
        last_chunk = runs[run + 1][0] - 1 if run + 1 < len(runs) else len(chunks)
        for chunk in range(first_chunk - 1, last_chunk):
            offset = chunks[chunk]
            for frame in sizes[len(offsets):min(count, len(offsets) + per_chunk)]:
                offsets.append(offset)
                offset += frame
    if len(offsets) != count:
        return None, []
    return offsets, sizes
