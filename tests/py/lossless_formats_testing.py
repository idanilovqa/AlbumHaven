"""Tiny WavPack (.wv), TTA (.tta), OGG Vorbis, Opus and AAC (.m4a) tracks made at test time with FFmpeg:
synthetic tones, no private media.

FFmpeg tags WavPack and TTA with APEv2, as the owner's test album was tagged (owner decision 2026-12-11)."""

from __future__ import annotations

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
# The library indexes no .opus file (LIBRARY_AUDIO_EXTENSIONS), so the Opus track is Opus in an Ogg file.
LOSSY_ALBUM = ["01 - Vorbis One.ogg", "02 - Opus Two.ogg", "03 - AAC Three.m4a"]
LOSSY_ENCODERS = {"02 - Opus Two.ogg": "libopus"}


def write_lossless_album(folder: Path, *, artist: str, album: str, year: int, seconds: int = 2,
                         names: list[str] = LOSSLESS_ALBUM, encoders: dict[str, str] | None = None) -> list[Path]:
    """One album of `names` (by default tracks 1-2 WavPack and 3-4 TTA), each `seconds` long."""
    return [
        write_tagged_track(folder / name, seconds=seconds, frequency=330 + 110 * number, tags={
            "artist": artist, "album_artist": artist, "album": album, "date": str(year),
            "title": Path(name).stem.partition(" - ")[2], "track": f"{number}/{len(names)}",
        }, encoder=(encoders or {}).get(name))
        for number, name in enumerate(names, start=1)
    ]


# A disc image wrapping a WavPack stream (an ".iso.wv" rip): zeros, an ISO 9660 volume descriptor at
# 32768, and the stream from byte 51200. Synthetic, as the owner's images were measured to be laid out.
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
