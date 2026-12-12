"""Process-wide state an in-place E2E reset clears.

Each owner of module-level state that lives in this process and mirrors the database (a cache, a
memo, a queue of pending work) registers how to empty it, beside the state it defines. State held
by objects `create_asgi_app()` builds is rebuilt with the app and is not registered. The E2E reset
host of the harness (`tests/e2e/support/e2eResetHost.py`) empties all of them after the database has been put back
to its fixture state, so the next app answers as one in a freshly started process would. State
keyed by a file's content or identity (its size and modification time) is not registered: a
restored file still matches it.

Delayed work (a rewarm or a retry a few seconds later) starts through `start_timer`, so the reset's
quiesce step can cancel what is still waiting: a timer that fired while the database is being reset
would read or write it half-way.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable


E2E_RESET_TOKEN_ENV = "ALBUM_HAVEN_E2E_RESET_TOKEN"

_LOCK = threading.Lock()
_RESETS: dict[str, Callable[[], None]] = {}
_TIMERS: set[threading.Timer] = set()


def e2e_reset_token() -> str:
    """The token of the E2E reset host this process serves, or "" in every production process."""
    return str(os.environ.get(E2E_RESET_TOKEN_ENV) or "").strip()


def refuse_e2e_reset_token(*, allow_e2e_reset: bool) -> None:
    """Refuses a start while the token is set, unless the E2E reset host builds the app. Every
    production launcher calls `create_asgi_app()` without `allow_e2e_reset`, so it refuses."""
    if e2e_reset_token() and not allow_e2e_reset:
        raise RuntimeError(
            f"{E2E_RESET_TOKEN_ENV} is set: Album Haven refuses to start, because the E2E reset "
            "host is for the test harness only. Unset the variable."
        )


def register_process_state(name: str, reset: Callable[[], None]) -> None:
    """Registers `reset`, which empties the state `name` names. A name registers once."""
    with _LOCK:
        registered = _RESETS.get(name)
        if registered is not None and registered != reset:
            raise ValueError(f"Process state {name!r} is already registered.")
        _RESETS[name] = reset


def registered_process_state() -> tuple[str, ...]:
    with _LOCK:
        return tuple(_RESETS)


def reset_process_state() -> tuple[str, ...]:
    """Empties every registered state, in registration order, and returns the names.

    Every reset runs even when an earlier one fails, and the failed names are raised together, since a
    state left behind would make the next answers stale; the first failure is the cause.
    """
    with _LOCK:
        resets = tuple(_RESETS.items())
    failed: list[tuple[str, Exception]] = []
    for name, reset in resets:
        try:
            reset()
        except Exception as error:  # noqa: BLE001 - every reset runs; the failures are raised below
            failed.append((name, error))
    if failed:
        names = ", ".join(name for name, _error in failed)
        raise RuntimeError(f"Process state reset failed for: {names}") from failed[0][1]
    return tuple(name for name, _reset in resets)


def start_timer(delay_seconds: float, function: Callable[..., object], args: tuple = ()) -> threading.Timer:
    """Runs `function(*args)` on a daemon thread after `delay_seconds`, unless cancelled first."""

    def run() -> None:
        try:
            function(*args)
        finally:
            with _LOCK:
                _TIMERS.discard(timer)

    timer = threading.Timer(delay_seconds, run)
    timer.daemon = True
    with _LOCK:
        _TIMERS.add(timer)
    timer.start()
    return timer


def cancel_timers(*, timeout: float) -> int:
    """Cancels every timer still waiting and waits for any already running. Returns how many."""
    with _LOCK:
        timers = tuple(_TIMERS)
        _TIMERS.clear()
    for timer in timers:
        timer.cancel()
    for timer in timers:
        timer.join(timeout)
        if timer.is_alive():
            raise TimeoutError(f"{timer.name} was still running after {timeout:g} s.")
    return len(timers)
