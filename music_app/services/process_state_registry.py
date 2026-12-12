"""Process-wide state an in-place E2E reset clears.

Each owner of state that lives in this process and mirrors the database (a cache, a memo, a
queue of pending work) registers how to empty it, beside the state it defines. The E2E reset
(`music_app/routes/e2e_reset_asgi.py`) empties all of them after the database has been put back
to its fixture state, so the running app answers as a freshly started one would.
"""

from __future__ import annotations

import threading
from collections.abc import Callable


_LOCK = threading.Lock()
_RESETS: dict[str, Callable[[], None]] = {}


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
