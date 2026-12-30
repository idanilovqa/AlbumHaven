"""Tiny WavPack (.wv), TTA (.tta), OGG Vorbis, Opus and AAC (.m4a) tracks made at test time with FFmpeg:
synthetic tones, no private media. FFmpeg writes neither Monkey's Audio (.ape) nor DSF (.dsf): those are
synthetic headers (`write_header_track`), which is all a scan reads of them. Nor does it write DSD WavPack: that
stream is laid out by hand (`write_dsd_wavpack`) and decoded by FFmpeg.

FFmpeg tags WavPack and TTA with APEv2, as the owner's test album was tagged (owner decision 2026-12-11)."""

from __future__ import annotations

import struct
from dataclasses import dataclass
import subprocess
from pathlib import Path

from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags, resolve_ffmpeg_executable

ENCODERS = {".wv": "wavpack", ".tta": "tta", ".ogg": "libvorbis", ".opus": "libopus", ".m4a": "aac"}


def write_tagged_track(path: Path, *, seconds: int, tags: dict[str, str], frequency: int = 440,
                       encoder: str | None = None, sample_rate: int = 44100, encoder_args: tuple[str, ...] = ()) -> Path:
    ffmpeg = resolve_ffmpeg_executable()
    assert ffmpeg, "the WavPack and TTA tests need ffmpeg"
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata = [argument for key, value in tags.items() for argument in ("-metadata", f"{key}={value}")]
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", f"sine=frequency={frequency}:duration={seconds}:sample_rate={sample_rate}", "-ac", "2",
         "-c:a", encoder or ENCODERS[path.suffix], *encoder_args, *metadata, str(path)],
        check=True, capture_output=True, timeout=60, creationflags=hidden_subprocess_creation_flags(),
    )
    return path


LOSSLESS_ALBUM = ["01 - WavPack One.wv", "02 - WavPack Two.wv", "03 - TTA Three.tta", "04 - TTA Four.tta"]
# Owner 2026-12-08 (STREAM-LOSSY-ORIGINAL-01): OGG, Opus and AAC play in their original quality in the browser.
# Its Opus track is Opus in an Ogg file (a .opus file is indexed too, since LIBRARY_AUDIO_EXTENSIONS has it).
LOSSY_ALBUM = ["01 - Vorbis One.ogg", "02 - Opus Two.ogg", "03 - AAC Three.m4a"]
LOSSY_ENCODERS = {"02 - Opus Two.ogg": "libopus"}


def write_lossless_album(folder: Path, *, artist: str, album: str, year: int, seconds: int = 2,
                         names: list[str] = LOSSLESS_ALBUM, encoders: dict[str, str] | None = None) -> list[Path]:
    """One album of `names` (by default tracks 1-2 WavPack and 3-4 TTA), each `seconds` long. An .ape or .dsf
    name is a synthetic header (`write_header_track`)."""
    paths = []
    for number, name in enumerate(names, start=1):
        tags = {"artist": artist, "album_artist": artist, "album": album, "date": str(year),
                "title": Path(name).stem.partition(" - ")[2], "track": f"{number}/{len(names)}"}
        if Path(name).suffix.casefold() in (".ape", ".dsf"):
            paths.append(write_header_track(folder / name, seconds=seconds, tags=tags))
        else:
            paths.append(write_tagged_track(folder / name, seconds=seconds, frequency=330 + 110 * number, tags=tags,
                                            encoder=(encoders or {}).get(name)))
    return paths


_APE_SAMPLE_RATE = 44_100
# Monkey's Audio 3.99's frame: 73728 * 4 blocks (one block is one sample of every channel).
_APE_BLOCKS_PER_FRAME = 73_728 * 4
DSD64 = 2_822_400
_DSF_BLOCK = 4096


def ape_header(seconds: int) -> bytes:
    """A 76-byte Monkey's Audio 3.99 descriptor and header for `seconds` of 16-bit stereo at 44.1 kHz, then
    4 KiB of zeros where its frames would start."""
    blocks = seconds * _APE_SAMPLE_RATE
    total_frames = -(-blocks // _APE_BLOCKS_PER_FRAME)
    final_frame_blocks = blocks % _APE_BLOCKS_PER_FRAME or _APE_BLOCKS_PER_FRAME
    head = bytearray(76)
    head[0:4] = b"MAC "
    head[4:6] = struct.pack("<H", 3990)
    head[56:76] = struct.pack("<IIIHHI", _APE_BLOCKS_PER_FRAME, final_frame_blocks, total_frames, 16, 2,
                              _APE_SAMPLE_RATE)
    return bytes(head) + bytes(4096)


def dsf_audio(seconds: int, *, whole: bool = False) -> bytes:
    """A DSF file's DSD, fmt and data chunks for `seconds` of stereo DSD64, with no metadata chunk. Its data
    chunk holds one block of silence per channel: the length is the fmt chunk's sample count over its rate.
    ``whole``: every block of its length, so it decodes as long as it says."""
    blocks = -(-DSD64 * seconds // 8 // _DSF_BLOCK) if whole else 1
    data = b"\x69" * (_DSF_BLOCK * 2 * blocks)
    fmt = struct.pack("<4sQIIIIIIQII", b"fmt ", 52, 1, 0, 2, 2, DSD64, 1, DSD64 * seconds, _DSF_BLOCK, 0)
    body = fmt + struct.pack("<4sQ", b"data", 12 + len(data)) + data
    return struct.pack("<4sQQQ", b"DSD ", 28, 28 + len(body), 0) + body


def write_header_track(path: Path, *, seconds: int, tags: dict[str, str]) -> Path:
    """A synthetic .ape (APEv2 tag) or .dsf (ID3v2 chunk) track, tagged with `write_tagged_track`'s names."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.casefold() == ".ape":
        from mutagen.apev2 import APEv2

        path.write_bytes(ape_header(seconds))
        ape = APEv2()
        for key, value in tags.items():
            ape[{"artist": "Artist", "album_artist": "Album Artist", "album": "Album", "date": "Year",
                 "title": "Title", "track": "Track", "genre": "Genre"}[key]] = value
        ape.save(path)
        return path
    from mutagen import id3
    from mutagen.dsf import DSF

    path.write_bytes(dsf_audio(seconds))
    dsf = DSF(path)
    dsf.add_tags()
    frames = {"artist": id3.TPE1, "album_artist": id3.TPE2, "album": id3.TALB, "date": id3.TDRC,
              "title": id3.TIT2, "track": id3.TRCK, "genre": id3.TCON}
    for key, value in tags.items():
        dsf.tags.add(frames[key](text=value))
    dsf.save()
    return path


# A disc image wrapping a WavPack stream (an ".iso.wv" rip): zeros, an ISO 9660 volume descriptor at
# 32768, and the stream from byte 51200. Synthetic, laid out like measured real images.
ISO_WAVPACK_OFFSET = 51200


def wrap_in_iso_image(stream: Path, image: Path) -> Path:
    head = bytearray(ISO_WAVPACK_OFFSET)
    head[32768:32774] = b"\x01CD001"
    image.write_bytes(bytes(head) + stream.read_bytes())
    return image

# A WavPack DSD stream (DSD64: 2,822,400 bits/s per channel, stereo), laid out as the WavPack format stores DSD
# uncompressed: per block a sample rate sub-block (the byte rate, bits / 8) and a DSD sub-block (rate shift 0, mode 0,
# then the channels' bytes interleaved, most significant bit first). Synthetic: a 1102.5 Hz tone through a second-order
# sigma-delta modulator, one period (2,560 bits) of its settled output repeated, so it is made in well under a second.
DSD_TONE_HZ = 1102.5
_DSD_BYTE_RATE = 352800


def _dsd_tone_period() -> bytes:
    import math

    rate, period = _DSD_BYTE_RATE * 8, 2560
    first = second = 0.0
    out = 1.0
    bits = bytearray(period // 8)
    for index in range(period * 40):
        sample = 0.5 * math.sin(2 * math.pi * DSD_TONE_HZ * index / rate)
        first += sample - out
        second += first - out
        out = 1.0 if second >= 0 else -1.0
        if index >= period * 39 and out > 0:
            bit = index - period * 39
            bits[bit >> 3] |= 0x80 >> (bit & 7)
    return bytes(bits)


def _wavpack_sub_block(ident: int, data: bytes) -> bytes:
    words = (len(data) + 1) // 2
    flags = (0x40 if len(data) & 1 else 0) | (0x80 if words > 255 else 0)
    size = words.to_bytes(3, "little") if words > 255 else bytes([words])
    return bytes([ident | flags]) + size + data + (b"\0" if len(data) & 1 else b"")


def write_dsd_wavpack(path: Path, *, seconds: int) -> Path:
    period = _dsd_tone_period()
    total = _DSD_BYTE_RATE * seconds
    channel = (period * (total // len(period) + 1))[:total]
    blocks = bytearray()
    for start in range(0, total, _DSD_BYTE_RATE // 8):
        chunk = channel[start:start + _DSD_BYTE_RATE // 8]
        interleaved = bytes(byte for pair in zip(chunk, chunk) for byte in pair)
        crc = 0xFFFFFFFF
        for byte in interleaved:
            crc = (crc * 3 + byte) & 0xFFFFFFFF
        body = (_wavpack_sub_block(0x27, _DSD_BYTE_RATE.to_bytes(3, "little"))
                + _wavpack_sub_block(0x0E, bytes([0, 0]) + interleaved))
        # DSD, a sample rate of its own (rate index 15), and each block its stereo pair's first and last.
        flags = 0x80000000 | (0xF << 23) | 0x800 | 0x1000
        blocks += b"wvpk" + struct.pack("<IHBBIIIII", 24 + len(body), 0x410, 0, 0, total, start, len(chunk), flags, crc)
        blocks += body
    path.write_bytes(bytes(blocks))
    return path


def decodes_cleanly(path: Path) -> float:
    """The seconds of audio FFmpeg decodes from `path`, read as playback names it, its cover left out;
    fails on any decode error."""
    from music_app.services.playback_own_lossless import ffmpeg_input_arguments

    ffmpeg = resolve_ffmpeg_executable()
    report = subprocess.run(
        [ffmpeg, "-hide_banner", "-v", "error", "-stats", *ffmpeg_input_arguments(path), "-vn", "-f", "null", "-"],
        check=False, capture_output=True, timeout=60, creationflags=hidden_subprocess_creation_flags(),
    )
    errors = [line for line in report.stderr.decode(errors="replace").splitlines()
              if line.strip() and not line.startswith(("size=", "frame=")) and "time=" not in line]
    assert report.returncode == 0 and not errors, errors
    stats = report.stderr.decode(errors="replace").rsplit("time=", 1)[1].split()[0]
    hours, minutes, seconds = stats.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


# An Alcohol 120% CD image: an .mds table of contents (laid out as music_app/services/cd_image.py reads it) and an
# .mdf of raw CD-DA sectors. Synthetic: each audio track a tone, each data track zeros.
@dataclass(frozen=True)
class ImageTrack:
    sectors: int
    audio: bool = True
    session: int = 1


def mds_bytes(tracks: list[ImageTrack], *, sector_size: int = 2352, first_sector: int = 0) -> bytes:
    """The .mds describing ``tracks`` stored back to back in the .mdf from byte 0, the first at ``first_sector``."""
    sessions = sorted({track.session for track in tracks})
    header = bytearray(88)
    header[0:16] = b"MEDIA DESCRIPTOR"
    header[16:18] = b"\x01\x05"
    struct.pack_into("<H", header, 20, len(sessions))
    struct.pack_into("<I", header, 80, 88)
    sessions_offset = 88
    blocks_offset = sessions_offset + 24 * len(sessions)
    extras_offset = blocks_offset + 80 * len(tracks)
    session_blocks, track_blocks, extras = b"", b"", b""
    start, number = first_sector, 0
    for session in sessions:
        own = [track for track in tracks if track.session == session]
        first_number, first_block = number + 1, blocks_offset + 80 * number
        for track in own:
            number += 1
            track_blocks += struct.pack(
                "<BBBBBBBBBBBBIH18xIQII24x", 0xA9 if track.audio else 0xAA, 8 if sector_size == 2448 else 0,
                0x10 if track.audio else 0x14, 0, number, 0, 0, 0, 0, 0, 0, 0,
                extras_offset + 8 * (number - 1), sector_size, start, (start - first_sector) * sector_size, 1, 0)
            extras += struct.pack("<II", 0, track.sectors)
            start += track.sectors
        session_blocks += struct.pack("<iiHBBHHII", -150, start, session, len(own), 0, first_number, number, 0,
                                      first_block)
    return bytes(header) + session_blocks + track_blocks + extras


def write_cd_image(folder: Path, stem: str, tracks: list[ImageTrack], *, sector_size: int = 2352,
                   first_sector: int = 0, descriptor: bool = True) -> Path:
    """``stem``.mdf (and ``stem``.mds unless ``descriptor`` is False) in ``folder``; returns the .mdf."""
    import math

    folder.mkdir(parents=True, exist_ok=True)
    sectors = []
    for number, track in enumerate(tracks, start=1):
        if not track.audio:
            sectors.append(bytes(sector_size * track.sectors))
            continue
        samples = 588 * track.sectors
        tone = b"".join(struct.pack("<hh", value, value) for value in (
            round(6000 * math.sin(2 * math.pi * (220 * number) * index / 44100)) for index in range(samples)))
        sectors.append(b"".join(tone[at:at + 2352] + bytes(sector_size - 2352) for at in range(0, len(tone), 2352)))
    image = folder / f"{stem}.mdf"
    image.write_bytes(b"".join(sectors))
    if descriptor:
        (folder / f"{stem}.mds").write_bytes(mds_bytes(tracks, sector_size=sector_size, first_sector=first_sector))
    return image
