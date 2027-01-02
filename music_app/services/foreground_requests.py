"""HTTP requests in flight, so background warm-up work can step aside for them (11-28).

A request counts from its arrival until its response starts: a long streamed body (audio) is no longer
doing the work a warm-up would compete with.

The background worker is a process of its own and answers no requests, so the server tells it whether one is in
flight: one byte of shared memory (`share_with_worker`, handed over by the worker's supervisor; `follow_server`).
The server only stores the byte, so a request never waits for the worker, and every wait here has its own limit, so
a byte that stays set can slow background work but never stop it. The memory is the pair's own: it ends with them,
and a worker that is started again is given the same one.
"""
from __future__ import annotations

import logging
import mmap
import os
import secrets
import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Condition, get_ident, local
from time import monotonic, perf_counter, process_time, sleep, thread_time
from typing import TypeVar

import anyio.to_thread

from music_app.services.route_templates import matched_route_path

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")
_changed = Condition()
_in_flight = 0
# The byte this server sets for its worker, by the name the worker opens it under; and the one a worker reads.
_shared: tuple[str, mmap.mmap] | None = None
_server: mmap.mmap | None = None
# How often a worker's wait looks at the server's byte: nothing wakes it across processes.
_SERVER_POLL_SECONDS = 0.01
# Set while a request's own code runs (its threadpool work inherits it), so request code never waits for requests.
_handling_request: ContextVar[bool] = ContextVar("album_haven_handling_request", default=False)
# What a long in-memory loop calls at its pause points (`checking_at_pauses`); None: nothing.
_pause_check: ContextVar[Callable[[], None] | None] = ContextVar("album_haven_pause_check", default=None)
# Seconds each thread inside counting_steps_aside() has waited for requests in flight (a catch-up pass's progress
# lines, LIBROOTS-027); a thread leaves the map when it leaves the block, so it holds only the passes running now.
_aside_seconds: dict[int, float] = {}
# A pause point waits at most this long for the requests in flight, so a busy server only slows background work.
STEP_ASIDE_MAX_SECONDS = 0.25
# `give_way` waits this long: a small request during a scan ends in 15 to 40 ms.
GIVE_WAY_MAX_SECONDS = 0.05
GIVE_WAY_WORK_RATIO = 4
# Inside `giving_the_interpreter_up` a pause point also does that for YIELD_SECONDS, when its thread last did so
# this long ago. A request that has just arrived is not counted yet and waits for the interpreter: Python hands it over after 5 ms
# without a change, and a release that is taken back at once (sleep(0)) starts those 5 ms again. With one after every
# short step of a rescan, small requests waited up to 2 s.
YIELD_EVERY_SECONDS = 0.02
YIELD_SECONDS = 0.001
# On a computer whose processors are all busy a sleep of 1 ms lasts 15 ms and more. The loop then works this many
# times as long before the next one, so the sleeps cost it a tenth of its time at most.
YIELD_WORK_RATIO = 9
_gives_up: ContextVar[bool] = ContextVar("album_haven_gives_the_interpreter_up", default=False)
_yielded = local()
# Inside `holding_a_lock` nothing steps aside: a request in flight can be waiting for that very lock.
_holds_a_lock: ContextVar[bool] = ContextVar("album_haven_holds_a_lock", default=False)
# A request whose response starts later than this after its arrival is logged with the time of each step
# (FTC-GALLERY-NAV-032: a gallery page waited 3.07 s before its handler ran, and nothing said where).
SLOW_REQUEST_LOG_SECONDS = 1.0
# The request's step times (perf_counter), shared with its threadpool work, which inherits the context.
_request_steps: ContextVar[dict | None] = ContextVar("album_haven_request_steps", default=None)
# The steps in order; each logged duration runs from the step before that was reached. The two cover steps say
# whether a slow /cover waited for its source file or for its preview (run 51244957368: one waited for neither
# a commit nor a lock, and nothing said where).
# The status steps say which of /status's reads a slow one waited in (a /status took 3.2 s on 16 ms of processor
# time, between its background-status warning and its watcher-health read, and nothing said where).
# The remote cover steps say what a card's image waited for: its stored preview's read, the certificates a process
# loads once, the provider, the shrinking, or the write of the new preview.
_STEPS = (
    "authenticated", "threadpool_queued", "handler_started", "cover_source_found", "cover_preview_ready",
    "remote_cover_row_read", "remote_cover_certificates_ready", "remote_cover_downloaded", "remote_cover_shrunk",
    "remote_cover_row_written",
    "status_background_read", "status_background_warning_logged", "status_catch_up_read",
    "status_watcher_health_read", "status_history_revision_read",
    # The Edits Queue's opening read (one took 15.6 s on 1 s of processor time, and nothing said in which part).
    "edits_queue_started", "edits_queue_settings_read", "edits_queue_searched", "edits_queue_loose_tracks_counted",
    "edits_queue_albums_counted", "edits_queue_review_page_read",
    "edits_queue_applied_page_read",
    "handler_finished",
)


def mark_request_step(step: str) -> None:
    """Notes when the current request reached `step` (one of _STEPS); nothing outside a request."""
    steps = _request_steps.get()
    if steps is not None:
        steps[step] = perf_counter()


def note_lease_wait(waited_ms: float) -> None:
    """Notes how long the current request waited for one database connection; nothing outside a request."""
    steps = _request_steps.get()
    if steps is not None:
        steps["lease_waits"].append(waited_ms)


def current_request():
    """The ASGI scope of the request this code runs for, for `request_route`; None outside one."""
    steps = _request_steps.get()
    return steps["scope"] if steps is not None else None


def request_route(scope) -> str:
    """A request's method and route template for a log line. Its path is not for one: it can carry an album's
    key, which names the album or its folder, or a download token."""
    app, method = scope.get("app"), scope.get("method")
    template = matched_route_path(app, method, scope["path"]) if hasattr(app, "routes") else None
    return f"{method} {template or '(no route)'}"


def _log_slow_request(scope, steps: dict, status: int) -> None:
    responded = perf_counter()
    total = responded - steps["arrived"]
    if total <= SLOW_REQUEST_LOG_SECONDS:
        return
    durations = {}
    previous = steps["arrived"]
    for step in _STEPS:
        if step in steps:
            durations[step] = round((steps[step] - previous) * 1000)
            previous = steps[step]
    durations["response_started"] = round((responded - previous) * 1000)
    # Processor time between arrival and here, against total_ms of wall time (FTC-PLAYBACK-TAKEOVER-006, run
    # 51597427765: 18 s on a loaded machine, and nothing said who had the processor). `process` is every thread of
    # the server, this request's threadpool handler and every other request and worker included, so it can exceed
    # total_ms; far below it, the server waited or was kept off the processor. `event_loop_thread` is the loop's
    # own thread: near total_ms, code on the loop held up every request. The handler's own thread is not measured.
    process_started, loop_started = steps["cpu_at_arrival"]
    cpu = {"process": round((process_time() - process_started) * 1000),
           "event_loop_thread": round((thread_time() - loop_started) * 1000)}
    # Its database connections: how many it took and how long it waited for them in all. The rest of a step that used
    # little processor time went to the statements themselves.
    leases = {"count": len(steps["lease_waits"]), "waited_ms": round(sum(steps["lease_waits"]))}
    # The thread pool's part is counts only.
    _LOGGER.warning("Slow request %s status=%s total_ms=%s steps_ms=%s leases=%s cpu_ms=%s threadpool_at_arrival=%s",
                    request_route(scope), status, round(total * 1000), durations, leases, cpu,
                    steps["threadpool_at_arrival"])


def _threadpool_counts() -> dict[str, int]:
    """The shared worker-thread pool's slots in use, its size and the calls waiting for a slot (FTC-GALLERY-NAV-036,
    FTC-PLAYBACK-OFFLINE-009: held requests answered together, and nothing said whether they had queued for it)."""
    pool = anyio.to_thread.current_default_thread_limiter().statistics()
    return {"in_use": pool.borrowed_tokens, "total": pool.total_tokens, "waiting": pool.tasks_waiting}


@contextmanager
def foreground_request():
    _started()
    handling = _handling_request.set(True)
    try:
        yield
    finally:
        _handling_request.reset(handling)
        _finished()


def share_with_worker() -> str | None:
    """Server side: the name under which a worker process can follow this process's requests, the same on every call.
    None outside Windows, where only an unnamed mapping needs no file: that worker knows of no request."""
    global _shared
    if sys.platform != "win32":
        return None
    with _changed:
        if _shared is None:
            name = f"Local\\album-haven-requests-{os.getpid()}-{secrets.token_hex(8)}"
            _shared = (name, mmap.mmap(-1, 1, tagname=name))
            _shared[1][0] = _in_flight > 0
        return _shared[0]


def follow_server(name: str) -> None:
    """Worker side: from now on the server's requests count here as well."""
    global _server
    _server = mmap.mmap(-1, 1, tagname=name)


def _started() -> None:
    global _in_flight
    with _changed:
        _in_flight += 1
        if _shared is not None and _in_flight == 1:
            _shared[1][0] = 1


def _finished() -> None:
    global _in_flight
    with _changed:
        _in_flight -= 1
        if _shared is not None and _in_flight == 0:
            _shared[1][0] = 0
        _changed.notify_all()


def busy() -> bool:
    return _in_flight > 0 or (_server is not None and _server[0] != 0)


def step_aside(max_wait_seconds: float = STEP_ASIDE_MAX_SECONDS) -> float:
    """A background worker's pause point: while a request is in flight, wait for it (bounded) instead of
    competing with it for the interpreter and the database. Request code never waits here (11-29: a search
    during a full rescan was twice as slow while the scan loaded and grouped its whole file cache).
    Returns the seconds it waited."""
    if _handling_request.get() or _holds_a_lock.get() or not busy():
        return 0.0
    started = monotonic()
    wait_until_idle(max_wait_seconds)
    return monotonic() - started


def give_way() -> None:
    """`pause` for a scan's work in a transaction, which holds locks a request in flight could be waiting for. It
    waits GIVE_WAY_MAX_SECONDS at most and works GIVE_WAY_WORK_RATIO times as long before the next wait, so its waits
    add a quarter to its work at most; after a wait the requests did not end in, nine times as long. A request passes
    between threads many times, and each time it waited while such work computed: 0.3 to 1.1 s in all while a full
    rescan saved the relations."""
    if not _gives_up.get() or _handling_request.get():
        return
    now = perf_counter()
    if busy() and now >= getattr(_yielded, "wait_at", 0.0):
        idle = wait_until_idle(GIVE_WAY_MAX_SECONDS)
        woke = perf_counter()
        _yielded.wait_at = woke + (woke - now) * (GIVE_WAY_WORK_RATIO if idle else YIELD_WORK_RATIO)
        _yielded.next_at = woke + YIELD_EVERY_SECONDS
    elif now >= getattr(_yielded, "next_at", 0.0):
        sleep(YIELD_SECONDS)
        woke = perf_counter()
        _yielded.wait_at = getattr(_yielded, "wait_at", 0.0) + woke - now  # a break is no work
        _yielded.next_at = woke + max(YIELD_EVERY_SECONDS, (woke - now) * YIELD_WORK_RATIO)


def giving_way(items: Iterable[_T]) -> Iterable[_T]:
    """`items` of a long loop, with `give_way` at each one in a scan; anywhere else `items` themselves."""
    return _giving_way(items) if _gives_up.get() and not _handling_request.get() else items


def _giving_way(items: Iterable[_T]) -> Iterable[_T]:
    for item in items:
        give_way()
        yield item


def pause(max_wait_seconds: float = STEP_ASIDE_MAX_SECONDS) -> float:
    """A long loop's pause point: step aside for requests in flight and, in a scan (`giving_the_interpreter_up`),
    let other threads have the interpreter; a request's own code does neither.
    Returns the seconds it waited for requests."""
    waited = step_aside(max_wait_seconds)
    if waited:
        _yielded.next_at = perf_counter() + YIELD_EVERY_SECONDS
    else:
        give_way()
    if (check := _pause_check.get()) is not None:
        check()
    return waited


def pause_every(count: int, interval: int = 250, max_wait_seconds: float = STEP_ASIDE_MAX_SECONDS) -> None:
    """`pause` at every `interval`th item of a long in-memory loop. A whole-library album build ran up to 11 s
    between pauses, and gallery reads during a scan waited seconds for it (measured 2026-12-02)."""
    if count > 0 and count % interval == 0:
        pause(max_wait_seconds)


@contextmanager
def giving_the_interpreter_up() -> Iterator[None]:
    """For work nobody waits for, a library scan and its cover lookup: inside, each `pause` on this thread may also
    sleep. A person can wait for the other long loops (a tag edit, a move, the start of the app), so those only step
    aside."""
    token = _gives_up.set(True)
    try:
        yield
    finally:
        _gives_up.reset(token)


@contextmanager
def holding_a_lock() -> Iterator[None]:
    """For a transaction that holds a lock requests can wait for: `pause` no longer steps aside for them, which only
    made both wait. In `giving_the_interpreter_up` it still gives way, a quarter of its work at most."""
    token = _holds_a_lock.set(True)
    try:
        yield
    finally:
        _holds_a_lock.reset(token)


@contextmanager
def checking_at_pauses(check: Callable[[], None]) -> Iterator[None]:
    """Inside the block, a `pause` on this thread also calls `check()`, which may raise to end the loop."""
    token = _pause_check.set(check)
    try:
        yield
    finally:
        _pause_check.reset(token)


def wait_until_idle(timeout_seconds: float, stop=None) -> bool:
    """Whether no request was in flight within `timeout_seconds`; a set `stop` ends the wait early."""
    started = monotonic()
    deadline = started + timeout_seconds
    with _changed:
        if not busy():
            return True
        look_again = 0.1 if _server is None else _SERVER_POLL_SECONDS
        try:
            while busy():
                remaining = deadline - monotonic()
                if remaining <= 0 or (stop is not None and stop.is_set()):
                    return False
                _changed.wait(min(remaining, look_again))
            return True
        finally:
            ident = get_ident()
            if ident in _aside_seconds:
                _aside_seconds[ident] += monotonic() - started


@contextmanager
def counting_steps_aside():
    """Counts the seconds the calling thread waits for requests in this block; yields a reader of the total."""
    ident = get_ident()
    with _changed:
        _aside_seconds[ident] = 0.0
    try:
        yield lambda: _aside_seconds.get(ident, 0.0)
    finally:
        with _changed:
            _aside_seconds.pop(ident, None)


# Background warm-up waits this long for requests to finish, then runs anyway under steady traffic.
BACKGROUND_WAIT_SECONDS = 30.0


def wait_between_requests(stop=None) -> None:
    """Hold a background warm-up step until no request is in flight (bounded), so it never starts beside one."""
    wait_until_idle(BACKGROUND_WAIT_SECONDS, stop=stop)


# How often a waiting one-time pass looks whether the library scan it waits for has ended.
SCAN_POLL_SECONDS = 1.0


def wait_for_requests_and_scan(stop, scan_running) -> None:
    """Hold a one-time pass until no request is in flight and no library scan is starting or running. The request that
    starts a scan marks it before it is answered: a pass that waited for requests alone was let go by that very
    answer and worked beside the scan's start."""
    while not stop.is_set():
        while scan_running() and not stop.wait(SCAN_POLL_SECONDS):
            pass
        wait_between_requests(stop)
        if not scan_running():
            return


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
        # The response start is sent on this same thread, the event loop's, so its thread clock is read there again.
        steps = {"arrived": perf_counter(), "scope": scope, "threadpool_at_arrival": _threadpool_counts(),
                 "cpu_at_arrival": (process_time(), thread_time()), "lease_waits": []}
        _started()
        counted = True
        handling = _handling_request.set(True)
        timing = _request_steps.set(steps)

        async def send_and_release(message):
            nonlocal counted
            if counted and message["type"] == "http.response.start":
                counted = False
                _finished()
                _log_slow_request(scope, steps, message.get("status"))
            await send(message)

        try:
            await self.app(scope, receive, send_and_release)
        finally:
            _request_steps.reset(timing)
            _handling_request.reset(handling)
            if counted:
                _finished()
