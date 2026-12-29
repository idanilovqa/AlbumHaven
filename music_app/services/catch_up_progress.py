"""A long library change catch-up explains itself while it runs (LIBROOTS-027: a pass took 120 s on PR Gates, and its
only line said so when it ended). From a minute on, one line a minute: the phase, the seconds in it, the time the
pass stepped aside for requests, and the innermost app frames of its thread. One timer thread per pass, which ends
with it; no database query, and no path or title (frames are package source locations).
"""
from __future__ import annotations

import sys
import threading
import traceback
from collections.abc import Callable
from pathlib import PurePath
from time import monotonic

from music_app.services.app_logging import log_app_message

INTERVAL_SECONDS = 60.0
_APP_FRAMES = 8
_PACKAGE = "music_app"


def _app_frames(thread_id: int) -> list[str]:
    frame = sys._current_frames().get(thread_id)
    if frame is None:
        return []
    frames = []
    for entry in traceback.extract_stack(frame):
        parts = PurePath(entry.filename).parts
        if _PACKAGE in parts:
            package_at = len(parts) - 1 - parts[::-1].index(_PACKAGE)
            frames.append(f"{'/'.join(parts[package_at:])}:{entry.lineno} {entry.name}")
    return frames[-_APP_FRAMES:]


class CatchUpProgress:
    """One pass's phase, logged once a minute from its first minute on while the pass runs."""

    def __init__(
        self, logger, *, stepped_aside: Callable[[], float], clock: Callable[[], float] = monotonic,
        thread_id: int | None = None,
    ) -> None:
        self._logger = logger
        self._stepped_aside = stepped_aside
        self._clock = clock
        self._thread_id = threading.get_ident() if thread_id is None else thread_id
        self._started = self._phase_started = clock()
        self._next_line = self._started + INTERVAL_SECONDS
        self._phase = "start"
        self._done = threading.Event()
        self._due_lock = threading.Lock()
        self._timer: threading.Thread | None = None

    def __enter__(self) -> CatchUpProgress:
        self._timer = threading.Thread(target=self._watch, daemon=True, name="catch-up-progress")
        self._timer.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._done.set()
        self._timer.join()

    def phase(self, name: str) -> None:
        self._phase, self._phase_started = name, self._clock()

    def stepped_aside(self) -> float:
        return self._stepped_aside()

    def check(self) -> None:
        """Logs the pass if its next minute has come; a missed minute is not logged twice."""
        with self._due_lock:
            now = self._clock()
            if now < self._next_line:
                return
            while self._next_line <= now:
                self._next_line += INTERVAL_SECONDS
        log_app_message(
            self._logger, "Library change catch-up still running", level="info",
            elapsed_s=round(now - self._started, 1), phase=self._phase,
            phase_s=round(now - self._phase_started, 1), stepped_aside_s=round(self._stepped_aside(), 1),
            frames=_app_frames(self._thread_id),
        )

    def _watch(self) -> None:
        while not self._done.wait(max(0.0, self._next_line - self._clock())):
            self.check()
