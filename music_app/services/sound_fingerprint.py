"""How a song sounds, as the short text AcoustID knows it by, over the song's first two minutes.

AcoustID's own ``fpcalc``, carried with the app (``music_app/vendor/fpcalc``, see its NOTICE.md), makes it from the
sound the app's FFmpeg cuts and decodes. Where no fpcalc is carried for the computer, FFmpeg's ``chromaprint`` muxer
makes it, in the FFmpeg builds that have one; ``makes_fingerprints`` is asked first.

Nothing here writes; the file is only read.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import platform
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

# As AcoustID's own fpcalc: longer than this adds nothing to a look-up.
FINGERPRINT_SECONDS = 120
_TIMEOUT_SECONDS = 180
NOT_READ = "The file could not be read as sound"
_CARRIED = Path(__file__).resolve().parents[1] / "vendor" / "fpcalc"
# The carried programs and their SHA-256, as NOTICE.md lists them.
FPCALC_SHA256 = {
    "windows-x86_64/fpcalc.exe": "1fff0e00387ae96eb461f9913511e3adfd4f634cf80c67c761fc88f69027251e",
    "linux-x86_64/fpcalc": "4dc7e0bc8fff76d07b15fd124d1fe45ed6b08cdd4d9aa14c6948524d4d7a9d96",
}
# The computers a carried program is run on. The Linux one is not run until a test job has run it there.
_FPCALC_FOR = {("win32", "amd64"): "windows-x86_64/fpcalc.exe"}
# What fpcalc says of sound too short to have a fingerprint.
_TOO_SHORT = (b"Empty fingerprint", b"Not enough audio data")


@lru_cache(maxsize=1)
def carried_fpcalc() -> str | None:
    """The carried fpcalc for this computer: None where there is none, or where the file is not the pinned one.
    Read and checked once a process."""
    name = _FPCALC_FOR.get((sys.platform, platform.machine().casefold()))
    if not name:
        return None
    program = _CARRIED / name
    try:
        digest = hashlib.sha256(program.read_bytes()).hexdigest()
    except OSError:
        return None
    return str(program) if digest == FPCALC_SHA256[name] else None


@lru_cache(maxsize=4)
def makes_fingerprints(ffmpeg_executable: str) -> bool:
    """Whether a fingerprint can be made with this FFmpeg: with the carried fpcalc any FFmpeg will do, without it
    only one with the muxer; asked once a process."""
    from music_app.services.ffmpeg_runtime import background_command

    if carried_fpcalc():
        return True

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
    fpcalc = carried_fpcalc()
    command, flags = background_command([
        ffmpeg_executable, "-hide_banner", "-nostdin", "-v", "error", "-threads", "1",
        *(["-ss", f"{start_seconds:.6f}"] if start_seconds > 0 else []), "-t", f"{seconds:.6f}",
        *ffmpeg_input_arguments(Path(path)), "-map", "0:a:0",
        # fpcalc takes the sound at the song's own rate and channels and reduces it itself: reduced beforehand, a
        # long song's fingerprint comes out different.
        *(["-f", "wav", "-"] if fpcalc else ["-f", "chromaprint", "-fp_format", "base64", "-"])])
    if fpcalc:
        made = _through_fpcalc(command, flags, fpcalc)
        if made is None:
            return None
    else:
        try:
            ran = subprocess.run(command, check=False, capture_output=True, stdin=subprocess.DEVNULL,
                                 timeout=_TIMEOUT_SECONDS, creationflags=flags)
        except (OSError, subprocess.TimeoutExpired):
            raise RuntimeError(NOT_READ) from None
        if ran.returncode != 0:
            raise RuntimeError(NOT_READ)
        made = ran.stdout
    text = made.decode("ascii", "replace").strip()
    try:
        head = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))[:4]
    except (binascii.Error, ValueError):
        raise RuntimeError(NOT_READ) from None
    # One byte names the algorithm, three count the values: a second of sound has none.
    return text if len(head) == 4 and int.from_bytes(head[1:], "big") else None


def _through_fpcalc(decode: list[str], flags: int, fpcalc: str) -> bytes | None:
    """What fpcalc prints for the sound ``decode`` writes: None for sound too short. Two processes joined by a pipe,
    no shell; one time limit for both, and both are ended whatever happens to either."""
    from music_app.services.ffmpeg_runtime import background_command

    make, _flags = background_command([fpcalc, "-length", str(FINGERPRINT_SECONDS), "-plain", "-"])
    started = []
    try:
        decoder = subprocess.Popen(decode, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, creationflags=flags)
        started.append(decoder)
        maker = subprocess.Popen(make, stdin=decoder.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 creationflags=flags)
        started.append(maker)
        # The pipe is the maker's now: closed here, the decoder ends when the maker stops reading.
        decoder.stdout.close()
        printed, said = maker.communicate(timeout=_TIMEOUT_SECONDS)
        decoded = decoder.wait(timeout=_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError(NOT_READ) from None
    finally:
        for process in started:
            if process.poll() is None:
                process.kill()
                process.wait()
            for pipe in (process.stdout, process.stderr):
                if pipe and not pipe.closed:
                    pipe.close()
    if decoded != 0:
        raise RuntimeError(NOT_READ)
    if maker.returncode != 0:
        if any(reason in said for reason in _TOO_SHORT):
            return None
        raise RuntimeError(NOT_READ)
    return printed
