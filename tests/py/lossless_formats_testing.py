"""Tiny WavPack (.wv) and TTA (.tta) tracks made at test time with FFmpeg: synthetic tones, no private media.

FFmpeg tags both formats with APEv2, as the owner's test album was tagged (owner decision 2026-12-11)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from music_app.services.ffmpeg_runtime import hidden_subprocess_creation_flags, resolve_ffmpeg_executable

ENCODERS = {".wv": "wavpack", ".tta": "tta"}


def write_tagged_track(path: Path, *, seconds: int, tags: dict[str, str], frequency: int = 440) -> Path:
    ffmpeg = resolve_ffmpeg_executable()
    assert ffmpeg, "the WavPack and TTA tests need ffmpeg"
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata = [argument for key, value in tags.items() for argument in ("-metadata", f"{key}={value}")]
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", f"sine=frequency={frequency}:duration={seconds}:sample_rate=44100", "-ac", "2",
         "-c:a", ENCODERS[path.suffix], *metadata, str(path)],
        check=True, capture_output=True, timeout=60, creationflags=hidden_subprocess_creation_flags(),
    )
    return path


def write_lossless_album(folder: Path, *, artist: str, album: str, year: int, seconds: int = 2) -> list[Path]:
    """Tracks 1-2 WavPack and 3-4 TTA, one album, each `seconds` long."""
    names = ["01 - WavPack One.wv", "02 - WavPack Two.wv", "03 - TTA Three.tta", "04 - TTA Four.tta"]
    return [
        write_tagged_track(folder / name, seconds=seconds, frequency=330 + 110 * number, tags={
            "artist": artist, "album_artist": artist, "album": album, "date": str(year),
            "title": Path(name).stem.partition(" - ")[2], "track": f"{number}/{len(names)}",
        })
        for number, name in enumerate(names, start=1)
    ]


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
