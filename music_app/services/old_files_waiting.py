"""An old file recorded for the Recycle Bin is told at once to whoever moves it: the helper's held request
(recycle_bin_helper_asgi) and this server's own pass (recycle_bin_mover); and whether anybody moves files now, which the
Edits Queue's sentence depends on. Kept in this process only: the files themselves wait in library.replaced_files, and
each one missed here is found by the next pass."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from music_app.services.library_change_broker import LibraryChangeBroker, close_streams_on_exit_signal

# A helper asks again at least every half minute; one not heard of for longer than this is not there.
HELPER_SEEN_SECONDS = 90.0

_held = LibraryChangeBroker()  # Its waiters only: it listens to nothing.
_recorded = 0
_helper_seen_at: float | None = None
_own_pass = None


def start(loop: asyncio.AbstractEventLoop) -> None:
    """For a server that starts: held requests end as soon as its stop begins."""
    global _held, _helper_seen_at
    _held, _helper_seen_at = LibraryChangeBroker(), None
    close_streams_on_exit_signal(_held, loop)


def use_own_pass(own_pass) -> None:
    """This server's own pass (``wake``, ``moves_files``), or None once it stops."""
    global _own_pass
    _own_pass = own_pass


def announce() -> None:
    """An old file is recorded (its transaction is committed); from any thread."""
    global _recorded
    _recorded += 1
    _held.publish()
    own_pass = _own_pass
    if own_pass is not None:
        own_pass.wake()


def recorded() -> int:
    """How many were announced: read before a look at the files, it says whether one came after it."""
    return _recorded


async def wait_for_more(since: int, seconds: float) -> bool:
    """Whether a file was announced after ``since``, waiting for one on the event loop: at most ``seconds``, and no
    longer than this server runs."""
    held = _held
    with held.subscribe() as wait:
        if _recorded == since and seconds > 0 and not held.closing:
            await wait(seconds)
    return _recorded != since


def note_helper(clock: Callable[[], float] = time.monotonic) -> None:
    global _helper_seen_at
    _helper_seen_at = clock()


def being_moved(clock: Callable[[], float] = time.monotonic) -> bool:
    """Whether a waiting file is on its way now: a helper is connected, or this server moves files itself."""
    own_pass = _own_pass
    if own_pass is not None and own_pass.moves_files():
        return True
    return _helper_seen_at is not None and clock() - _helper_seen_at < HELPER_SEEN_SECONDS
