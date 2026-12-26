from __future__ import annotations

import shutil
import subprocess
import sys


def resolve_ffmpeg_executable() -> str | None:
    executable = shutil.which("ffmpeg")
    if executable:
        return executable

    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def hidden_subprocess_creation_flags() -> int:
    if not sys.platform.startswith("win"):
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def background_command(command: list[str]) -> tuple[list[str], int]:
    """``command`` and its creation flags for a long background run, below normal priority, so it never takes the
    processor from playback: Windows' priority class, elsewhere ``nice``."""
    if sys.platform.startswith("win"):
        return command, hidden_subprocess_creation_flags() | int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    return (["nice", "-n", "10", *command] if shutil.which("nice") else command), 0
