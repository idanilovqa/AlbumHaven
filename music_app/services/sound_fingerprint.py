"""How a song sounds, as the short text AcoustID knows it by: FFmpeg's ``chromaprint`` muxer over the song's first two
minutes. Only the FFmpeg builds with that muxer can make one, so ``makes_fingerprints`` is asked first.

Nothing here writes; the file is only read.
"""
from __future__ import annotations

import base64
import binascii
import subprocess
from functools import lru_cache
from pathlib import Path

# As AcoustID's own fpcalc: longer than this adds nothing to a look-up.
FINGERPRINT_SECONDS = 120
_TIMEOUT_SECONDS = 180
NOT_READ = "The file could not be read as sound"


@lru_cache(maxsize=4)
def makes_fingerprints(ffmpeg_executable: str) -> bool:
    """Whether this FFmpeg has the muxer; asked once a process."""
    from music_app.services.ffmpeg_runtime import background_command

    command, flags = background_command([ffmpeg_executable, "-hide_banner", "-h", "muxer=chromaprint"])
    try:
        told = subprocess.run(command, check=False, capture_output=True, stdin=subprocess.DEVNULL, timeout=30,
                              creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return b"Muxer chromaprint" in told.stdout


def fingerprint(path: Path, *, ffmpeg_executable: str, start_seconds: float = 0,
                length_seconds: float | None = None) -> str | None:
    """The fingerprint of the song in ``path``, None where it is too short to have one. A song of a CUE sheet begins
    at ``start_seconds`` and lasts ``length_seconds``: the next song's sound is never part of it. Blocking, for a
    background worker only. RuntimeError where the file holds no readable sound; it names no path."""
    from music_app.services.ffmpeg_runtime import background_command
    from music_app.services.playback_own_lossless import ffmpeg_input_arguments

    seconds = FINGERPRINT_SECONDS if length_seconds is None else min(FINGERPRINT_SECONDS, length_seconds)
    if seconds <= 0:
        return None
    command, flags = background_command([
        ffmpeg_executable, "-hide_banner", "-nostdin", "-v", "error", "-threads", "1",
        *(["-ss", f"{start_seconds:.6f}"] if start_seconds > 0 else []), "-t", f"{seconds:.6f}",
        *ffmpeg_input_arguments(Path(path)), "-map", "0:a:0", "-f", "chromaprint", "-fp_format", "base64", "-"])
    try:
        made = subprocess.run(command, check=False, capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=_TIMEOUT_SECONDS, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError(NOT_READ) from None
    if made.returncode != 0:
        raise RuntimeError(NOT_READ)
    text = made.stdout.decode("ascii", "replace").strip()
    try:
        head = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))[:4]
    except (binascii.Error, ValueError):
        raise RuntimeError(NOT_READ) from None
    # One byte names the algorithm, three count the values: a second of sound has none.
    return text if len(head) == 4 and int.from_bytes(head[1:], "big") else None
