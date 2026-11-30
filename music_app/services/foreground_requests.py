"""HTTP requests in flight, so background warm-up work can step aside for them (11-28).

A request counts from its arrival until its response starts: a long streamed body (audio) is no longer
doing the work a warm-up would compete with.
"""
from __future__ import annotations

from contextlib import contextmanager
from threading import Condition

_changed = Condition()
_in_flight = 0


@contextmanager
def foreground_request():
    _started()
    try:
        yield
    finally:
        _finished()


def _started() -> None:
    global _in_flight
    with _changed:
        _in_flight += 1


def _finished() -> None:
    global _in_flight
    with _changed:
        _in_flight -= 1
        _changed.notify_all()


def busy() -> bool:
    return _in_flight > 0


def wait_until_idle(timeout_seconds: float) -> bool:
    """Whether no request was in flight within `timeout_seconds`."""
    with _changed:
        return _changed.wait_for(lambda: _in_flight == 0, timeout_seconds)


class ForegroundRequestMiddleware:
    """Counts each HTTP request from its arrival until its response starts (or it ends without one)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        _started()
        counted = True

        async def send_and_release(message):
            nonlocal counted
            if counted and message["type"] == "http.response.start":
                counted = False
                _finished()
            await send(message)

        try:
            await self.app(scope, receive, send_and_release)
        finally:
            if counted:
                _finished()
