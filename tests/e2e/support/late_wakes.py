"""The app's part of scripts/ci/late-wakes.cjs: a thread of the app process notes each wake over 30 ms late.

A late wake here means the process was not run, or another thread held the interpreter's lock. Off unless
ALBUM_HAVEN_LATE_WAKES names "app" and the attempt gave a folder.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

_INTERVAL_SECONDS = 0.02
_LATE_SECONDS = 0.03


def _watch(file: Path) -> None:
    with file.open("w", encoding="utf-8", buffering=1) as kept:
        kept.write(json.dumps({"startedAt": round(time.time() * 1000)}) + "\n")
        while True:
            slept = time.perf_counter()
            time.sleep(_INTERVAL_SECONDS)
            late = time.perf_counter() - slept - _INTERVAL_SECONDS
            if late > _LATE_SECONDS:
                kept.write(json.dumps({"at": round((time.time() - late) * 1000), "lateMs": round(late * 1000, 1)}) + "\n")


def start_if_enabled() -> threading.Thread | None:
    folder = os.environ.get("ALBUM_HAVEN_LATE_WAKES_DIR", "").strip()
    if not folder or "app" not in os.environ.get("ALBUM_HAVEN_LATE_WAKES", "").split(","):
        return None
    thread = threading.Thread(target=_watch, args=(Path(folder) / f"app-{os.getpid()}.jsonl",), daemon=True, name="late-wakes")
    thread.start()
    return thread
