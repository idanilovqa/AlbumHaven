"""Run callbacks the moment the server's stop begins, whatever asked it to stop (owner Q57, 2026-12-21).

Uvicorn stops accepting, waits up to its graceful timeout for open responses, then cancels them, and only after
that runs the application's shutdown. A stream that never ends by itself (live library updates) therefore held
every stop for the whole timeout and was cut. A signal handler only sees Ctrl+C and service signals; production
stops through its control pipe, which sets `should_exit` and sends none. Every stop path awaits
`uvicorn.Server.shutdown`, so that is where the callbacks run: on the server's loop, before the wait.
"""

from __future__ import annotations

import logging
import threading
import weakref
from collections.abc import Callable

_LOGGER = logging.getLogger(__name__)
_lock = threading.Lock()
# owner -> callback; an owner (a broker) that is gone takes its callback with it.
_callbacks: "weakref.WeakKeyDictionary[object, Callable[[], None]]" = weakref.WeakKeyDictionary()
_installed = False


def on_server_stop(owner: object, callback: Callable[[], None]) -> None:
    """Calls `callback` once when a server stop begins, while `owner` is alive."""
    with _lock:
        _callbacks[owner] = callback
        _install()


def begin_server_stop() -> None:
    with _lock:
        callbacks = list(_callbacks.values())
        _callbacks.clear()
    for callback in callbacks:
        try:
            callback()
        except Exception:
            _LOGGER.warning("A server-stop callback failed.", exc_info=True)


def _install() -> None:
    global _installed
    if _installed:
        return
    try:
        from uvicorn.server import Server
    except ImportError:  # Not served by uvicorn: nothing to hook.
        return
    original = Server.shutdown

    async def shutdown(self, *args, **kwargs):
        begin_server_stop()
        return await original(self, *args, **kwargs)

    shutdown.__wrapped__ = original
    Server.shutdown = shutdown
    _installed = True
