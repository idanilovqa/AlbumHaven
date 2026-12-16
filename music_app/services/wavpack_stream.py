"""A WavPack file's length when mutagen cannot read its stream: a sample rate outside WavPack's table.

Mutagen indexes WavPack's fifteen standard rates by the header's rate field; the sixteenth value (15) means
"stored in the block's sample-rate metadata", which DSD images (an SACD rip kept as one ``.iso.wv``) and other
non-standard rates use. Mutagen then fails, and the file had no duration, so its CUE sheet could not end its
last track. This reads the first block's header and that metadata, by the WavPack 5 block format, from the
handle the tag read already opened.
"""
from __future__ import annotations

import struct
from typing import BinaryIO

_HEADER = struct.Struct("<4sIHBBIIIII")
_RATES = (6000, 8000, 9600, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000, 192000)
_CUSTOM_RATE = 15
_ID_SAMPLE_RATE = 0x27
_ID_LARGE = 0x80
_ID_ODD_SIZE = 0x40
_ID_FUNCTION = 0x3F
_UNKNOWN_SAMPLES = 0xFFFFFFFF
# Blocks walked to count the samples of a file that does not store its total (a streamed encode).
_BLOCK_LIMIT = 1_000_000


def _read_header(handle: BinaryIO) -> tuple | None:
    raw = handle.read(_HEADER.size)
    if len(raw) != _HEADER.size or not raw.startswith(b"wvpk"):
        return None
    return _HEADER.unpack(raw)


def _custom_rate(metadata: bytes) -> int | None:
    """The block's sample-rate metadata (its ID_SAMPLE_RATE sub-block), in Hz."""
    position = 0
    while position + 2 <= len(metadata):
        block_id = metadata[position]
        size = metadata[position + 1] * 2
        position += 2
        if block_id & _ID_LARGE:
            if position + 2 > len(metadata):
                return None
            size += (metadata[position] << 9) + (metadata[position + 1] << 17)
            position += 2
        data = metadata[position:position + size - (1 if block_id & _ID_ODD_SIZE else 0)]
        if block_id & _ID_FUNCTION == _ID_SAMPLE_RATE & _ID_FUNCTION and len(data) >= 3:
            return int.from_bytes(data[:3], "little") or None
        position += size
    return None


def wavpack_length(handle: BinaryIO) -> float | None:
    """Seconds of audio in the WavPack file read by ``handle`` (from its start), or None if it is not one."""
    handle.seek(0)
    header = _read_header(handle)
    if header is None:
        return None
    _magic, block_size, _version, _track, _index, total, block_index, block_samples, flags, _crc = header
    rate_index = (flags >> 23) & 0xF
    if rate_index == _CUSTOM_RATE:
        rate = _custom_rate(handle.read(max(0, block_size + 8 - _HEADER.size)))
    else:
        rate = _RATES[rate_index]
    if not rate:
        return None
    if total == _UNKNOWN_SAMPLES or block_index != 0:
        total = block_samples
        handle.seek(block_size + 8)
        for _ in range(_BLOCK_LIMIT):
            following = _read_header(handle)
            if following is None:
                break
            total += following[7]
            handle.seek(following[1] + 8 - _HEADER.size, 1)
    return total / rate
