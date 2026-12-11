"""Record every repository path a pytest session reads (P9-CI-046(b)).

When JOB_REUSE_AUDIT names a file, every repository file this process opens and every repository
folder it lists (a trailing slash marks a folder) is written there when the session ends. The PR
Gates Python job then runs `node scripts/ci/job-reuse.cjs audit`, which fails when one of them lies
in a path scripts/ci/job-reuse-inputs.json excludes from the job's reuse key. Child processes are
not audited, so no excluded path may hold code a test starts in another process.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]
_ROOT = os.path.normcase(str(REPOSITORY)) + os.sep
_LISTING_EVENTS = {"os.listdir", "os.scandir"}
_reads: set[str] = set()


def _relative(path: object, folder: bool) -> str | None:
    if isinstance(path, int) or path is None:
        return None
    try:
        absolute = os.path.abspath(os.fsdecode(path))
    except (TypeError, ValueError):
        return None
    # normcase only folds case and separators, so the prefix length still matches.
    if not os.path.normcase(absolute).startswith(_ROOT):
        return None
    relative = absolute[len(_ROOT):].replace("\\", "/")
    return f"{relative}/" if folder and relative else relative


def _hook(event: str, args: tuple) -> None:
    if event == "open" and args:
        relative = _relative(args[0], False)
    elif event in _LISTING_EVENTS:
        relative = _relative(args[0] if args else ".", True)
    else:
        return
    if relative:
        _reads.add(relative)


def install() -> bool:
    """Start recording when JOB_REUSE_AUDIT is set; an audit hook cannot be removed."""
    if not os.environ.get("JOB_REUSE_AUDIT"):
        return False
    sys.addaudithook(_hook)
    return True


def write() -> None:
    target = os.environ.get("JOB_REUSE_AUDIT")
    if target:
        Path(target).write_text("".join(f"{read}\n" for read in sorted(_reads)), encoding="utf-8")
