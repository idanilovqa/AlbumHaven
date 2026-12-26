"""One pass over the old files that wait for the Recycle Bin, and the loop that keeps making it.

The helper program (scripts/recycle_bin_helper.py) and a server that itself runs in the signed-in desktop session
(recycle_bin_mover) both run this, with the same checks (recycle_bin.take); they differ only in how they ask the app:
``server.files(after, again=, wait=)`` gives a page of files, ``server.report(file, state, reason)`` tells what became
of one. Nothing is remembered here: a file not reported stays waiting and is given again. No path is ever in a message.
"""
from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping

from music_app.services.recycle_bin import NotHere

# A file that was in use is tried again this often.
AGAIN_SECONDS = 120.0
# The pause after a pass that could not be made, or that left a file waiting (its drive did not answer).
PAUSE_SECONDS = 30.0
# A held request answered faster than this with nothing was not held: the loop pauses instead of asking on.
_HELD_SECONDS = 1.0

LEFT, NOT_RECORDED = "left for later", "not recorded"


class PassStopped(RuntimeError):
    """Why a pass ended early, in words that name no file, folder or key."""


def run(server, take: Callable[[Mapping[str, object]], tuple[str, str | None] | None], *, again: bool = True,
        wait: bool = False) -> Counter:
    """Every file waiting now, each asked for once: how many ended in each state. ``again``: also the ones that were
    in use; ``wait``: the app may hold the first question until a file is recorded."""
    counted: Counter = Counter()
    after: int | None = 0
    while after is not None:
        page = server.files(after, again=again, wait=wait and after == 0)
        for file in page["files"]:
            try:
                result = take(file)
            except NotHere:
                raise
            except Exception:  # One file Windows answers strangely about never holds up the others.
                result = None
            if result is None:
                counted[LEFT] += 1
            elif server.report(file, *result):
                counted[result[0]] += 1
            else:
                counted[NOT_RECORDED] += 1
        if page["next_after"] is not None and int(page["next_after"]) <= after:
            raise PassStopped("the app's list does not go on")
        after = None if page["next_after"] is None else int(page["next_after"])
    return counted


def keep_running(connect: Callable[[], object], take, stop: threading.Event, *, say: Callable[[str], object],
                 clock: Callable[[], float] = time.monotonic) -> None:
    """Passes until ``stop``: one over everything open at the start and every ``AGAIN_SECONDS``, between them held
    questions for new files. A pass that fails is made again after a pause; ``say`` is told once why."""
    again_at, said = None, None
    while not stop.is_set():
        started, trouble, pause = clock(), None, False
        again = again_at is None or started >= again_at
        try:
            counted = run(connect(), take, again=again, wait=not again)
            pause = bool(counted[LEFT] or counted[NOT_RECORDED]) or (
                not again and not counted and clock() - started < _HELD_SECONDS)
            if again:
                again_at = started + AGAIN_SECONDS
        except Exception as error:
            trouble, pause, again_at = words(error), True, None
        if trouble is not None and trouble != said:
            say(trouble)
        said = trouble
        if pause:
            stop.wait(PAUSE_SECONDS)


def words(error: Exception) -> str:
    """The failure without anything that could name a file."""
    return str(error) if isinstance(error, (PassStopped, NotHere)) else type(error).__name__
