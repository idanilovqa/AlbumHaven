"""HTTP requests in flight, so background warm-up work can step aside for them (11-28).

A request counts from its arrival until its response starts: a long streamed body (audio) is no longer
doing the work a warm-up would compete with.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Condition
from time import monotonic, sleep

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


def pause_every(count: int, interval: int = 250) -> None:
    """A long in-memory loop's pause point every `interval` items: step aside for requests in flight, then hand
    the interpreter to other threads. A whole-library album build ran up to 11 s between pauses, and gallery
    reads during a scan waited seconds for it (measured 2026-12-02)."""
    if count > 0 and count % interval == 0:
        step_aside()
        sleep(0)


def wait_until_idle(timeout_seconds: float, stop=None) -> bool:
    """Whether no request was in flight within `timeout_seconds`; a set `stop` ends the wait early."""
    deadline = monotonic() + timeout_seconds
    with _changed:
        while _in_flight:
            remaining = deadline - monotonic()
            if remaining <= 0 or (stop is not None and stop.is_set()):
                return False
            _changed.wait(min(remaining, 0.1))
        return True


# Background warm-up waits this long for requests to finish, then runs anyway under steady traffic.
BACKGROUND_WAIT_SECONDS = 30.0


def wait_between_requests(stop=None) -> None:
    """Hold a background warm-up step until no request is in flight (bounded), so it never starts beside one."""
    wait_until_idle(BACKGROUND_WAIT_SECONDS, stop=stop)


class RequestOrStop:
    """A cancellation flag for one background read: set once `stop` is, or once a request is in flight before
    the read `settle`s. The read cancels itself and runs again after the request (11-30)."""

    def __init__(self, stop=None):
        self._stop = stop
        self._settled = False
        self.request_arrived = False

    def settle(self) -> None:
        self._settled = True

    def is_set(self) -> bool:
        if self._stop is not None and self._stop.is_set():
            return True
        if not self._settled and busy():
            self.request_arrived = True
        return self.request_arrived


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
