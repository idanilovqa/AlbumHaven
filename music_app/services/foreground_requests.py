"""HTTP requests in flight, so background warm-up work can step aside for them (11-28).

A request counts from its arrival until its response starts: a long streamed body (audio) is no longer
doing the work a warm-up would compete with.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Condition
from time import monotonic

_changed = Condition()
_in_flight = 0
# Set while a request's own code runs (its threadpool work inherits it), so request code never waits for requests.
_handling_request: ContextVar[bool] = ContextVar("album_haven_handling_request", default=False)
# A pause point waits at most this long for the requests in flight, so a busy server only slows background work.
STEP_ASIDE_MAX_SECONDS = 0.25


@contextmanager
def foreground_request():
    _started()
    handling = _handling_request.set(True)
    try:
        yield
    finally:
        _handling_request.reset(handling)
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


def step_aside(max_wait_seconds: float = STEP_ASIDE_MAX_SECONDS) -> float:
    """A background worker's pause point: while a request is in flight, wait for it (bounded) instead of
    competing with it for the interpreter and the database. Request code never waits here (11-29: a search
    during a full rescan was twice as slow while the scan loaded and grouped its whole file cache).
    Returns the seconds it waited."""
    if _handling_request.get() or not busy():
        return 0.0
    started = monotonic()
    wait_until_idle(max_wait_seconds)
    return monotonic() - started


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
        handling = _handling_request.set(True)

        async def send_and_release(message):
            nonlocal counted
            if counted and message["type"] == "http.response.start":
                counted = False
                _finished()
            await send(message)

        try:
            await self.app(scope, receive, send_and_release)
        finally:
            _handling_request.reset(handling)
            if counted:
                _finished()
