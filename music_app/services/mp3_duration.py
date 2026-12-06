"""The real length of an MP3 whose header cannot be trusted (LIB-010).

Mutagen reports an MP3's length from its Xing/Info/VBRI header, or estimates it from the first frame's
bitrate when there is none. A VBR file without a header and a file truncated after its header was written
then show a wrong length. Owner decisions (2026-12-05): option A refined as A2 so nothing gets slower (trust a VBR header whose byte
count matches the audio; for a file without a header, sample eight small windows and keep mutagen's
size-based length when every sampled frame shares one bitrate; walk every frame otherwise), and "full
length if full length of data signal is present, otherwise - expected full length with a PF label": a
truncated file keeps its header's full length and is marked incomplete. Called on the scan, watcher and save re-read paths only; never on a request.
"""

from __future__ import annotations

from pathlib import Path
from typing import BinaryIO

from music_app.services.mp3_gapless import parse_mp3_frame_header

_SYNC_SEARCH_BYTES = 64 * 1024
_WALK_CHUNK_BYTES = 1024 * 1024
_RESYNC_BYTES = 4096


def _audio_start(handle: BinaryIO) -> int:
    handle.seek(0)
    header = handle.read(10)
    if len(header) == 10 and header[:3] == b"ID3":
        size = (header[6] << 21) | (header[7] << 14) | (header[8] << 7) | header[9]
        return 10 + size + (10 if header[5] & 0x10 else 0)
    return 0


def _audio_end(handle: BinaryIO, size: int) -> int:
    end = size
    if end >= 128:
        handle.seek(end - 128)
        if handle.read(3) == b"TAG":
            end -= 128
    if end >= 32:
        handle.seek(end - 32)
        footer = handle.read(32)
        if footer[:8] == b"APETAGEX":
            tag_size = int.from_bytes(footer[12:16], "little")
            has_header = bool(int.from_bytes(footer[20:24], "little") & 0x80000000)
            end -= tag_size + (32 if has_header else 0)
    return max(end, 0)


def _first_frame(data: bytes, base: int) -> tuple[int, tuple[int, int, int, int]] | None:
    """Offset (in the file) and header of the first frame followed by another valid frame."""
    for offset in range(len(data) - 4):
        if data[offset] != 0xFF:
            continue
        header = parse_mp3_frame_header(data, offset)
        if header is None:
            continue
        following = offset + header[2]
        if following + 4 <= len(data) and parse_mp3_frame_header(data, following) is None:
            continue
        return base + offset, header
    return None


def _vbr_header_bytes(frame: bytes, version: int) -> tuple[bool, int | None]:
    """Whether the first frame is a Xing/Info/VBRI header, and the audio byte count it records."""
    mono = ((int.from_bytes(frame[:4], "big") >> 6) & 3) == 3
    side_info = (17 if mono else 32) if version == 3 else (9 if mono else 17)
    xing = 4 + side_info
    if frame[xing:xing + 4] in (b"Xing", b"Info"):
        flags = int.from_bytes(frame[xing + 4:xing + 8], "big")
        position = xing + 8 + (4 if flags & 1 else 0)
        if flags & 2:
            return True, int.from_bytes(frame[position:position + 4], "big")
        return True, None
    if frame[36:40] == b"VBRI":
        return True, int.from_bytes(frame[46:50], "big")
    return False, None


def _walk_seconds(handle: BinaryIO, start: int, end: int, skip_first: bool) -> float | None:
    samples = 0
    rate = 0
    position = start
    buffer = b""
    buffer_start = start
    first = True
    while position + 4 <= end:
        if position + 4 > buffer_start + len(buffer):
            handle.seek(position)
            buffer = handle.read(min(_WALK_CHUNK_BYTES, end - position))
            buffer_start = position
            if len(buffer) < 4:
                break
        header = parse_mp3_frame_header(buffer, position - buffer_start)
        if header is None:
            # Junk between frames: look a little further for the next frame, else the audio has ended.
            handle.seek(position + 1)
            window = handle.read(min(_RESYNC_BYTES, max(end - position - 1, 0)))
            found = _first_frame(window, position + 1)
            if found is None:
                break
            position = found[0]
            buffer = b""
            continue
        _version, frame_rate, frame_bytes, frame_samples = header
        if position + frame_bytes > end:
            break  # a frame cut off by truncation holds no complete audio
        if not (first and skip_first):
            samples += frame_samples
            rate = rate or frame_rate
        first = False
        position += frame_bytes
    return samples / rate if rate else None


def header_matches_audio(info: object, source: BinaryIO) -> bool:
    """Whether mutagen's own parse shows a VBR header whose byte count matches the audio after it.

    Reads nothing: mutagen already found the first frame and the Xing/Info/VBRI header and derived its
    bitrate from the header's byte count, and the size is the end offset of the stream mutagen read.
    """
    from mutagen.mp3 import BitrateMode

    if getattr(info, "bitrate_mode", BitrateMode.UNKNOWN) == BitrateMode.UNKNOWN:
        return False  # no Xing/Info/VBRI header
    frame_offset = getattr(info, "frame_offset", None)
    length = float(getattr(info, "length", 0) or 0)
    bitrate = float(getattr(info, "bitrate", 0) or 0)
    if frame_offset is None or length <= 0 or bitrate <= 0:
        return False
    real_bytes = source.seek(0, 2) - frame_offset
    header_bytes = bitrate * length / 8
    # Trailing ID3v1/APEv2 tags and the header frame itself sit inside this tolerance.
    return abs(real_bytes - header_bytes) <= max(8 * 1024, real_bytes / 100)


_SAMPLE_WINDOWS = 8
_MAX_FRAME_BYTES = 1441  # the largest Layer III frame (MPEG-1, 320 kbps, 32 kHz, padded)
_SAMPLE_WINDOW_BYTES = 4096


def _bitrate_index(data: bytes, offset: int) -> int:
    return (int.from_bytes(data[offset:offset + 4], "big") >> 12) & 15


def sample_positions(frame_offset: int, end: int) -> list[int]:
    """Where the CBR sample windows start: evenly spread over the audio, the last one ending at its end."""
    span = max(end - frame_offset - _SAMPLE_WINDOW_BYTES, 0)
    return [frame_offset + span * index // (_SAMPLE_WINDOWS - 1) for index in range(_SAMPLE_WINDOWS)]


def _frames_share_bitrate(source: BinaryIO, frame_offset: int, end: int) -> bool:
    """Whether every frame in eight small windows spread over the audio has one bitrate (about 32 KB read).

    Mutagen's length for a file without a VBR header is computed from its size and that bitrate, so it is
    right for a CBR file, truncated or not. Only a VBR file without a header was wrong; its frames change
    bitrate, so a window that disagrees sends the file to the frame walk.
    """
    expected: int | None = None
    for position in sample_positions(frame_offset, end):
        source.seek(position)
        window = source.read(_SAMPLE_WINDOW_BYTES)
        found = _first_frame(window, 0)
        if found is None:
            return False
        offset = found[0]
        frames = 0
        while offset + 4 <= len(window):
            header = parse_mp3_frame_header(window, offset)
            if header is None:
                break
            index = _bitrate_index(window, offset)
            expected = index if expected is None else expected
            if index != expected:
                return False
            frames += 1
            offset += header[2]
        if frames == 0:
            return False
    return expected is not None


def real_mp3_length(info: object, source: BinaryIO, handle: BinaryIO) -> tuple[float | None, bool, float | None]:
    """(length to store instead of mutagen's or None, incomplete, decoded length of an incomplete file).

    Owner contract (2026-12-05): show the full length when the whole audio signal is present, otherwise the
    expected full length with a Problematic Files label. A header mutagen recognised and that agrees with
    the audio is trusted with no read. Otherwise the first frame (one frame, already cached) shows whether
    there is a Xing/Info/VBRI header. A header that disagrees with the audio is checked frame by frame: when
    the audio is shorter than the header says, the file is incomplete (truncated) and keeps the header's
    full length; when it is complete, its decoded length is stored. A file without a header whose sampled
    frames share one bitrate is CBR and keeps mutagen's size-based length; a file without a header whose
    frames change bitrate (VBR) stores its decoded length.
    """
    if header_matches_audio(info, source):
        return None, False, None
    frame_offset = getattr(info, "frame_offset", None)
    if frame_offset is None:
        return verified_mp3_seconds(handle), False, None
    end = source.seek(0, 2)
    source.seek(frame_offset)
    first = source.read(_MAX_FRAME_BYTES)
    parsed = parse_mp3_frame_header(first, 0)
    if parsed is None:
        return verified_mp3_seconds(handle), False, None
    has_header, header_bytes = _vbr_header_bytes(first, parsed[0])
    if has_header:
        real_bytes = end - frame_offset
        tolerance = max(2 * parsed[2], real_bytes // 100)
        if header_bytes and min(abs(real_bytes - header_bytes), abs(real_bytes - parsed[2] - header_bytes)) <= tolerance:
            return None, False, None
        walked = verified_mp3_seconds(handle)
        header_seconds = float(getattr(info, "length", 0) or 0)
        if walked is not None and walked < header_seconds - 1:
            return None, True, walked
        return walked, False, None
    if _frames_share_bitrate(source, frame_offset, end):
        return None, False, None
    return verified_mp3_seconds(handle), False, None


def verified_mp3_seconds(handle: BinaryIO) -> float | None:
    """The walked length when the header cannot be trusted; None when the header agrees with the file."""
    handle.seek(0, 2)
    size = handle.tell()
    start = _audio_start(handle)
    end = _audio_end(handle, size)
    handle.seek(start)
    found = _first_frame(handle.read(_SYNC_SEARCH_BYTES), start)
    if found is None:
        return None
    frame_start, (version, _rate, frame_bytes, _samples) = found
    handle.seek(frame_start)
    has_vbr_header, header_bytes = _vbr_header_bytes(handle.read(max(frame_bytes, 64)), version)
    if has_vbr_header and header_bytes:
        real_bytes = end - frame_start
        tolerance = max(2 * frame_bytes, real_bytes // 100)
        # Encoders differ on whether the header counts its own frame; either agrees with the file.
        if min(abs(real_bytes - header_bytes), abs(real_bytes - frame_bytes - header_bytes)) <= tolerance:
            return None
    return _walk_seconds(handle, frame_start, end, skip_first=has_vbr_header)


def stored_mp3_length(path: Path) -> tuple[int, bool] | None:
    """(length in whole seconds as read_tags stores it, incomplete) for one MP3, or None if unreadable.

    The one-time LIB-010 correction checks stored lengths with this: the same art-free read, mutagen parse and
    A2 decision as the scan, so a header that agrees with the audio needs no extra read.
    """
    from mutagen.mp3 import MP3

    from music_app.services.art_free_tag_reader import art_free_view

    with open(path, "rb") as handle:
        view = art_free_view(handle, path)
        try:
            if view is None:
                handle.seek(0)
            source = view if view is not None else handle
            info = MP3(source).info
            if not getattr(info, "length", None):
                return None
            walked, incomplete, _decoded = real_mp3_length(info, source, handle)
            return int(walked if walked is not None else info.length), incomplete
        finally:
            if view is not None:
                view.close()
