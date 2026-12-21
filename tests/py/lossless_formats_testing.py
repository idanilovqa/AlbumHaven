"""Tiny WavPack (.wv), TTA (.tta), OGG Vorbis, Opus and AAC (.m4a) tracks made at test time with FFmpeg:
synthetic tones, no private media. FFmpeg writes neither Monkey's Audio (.ape) nor DSF (.dsf): those are
synthetic headers (`write_header_track`), which is all a scan reads of them.

FFmpeg tags WavPack and TTA with APEv2, as the owner's test album was tagged (owner decision 2026-12-11)."""

from __future__ import annotations

import struct
import subprocess
from pathlib import Path

from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags, resolve_ffmpeg_executable

ENCODERS = {".wv": "wavpack", ".tta": "tta", ".ogg": "libvorbis", ".opus": "libopus", ".m4a": "aac"}


def write_tagged_track(path: Path, *, seconds: int, tags: dict[str, str], frequency: int = 440,
                       encoder: str | None = None) -> Path:
    ffmpeg = resolve_ffmpeg_executable()
    assert ffmpeg, "the WavPack and TTA tests need ffmpeg"
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata = [argument for key, value in tags.items() for argument in ("-metadata", f"{key}={value}")]
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", f"sine=frequency={frequency}:duration={seconds}:sample_rate=44100", "-ac", "2",
         "-c:a", encoder or ENCODERS[path.suffix], *metadata, str(path)],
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


def dsf_audio(seconds: int) -> bytes:
    """A DSF file's DSD, fmt and data chunks for `seconds` of stereo DSD64, with no metadata chunk. Its data
    chunk holds one block of silence per channel: the length is the fmt chunk's sample count over its rate."""
    data = b"\x69" * (_DSF_BLOCK * 2)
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

def decodes_cleanly(path: Path) -> float:
    """The seconds of audio FFmpeg decodes from `path`; fails on any decode error."""
    ffmpeg = resolve_ffmpeg_executable()
    report = subprocess.run(
        [ffmpeg, "-hide_banner", "-v", "error", "-stats", "-i", str(path), "-f", "null", "-"],
        check=False, capture_output=True, timeout=60, creationflags=hidden_subprocess_creation_flags(),
    )
    errors = [line for line in report.stderr.decode(errors="replace").splitlines()
              if line.strip() and not line.startswith(("size=", "frame=")) and "time=" not in line]
    assert report.returncode == 0 and not errors, errors
    stats = report.stderr.decode(errors="replace").rsplit("time=", 1)[1].split()[0]
    hours, minutes, seconds = stats.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
