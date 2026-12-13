"""DIAGNOSTIC ONLY (branch claude/diag-nav032-stall-probe, never for main): names what holds a request.

FTC-GALLERY-NAV-032 (run 49061020489): a /view-data request waited ~3.07 s before its handler, with a silent
server log. This probe watches, from threads of its own, every way the server can stall and logs each stall
with every thread's stack:
- requests in flight longer than STUCK_MS (with the last step each reached),
- event-loop lag (a call_soon_threadsafe callback that runs late),
- anyio threadpool lag (a no-op run_sync from the loop that starts late),
- interpreter lag (a short sleep that wakes late: GIL or scheduler),
- Postgres lag (`select 1` on a connection of its own) and, on any stall, pg_stat_activity and checkpoint stats,
- garbage-collector passes longer than GC_MS.
It also logs pg_stat_checkpointer whenever a checkpoint completes, so stalls can be lined up with checkpoints.
"""
from __future__ import annotations

import asyncio
import gc
import logging
import sys
import threading
import traceback
from time import perf_counter, sleep

_LOGGER = logging.getLogger("music_app.diag_stall")
STUCK_MS = 700.0
LAG_MS = 300.0
GC_MS = 100.0
_inflight: dict[int, tuple[dict, str]] = {}
_inflight_lock = threading.Lock()
_loop = None
_started = False
_last_dump = 0.0
_gc_started = {}


def note_request(steps: dict, scope) -> int:
    key = id(steps)
    with _inflight_lock:
        _inflight[key] = (steps, f"{scope.get('method')} {scope.get('path')} client={scope.get('client')}")
    return key


def forget_request(key: int) -> None:
    with _inflight_lock:
        _inflight.pop(key, None)


def note_loop() -> None:
    global _loop
    if _loop is None:
        try:
            _loop = asyncio.get_running_loop()
        except RuntimeError:
            pass


def _stacks() -> str:
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    out = []
    for ident, frame in sys._current_frames().items():
        stack = traceback.extract_stack(frame)[-14:]
        out.append(f"--- thread {names.get(ident, '?')} ({ident})\n" + "".join(traceback.format_list(stack)))
    return "\n".join(out)


def _dump(reason: str, database_url: str) -> None:
    global _last_dump
    now = perf_counter()
    if now - _last_dump < 1.0:
        _LOGGER.warning("DIAG stall %s (stacks suppressed, dumped %.0f ms ago)", reason, (now - _last_dump) * 1000)
        return
    _last_dump = now
    _LOGGER.warning("DIAG stall %s gc_counts=%s\n%s", reason, gc.get_count(), _stacks())
    if not database_url:  # never the libpq defaults (they name the local production server)
        return
    threading.Thread(target=_pg_snapshot, args=(database_url, reason), daemon=True, name="diag-pg-snapshot").start()


def _connect(database_url: str):
    import psycopg

    if not database_url:
        raise RuntimeError("no database URL")
    return psycopg.connect(database_url, autocommit=True, connect_timeout=10)


def _pg_snapshot(database_url: str, reason: str) -> None:
    started = perf_counter()
    try:
        with _connect(database_url) as connection:
            rows = connection.execute(
                "select pid, backend_type, state, wait_event_type, wait_event, "
                "round(extract(epoch from now() - query_start) * 1000) as query_ms, left(query, 120) "
                "from pg_stat_activity where pid <> pg_backend_pid() and (state <> 'idle' or backend_type <> 'client backend')"
            ).fetchall()
            checkpoint = connection.execute("select * from pg_stat_checkpointer").fetchone()
        _LOGGER.warning("DIAG pg snapshot for %s (%.0f ms): checkpointer=%s activity=%s",
                        reason, (perf_counter() - started) * 1000, checkpoint, rows)
    except Exception as error:
        _LOGGER.warning("DIAG pg snapshot for %s failed after %.0f ms: %r", reason, (perf_counter() - started) * 1000, error)


def _gc_callback(phase, info) -> None:
    if phase == "start":
        _gc_started["at"] = perf_counter()
        return
    elapsed = (perf_counter() - _gc_started.get("at", perf_counter())) * 1000
    if elapsed >= GC_MS:
        _LOGGER.warning("DIAG gc pass generation=%s elapsed_ms=%.0f collected=%s thread=%s",
                        info.get("generation"), elapsed, info.get("collected"), threading.current_thread().name)


def _watch_requests_and_interpreter(database_url: str) -> None:
    reported = set()
    while True:
        started = perf_counter()
        sleep(0.05)
        lag = (perf_counter() - started - 0.05) * 1000
        if lag >= LAG_MS:
            _dump(f"interpreter lag_ms={lag:.0f}", database_url)
        now = perf_counter()
        with _inflight_lock:
            items = list(_inflight.items())
        for key, (steps, label) in items:
            age = (now - steps["arrived"]) * 1000
            if age >= STUCK_MS and key not in reported:
                reported.add(key)
                reached = {step: round((at - steps["arrived"]) * 1000) for step, at in steps.items() if step != "arrived"}
                _dump(f"request in flight {label} age_ms={age:.0f} steps_ms={reached}", database_url)
        live = {key for key, _ in items}
        reported &= live


def _watch_loop(database_url: str) -> None:
    import anyio

    async def threadpool_noop():
        queued = perf_counter()
        started = await anyio.to_thread.run_sync(perf_counter)
        return (started - queued) * 1000

    while True:
        sleep(0.1)
        loop = _loop
        if loop is None or loop.is_closed():
            continue
        ran = threading.Event()
        sent = perf_counter()
        try:
            loop.call_soon_threadsafe(ran.set)
        except RuntimeError:
            continue
        if not ran.wait(LAG_MS / 1000):
            _dump(f"event loop still blocked after {LAG_MS:.0f} ms", database_url)
            ran.wait(30)
            _LOGGER.warning("DIAG event loop lag_ms=%.0f", (perf_counter() - sent) * 1000)
            continue
        try:
            future = asyncio.run_coroutine_threadsafe(threadpool_noop(), loop)
            queued_ms = future.result(30)
        except Exception:
            continue
        if queued_ms >= LAG_MS:
            _dump(f"threadpool start lag_ms={queued_ms:.0f}", database_url)


def _watch_database(database_url: str) -> None:
    last_checkpoints = None
    connection = None
    ticks = 0
    while True:
        sleep(0.25)
        ticks += 1
        try:
            if connection is None or connection.closed:
                connection = _connect(database_url)
            started = perf_counter()
            connection.execute("select 1").fetchone()
            elapsed = (perf_counter() - started) * 1000
            if elapsed >= LAG_MS:
                _dump(f"postgres select 1 lag_ms={elapsed:.0f}", database_url)
            if ticks % 4 == 0:
                checkpoints = connection.execute("select * from pg_stat_checkpointer").fetchone()
                counts = checkpoints[:2] if checkpoints else None
                if last_checkpoints is not None and counts != last_checkpoints:
                    _LOGGER.warning("DIAG checkpoint completed: %s", checkpoints)
                elif last_checkpoints is None:
                    _LOGGER.warning("DIAG checkpointer at probe start: %s", checkpoints)
                last_checkpoints = counts
        except Exception as error:
            _LOGGER.warning("DIAG postgres probe error: %r", error)
            connection = None
            sleep(1)


def start(config) -> None:
    global _started
    if _started:
        return
    _started = True
    database_url = str((config or {}).get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    gc.callbacks.append(_gc_callback)
    for target in (_watch_requests_and_interpreter, _watch_loop, _watch_database):
        if target is _watch_database and not database_url:
            continue
        threading.Thread(target=target, args=(database_url,), daemon=True, name=f"diag-{target.__name__}").start()
    _LOGGER.warning("DIAG stall probe started (stuck %s ms, lag %s ms, gc %s ms)", STUCK_MS, LAG_MS, GC_MS)
