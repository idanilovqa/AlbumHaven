"""Small shared connection pools for request-scoped account repositories.

Every repository still executes its live queries and owns its transaction.
Reusing a TLS connection must never turn into caching actors, grants or sessions.
"""
from __future__ import annotations

import atexit
import contextvars
import logging
import re
import select
from collections.abc import Callable, Mapping, Sequence
from itertools import count
from contextlib import ExitStack, contextmanager
from threading import Condition, Lock, Thread, current_thread, get_ident
from time import monotonic, perf_counter, sleep
from weakref import WeakSet

from music_app.services import foreground_requests

try:  # Keep schema-independent tooling importable.
    from psycopg import Connection, Cursor, Error, OperationalError, ServerCursor
    from psycopg.conninfo import conninfo_to_dict
    from psycopg.pq import TransactionStatus
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool, PoolClosed, PoolTimeout
except ImportError:  # pragma: no cover
    Connection = None
    ConnectionPool = None
    Cursor = ServerCursor = None
    Error = OperationalError = RuntimeError
    TransactionStatus = None
    PoolTimeout = TimeoutError
    PoolClosed = RuntimeError
    conninfo_to_dict = None
    dict_row = None

_LOGGER = logging.getLogger(__name__)
_pools = {}
_lock = Lock()
# The pool connects in the background and retries a failed attempt, so against an unreachable
# database a checkout would wait out its whole timeout (freeze-guard backlog case 30). Only a pool
# with no live connection is unreachable: it fails checkouts at once with its own connection error.
# A pool that has a connection, idle or leased, serves or queues as usual whatever growth attempts
# do. The pool gives up a failed attempt after a few seconds rather than backing off for minutes,
# and every refused checkout asks it to connect again (a no-op while it is already trying). A
# failure nobody has met for that long says nothing about now: the next checkout waits for a fresh
# attempt, so the first request after a quiet outage is served.
_RECONNECT_GIVE_UP_SECONDS = 5.0
_connect_states: dict[object, "_ConnectState"] = {}


class _ConnectState:
    """A pool's live connections and, while it has none, why it could not open one."""

    def __init__(self):
        self._changed = Condition()
        self._connections = WeakSet()
        self._error = None
        self._error_seen_at = 0.0
        self._pool_closed = False

    def _has_live_connection(self) -> bool:
        return any(not connection.closed for connection in self._connections)

    def connected(self, connection) -> None:
        with self._changed:
            self._connections.add(connection)
            self._error = None
            self._changed.notify_all()

    def failed(self, error: Exception) -> None:
        with self._changed:
            if not self._has_live_connection():
                if self._error is None:  # the pool's own retries do not count as meeting it
                    self._error_seen_at = perf_counter()
                self._error = error
                self._changed.notify_all()

    def closed(self) -> None:
        """The pool closes: whoever waits for its connection stops waiting."""
        with self._changed:
            self._pool_closed = True
            self._changed.notify_all()

    def _raise_if_closed(self) -> None:
        # A closed pool still counts the connection it is asked for, but nothing is left to open it.
        if self._pool_closed:
            raise PoolClosed("the pool is closed")

    def require_connection(self, pool, timeout_seconds: float) -> bool:
        """Return once the pool has a live connection, and whether that meant waiting; raise if it
        cannot open one."""
        with self._changed:
            self._raise_if_closed()
            if self._has_live_connection():
                return False
            now = perf_counter()
            if now - self._error_seen_at > _RECONNECT_GIVE_UP_SECONDS:
                self._error = None
            self._error_seen_at = now
            error = self._error
        # Not through the pool's queue: timed-out waiters stay in it, and a full queue stops growth.
        _start_connection_attempt(pool)
        with self._changed:
            if error is None:
                if not self._changed.wait_for(
                    lambda: self._pool_closed or self._error or self._has_live_connection(), timeout_seconds,
                ):
                    raise PoolTimeout(f"couldn't get a connection after {timeout_seconds:.2f} sec")
                self._raise_if_closed()
                error = self._error
        if error is not None:
            raise OperationalError(f"Postgres is unreachable: {error}") from error
        return True


# Serializes changes to a pool's minimum: the warm minimum a lease sets, and the brief one a connection attempt sets.
_resize_lock = Lock()


def _start_connection_attempt(pool) -> None:
    """Have the pool open one connection now, or keep the attempt it already has under way."""
    # The check replaces idle connections the server dropped and tops a warm pool up to its minimum.
    pool.check()
    # A pool opens connections only to reach its minimum (psycopg-pool 3.3.4), so the minimum is raised for this
    # call to one more than are lent: the pool has no live connection, so those are dead, yet it counts them until
    # their holders return them. Resizing starts what it lacks. Restored at once, a failed attempt leaves no
    # reconnect loop behind, and a connection that succeeds idles out.
    with _resize_lock:
        minimum = pool.min_size
        needed = min(len(_holders_of(pool)) + 1, pool.max_size)
        if minimum < needed:
            pool.resize(needed, pool.max_size)
            pool.resize(minimum, pool.max_size)


# Leases each thread holds right now, by thread id. A lease taken while the thread already holds one
# comes from a pool one level deeper, so nested repository calls never wait on a connection their own
# request is holding: waits only ever go deeper, so pool exhaustion cannot deadlock. A lease released
# on another thread (a shared connection handed between workers) still unwinds its own thread's count.
_held: dict[int, int] = {}
# Who holds a connection of which pool since when. A lease that waited longer than this names them: two requests waited
# 2.2 s and ended together, and nothing said whether they had waited here (run 51022548035).
_SLOW_LEASE_SECONDS = 0.5
# One line per workload in this time, with how many it stands for: an exhausted pool delays every request.
_SLOW_LEASE_LOG_SECONDS = 10.0
_slow_lease_log_lock = Lock()
_slow_leases: dict[str, tuple[float, int]] = {}  # workload: when it last logged, the slow leases not logged since
_lease_ids = count()
# (pool, the borrowing request's scope or thread's name, since when)
_lease_holders: dict[int, tuple[object, object, float]] = {}
# Set while a warm-up opens the pools: connecting is its work, not a wait anyone met.
_warming = contextvars.ContextVar("album_haven_pool_warming", default=False)
# The default workload carries every request-path repository; the others keep their small pools.
_DEFAULT_WORKLOAD_MAX_SIZE = 8
_MAX_SIZE = 4
# The request-path pools keep this many connections open (11-25): opening one costs 75-210 ms and a fresh
# backend spends 0.4-2.7 s planning the search query, so the first request after a start or an idle spell
# paid both. Each pool starts cold and keeps its minimum only after a connection succeeded, so an
# unreachable database never leaves a reconnect loop behind (shutdown waits on it).
POOL_MIN_CONNECTIONS = 2
# The warm request pools, by workload and nesting depth, in the order a start warms them. What its first page needs
# comes first, the quick ones ahead: every response naming covers; every response naming tracks; gallery and search.
# Then Cover Look Up and the other request repositories; Cover Look Up's local images.
_WARM_POOLS = (
    ("cover-references", 0), ("track-references", 0), ("browse", 0), ("default", 0), ("cover_inventory", 0),
)
# A user's save is warm too: on cold backends the first save after a start took 2-3 times as long as the next
# (FTC-TAGS-032P). It holds its intent lock's session lease throughout, so after its first reads it leases one
# level deeper. One connection each: a backend stays slower until it has run a save's writes once, and
# consecutive saves reuse the one the last save warmed. The session lease's connection is never reused, but one
# stands open for it. Background work stays cold.
_SAVE_POOLS = (("session", 0), ("save", 0), ("save", 1), ("browse", 1), ("playback", 0))
# Connections above the minimum close after this long unused.
_MAX_IDLE_SECONDS = 120
# A connection last lent this long ago is checked before it is lent again, so one the server dropped while it
# sat idle is replaced instead of failing its request. The check costs a round trip only when its socket shows
# the server ended it (12-08: an empty query on every such lease added a statement to the request).
_IDLE_CHECK_SECONDS = 30.0
# Every connection the app opens, pooled, session or direct, asks TCP for keepalives (12-08): a database on another
# machine can vanish without closing the socket (a dropped network, a NAT or firewall idle timeout, a host losing
# power). The kernel then ends a connection whose peer stays silent for keepalives_idle + keepalives_interval *
# keepalives_count seconds, and tcp_user_timeout ends one whose sends stay unacknowledged that long, so its socket
# reads as ready: the idle check above replaces a pooled one instead of a request hanging on it, and a direct one
# (the change listener's LISTEN) fails its wait and reconnects. A value the database URL names wins.
# Windows applies the idle time and interval but always probes 10 times, and ignores tcp_user_timeout.
_TCP_KEEPALIVES = {
    "keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3, "tcp_user_timeout": 30000,
}
# Set while a lease replaces a connection its server ended: every connection the pool offers then is checked as an
# idle one, since a server restart ends the pool's other connections too.
_replacing = contextvars.ContextVar("album_haven_replacing_connection", default=False)
# Each workload's first-request statements, run on every connection its warm pool opens: by the start-up
# warm-up, and once it sits idle for a connection the pool opens later (a replacement or a spare).
_connection_warmers: dict[tuple[str, str], Callable[[Callable[..., object]], None]] = {}
# What a connection runs after those, a step at a time: the plans of statements the first page does not read. Known
# once a start has warmed every pool for its first page, so no connection opened meanwhile runs them before that.
_later_warmers: dict[tuple[str, str], Sequence[Callable[[Callable[..., object]], None]]] = {}
# One connection warms at a time across every pool, and never beside a request (11-28): warm-up reads running
# beside the first selected-artist request after a start pushed it past its budget.
_warm_up_lock = Lock()
# How long the start-up warm-up waits for requests to finish before it leaves the rest cold.
_FOREGROUND_WAIT_SECONDS = 30.0
# How long one pool's warm-up waits for its connections still opening or lent; any left then warm in the background.
_WARM_WAIT_SECONDS = 10.0
# What a borrower can change on the connection object. The pool's own reset only rolls back, so each
# checkout restores these (none needs a round trip): one caller's autocommit must never turn the next
# caller's transaction into separate commits.
_SESSION_DEFAULTS = (
    ("autocommit", False),
    ("isolation_level", None),
    ("read_only", None),
    ("deferrable", None),
    ("row_factory", dict_row),
    ("cursor_factory", Cursor),
    ("server_cursor_factory", ServerCursor),
    ("prepare_threshold", 5),
)
_SESSION_SETTINGS = frozenset(name for name, _default in _SESSION_DEFAULTS)
# State the server keeps for the session (an advisory lock, LISTEN) cannot be restored that way. Its
# holders lease from this workload, whose connections expire on return: closing one ends whatever its
# holder left behind, and the pool opens the replacement in the background.
_SESSION_WORKLOAD = "session"
# An edit holds its session lease through the media writes, so session leases need the request
# pool's headroom or a fifth concurrent save would wait for the first.
_LARGE_WORKLOADS = frozenset({"default", _SESSION_WORKLOAD})
# Background work that keeps one connection for its whole run leases it here, never from a warm request pool:
# the start-up warm-up waits for every connection of a pool it warms, so one lent for a whole run cost each
# start that whole wait, and every pool warmed after it stayed cold as long. Six users, one connection each:
# the one-time grouping passes, the empty-album retirement, the Series tree pass, the Loose Tracks store's
# one-time build, and the journal drain at a scan's end and when queued. The pool holds all six at once, opens
# a connection only when one is asked for and keeps none warm; a lease it cannot serve waits 30 s, then fails.
MAINTENANCE_WORKLOAD = "maintenance"
_MAINTENANCE_WORKLOAD_MAX_SIZE = 6
# A user's save leases its default-workload connections from a pool of its own (6.5, 11-23, row B3), so
# publications and browse reads holding every request connection never make a save wait or fail.
_SAVE_WORKLOAD = "save"
_SAVE_WORKLOAD_MAX_SIZE = 2
_user_save = contextvars.ContextVar("album_haven_user_save", default=False)
# Playback's default-workload leases come from a pool of its own (2026-12-08): a start's claim, actor refresh
# and reference reads never queue behind browse, cover look-up or save work holding request connections. One
# connection stays open, so a press never pays for connecting.
_PLAYBACK_WORKLOAD = "playback"
_PLAYBACK_WORKLOAD_MAX_SIZE = 4
_playback = contextvars.ContextVar("album_haven_playback", default=False)
# What the pools add up to, for whoever sizes one next. One process can open 52 connections at nesting depth 0
# (default 8, session 8, maintenance 6, playback 4, save 2, and 4 each for browse, cover-references,
# cover_inventory, track-references, background and live-events): 46 before the maintenance pool. A lease taken
# while its thread holds another comes from a further pool of 4 per workload and depth; save, browse and default
# are leased that way, 12 more. A web and a worker process together: 104 at depth 0, 128 with those nested
# pools (92 and 116 before), against a server default of max_connections = 100 that this repository does not
# configure. Pools open lazily and close what sits idle above their minimum, so the sum is a ceiling, not a
# count. Never a held pass in the background pool: the job platform leases there (enqueue, claims, worker
# status), 4 connections, and a long holder makes those calls wait 30 s and fail. Known long holders there:
# a scan's status sync (library_scan_job, one connection for the scan's life), the file identity backfill
# (its one-time pass) and the in-process gallery catch-up job.


@contextmanager
def playback_connections():
    """While active (in this context), default-workload leases come from the playback workload."""
    token = _playback.set(True)
    try:
        yield
    finally:
        _playback.reset(token)


@contextmanager
def user_save_connections():
    """While active (in this context and the thread-pool calls it makes), default-workload leases come
    from the save workload."""
    token = _user_save.set(True)
    try:
        yield
    finally:
        _user_save.reset(token)


def _observe_pool_lease(
    observer: Callable[[Mapping[str, object]], None] | None,
    event: str,
    *,
    workload: str,
    elapsed_ms: float,
    pool,
) -> None:
    if observer is None:
        return
    try:
        payload = {
            "event": event,
            "workload": workload,
            "held_ms" if event == "released" else "wait_ms": elapsed_ms,
            **pool.get_stats(),
        }
        observer(payload)
    except Exception:
        return


def pooled_connection(
    database_url: str,
    *,
    workload: str = "default",
    lease_observer: Callable[[Mapping[str, object]], None] | None = None,
    checkout_timeout_seconds: float | None = None,
):
    if not isinstance(database_url, str) or not database_url.strip():
        raise RuntimeError("Postgres configuration is required.")
    normalized_workload = str(workload or "").strip()
    if not normalized_workload:
        raise RuntimeError("Postgres pool workload is required.")
    if ConnectionPool is None:
        raise RuntimeError("psycopg pool support is required; install the application requirements.")
    if normalized_workload == "default" and _user_save.get():
        normalized_workload = _SAVE_WORKLOAD
    elif normalized_workload == "default" and _playback.get():
        normalized_workload = _PLAYBACK_WORKLOAD
    depth = _held.get(get_ident(), 0)
    pool_key = _pool_key(database_url, normalized_workload, depth)
    warm_minimum = _warm_minimum(normalized_workload, depth)
    with _lock:
        pool = _pools.get(pool_key)
        if pool is None:
            connect_state = _connect_states[pool_key] = _ConnectState()
            warmer_key = (database_url, normalized_workload) if warm_minimum else None
            pool = ConnectionPool(
                conninfo=database_url,
                connection_class=_state_recording_connection_class(connect_state),
                min_size=0,
                max_size=_pool_max_size(normalized_workload, depth),
                max_waiting=32,
                timeout=30, max_idle=_MAX_IDLE_SECONDS,
                max_lifetime=0 if normalized_workload == _SESSION_WORKLOAD else 600,
                configure=lambda connection: _configure_new_connection(connection, pool_key, warmer_key),
                check=_prepare_loan,
                reconnect_timeout=_RECONNECT_GIVE_UP_SECONDS,
                kwargs={**tcp_keepalives(database_url), "row_factory": dict_row, "connect_timeout": 15},
                open=True,
            )
            _pools[pool_key] = pool
        connect_state = _connect_states.get(pool_key)
    checkout_started = perf_counter()
    timeout_seconds = max(0.001, float(checkout_timeout_seconds)) if checkout_timeout_seconds is not None else None
    try:
        checkout = _pool_checkout(pool, timeout_seconds)
    except PoolTimeout:
        _observe_pool_lease(
            lease_observer,
            "timeout",
            workload=normalized_workload,
            elapsed_ms=(perf_counter() - checkout_started) * 1000,
            pool=pool,
        )
        raise
    return _lease_connection(
        checkout,
        pool=pool,
        # Only a pool that connects through the recording class can report its connections.
        connect_state=connect_state if hasattr(pool, "connection_class") else None,
        timeout_seconds=timeout_seconds,
        workload=normalized_workload,
        lease_observer=lease_observer,
        warm_minimum=warm_minimum,
    )


# How long a gallery answer's added read tries for a connection seen idle. The pool has no lease without a wait, and
# its clock may step 16 ms at a time on Windows: a shorter try gives up beside an idle connection.
_GALLERY_ADDITION_WAIT_SECONDS = 0.05


@contextmanager
def gallery_addition_connection(database_url: str):
    """For the short reads a gallery answer adds once its page is built and the page's connection is returned. An idle
    gallery connection serves them, mostly the page's own. When all are lent they take a request connection, so many
    pages at once never wait on each other for these reads."""
    pool = _pools.get(_pool_key(database_url, "browse", _held.get(get_ident(), 0)))
    idle = pool is not None and pool.get_stats().get("pool_available", 0)
    with ExitStack() as lease:
        connection = None
        if idle:
            try:
                connection = lease.enter_context(pooled_connection(
                    database_url, workload="browse", checkout_timeout_seconds=_GALLERY_ADDITION_WAIT_SECONDS))
            except PoolTimeout:  # another page took it since
                pass
        yield connection if connection is not None else lease.enter_context(pooled_connection(database_url))


def tcp_keepalives(database_url: str) -> dict:
    """The keepalive settings to pass to `psycopg.connect` (or a pool) for this URL, for every connection the app
    opens: keyword arguments override the URL's, so only the settings the URL leaves out are returned."""
    if conninfo_to_dict is None:  # pragma: no cover
        return {}
    try:
        named = conninfo_to_dict(database_url)
    except Error:  # connecting reports the malformed URL
        named = {}
    return {name: value for name, value in _TCP_KEEPALIVES.items() if name not in named}


def _borrower_name(borrower) -> str:
    return borrower if isinstance(borrower, str) else foreground_requests.request_route(borrower)


def _holders_of(pool) -> list[tuple[object, float]]:
    return [(holder, since) for held, holder, since in list(_lease_holders.values()) if held is pool]


def _log_slow_lease(pool, workload: str, borrower, wait_started: float, holders: list[tuple[object, float]]) -> None:
    """Names a slow lease's pool and who held its connections when the wait began. No path, statement or value."""
    now = perf_counter()
    if now - wait_started < _SLOW_LEASE_SECONDS or _warming.get():
        return
    with _slow_lease_log_lock:
        logged_at, unlogged = _slow_leases.get(workload, (None, 0))
        if logged_at is not None and now - logged_at < _SLOW_LEASE_LOG_SECONDS:
            _slow_leases[workload] = (logged_at, unlogged + 1)
            return
        _slow_leases[workload] = (now, 0)
    stats = pool.get_stats()
    _LOGGER.warning(
        "Slow Postgres lease workload=%s wait_ms=%.0f borrower=%s pool_size=%s pool_max=%s waiting=%s "
        "not_logged_since_last=%s held_by=%s",
        workload, (now - wait_started) * 1000, _borrower_name(borrower), stats.get("pool_size"), pool.max_size,
        stats.get("requests_waiting", 0), unlogged,
        [f"{_borrower_name(holder)} for {(wait_started - since) * 1000:.0f} ms" for holder, since in holders],
    )


def _pool_checkout(pool, timeout_seconds: float | None):
    return pool.connection(timeout=timeout_seconds) if timeout_seconds is not None else pool.connection()


def _pool_key(database_url: str, workload: str, depth: int) -> tuple:
    return (database_url, workload) if depth == 0 else (database_url, workload, depth)


def _warm_minimum(workload: str, depth: int) -> int:
    if (workload, depth) in _SAVE_POOLS:
        return 1
    return POOL_MIN_CONNECTIONS if (workload, depth) in _WARM_POOLS else 0


def _pool_max_size(workload: str, depth: int) -> int:
    if depth == 0 and workload == _SAVE_WORKLOAD:
        return _SAVE_WORKLOAD_MAX_SIZE
    if depth == 0 and workload == _PLAYBACK_WORKLOAD:
        return _PLAYBACK_WORKLOAD_MAX_SIZE
    if depth == 0 and workload == MAINTENANCE_WORKLOAD:
        return _MAINTENANCE_WORKLOAD_MAX_SIZE
    return _DEFAULT_WORKLOAD_MAX_SIZE if depth == 0 and workload in _LARGE_WORKLOADS else _MAX_SIZE


def _restore_session_defaults(connection) -> None:
    for name, default in _SESSION_DEFAULTS:
        if getattr(connection, name) != default:
            setattr(connection, name, default)


def _prepare_loan(connection) -> None:
    now = monotonic()
    idle = now - getattr(connection, "_album_haven_lent_at", now) >= _IDLE_CHECK_SECONDS
    if (idle or _replacing.get()) and _may_be_dropped(connection):
        ConnectionPool.check_connection(connection)  # raising makes the pool discard and replace it
    connection._album_haven_lent_at = now
    _restore_session_defaults(connection)


def _may_be_dropped(connection) -> bool:
    # Without a round trip: a server that ends a backend (restart, termination, idle timeout) sends its notice
    # and closes the socket, which then reads as ready. An idle healthy connection has nothing to read.
    if connection.closed:
        return True
    try:
        readable, _writable, _failed = select.select([connection.fileno()], [], [], 0)
    except (AttributeError, OSError, ValueError, OperationalError):
        return True
    return bool(readable)


def _configure_new_connection(connection, pool_key, warmer_key) -> None:
    # Never here: warming while the pool opens a connection keeps it from the request that may want it. A
    # connection the pool opened later (a replacement, a spare) is warmed once it sits idle.
    warm = _connection_warmers.get(warmer_key)
    if warm is not None:
        Thread(target=_warm_pool_later, args=(pool_key, warm, _later_warmers.get(warmer_key, ())),
               name="albumhaven-postgres-rewarm", daemon=True).start()


def _warm_pool_later(pool_key, warm, later=()) -> None:
    pool = _pools.get(pool_key)
    if pool is None:
        return
    try:
        _warm_idle_connections(pool, warm, later)
    except Exception as error:  # the pool closed meanwhile
        _LOGGER.debug("Postgres connection warm-up stopped: %s", error)


def _state_recording_connection_class(connect_state: _ConnectState):
    if Connection is None:  # pragma: no cover
        return None

    class _StateRecordingConnection(Connection):
        @classmethod
        def connect(cls, *args, **kwargs):
            try:
                connection = super().connect(*args, **kwargs)
            except Exception as error:
                connect_state.failed(error)
                raise
            connect_state.connected(connection)
            return connection

    return _StateRecordingConnection


@contextmanager
def _lease_connection(
    checkout,
    *,
    pool,
    connect_state: _ConnectState | None,
    timeout_seconds: float | None,
    workload: str,
    lease_observer: Callable[[Mapping[str, object]], None] | None,
    warm_minimum: int = 0,
):
    borrower = foreground_requests.current_request() or current_thread().name
    held_at_start = _holders_of(pool)
    wait_started = perf_counter()
    acquired = False
    acquired_at = 0.0

    def connected(checkout, started: float):
        if connect_state is not None:
            timeout = timeout_seconds or pool.timeout
            if connect_state.require_connection(pool, timeout):
                # Connecting and leasing share one timeout: lease with what connecting left of it.
                return pool.connection(timeout=max(0.001, timeout - (perf_counter() - started)))
        return checkout

    try:
        checkout = connected(checkout, wait_started)
        with ExitStack() as checkouts:
            connection = checkouts.enter_context(checkout)

            def replace(ended):
                settings = {name: getattr(ended, name) for name in _SESSION_SETTINGS}
                holding = _lease_holders.pop(lease_id)
                checkouts.close()  # the pool discards the ended connection and opens another
                token = _replacing.set(True)
                try:
                    fresh = checkouts.enter_context(connected(_pool_checkout(pool, timeout_seconds), perf_counter()))
                finally:
                    _replacing.reset(token)
                _lease_holders[lease_id] = holding
                for name, value in settings.items():
                    if getattr(fresh, name) != value:
                        setattr(fresh, name, value)
                return fresh

            acquired_at = perf_counter()
            acquired = True
            foreground_requests.note_lease_wait((acquired_at - wait_started) * 1000)
            _log_slow_lease(pool, workload, borrower, wait_started, held_at_start)
            lease_id = next(_lease_ids)
            _lease_holders[lease_id] = (pool, borrower, acquired_at)
            holder = get_ident()
            _held[holder] = _held.get(holder, 0) + 1
            if pool.min_size < warm_minimum:
                with _resize_lock:
                    if pool.min_size < warm_minimum:
                        pool.resize(warm_minimum, pool.max_size)
            _observe_pool_lease(
                lease_observer,
                "acquired",
                workload=workload,
                elapsed_ms=(acquired_at - wait_started) * 1000,
                pool=pool,
            )
            yield _PooledLease(connection, replace)
    except PoolTimeout:
        if not acquired:
            foreground_requests.note_lease_wait((perf_counter() - wait_started) * 1000)
            _log_slow_lease(pool, workload, borrower, wait_started, held_at_start)
            _observe_pool_lease(
                lease_observer,
                "timeout",
                workload=workload,
                elapsed_ms=(perf_counter() - wait_started) * 1000,
                pool=pool,
            )
        raise
    finally:
        if acquired:
            _lease_holders.pop(lease_id, None)
            if _held[holder] > 1:
                _held[holder] -= 1
            else:
                del _held[holder]
            _observe_pool_lease(
                lease_observer,
                "released",
                workload=workload,
                elapsed_ms=(perf_counter() - acquired_at) * 1000,
                pool=pool,
            )


# A statement that only reads: one SELECT, WITH, VALUES, TABLE or SHOW statement naming nothing that writes, takes a
# lock or changes what a rollback cannot restore (a sequence, a session setting, an advisory lock, a notification).
_LEADING_COMMENTS = r"(?:\s+|--[^\n]*(?:\n|$)|/\*.*?\*/)*"
_READ_STATEMENT = re.compile(_LEADING_COMMENTS + r"(?:select|with|values|table|show|set\s+local)\b", re.IGNORECASE | re.DOTALL)
_MAY_CHANGE_STATE = re.compile(
    r";\s*\S|\b(?:insert|update|delete|merge|truncate|copy|call|do|lock|into|nextval|setval|set_config"
    r"|pg_advisory\w*|pg_notify|pg_terminate_backend|pg_cancel_backend|lo_\w+|dblink\w*)\b",
    re.IGNORECASE,
)


def _only_reads(query) -> bool:
    if isinstance(query, bytes):
        text = query.decode("utf-8", "replace")
    elif isinstance(query, str):
        text = query
    else:  # a composed statement
        try:
            text = query.as_string(None)
        except Exception:
            return False
    return bool(_READ_STATEMENT.match(text)) and not _MAY_CHANGE_STATE.search(text)


def _may_send_again(connection, query) -> bool:
    """Whether a statement that failed on this connection may be sent again on another one."""
    # Only when the connection itself broke: a query error (a timeout, a cancel, a conflict) is the statement's own
    # outcome and leaves the connection usable.
    if not getattr(connection, "broken", False):
        return False
    # In autocommit the server may have committed the statement before the connection broke. Otherwise the server
    # rolls back the transaction of a connection it lost, so a statement that only reads left nothing behind, nor did
    # a `set local`, whose setting is the transaction's own.
    return not connection.autocommit and _only_reads(query)


# What a borrower may read or set on a lease before its first statement without settling it on its connection.
_PASSIVE_ATTRIBUTES = _SESSION_SETTINGS | {"closed", "broken", "info"}


class _PooledLease:
    """A pool lease's connection: everything is the leased connection itself, except its first statement.

    When the server ended the connection while it sat in the pool (12-08: a restart, a termination, a network drop the
    lease's idle check could not see yet), the lease's first statement fails with the connection. A statement that
    only reads, outside autocommit, cannot have changed anything, so it is sent once more on a fresh connection that
    keeps the settings made on the lease. Anything else the borrower does first (a cursor, a transaction block, a
    second statement) settles the lease on its connection, and failures reach the caller as they are."""

    __slots__ = ("_connection", "_replace")

    def __init__(self, connection, replace: Callable[[object], object]):
        object.__setattr__(self, "_connection", connection)
        object.__setattr__(self, "_replace", replace)  # None once settled on its connection

    def _settle(self):
        replace = self._replace
        object.__setattr__(self, "_replace", None)
        return replace

    def __getattr__(self, name: str):
        if name not in _PASSIVE_ATTRIBUTES:
            self._settle()
        return getattr(self._connection, name)

    def __setattr__(self, name: str, value) -> None:
        if name not in _SESSION_SETTINGS:
            self._settle()
        setattr(self._connection, name, value)

    def __eq__(self, other) -> bool:
        return self._connection == (other._connection if isinstance(other, _PooledLease) else other)

    def __hash__(self) -> int:
        return hash(self._connection)

    def __enter__(self):
        self._settle()
        self._connection.__enter__()
        return self

    def __exit__(self, *exc_info):
        return self._connection.__exit__(*exc_info)

    def execute(self, query, *args, **kwargs):
        replace = self._settle()
        try:
            return self._connection.execute(query, *args, **kwargs)
        except OperationalError:
            if replace is None or not _may_send_again(self._connection, query):
                raise
            _LOGGER.info("Postgres connection ended by its server; its first read goes to a fresh connection")
            object.__setattr__(self, "_connection", replace(self._connection))
            return self._connection.execute(query, *args, **kwargs)


class _ReleasedConnection:
    """What a released lease holds in place of the connection its next borrower may be using."""

    closed = True

    def __getattr__(self, name: str):
        raise OperationalError("the connection is closed")

    def __setattr__(self, name: str, value) -> None:
        raise OperationalError("the connection is closed")


_RELEASED = _ReleasedConnection()


class _LeasedConnection:
    """A pool lease used like a `psycopg.connect()` connection.

    `with` commits on success and rolls back on error, then returns the
    connection to the pool; `close()` rolls back what was not committed and
    returns it. Everything else is the leased connection itself, until it is
    returned: from then on the lease is a closed connection."""

    def __init__(self, database_url: str, workload: str, checkout_timeout_seconds: float | None = None):
        wait = {} if checkout_timeout_seconds is None else {"checkout_timeout_seconds": checkout_timeout_seconds}
        self._lease = pooled_connection(database_url, workload=workload, **wait)
        self._connection = self._lease.__enter__()

    def __getattr__(self, name: str):
        return getattr(self._connection, name)

    def __setattr__(self, name: str, value) -> None:
        # Settings such as `autocommit` belong to the leased connection, not to this wrapper.
        if name in ("_lease", "_connection"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._connection, name, value)

    def __enter__(self):
        if self._lease is None:
            raise OperationalError("the connection is closed")
        return self

    def __exit__(self, exc_type, exc, traceback):
        self._release(exc_type, exc, traceback)

    def close(self) -> None:
        try:
            if self._lease is not None:
                self._connection.rollback()
        finally:
            self._release(None, None, None)

    def _release(self, exc_type, exc, traceback) -> None:
        lease, self._lease = self._lease, None
        # Before the pool can hand the connection on, not after.
        self._connection = _RELEASED
        if lease is not None:
            lease.__exit__(exc_type, exc, traceback)


def leased_connection(
    database_url: str, *, workload: str = "default", checkout_timeout_seconds: float | None = None,
) -> _LeasedConnection:
    """A shared-pool connection for repositories written against `psycopg.connect()`. It waits the pool's own
    time for a connection, or `checkout_timeout_seconds`."""
    return _LeasedConnection(database_url, workload, checkout_timeout_seconds)


def session_connection(database_url: str) -> _LeasedConnection:
    """A lease for session state such as a session advisory lock; its connection is never reused."""
    return _LeasedConnection(database_url, _SESSION_WORKLOAD)


def execute_on_one_plan(connection, query, params):
    """Runs a large statement on a plan its connection makes once and keeps, for one that takes longer to plan than
    to run. Postgres remakes it when a table it reads is altered or analyzed. The setting ends with the statement
    (two short statements around it), or with the transaction when the statement fails."""
    connection.execute("set local plan_cache_mode = force_generic_plan")
    cursor = connection.execute(query, params, prepare=True)
    connection.execute("set local plan_cache_mode to default")
    return cursor


def end_read(connection) -> None:
    """Ends a transaction that only read. The driver drops every statement a connection keeps prepared on a rollback, so
    a read Postgres accepted commits, which keeps the plans of the statements after it. A failed one rolls back."""
    transaction = getattr(connection, "pgconn", None)
    if transaction is not None and transaction.transaction_status == TransactionStatus.INTRANS:
        connection.commit()
    elif callable(rollback := getattr(connection, "rollback", None)):
        rollback()


class _BorrowedConnection:
    """A warm-up's connection, used like a `psycopg.connect()` one: leaving `with` or closing ends its read."""

    def __init__(self, connection):
        object.__setattr__(self, "_connection", connection)

    def __getattr__(self, name: str):
        return getattr(self._connection, name)

    def __setattr__(self, name: str, value) -> None:
        setattr(self._connection, name, value)

    def __enter__(self):
        return self

    def __exit__(self, *_exc_info):
        end_read(self._connection)

    def close(self) -> None:
        end_read(self._connection)


class _WarmUpYielded(BaseException):
    """A request arrived: the warm-up's remaining reads on this connection are skipped. No failure, so a read's own
    `except Exception` never takes it for one: it ends the whole warm-up of the connection."""


def _warm_connection(connection, warm: Callable[[Callable[..., object]], None]) -> bool:
    """Run `warm` on this connection in read-only transactions, then leave it as a request expects it: whether it
    ran to its end. Each read asks for its connection; once a request is in flight none is handed out, so no
    warm-up read starts beside a request."""
    yielded = ran = False

    def connect(*_args, **_kwargs):
        nonlocal yielded
        if yielded or foreground_requests.busy():
            yielded = True
            raise _WarmUpYielded("a request is in flight")
        return _BorrowedConnection(connection)

    try:
        connection.read_only = True
        warm(connect)
        ran = not yielded
    except _WarmUpYielded:
        pass
    except Exception:
        _LOGGER.warning("Postgres connection warm-up failed", exc_info=True)
    finally:
        end_read(connection)
        _restore_session_defaults(connection)
    return ran


def _next_warm_step(connection, warm, later) -> Callable[[Callable[..., object]], None] | None:
    """What this connection's warm-up runs next: `warm`, then each step of `later`; None once it ran them all."""
    if not getattr(connection, "_album_haven_warmed", False):
        return warm
    planned = getattr(connection, "_album_haven_planned", None) or 0
    return later[planned] if planned < len(later) else None


def _run_warm_step(connection, step, warm) -> None:
    if not _warm_connection(connection, step):
        return
    if step is warm:
        connection._album_haven_warmed = True
    else:
        connection._album_haven_planned = (getattr(connection, "_album_haven_planned", None) or 0) + 1


def prewarm_connection_pool(
    database_url: str,
    warmers: Mapping[str, Callable[[Callable[..., object]], None]] | None = None,
    later_warmers: Mapping[str, Sequence[Callable[[Callable[..., object]], None]]] | None = None,
    stop=None,
) -> None:
    """Open every request-path pool to its warm minimum and run each workload's first-request statements on
    every connection it keeps, so the first request after a start neither connects nor plans cold. A warmer
    is called with a `connect(database_url)` to hand the repositories it reads through. Connections warm
    one at a time, and only while no request is in flight; one still busy after a while stays cold.
    `later_warmers`: what each workload's connections run once every pool is warm, each step on its own, so a request
    waits for one statement at most. A set `stop` ends the warm-up."""
    token = _warming.set(True)
    try:
        finished = _warm_every_pool(database_url, warmers, stop)
        if stop is not None and stop.is_set():
            return
        for workload, steps in (later_warmers or {}).items():
            _later_warmers[(database_url, workload)] = steps
        if finished:
            _run_later_warmers(database_url, stop)
    finally:
        _warming.reset(token)


def _run_later_warmers(database_url, stop) -> None:
    for workload, depth in (*_WARM_POOLS, *_SAVE_POOLS):
        warm, later = (known.get((database_url, workload)) for known in (_connection_warmers, _later_warmers))
        pool = _pools.get(_pool_key(database_url, workload, depth))
        if warm and later and pool is not None and not _warm_idle_connections(pool, warm, later, stop):
            return


def _warm_every_pool(database_url, warmers, stop) -> bool:
    """False when requests stayed in flight too long, or at a set `stop`."""
    for workload, warm in (warmers or {}).items():
        _connection_warmers[(database_url, workload)] = warm
    for workload, depth in (*_WARM_POOLS, *_SAVE_POOLS):
        if stop is not None and stop.is_set():
            return False
        # Holding a lease of each level above, as a nested caller does: proves the database reachable and
        # keeps the minimum.
        with ExitStack() as leases:
            for _level in range(depth + 1):
                leases.enter_context(pooled_connection(database_url, workload=workload))
        warm = _connection_warmers.get((database_url, workload))
        if warm is None:
            continue
        pool = _pools[_pool_key(database_url, workload, depth)]
        # A borrower waiting on the minimum's last connection would make the pool open one more.
        deadline = monotonic() + pool.timeout
        while pool.get_stats().get("pool_available", 0) < pool.min_size and monotonic() < deadline:
            sleep(0.01)
        if not _warm_idle_connections(pool, warm, stop=stop):
            return False
    return True


def _warm_idle_connections(pool, warm, later=(), stop=None) -> bool:
    """Warm each of the pool's connections that has not run its warm-up, then the steps of `later`, borrowing one
    idle connection for one step at a time while no request is in flight. False when requests stayed in flight too
    long, or at a set `stop`."""
    warmed = set()
    # The pool lends its oldest idle connection and takes a returned one last, so borrowing one at a time
    # visits each in turn. A connection lent or still opening is waited for, up to a bound: counting borrows
    # instead let a slow connection still opening (12-04, the pool's third on its first lease) stay cold.
    deadline = monotonic() + _WARM_WAIT_SECONDS
    while monotonic() < deadline:
        stats = pool.get_stats()
        # Only open ones count: the idle shrink may have closed a warmed one and kept a cold one.
        if sum(not connection.closed for connection in warmed) >= stats.get("pool_size", 0):
            return True
        waited_from = monotonic()
        if (not foreground_requests.wait_until_idle(_FOREGROUND_WAIT_SECONDS, stop=stop)
                or stop is not None and stop.is_set()):
            return False
        if later:  # a busy start puts these off and never takes their time
            deadline += monotonic() - waited_from
        if not stats.get("pool_available"):
            sleep(0.05)
            continue
        with _warm_up_lock:
            # Another warm-up may have taken the last idle connection while this one waited; borrowing then
            # would make the pool open one more.
            if not pool.get_stats().get("pool_available"):
                continue
            try:
                connection = pool.getconn(timeout=1.0)
            except PoolTimeout:  # a request took it meanwhile
                continue
            revisited = connection in warmed
            try:
                if (step := _next_warm_step(connection, warm, later)) is not None:
                    _run_warm_step(connection, step, warm)
                if _next_warm_step(connection, warm, later) is None:
                    warmed.add(connection)
            finally:
                pool.putconn(connection)
        if revisited:  # every idle one is warm: the rest are lent or still opening
            sleep(0.05)
    return True


def close_pools() -> None:
    with _lock:
        pools = list(_pools.values())
        connect_states = list(_connect_states.values())
        _pools.clear()
        _connect_states.clear()
        _connection_warmers.clear()
        _later_warmers.clear()
    for connect_state in connect_states:
        connect_state.closed()
    for pool in pools:
        pool.close()


atexit.register(close_pools)
