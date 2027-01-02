"""Trial only, never merged: where a /status request spends its time, written by the E2E app's launcher.

Each part's wall time stands beside its thread's and the process's processor time. While a /status is out for longer than
LOOK_FROM seconds, a watcher notes what the app's database sessions wait for and where the Python threads stand.
Every database connection the app opens is noted too: its pool or the function that opens it, its start, its length and its server process,
and so is each session lease's wait for its connection.
Numbers, table names, pool names and function names only."""
from __future__ import annotations

import ctypes
import json
import re
import sys
import threading
import time
from contextvars import ContextVar
from pathlib import Path

OUT = Path(__file__).resolve().parents[3] / "test-results/regression-gates/status-parts/current/app.jsonl"
LOOK_FROM, LOOK_EVERY, LOOKS = 0.045, 0.02, 15
_record: ContextVar[dict | None] = ContextVar("status_parts_trial", default=None)
_live: list[dict] = []
_wake = threading.Event()
_write_lock = threading.Lock()
_opening = threading.local()
_TABLE = re.compile(r"\b(?:from|into|update|select)\s+([a-z_]+\.[a-z_0-9]+)", re.IGNORECASE)


def _write(entry: dict) -> None:
    with _write_lock, OUT.open("a", encoding="utf-8") as out:
        out.write(json.dumps(entry) + "\n")


def _label(query) -> str:
    text = query if isinstance(query, str) else query.decode("utf-8", "replace") if isinstance(query, bytes) else ""
    found = _TABLE.search(text)
    return found.group(1).lower() if found else (text.split() or ["composed"])[0].lower()[:20]


def _machine() -> tuple[int, int]:
    values = [ctypes.c_ulonglong() for _ in range(3)]
    ctypes.windll.kernel32.GetSystemTimes(*(ctypes.byref(value) for value in values))
    idle, kernel, user = (value.value // 10_000 for value in values)
    return idle, kernel + user


class _Part:
    def __init__(self, record: dict, name: str) -> None:
        self.record, self.name = record, name

    def __enter__(self):
        self.start, self.thread, self.process = time.perf_counter(), time.thread_time(), time.process_time()
        return self

    def __exit__(self, *_exc) -> None:
        now = time.perf_counter()
        self.record["parts"].append([
            self.name, round((self.start - self.record["t0"]) * 1000, 1), round((now - self.start) * 1000, 1),
            round((time.thread_time() - self.thread) * 1000, 1), round((time.process_time() - self.process) * 1000, 1)])


def _stacks() -> list[str]:
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    found = []
    for ident, frame in sys._current_frames().items():
        if ident == threading.get_ident():
            continue
        innermost = f"{Path(frame.f_code.co_filename).stem}.{frame.f_code.co_name}:{frame.f_lineno}"
        own = []
        while frame is not None and len(own) < 4:
            if "music_app" in frame.f_code.co_filename:
                own.append(f"{Path(frame.f_code.co_filename).stem}.{frame.f_code.co_name}:{frame.f_lineno}")
            frame = frame.f_back
        if own:
            found.append(f"{names.get(ident, '?')[:28]} | {innermost} | {' < '.join(own)}")
    return found


_SESSIONS = """select pid, state, wait_event_type, wait_event, query, pg_blocking_pids(pid) as blockers,
  round(extract(epoch from clock_timestamp() - query_start) * 1000) as ms, backend_type,
  round(extract(epoch from clock_timestamp() - backend_start) * 1000) as age
  from pg_stat_activity where pid <> pg_backend_pid() and datname = current_database() and state <> 'idle'"""


def _watch(database_url: str) -> None:
    import psycopg

    connection = psycopg.connect(database_url, autocommit=True)
    connection.execute(_SESSIONS).fetchall()
    while True:
        _wake.wait()
        _wake.clear()
        for record in list(_live):
            time.sleep(max(0.0, record["t0"] + LOOK_FROM - time.perf_counter()))
            for _ in range(LOOKS):
                if record not in _live:
                    break
                at = round((time.perf_counter() - record["t0"]) * 1000, 1)
                stacks = _stacks()
                sessions = [
                    [pid, state, kind, event, _label(query), blockers, int(ms or 0), backend, int(age)]
                    for pid, state, kind, event, query, blockers, ms, backend, age in connection.execute(_SESSIONS).fetchall()]
                taken = round((time.perf_counter() - record["t0"]) * 1000 - at, 1)
                record["looks"].append({"at": at, "took": taken, "sessions": sessions, "threads": stacks})
                time.sleep(LOOK_EVERY)


def _session_pool() -> list[int] | None:
    from music_app.services import postgres_connections

    for key, pool in list(postgres_connections._pools.items()):
        if key[1:] == ("session",):
            return [pool.min_size, pool.get_stats().get("pool_size", 0)]
    return None


def _note_connections() -> None:
    import psycopg
    import psycopg_pool

    from music_app.services import postgres_connections

    connect, pool_connect = psycopg.Connection.connect.__func__, psycopg_pool.ConnectionPool._connect

    def noted_pool_connect(self, *args, **options):
        found = [key[1:] for key, pool in list(postgres_connections._pools.items()) if pool is self]
        _opening.pool = " ".join(map(str, found[0])) if found else "pool"
        try:
            return pool_connect(self, *args, **options)
        finally:
            _opening.pool = None

    def noted_connect(cls, *args, **options):
        epoch, start = time.time() * 1000, time.perf_counter()
        opener = getattr(_opening, "pool", None)
        if opener is None:
            caller = sys._getframe(1)
            opener = f"{Path(caller.f_code.co_filename).stem}.{caller.f_code.co_name}"
        connection = connect(cls, *args, **options)
        _write({"opened": opener, "epoch": epoch,
                "ms": round((time.perf_counter() - start) * 1000, 1), "pid": connection.info.backend_pid})
        return connection

    psycopg_pool.ConnectionPool._connect = noted_pool_connect
    psycopg.Connection.connect = classmethod(noted_connect)
    psycopg.connect = psycopg.Connection.connect


SIDES = {"today": 3, "three": 3, "four": 4, "five": 5}


def session_pool_class(side: str, note):
    """What `postgres_connections.session_pool_class` is on this side; it also notes how long each session lease waits."""
    from music_app.services.session_connection_pool import session_pool_class as in_quiet

    def chosen(pool_class):
        class NotedPool(pool_class if side == "today" else in_quiet(pool_class)):
            def getconn(self, timeout=None):
                epoch, start = time.time() * 1000, time.perf_counter()
                connection = super().getconn(timeout)
                note({"sessionWait": round((time.perf_counter() - start) * 1000, 2), "epoch": epoch})
                return connection

        return NotedPool

    return chosen


def choose_side() -> None:
    from music_app.services import postgres_connections

    side = OUT.with_name("side.txt").read_text(encoding="utf-8").strip()
    if postgres_connections._SAVE_POOLS["session", 0] != SIDES["today"]:
        raise RuntimeError("the trial's sides are not what it was written for")
    postgres_connections.session_pool_class = session_pool_class(side, _write)
    postgres_connections._SAVE_POOLS["session", 0] = SIDES[side]
    _write({"side": side, "sessionMinimum": postgres_connections._warm_minimum("session", 0)})


def install(database_url: str) -> None:
    import anyio.to_thread
    import psycopg
    import psycopg_pool

    OUT.parent.mkdir(parents=True, exist_ok=True)
    _note_connections()
    run_sync = anyio.to_thread.run_sync

    async def timed_run_sync(func, *args, **options):
        record = _record.get()
        if record is None:
            return await run_sync(func, *args, **options)
        inner = getattr(func, "func", func)
        name = getattr(inner, "__name__", type(inner).__name__)

        def timed(*values):
            with _Part(record, f"runs {name}"):
                return func(*values)

        with _Part(record, f"asks {name}"):
            return await run_sync(timed, *args, **options)

    anyio.to_thread.run_sync = timed_run_sync

    def wrap(owner, method: str, name) -> None:
        original = getattr(owner, method)

        def timed(self, *args, **options):
            record = _record.get()
            if record is None:
                return original(self, *args, **options)
            with _Part(record, name(args)):
                return original(self, *args, **options)

        setattr(owner, method, timed)

    wrap(psycopg_pool.ConnectionPool, "getconn", lambda _args: "pool getconn")
    wrap(psycopg_pool.ConnectionPool, "putconn", lambda _args: "pool putconn")
    wrap(psycopg.Cursor, "execute", lambda args: f"sql {_label(args[0]) if args else '?'}")
    wrap(psycopg.Connection, "commit", lambda _args: "commit")
    wrap(psycopg.Connection, "rollback", lambda _args: "rollback")
    threading.Thread(target=_watch, args=(database_url,), daemon=True, name="status-parts-watch").start()


def asgi(app):
    async def answer(scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith("/static/"):
            await app(scope, receive, send)
            return
        status = scope["path"] == "/status"
        record = {"route": "/".join(scope["path"].split("/")[:3]), "method": scope["method"], "epoch": time.time() * 1000,
                  "t0": time.perf_counter(), "parts": [], "looks": []}
        process, machine = time.process_time(), _machine()
        token = _record.set(record) if status else None
        if status:
            _live.append(record)
            _wake.set()

        async def timed_send(message):
            if message["type"] == "http.response.start":
                record["answered"] = round((time.perf_counter() - record["t0"]) * 1000, 1)
            await send(message)

        try:
            await app(scope, receive, timed_send)
        finally:
            if status:
                _record.reset(token)
                _live.remove(record)
            idle, total = (after - before for after, before in zip(_machine(), machine))
            _write({**{key: value for key, value in record.items() if key != "t0"},
                    "ms": round((time.perf_counter() - record["t0"]) * 1000, 1),
                    "sessionPool": _session_pool() if status else None,
                    "appCpu": round((time.process_time() - process) * 1000, 1),
                    "machineBusy": round(1 - idle / total, 2) if total else None})

    return answer
