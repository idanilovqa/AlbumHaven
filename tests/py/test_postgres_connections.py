import threading
import time
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row, tuple_row
from psycopg_pool import PoolClosed, PoolTimeout
from psycopg_pool.base import AttemptWithBackoff

from music_app.services import postgres_connections


class _FakeConnection:
    autocommit = False

    def rollback(self):
        pass


class _FakeCheckout:
    def __init__(self, pool):
        self._pool = pool

    def __enter__(self):
        self._pool.acquired += 1
        return _FakeConnection()

    def __exit__(self, _exc_type, _exc, _traceback):
        self._pool.released += 1


class _FakePool:
    created = []

    def __init__(self, **options):
        self.options = options
        self.min_size = options["min_size"]
        self.max_size = options["max_size"]
        self.connection_calls = 0
        self.acquired = 0
        self.released = 0
        self.created.append(self)

    def connection(self):
        self.connection_calls += 1
        return _FakeCheckout(self)

    def get_stats(self):
        return {}

    def resize(self, min_size, max_size=None):
        self.min_size = min_size
        self.max_size = max_size

    def close(self):
        pass


def test_connection_pool_prewarm_is_bounded_to_one_released_lease_per_warm_pool(monkeypatch):
    _FakePool.created = []
    monkeypatch.setattr(postgres_connections, "ConnectionPool", _FakePool)
    monkeypatch.setattr(postgres_connections, "_pools", {})
    url = "postgresql://isolated/test"

    postgres_connections.prewarm_connection_pool(url)

    # A save leases below its intent lock's session lease, so its pools one level deeper are warm too.
    assert list(postgres_connections._pools) == [
        (url, "cover-references"), (url, "track-references"), (url, "browse"), (url, "default"),
        (url, "cover_inventory"), (url, "session"), (url, "save"), (url, "save", 1), (url, "browse", 1),
        (url, "playback"),
    ]
    assert [pool.options["max_size"] for pool in _FakePool.created] == [4, 4, 4, 8, 4, 8, 2, 4, 4, 4]
    # Pools start cold; once one succeeded the request pools keep two connections and a save's pools one.
    assert [pool.options["min_size"] for pool in _FakePool.created] == [0] * 10
    assert [pool.min_size for pool in _FakePool.created] == [2, 2, 2, 2, 2, 1, 1, 1, 1, 1]
    assert [pool.options["max_lifetime"] for pool in _FakePool.created] == [600] * 5 + [0] + [600] * 4
    for pool in _FakePool.created:
        assert pool.options["max_waiting"] == 32
        assert pool.options["timeout"] == 30
        assert pool.options["max_idle"] == 120
        assert pool.options["kwargs"]["connect_timeout"] == 15
        assert pool.acquired == pool.released == pool.connection_calls
    # One lease each, and one more of the pool a deeper one is opened beneath.
    assert [pool.acquired for pool in _FakePool.created] == [1, 1, 2, 1, 1, 1, 2, 1, 1, 1]


def test_a_lease_nested_inside_another_comes_from_a_deeper_pool_and_the_depth_unwinds(monkeypatch):
    _FakePool.created = []
    monkeypatch.setattr(postgres_connections, "ConnectionPool", _FakePool)
    monkeypatch.setattr(postgres_connections, "_pools", {})
    url = "postgresql://isolated/test"

    with postgres_connections.pooled_connection(url):
        with postgres_connections.pooled_connection(url, workload="browse"):
            with postgres_connections.pooled_connection(url):
                pass
    with postgres_connections.pooled_connection(url):
        pass

    assert list(postgres_connections._pools) == [(url, "default"), (url, "browse", 1), (url, "default", 2)]
    assert [pool.options["max_size"] for pool in _FakePool.created] == [8, 4, 4]
    assert [(pool.acquired, pool.released) for pool in _FakePool.created] == [(2, 2), (1, 1), (1, 1)]


def test_playback_leases_its_own_pool_so_background_work_never_queues_a_start(monkeypatch):
    # Sandbox1, 2026-12-08: claims and stream resolves waited 0.5-1.3 s on the shared default
    # pool behind cover look-ups. Playback's default leases come from a pool of its own.
    _FakePool.created = []
    monkeypatch.setattr(postgres_connections, "ConnectionPool", _FakePool)
    monkeypatch.setattr(postgres_connections, "_pools", {})
    url = "postgresql://isolated/test"

    with postgres_connections.playback_connections():
        with postgres_connections.pooled_connection(url):
            pass
        with postgres_connections.pooled_connection(url, workload="browse"):
            pass
    with postgres_connections.pooled_connection(url):
        pass

    assert list(postgres_connections._pools) == [(url, "playback"), (url, "browse"), (url, "default")]
    assert [pool.options["max_size"] for pool in _FakePool.created] == [4, 4, 8]


def test_a_lease_released_on_another_thread_unwinds_the_acquiring_threads_depth(monkeypatch):
    import threading

    _FakePool.created = []
    monkeypatch.setattr(postgres_connections, "ConnectionPool", _FakePool)
    monkeypatch.setattr(postgres_connections, "_pools", {})
    monkeypatch.setattr(postgres_connections, "_held", {})
    url = "postgresql://isolated/test"

    shared = postgres_connections.leased_connection(url)
    released = threading.Thread(target=shared.close)
    released.start()
    released.join()

    assert postgres_connections._held == {}
    with postgres_connections.pooled_connection(url):
        pass
    assert list(postgres_connections._pools) == [(url, "default")]


def test_a_leased_connection_applies_settings_to_the_connection_it_wraps(monkeypatch):
    # scan_cache persistence reads revisions in autocommit before its write transaction; a setting kept
    # on the wrapper would leave that read inside an open transaction and nest the save in a savepoint.
    _FakePool.created = []
    monkeypatch.setattr(postgres_connections, "ConnectionPool", _FakePool)
    monkeypatch.setattr(postgres_connections, "_pools", {})
    monkeypatch.setattr(postgres_connections, "_held", {})

    with postgres_connections.leased_connection("postgresql://isolated/test") as connection:
        connection.autocommit = True
        assert connection._connection.autocommit is True
        assert connection.autocommit is True
        assert "autocommit" not in vars(connection)


def test_a_browse_pool_whose_connection_fails_stays_cold(monkeypatch):
    class _FailingCheckout:
        def __enter__(self):
            raise OSError("database unreachable")

        def __exit__(self, *_args):
            return False

    _FakePool.created = []
    monkeypatch.setattr(postgres_connections, "ConnectionPool", _FakePool)
    monkeypatch.setattr(postgres_connections, "_pools", {})
    monkeypatch.setattr(_FakePool, "connection", lambda self: _FailingCheckout())

    try:
        with postgres_connections.pooled_connection("postgresql://isolated/test", workload="browse"):
            pass
    except OSError:
        pass

    # A warm minimum on an unreachable database would leave a reconnect loop that shutdown waits on.
    assert [pool.min_size for pool in _FakePool.created] == [0]


class _DriverConnection:
    """What the real pool needs from a psycopg connection."""

    def __init__(self):
        self.closed = False
        self.broken = False
        self.ended_by_server = False  # the backend is gone; the client learns it on its next statement
        self.statements = []
        self.pgconn = self
        self.autocommit = False
        self.isolation_level = self.read_only = self.deferrable = None
        self.row_factory = dict_row
        self.prepare_threshold = 5
        self.cursor_factory = psycopg.Cursor
        self.server_cursor_factory = psycopg.ServerCursor

    @property
    def transaction_status(self):
        return TransactionStatus.UNKNOWN if self.closed else TransactionStatus.IDLE

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def rollback(self):
        pass

    def cursor(self):
        return self

    def execute(self, *statement):
        if self.closed:
            raise psycopg.OperationalError("the connection is closed")
        self.statements.append(statement[0])
        if self.ended_by_server:
            self.closed = self.broken = True
            raise psycopg.OperationalError("server closed the connection unexpectedly")
        self.executed = statement
        return self

    def close(self):
        self.closed = True


class _Driver:
    def __init__(self):
        self.refusing = False
        self.delay = 0.0
        self.attempts = 0
        self.refused = threading.Event()
        self.connections = []
        self.connect_calls = []

    def connect(self, *args, **kwargs):
        self.attempts += 1
        self.connect_calls.append((args, kwargs))
        time.sleep(self.delay)
        if self.refusing:
            self.refused.set()
            raise psycopg.OperationalError("connection refused")
        connection = _DriverConnection()
        self.connections.append(connection)
        return connection


@pytest.fixture
def driver(monkeypatch):
    """The real pool, workers and recording class; only the driver's connect is replaced."""
    driver = _Driver()
    monkeypatch.setattr(psycopg.Connection, "connect", classmethod(lambda _cls, *a, **k: driver.connect(*a, **k)))
    monkeypatch.setattr(postgres_connections, "_pools", {})
    monkeypatch.setattr(postgres_connections, "_connect_states", {})
    monkeypatch.setattr(postgres_connections, "_held", {})
    # No warm minimum unless a test asks for one, so "the pool's connection" is a single object.
    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 0)
    yield driver
    postgres_connections.close_pools()


_URL = "postgresql://album_haven_app@127.0.0.1/pool_contract"


# The outage tests' give-up time, and an outage longer than it.
_GIVE_UP_SECONDS = 0.3
_OUTAGE_SECONDS = 0.8


@pytest.fixture
def short_outage(monkeypatch):
    """A failure counts as current for _GIVE_UP_SECONDS instead of 5 s. The pool's own first retry would wait a
    minute, so within these tests only a checkout that starts a new attempt can reconnect it."""
    monkeypatch.setattr(postgres_connections, "_RECONNECT_GIVE_UP_SECONDS", _GIVE_UP_SECONDS)
    monkeypatch.setattr(AttemptWithBackoff, "INITIAL_DELAY", 60.0)


def _checkout(timeout=None):
    with postgres_connections.pooled_connection(_URL, checkout_timeout_seconds=timeout) as connection:
        return connection


def _fail_one_growth_attempt(driver):
    """With the only connection leased, another caller makes the pool grow and the driver refuse."""
    driver.refusing = True

    def wanting_another():
        with pytest.raises(PoolTimeout):
            _checkout(0.2)

    other = threading.Thread(target=wanting_another)
    other.start()
    assert driver.refused.wait(5)
    other.join(5)


def test_a_failed_growth_attempt_never_refuses_a_healthy_idle_connection(driver):
    with postgres_connections.pooled_connection(_URL) as only:
        _fail_one_growth_attempt(driver)

    assert [_checkout() for _ in range(100)] == [only] * 100


def test_a_busy_pool_with_failed_growth_waits_for_the_returned_connection(driver):
    served = []
    with postgres_connections.pooled_connection(_URL) as only:
        _fail_one_growth_attempt(driver)
        waiter = threading.Thread(target=lambda: served.append(_checkout(5)))
        waiter.start()
        time.sleep(0.1)
    waiter.join(5)

    assert served == [only]


def test_a_failed_growth_attempt_is_forgotten_once_the_healthy_connection_expires(driver):
    with postgres_connections.pooled_connection(_URL) as only:
        _fail_one_growth_attempt(driver)
    driver.refusing = False
    only.close()  # as max_idle and max_lifetime do

    # The pool discards the closed connection on its next check and opens another.
    postgres_connections._pools[(_URL, "default")].check()
    assert _checkout(5) != only


def test_an_unreachable_database_fails_the_first_and_every_later_checkout_at_once(driver):
    driver.refusing = True
    started = time.perf_counter()

    for _ in range(100):
        with pytest.raises(psycopg.OperationalError, match="Postgres is unreachable"):
            _checkout()

    assert time.perf_counter() - started < 1
    assert driver.attempts <= 3, "refused checkouts must not each open a connection"


def test_losing_the_last_connection_to_an_outage_fails_checkouts_at_once(driver):
    with postgres_connections.pooled_connection(_URL) as only:
        driver.refusing = True
        only.close()  # the server went away mid-lease
    assert driver.refused.wait(5)
    started = time.perf_counter()

    with pytest.raises(psycopg.OperationalError, match="Postgres is unreachable"):
        _checkout()

    assert time.perf_counter() - started < 0.5


def test_a_slow_healthy_first_connection_is_waited_for(driver, short_outage):
    driver.delay = _OUTAGE_SECONDS  # longer than a failed attempt is retried

    assert _checkout() == driver.connections[0]


def test_creating_a_lease_never_waits_only_entering_it_does(driver):
    lease = postgres_connections.pooled_connection(_URL)  # may happen on the event loop

    assert driver.attempts == 0
    with lease as connection:
        assert connection == driver.connections[0]


@pytest.mark.parametrize("requests_during_outage", [True, False])
def test_checkouts_recover_within_seconds_of_the_database_returning(driver, short_outage, requests_during_outage):
    driver.refusing = True
    outage_ends = time.perf_counter() + _OUTAGE_SECONDS
    with pytest.raises(psycopg.OperationalError):
        _checkout()
    while time.perf_counter() < outage_ends:
        if requests_during_outage:
            with pytest.raises(psycopg.OperationalError):
                _checkout()
        time.sleep(0.05)

    driver.refusing = False
    if not requests_during_outage:
        assert _checkout(5) in driver.connections, "the first request after a quiet outage is served"
        return
    recovered_by = time.perf_counter() + 4
    while True:
        try:
            assert _checkout(1) in driver.connections
            break
        except psycopg.OperationalError:
            assert time.perf_counter() < recovered_by, "still refusing after the database returned"
            time.sleep(0.05)


def test_a_pool_ends_its_attempts_once_the_database_refused_them_for_the_give_up_time(driver, short_outage):
    # An attempt still backing off counts as one of the pool's connections: one that never ended would keep the pool
    # from opening another until its own next retry, minutes after the database returned.
    driver.refusing = True
    with pytest.raises(psycopg.OperationalError):
        _checkout()

    pool = postgres_connections._pools[(_URL, "default")]
    _wait_until(lambda: pool.get_stats()["pool_size"] == 0)
    attempts = driver.attempts
    time.sleep(_GIVE_UP_SECONDS)
    assert driver.attempts == attempts, "nothing retries once the pool gave up and no request asks"


def test_a_full_queue_of_timed_out_waiters_cannot_block_reconnection(driver, short_outage):
    with postgres_connections.pooled_connection(_URL) as only:
        driver.refusing = True

        def wanting_another():
            with pytest.raises(psycopg.OperationalError):
                _checkout(0.2)

        waiters = [threading.Thread(target=wanting_another) for _ in range(32)]
        for waiter in waiters:
            waiter.start()
        for waiter in waiters:
            waiter.join(5)
        only.close()
    time.sleep(_OUTAGE_SECONDS)  # longer than the pool keeps retrying by itself

    driver.refusing = False
    recovered_by = time.perf_counter() + 4
    while True:
        try:
            assert _checkout(1) != only
            break
        except psycopg.OperationalError:
            assert time.perf_counter() < recovered_by, "the stale queue kept the pool from reconnecting"
            time.sleep(0.05)


@pytest.mark.parametrize(
    "setting, changed",
    [
        ("autocommit", True),
        ("isolation_level", psycopg.IsolationLevel.SERIALIZABLE),
        ("read_only", True),
        ("deferrable", True),
        ("row_factory", tuple_row),
        ("prepare_threshold", None),
        ("cursor_factory", psycopg.ClientCursor),
        ("server_cursor_factory", psycopg.ClientCursor),
    ],
)
def test_a_borrowers_session_setting_never_reaches_the_next_borrower(driver, setting, changed):
    # 0.11.45: the Last.fm retry's autocommit stayed on the connection, so later writes lost atomicity.
    with postgres_connections.pooled_connection(_URL) as first:
        default = getattr(first, setting)
        setattr(first, setting, changed)

    with postgres_connections.pooled_connection(_URL) as following:
        assert following == first
        assert getattr(following, setting) == default


def test_a_waiting_borrower_is_handed_the_connection_with_default_settings(driver):
    served = []

    def wait_for_it():
        with postgres_connections.pooled_connection(_URL) as connection:
            served.append(connection.autocommit)

    with postgres_connections.pooled_connection(_URL) as first:
        driver.delay = 1  # growth is slower than the first borrower's return
        waiter = threading.Thread(target=wait_for_it)
        waiter.start()
        time.sleep(0.1)
        first.autocommit = True
    waiter.join(5)

    assert served == [False]


def test_a_session_lease_is_never_reused_and_never_takes_a_request_connection(driver):
    with postgres_connections.session_connection(_URL) as holder:
        pass  # a session lock it failed to release ends with the connection

    assert holder.closed
    with postgres_connections.session_connection(_URL) as following:
        assert following != holder
    assert list(postgres_connections._pools) == [(_URL, "session")]
    assert postgres_connections._pools[(_URL, "session")].max_size == 8, "room for concurrent saves"


def test_the_tag_edit_lock_holds_a_session_lease():
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    repository = PostgresTagEditIntentRepository({"ALBUM_HAVEN_APP_DATABASE_URL": _URL})

    assert repository._lock_connect is postgres_connections.session_connection


@pytest.mark.parametrize("released_by", ["close", "with"])
@pytest.mark.parametrize(
    "late_use",
    [
        lambda released: released.execute("select 1"),
        lambda released: setattr(released, "autocommit", True),
        lambda released: released.__enter__(),
        lambda released: released.cursor,
    ],
    ids=["execute", "set-autocommit", "with-again", "read-attribute"],
)
def test_a_released_lease_cannot_drive_the_next_borrowers_connection(driver, released_by, late_use):
    released = postgres_connections.leased_connection(_URL)
    if released_by == "close":
        released.close()
    else:
        with released:
            pass

    with postgres_connections.pooled_connection(_URL) as following:
        with pytest.raises(psycopg.OperationalError, match="the connection is closed"):
            late_use(released)
        assert following.autocommit is False
        assert not hasattr(following, "executed")


def test_a_released_lease_reports_closed_and_closes_again_quietly(driver):
    released = postgres_connections.leased_connection(_URL)
    assert released.closed is False
    with released:
        released.close()

    released.close()

    assert released.closed is True


def test_a_checkout_spends_one_timeout_on_connecting_and_leasing_together(driver, monkeypatch):
    waits = []
    lease_from_pool = postgres_connections.ConnectionPool.connection

    def record_wait(pool, timeout=None):
        waits.append(timeout)
        return lease_from_pool(pool, timeout=timeout)

    monkeypatch.setattr(postgres_connections.ConnectionPool, "connection", record_wait)
    driver.delay = 1.0

    _checkout(3.0)

    assert waits[-1] <= 2.1, "connecting took about 1 s of the 3 s"


def test_a_cover_runs_shared_connection_never_leases_again_after_the_run(driver):
    from music_app.services.scan_cache_persistence import _SharedConnection

    leased = []
    shared = _SharedConnection(_URL, lambda: leased.append(True) or postgres_connections.leased_connection(_URL))
    shared.close()

    with pytest.raises(RuntimeError, match="closed"):
        with shared.transaction():
            pass
    assert leased == []


def _open_connections(driver):
    return [connection for connection in driver.connections if not connection.closed]


def _wait_until(condition, timeout=5.0):
    deadline = time.perf_counter() + timeout
    while not condition():
        assert time.perf_counter() < deadline, "timed out"
        time.sleep(0.02)


@pytest.mark.parametrize("status, ended", [("INTRANS", "commit"), ("INERROR", "rollback"), ("IDLE", "rollback")])
def test_a_read_that_succeeded_commits_so_its_connection_keeps_its_plans(status, ended):
    from psycopg.pq import TransactionStatus

    calls = []
    connection = SimpleNamespace(
        pgconn=SimpleNamespace(transaction_status=TransactionStatus[status]),
        commit=lambda: calls.append("commit"), rollback=lambda: calls.append("rollback"),
    )
    postgres_connections.end_read(connection)
    assert calls == [ended]


def test_a_request_pool_keeps_its_warm_minimum_open_past_the_idle_timeout(driver, monkeypatch):
    # 11-25: the first request after a restart or an idle spell connected and planned cold (0.4-3.5 s).
    monkeypatch.setattr(postgres_connections, "_MAX_IDLE_SECONDS", 0.1)
    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 2)

    for workload in ("default", "browse", "cover-references", "cover_inventory"):
        with postgres_connections.pooled_connection(_URL, workload=workload):
            pass
    pools = {workload: postgres_connections._pools[(_URL, workload)] for workload in (
        "default", "browse", "cover-references", "cover_inventory")}
    _wait_until(lambda: len(_open_connections(driver)) == 8)
    time.sleep(0.6)  # several idle periods

    assert {workload: pool.get_stats()["pool_size"] for workload, pool in pools.items()} == dict.fromkeys(pools, 2)
    assert len(_open_connections(driver)) == 8


def test_a_broken_idle_connection_is_replaced_and_its_replacement_warmed(driver, monkeypatch):
    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 2)
    monkeypatch.setattr(postgres_connections, "_IDLE_CHECK_SECONDS", 0.0)
    warmed = []
    postgres_connections.prewarm_connection_pool(
        _URL, warmers={"browse": lambda connect: warmed.append(connect(_URL).execute("select warm"))}
    )
    browse = postgres_connections._pools[(_URL, "browse")]
    broken = list(browse._pool)
    assert len(broken) >= 2
    for connection in broken:
        connection.close()  # the server restarted under the idle pool

    with postgres_connections.pooled_connection(_URL, workload="browse") as served:
        assert served not in broken and not served.closed
    _wait_until(lambda: len(browse._pool) >= 2)
    replacements = list(browse._pool)
    assert not set(map(id, replacements)) & set(map(id, broken))
    # Each replacement runs the warm-up once it sits idle.
    _wait_until(lambda: set(map(id, replacements)) <= set(map(id, warmed)))


def test_startup_warm_up_runs_each_workloads_statements_on_every_warm_connection_before_the_first_request(
    driver, monkeypatch
):
    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 2)
    executed = []

    def warmer(name):
        def warm(connect):
            with connect(_URL) as connection:
                # The test driver's execute returns its connection.
                executed.append((name, connection.execute(f"select {name}"), connection.read_only))
        return warm

    warmers = {workload: warmer(workload) for workload in ("default", "browse", "cover-references", "cover_inventory")}
    postgres_connections.prewarm_connection_pool(_URL, warmers=warmers)

    for workload in warmers:
        pool = postgres_connections._pools[(_URL, workload)]
        idle = list(pool._pool)
        assert len(idle) >= 2, (workload, pool.get_stats())
        warmed = [connection for name, connection, _read_only in executed if name == workload]
        assert {id(connection) for connection in idle} <= {id(connection) for connection in warmed}
        assert all(connection.read_only is None for connection in idle), "warm-up settings never reach a request"
    assert all(read_only is True for _name, _connection, read_only in executed), "warm-up never writes"
    with postgres_connections.pooled_connection(_URL, workload="browse") as first_request:
        assert first_request in [connection for name, connection, _read_only in executed if name == "browse"]


def test_a_start_warms_what_its_first_page_needs_before_everything_else(driver):
    """The page's own answer opened the connections that name its covers and tracks: the warm-up came to them last."""
    order = []
    warmers = {workload: lambda connect, name=workload: order.append(name)
               for workload in ("default", "cover_inventory", "browse", "track-references", "cover-references")}

    postgres_connections.prewarm_connection_pool(_URL, warmers=warmers)

    assert list(dict.fromkeys(order)) == [
        "cover-references", "track-references", "browse", "default", "cover_inventory"]


def test_a_gallery_answers_added_reads_take_the_pages_idle_connection_and_never_wait_for_a_lent_one(
    driver, monkeypatch,
):
    with postgres_connections.pooled_connection(_URL, workload="browse"):
        pass  # the page is read and its connection is back
    with postgres_connections.gallery_addition_connection(_URL):
        pass
    assert list(postgres_connections._pools) == [(_URL, "browse")] and len(driver.connections) == 1

    # Four other pages hold every gallery connection until the added read is done.
    done, held = threading.Event(), threading.Barrier(5)

    def page():
        with postgres_connections.pooled_connection(_URL, workload="browse"):
            held.wait(10)
            done.wait(10)

    pages = [threading.Thread(target=page) for _ in range(4)]
    for thread in pages:
        thread.start()
    held.wait(10)
    try:
        with postgres_connections.gallery_addition_connection(_URL):
            assert not done.is_set()
        assert (_URL, "default") in postgres_connections._pools

        # Another page took the last one just after it was seen idle: no wait for its return either.
        monkeypatch.setattr(postgres_connections._pools[(_URL, "browse")], "get_stats", lambda: {"pool_available": 1})
        asked = time.perf_counter()
        with postgres_connections.gallery_addition_connection(_URL):
            assert not done.is_set()
        assert time.perf_counter() - asked < 5, "the pool's own wait is 30 seconds"
    finally:
        done.set()
        for thread in pages:
            thread.join(10)


def test_many_pages_at_once_ask_for_no_connection_while_holding_one(driver):
    """Twelve gallery answers, three times the gallery's connections: each gives its page's connection back before it
    asks for the next, so none waits for one that waits for it. A connection asked for while one is held comes from a
    deeper pool, and none is opened."""
    together, failures = threading.Barrier(12), []

    def answer():
        try:
            together.wait(10)
            with postgres_connections.pooled_connection(_URL, workload="browse"):
                time.sleep(0.01)
            for _read in ("corrections", "labels"):
                with postgres_connections.gallery_addition_connection(_URL):
                    time.sleep(0.001)
        except Exception as error:
            failures.append(error)

    answers = [threading.Thread(target=answer) for _ in range(12)]
    for thread in answers:
        thread.start()
    for thread in answers:
        thread.join(20)

    assert not failures and not any(thread.is_alive() for thread in answers)
    assert set(postgres_connections._pools) <= {(_URL, "browse"), (_URL, "default")}


def test_a_failing_warm_statement_never_fails_the_prewarm_or_leaves_a_transaction_open(driver, monkeypatch):
    # The warm-up retries a connection that stays cold until this ends, once per browse pool (two of them).
    monkeypatch.setattr(postgres_connections, "_WARM_WAIT_SECONDS", 0.3)

    def failing(connect):
        with connect(_URL):
            raise psycopg.errors.UndefinedTable("relation does not exist")

    postgres_connections.prewarm_connection_pool(_URL, warmers={"browse": failing})

    with postgres_connections.pooled_connection(_URL, workload="browse") as connection:
        assert connection.pgconn.transaction_status == TransactionStatus.IDLE


def test_the_warm_up_waits_while_a_foreground_request_is_in_flight_and_runs_after_it(driver, monkeypatch):
    # 11-28: warm-up reads beside the first selected-artist request after a start pushed it past its budget.
    from music_app.services import foreground_requests

    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 2)
    ran = []
    request = foreground_requests.foreground_request()
    request.__enter__()
    prewarm = threading.Thread(target=postgres_connections.prewarm_connection_pool, args=(_URL,), kwargs={
        "warmers": {"browse": lambda connect: ran.append(connect(_URL).execute("select warm"))}})
    prewarm.start()
    time.sleep(0.5)
    assert ran == [], "no warm-up read runs while a request is in flight"
    request.__exit__(None, None, None)
    prewarm.join(10)
    assert not prewarm.is_alive()
    assert len(ran) >= 2


def _later_steps(ran, *names):
    return tuple(lambda connect, name=name: ran.append((name, connect(_URL).execute(f"select {name}")))
                 for name in names)


def test_a_start_runs_the_later_steps_on_every_connection_once_every_pool_is_warm(driver, monkeypatch):
    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 2)
    ran = []
    warmers = {workload: lambda connect, name=workload: ran.append((name, connect(_URL).execute("select warm")))
               for workload in ("browse", "default", "save")}

    postgres_connections.prewarm_connection_pool(
        _URL, warmers=warmers, later_warmers={"browse": _later_steps(ran, "search", "details")})

    names = [name for name, _connection in ran]
    first_later = names.index("search")
    assert set(names[:first_later]) == set(warmers) and not set(names[first_later:]) & set(warmers), names
    for connection in postgres_connections._pools[(_URL, "browse")]._pool:
        assert [name for name, used in ran if used is connection] == ["browse", "search", "details"]


def test_no_later_step_starts_beside_a_request_and_each_runs_once_it_is_quiet(driver, monkeypatch):
    from music_app.services import foreground_requests

    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 1)
    # Longer than this on requests alone: what is put off is not given up.
    monkeypatch.setattr(postgres_connections, "_WARM_WAIT_SECONDS", 1.0)
    arrived = threading.Event()
    ran = []

    def search(connect):
        connect(_URL).execute("select search")
        ran.append("search")
        if not arrived.is_set():
            foreground_requests._started()  # it arrives while the first statement runs
            arrived.set()

    def details(connect):
        connect(_URL).execute("select details")
        ran.append("details")

    monkeypatch.setattr(postgres_connections, "_SAVE_POOLS", ())
    prewarm = threading.Thread(target=postgres_connections.prewarm_connection_pool, args=(_URL,), kwargs={
        "warmers": {"browse": lambda connect: connect(_URL).execute("select warm")},
        "later_warmers": {"browse": (search, details)}})
    prewarm.start()
    try:
        assert arrived.wait(10)
        time.sleep(1.5)
        assert ran == ["search"], "the next statement waits for the request"
    finally:
        foreground_requests._finished()
    prewarm.join(10)
    assert not prewarm.is_alive()
    assert set(ran) == {"search", "details"}


def test_a_stop_ends_the_wait_for_requests_and_no_later_step_runs(driver, monkeypatch):
    from music_app.services import foreground_requests

    stop, waiting, ran = threading.Event(), threading.Event(), []

    def last_first_read(connect):
        connect(_URL).execute("select warm")
        if not waiting.is_set():
            foreground_requests._started()
            waiting.set()

    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 1)
    prewarm = threading.Thread(target=postgres_connections.prewarm_connection_pool, args=(_URL,), kwargs={
        "warmers": {"browse": last_first_read}, "later_warmers": {"browse": _later_steps(ran, "search")},
        "stop": stop})
    prewarm.start()
    try:
        assert waiting.wait(10)
        stopped_at = time.perf_counter()
        stop.set()
        prewarm.join(10)
        assert not prewarm.is_alive()
        assert time.perf_counter() - stopped_at < 5, "the wait for requests alone is 30 seconds"
    finally:
        foreground_requests._finished()
    assert ran == []


def test_a_connection_opened_during_the_first_warm_up_runs_no_later_step_before_every_pool_is_warm(
    driver, monkeypatch,
):
    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 2)
    monkeypatch.setattr(postgres_connections, "_IDLE_CHECK_SECONDS", 0.0)
    ran, seen = [], []

    def save(connect):
        time.sleep(0.3)  # the pool's background warm-ups of its new connections have their chance
        seen.append([name for name, _connection in ran])

    postgres_connections.prewarm_connection_pool(
        _URL, warmers={"browse": lambda connect: None, "save": save},
        later_warmers={"browse": _later_steps(ran, "search")})

    assert seen and seen[0] == []
    # One opened afterwards runs them too.
    browse = postgres_connections._pools[(_URL, "browse")]
    ended = list(browse._pool)
    for connection in ended:
        connection.close()
    with postgres_connections.pooled_connection(_URL, workload="browse"):
        pass
    _wait_until(lambda: any(getattr(connection, "_album_haven_planned", 0) == 1
                            for connection in list(browse._pool) if connection not in ended))


def test_a_request_arriving_mid_warm_up_stops_its_remaining_reads(driver, monkeypatch):
    from music_app.services import foreground_requests

    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 2)
    monkeypatch.setattr(postgres_connections, "_FOREGROUND_WAIT_SECONDS", 0.3)
    # Every warm-up of a connection is interrupted, so each of the two browse pools retries until this ends.
    monkeypatch.setattr(postgres_connections, "_WARM_WAIT_SECONDS", 0.3)
    reads = []

    def warm(connect):
        reads.append("first")
        with foreground_requests.foreground_request():  # a request arrives during the first read
            for name in ("second", "third"):
                try:
                    connect(_URL)
                    reads.append(name)
                except Exception:
                    pass

    postgres_connections.prewarm_connection_pool(_URL, warmers={"browse": warm})

    assert "second" not in reads and "third" not in reads
    browse = postgres_connections._pools[(_URL, "browse")]
    assert not any(getattr(connection, "_album_haven_warmed", False) for connection in browse._pool)


def test_a_warm_up_that_yields_to_a_request_is_no_failed_label_read(driver, monkeypatch, caplog):
    """Every yielded start logged "Artist labels were unavailable", which hides a read that did fail."""
    from music_app.services import foreground_requests
    from music_app.services.artist_labels import attach_artist_labels

    monkeypatch.setattr(postgres_connections, "_FOREGROUND_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(postgres_connections, "_WARM_WAIT_SECONDS", 0.3)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": _URL}
    reached = []

    def warm(connect):
        with foreground_requests.foreground_request():  # a request arrives before the label read
            reached.append("labels")
            attach_artist_labels(config, {"artist": "\u05d0"}, connect=connect)
            reached.append("a read after it")

    postgres_connections.prewarm_connection_pool(_URL, warmers={"browse": warm})

    assert set(reached) == {"labels"}
    assert not [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]


def test_only_one_connection_warms_at_a_time_across_pools(driver, monkeypatch):
    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 2)
    active, overlaps = [0], []
    lock = threading.Lock()

    def warm(connect):
        with lock:
            active[0] += 1
            overlaps.append(active[0])
        time.sleep(0.02)
        with lock:
            active[0] -= 1

    warmers = dict.fromkeys(("default", "browse", "cover-references", "cover_inventory"), warm)
    postgres_connections.prewarm_connection_pool(_URL, warmers=warmers)

    assert overlaps and max(overlaps) == 1


def test_the_startup_warm_up_waits_for_a_pool_connection_still_opening_and_warms_it_before_returning(
    driver, monkeypatch
):
    # 12-04 (CI): a pool's first lease opens one connection and the warm minimum opens the rest while it is out;
    # the last connected slowly, the warm-up ran out of borrows on the warm ones and returned with it cold.
    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 2)
    monkeypatch.setattr(postgres_connections, "_warm_pool_later", lambda *_args: None)  # no background warm-up
    connect = driver.connect

    def slow_second_connection(*args, **kwargs):
        if driver.attempts == 1:
            time.sleep(1.0)
        return connect(*args, **kwargs)

    monkeypatch.setattr(driver, "connect", slow_second_connection)

    postgres_connections.prewarm_connection_pool(
        _URL, warmers={"browse": lambda connect: connect(_URL).execute("select warm")}
    )

    browse = postgres_connections._pools[(_URL, "browse")]
    idle = list(browse._pool)
    assert len(idle) == browse.get_stats()["pool_size"] == 2
    assert all(getattr(connection, "_album_haven_warmed", False) for connection in idle)


def test_a_request_counts_as_in_flight_from_arrival_until_its_response_starts():
    import asyncio

    from music_app.services import foreground_requests

    seen = []

    async def app(_scope, _receive, send):
        seen.append(("handling", foreground_requests.busy()))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        seen.append(("streaming body", foreground_requests.busy()))
        await send({"type": "http.response.body", "body": b""})

    async def send(_message):
        pass

    middleware = foreground_requests.ForegroundRequestMiddleware(app)
    asyncio.run(middleware({"type": "http"}, None, send))
    asyncio.run(middleware({"type": "websocket"}, None, send))

    assert seen == [
        ("handling", True), ("streaming body", False),  # an HTTP request
        ("handling", False), ("streaming body", False),  # a websocket is never a request in flight
    ]
    assert not foreground_requests.busy()


def test_a_new_connection_is_lent_at_once_and_warmed_only_once_it_sits_idle(driver, monkeypatch):
    # 11-28: warming inside the pool's connect step held the first selected-artist request for a cold read.
    monkeypatch.setattr(postgres_connections, "POOL_MIN_CONNECTIONS", 2)
    leased = threading.Event()  # no warm-up ends before the lease: one inside the connect step would hold it
    monkeypatch.setitem(postgres_connections._connection_warmers, (_URL, "browse"), lambda connect: leased.wait(5))
    started = time.perf_counter()

    with postgres_connections.pooled_connection(_URL, workload="browse"):
        assert time.perf_counter() - started < 0.5
        leased.set()
    browse = postgres_connections._pools[(_URL, "browse")]
    _wait_until(lambda: len(browse._pool) >= 2 and all(
        getattr(connection, "_album_haven_warmed", False) for connection in browse._pool), timeout=10)


class _ShrinkingPool:
    """Lends its oldest idle connection; once two were lent and returned, the idle shrink closes the first."""

    max_size = 4

    def __init__(self, connections):
        self._pool = list(connections)
        self.returned = []

    def get_stats(self):
        return {"pool_size": len(self._pool), "pool_available": len(self._pool)}

    def getconn(self, timeout=None):
        return self._pool.pop(0)

    def putconn(self, connection):
        self._pool.append(connection)
        self.returned.append(connection)
        if len(self.returned) == 2:
            self._pool.remove(self.returned[0])
            self.returned[0].close()


def test_the_warm_up_finishes_only_once_every_connection_the_pool_keeps_is_warm():
    # 12-04: a pool resized to its warm minimum while the warm-up's lease is out keeps one connection more until
    # the idle shrink closes one. When it closed a warmed one, the warm-up counted two warmed connections against
    # a pool of two and stopped, leaving the newest cold (`test_postgres_warm_connections_live.py`, PR Gates run
    # 47424879834).
    pool = _ShrinkingPool(_DriverConnection() for _ in range(3))

    assert postgres_connections._warm_idle_connections(pool, lambda _connect: None)

    assert len(pool._pool) == 2
    assert all(getattr(connection, "_album_haven_warmed", False) for connection in pool._pool)


def test_warm_up_is_done_only_when_every_open_connection_is_warm():
    """psycopg's resize grows a pool by the change in its minimum, so the first lease leaves one connection
    above it, which the pool closes once idle. A warmed connection it closes no longer counts: the warm-up
    goes on to the one still cold instead of reporting the pool warm."""

    class Connection:
        def __init__(self, name):
            self.name, self.closed = name, False

        def __getattr__(self, _session_setting):  # the session defaults the warm-up restores
            return None

        pgconn = SimpleNamespace(transaction_status=TransactionStatus.IDLE)

        def rollback(self):
            pass

    first, second, newest = Connection("first"), Connection("second"), Connection("newest")

    class Pool:
        max_size = 4

        def __init__(self):
            self.idle = [first, second, newest]

        def get_stats(self):
            return {"pool_size": sum(not c.closed for c in (first, second, newest)), "pool_available": len(self.idle)}

        def getconn(self, timeout=None):
            return self.idle.pop(0)

        def putconn(self, connection):
            self.idle.append(connection)
            if connection is second:  # the pool closes its oldest idle connection, already warmed
                first.closed = True
                self.idle.remove(first)

    assert postgres_connections._warm_idle_connections(Pool(), lambda connect: connect())
    assert [c.name for c in (first, second, newest) if getattr(c, "_album_haven_warmed", False)] == [
        "first", "second", "newest"]


def test_warm_up_waits_for_a_connection_still_opening_instead_of_reborrowing_warm_ones():
    """The pool counts the connection resize is still opening; borrowing the warm ones again makes no
    progress, so the warm-up waits for the new one rather than running out of attempts."""

    class Connection:
        closed = False

        def __init__(self, name):
            self.name = name

        def __getattr__(self, _session_setting):
            return None

        pgconn = SimpleNamespace(transaction_status=TransactionStatus.IDLE)

        def rollback(self):
            pass

    first, second, opening = Connection("first"), Connection("second"), Connection("opening")
    opens_at = time.monotonic() + 0.3

    class Pool:
        max_size = 1  # few attempts: the old warm-up gave up after three borrows

        def __init__(self):
            self.idle = [first, second]

        def get_stats(self):
            if opening not in self.idle and time.monotonic() >= opens_at and getattr(opening, "_album_haven_warmed", None) is None:
                self.idle.append(opening)
            return {"pool_size": 3, "pool_available": len(self.idle)}

        def getconn(self, timeout=None):
            return self.idle.pop(0)

        def putconn(self, connection):
            self.idle.append(connection)

    assert postgres_connections._warm_idle_connections(Pool(), lambda connect: connect())
    assert getattr(opening, "_album_haven_warmed", None) is True


def test_an_idle_connection_costs_a_round_trip_only_when_its_server_closed_it():
    # 12-08: the empty-query probe ran on every lease of a connection idle for 30 s, adding a statement to requests.
    import socket

    class _Idle:
        closed = False

        def __init__(self, sock):
            self._sock = sock

        def fileno(self):
            return self._sock.fileno()

    ours, servers = socket.socketpair()
    try:
        assert postgres_connections._may_be_dropped(_Idle(ours)) is False
        servers.close()  # the server ended the backend
        assert postgres_connections._may_be_dropped(_Idle(ours)) is True
    finally:
        ours.close()


def test_every_pooled_and_session_connection_asks_tcp_for_keepalives_unless_its_url_sets_its_own(driver):
    # 12-08: a database on another machine can vanish without closing the socket (a dropped network, a NAT or
    # firewall idle timeout, a host losing power). Keepalives end such a connection so the idle check sees it.
    with postgres_connections.pooled_connection(_URL):
        pass
    with postgres_connections.session_connection(_URL):
        pass
    tuned = _URL + "?keepalives_idle=5&tcp_user_timeout=9000"
    with postgres_connections.pooled_connection(tuned):
        pass

    defaults = {"keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3,
                "tcp_user_timeout": 30000}
    plain = [kwargs for args, kwargs in driver.connect_calls if args[0] == _URL]
    (tuned_kwargs,) = [kwargs for args, kwargs in driver.connect_calls if args[0] == tuned]
    assert len(plain) >= 2, "the request pool and the session pool each connected"
    for kwargs in plain:
        assert {name: kwargs.get(name) for name in defaults} == defaults
    # A value in the URL wins over the default; the others still apply.
    assert "keepalives_idle" not in tuned_kwargs and "tcp_user_timeout" not in tuned_kwargs
    assert {name: tuned_kwargs.get(name) for name in ("keepalives", "keepalives_interval", "keepalives_count")} == {
        "keepalives": 1, "keepalives_interval": 10, "keepalives_count": 3}


def _lend_once_then_end_its_backend(driver, workload="default"):
    with postgres_connections.pooled_connection(_URL, workload=workload):
        pass
    (ended,) = driver.connections
    ended.ended_by_server = True  # within the idle check's window, so the lease cannot see it
    return ended


def _statements(driver):
    return [statement for connection in driver.connections for statement in connection.statements]


@pytest.mark.parametrize("read", [
    "select pg_backend_pid() as pid",
    "  -- the first read\n  WITH recent AS (select 1) select * from recent",
    psycopg.sql.SQL("select {} as one").format(psycopg.sql.Literal(1)),
    "set local plan_cache_mode = force_generic_plan",  # a search's first statement
])
def test_a_first_read_on_a_connection_its_server_ended_is_served_by_a_fresh_connection(driver, read):
    ended = _lend_once_then_end_its_backend(driver)

    with postgres_connections.pooled_connection(_URL) as connection:
        connection.row_factory = tuple_row  # a setting made before the first statement carries over
        assert connection.execute(read).executed == (read,)
        assert connection != ended and not connection.closed
        assert connection.row_factory is tuple_row

    assert ended.statements == [read], "the ended connection is tried once, then discarded"
    with postgres_connections.pooled_connection(_URL) as following:
        assert following != ended


def _read_after_a_read(connection, ended):
    ended.ended_by_server = False
    connection.execute("select 1")
    ended.ended_by_server = True  # the server ends it between the lease's statements
    connection.execute("select 2")


def _read_after_a_write(connection, ended):
    # The write was lost with the ended connection: replaying the read elsewhere would read without it.
    ended.ended_by_server = False
    connection.execute("insert into app.pool_probe (id) values (1)")
    ended.ended_by_server = True
    connection.execute("select id from app.pool_probe")


def _read_after_an_advisory_lock(connection, ended):
    # The lock was lost with the ended connection: replaying the read elsewhere would read unlocked.
    ended.ended_by_server = False
    connection.execute("select pg_advisory_xact_lock(1)")
    ended.ended_by_server = True
    connection.execute("select 1")


def _read_through_a_cursor(connection, _ended):
    # A cursor taken from the lease is bound to its connection: only the lease's own first execute may retry.
    connection.cursor().execute("select 1")


@pytest.mark.parametrize(("use", "sent"), [
    (lambda connection, _ended: connection.execute("insert into app.pool_probe (id) values (%s)", (1,)),
     ["insert into app.pool_probe (id) values (%s)"]),
    (lambda connection, _ended: connection.execute("update app.pool_probe set id = 2"),
     ["update app.pool_probe set id = 2"]),
    (lambda connection, _ended: connection.execute("with moved as (delete from app.pool_probe returning id) select * from moved"),
     ["with moved as (delete from app.pool_probe returning id) select * from moved"]),
    (lambda connection, _ended: connection.execute("set statement_timeout = 5"), ["set statement_timeout = 5"]),
    (lambda connection, _ended: connection.execute("select 1; select 2"), ["select 1; select 2"]),
    (lambda connection, _ended: connection.execute("call app.pool_probe_proc()"), ["call app.pool_probe_proc()"]),
    (lambda connection, _ended: connection.execute("select pg_advisory_lock(1)"), ["select pg_advisory_lock(1)"]),
    (lambda connection, _ended: (setattr(connection, "autocommit", True), connection.execute("select 1")), ["select 1"]),
    (_read_after_a_read, ["select 1", "select 2"]),
    (_read_after_a_write, ["insert into app.pool_probe (id) values (1)", "select id from app.pool_probe"]),
    (_read_after_an_advisory_lock, ["select pg_advisory_xact_lock(1)", "select 1"]),
    (_read_through_a_cursor, ["select 1"]),
], ids=["insert", "update", "writing-cte", "session-setting", "two-statements", "call", "advisory-lock", "autocommit-read",
        "read-after-a-read", "read-after-a-write", "read-after-an-advisory-lock", "read-through-a-cursor"])
def test_a_statement_that_may_have_changed_state_is_never_retried_on_a_connection_its_server_ended(driver, use, sent):
    ended = _lend_once_then_end_its_backend(driver)

    with pytest.raises(psycopg.OperationalError, match="server closed the connection unexpectedly"):
        with postgres_connections.pooled_connection(_URL) as connection:
            use(connection, ended)

    assert ended.statements == sent
    assert _statements(driver) == sent, "the failed statement was sent again on another connection"


def test_a_query_error_on_a_live_connection_is_never_retried(driver):
    with postgres_connections.pooled_connection(_URL):
        pass
    (only,) = driver.connections

    def cancelled(*statement):
        only.statements.append(statement[0])
        raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")

    only.execute = cancelled
    with pytest.raises(psycopg.errors.QueryCanceled):
        with postgres_connections.pooled_connection(_URL) as connection:
            connection.execute("select pg_sleep(60)")

    assert only.statements == ["select pg_sleep(60)"]
    assert len(driver.connections) == 1


def _warm_up_seconds_while_held(take_lease):
    """How long the start-up warm-up takes while a pass on a thread of its own keeps its connection throughout."""
    holding, finished = threading.Event(), threading.Event()

    def run_pass():
        with take_lease():
            holding.set()
            finished.wait(30)

    holder = threading.Thread(target=run_pass)
    holder.start()
    try:
        assert holding.wait(10), "the pass never got its connection"
        started = time.monotonic()
        postgres_connections.prewarm_connection_pool(
            _URL, warmers={"default": lambda connect: connect(_URL).execute("select warm")})
        return time.monotonic() - started
    finally:
        finished.set()
        holder.join(10)


def test_the_start_up_warm_up_waits_out_its_bound_on_a_request_pool_connection_lent_for_a_whole_run(driver, monkeypatch):
    # What a long-running pass on the default pool costs every start: the warm-up's whole wait for it.
    monkeypatch.setattr(postgres_connections, "_WARM_WAIT_SECONDS", 2.0)

    assert _warm_up_seconds_while_held(lambda: postgres_connections.leased_connection(_URL)) >= 2.0


@pytest.mark.parametrize("owner", ["grouping passes", "empty album retirement", "series tree"])
def test_the_start_up_warm_up_never_waits_on_a_background_pass_that_keeps_its_connection(driver, monkeypatch, owner):
    """Each pass that keeps one connection for its whole run leases it from the maintenance pool, which the
    warm-up does not warm: the warm-up ends long before its bound while the pass still holds it."""
    from music_app.services import series_tree_projection
    from music_app.services.empty_album_retirement_backfill import EmptyAlbumRetirementBackfill
    from music_app.services.one_time_grouping_passes import GroupingPasses

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": _URL}
    take_lease = {
        "grouping passes": lambda: GroupingPasses(config)._connection(),
        "empty album retirement": lambda: EmptyAlbumRetirementBackfill(config)._connect(_URL),
        "series tree": lambda: series_tree_projection._pass_connection(config),
    }[owner]
    monkeypatch.setattr(postgres_connections, "_WARM_WAIT_SECONDS", 2.0)

    assert _warm_up_seconds_while_held(take_lease) < 1.0
    assert all(workload != postgres_connections.MAINTENANCE_WORKLOAD
               for workload, _depth in (*postgres_connections._WARM_POOLS, *postgres_connections._SAVE_POOLS))


def test_the_maintenance_pool_serves_the_three_passes_and_holds_six_connections(driver):
    """The pool is shared by six holders of one connection each (see MAINTENANCE_WORKLOAD), so it is sized for
    all six at once; a nested lease keeps the ordinary size."""
    from music_app.services import series_tree_projection
    from music_app.services.empty_album_retirement_backfill import EmptyAlbumRetirementBackfill
    from music_app.services.one_time_grouping_passes import GroupingPasses

    assert postgres_connections.MAINTENANCE_WORKLOAD == "maintenance"
    assert postgres_connections._MAINTENANCE_WORKLOAD_MAX_SIZE == 6
    assert postgres_connections._pool_max_size("maintenance", 0) == 6
    assert postgres_connections._pool_max_size("maintenance", 1) == postgres_connections._MAX_SIZE
    assert "maintenance" not in postgres_connections._LARGE_WORKLOADS
    assert postgres_connections._warm_minimum("maintenance", 0) == 0, "opened on first use, never kept warm"

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": _URL}
    # Each pass runs on a thread of its own, so each lease here stands alone (a lease taken inside another on
    # one thread comes from the next level's pool).
    for take_lease in (lambda: GroupingPasses(config)._connection(),
                       lambda: EmptyAlbumRetirementBackfill(config)._connect(_URL),
                       lambda: series_tree_projection._pass_connection(config)):
        with take_lease():
            pool = postgres_connections._pools[(_URL, "maintenance")]
            assert pool.max_size == 6
            assert pool.get_stats()["pool_size"] - pool.get_stats()["pool_available"] == 1
    assert [key for key in postgres_connections._pools if key[0] == _URL] == [(_URL, "maintenance")]


def test_only_the_reviewed_long_passes_lease_from_the_maintenance_pool():
    """A new holder there is a reviewed decision: the pool is sized for users that hold one connection each at
    once. The job platform must never share a pool with a long holder (see the module's sizing note)."""
    import re
    from pathlib import Path

    application = Path(postgres_connections.__file__).resolve().parents[1]
    lease = re.compile(r"workload\s*=\s*(?:MAINTENANCE_WORKLOAD|[\"']maintenance[\"'])")
    users = {
        path.relative_to(application).as_posix(): len(lease.findall(path.read_text(encoding="utf-8")))
        for path in application.rglob("*.py")
    }

    # Each file's lease calls, and the connections it can hold at the same moment in one process.
    reviewed = {
        "services/empty_album_retirement_backfill.py": (1, 1),
        "services/loose_track_store.py": (1, 1),  # the Loose Tracks build's lock connection
        "services/one_time_grouping_passes.py": (1, 1),
        "services/scan_cache_persistence.py": (1, 2),  # the journal replay: a quick scan's end beside the queued drain
        "services/series_tree_projection.py": (1, 1),
    }
    assert {path: count for path, count in users.items() if count} == {
        path: leases for path, (leases, _held) in reviewed.items()}
    # A holder more than the pool has room for would wait up to half an hour instead of failing.
    size = postgres_connections._pool_max_size(postgres_connections.MAINTENANCE_WORKLOAD, 0)
    assert sum(held for _leases, held in reviewed.values()) <= size == 6
    assert postgres_connections._pool_max_size(postgres_connections.MAINTENANCE_WORKLOAD, 1) == 4
    assert postgres_connections._warm_minimum(postgres_connections.MAINTENANCE_WORKLOAD, 0) == 0


def _borrow_in_a_thread(lease):
    outcome = []

    def borrow():
        try:
            with lease() as connection:
                outcome.append(connection)
        except Exception as error:
            outcome.append(error)

    borrower = threading.Thread(target=borrow, daemon=True)
    borrower.start()
    return borrower, outcome


def test_a_borrower_on_its_way_to_a_pool_that_closes_is_told_at_once(driver):
    # A closed pool still counts the connection it is asked for, but nothing is left to open it.
    checkout = postgres_connections.pooled_connection(_URL)
    postgres_connections.close_pools()

    borrower, outcome = _borrow_in_a_thread(lambda: checkout)
    borrower.join(5)

    assert not borrower.is_alive(), "it waits the pool's 30 seconds for a connection nobody opens"
    assert isinstance(outcome[0], PoolClosed)
    assert driver.attempts == 0


def test_closing_the_pools_ends_a_wait_for_a_first_connection(driver, monkeypatch):
    connecting, answer = threading.Event(), threading.Event()
    connect = driver.connect

    def slow_connect(*args, **kwargs):
        connecting.set()
        answer.wait(20)
        return connect(*args, **kwargs)

    monkeypatch.setattr(driver, "connect", slow_connect)
    borrower, outcome = _borrow_in_a_thread(lambda: postgres_connections.pooled_connection(_URL))
    assert connecting.wait(5)
    closing = threading.Thread(target=postgres_connections.close_pools)
    closing.start()
    borrower.join(3)
    waited = borrower.is_alive()
    answer.set()
    closing.join(10)

    assert not waited
    assert isinstance(outcome[0], PoolClosed)


def _background_lease_of_the_pools_only_connection():
    """A first lease may make the pool open a spare beside it; held to one connection meanwhile, it cannot."""
    checkout = postgres_connections.pooled_connection(_URL, workload="background")
    pool = postgres_connections._pools[(_URL, "background")]
    room = pool.max_size
    pool.resize(0, 1)
    connection = checkout.__enter__()
    pool.resize(0, room)
    return checkout, connection, pool


def test_a_dead_connection_still_lent_leaves_the_next_borrower_a_fresh_one(driver):
    # This pool keeps no connection open and counts the lent one, which nobody can use any more.
    held, _connection, pool = _background_lease_of_the_pools_only_connection()
    driver.connections[0].closed = True
    assert pool.get_stats()["pool_size"] == 1

    borrower, outcome = _borrow_in_a_thread(
        lambda: postgres_connections.pooled_connection(_URL, workload="background"))
    borrower.join(5)
    waited = borrower.is_alive()
    held.__exit__(None, None, None)

    assert not waited, "it waits for the holder although the pool has room"
    assert outcome[0] in driver.connections[1:]


def test_a_lease_that_replaces_its_ended_connection_asks_for_one(driver, monkeypatch):
    held, connection, pool = _background_lease_of_the_pools_only_connection()
    minimums = []
    resize = pool.resize
    monkeypatch.setattr(pool, "resize", lambda low, high: (minimums.append(low), resize(low, high)))
    driver.connections[0].ended_by_server = True

    connection.execute("select 1")
    held.__exit__(None, None, None)

    assert max(minimums, default=1) == 1, "its own ended connection went back before it asked"


@pytest.mark.parametrize("dead", [1, 4])
def test_borrowers_beside_dead_connections_stay_within_the_maximum_and_a_returned_dead_one_is_discarded(
    driver, monkeypatch, dead,
):
    give_back, finish = threading.Event(), threading.Event()
    lent, served, seen = [], [], []

    def borrow(into, until):
        with postgres_connections.pooled_connection(_URL, workload="background") as connection:
            into.append(connection._connection)
            until.wait(20)

    def start(number, into, until):
        threads = [threading.Thread(target=borrow, args=(into, until), daemon=True) for _ in range(number)]
        for thread in threads:
            thread.start()
        return threads

    def wait_for(connections, number):
        deadline = time.monotonic() + 10
        while len(connections) < number and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.2)  # long enough for one too many
        assert len(connections) == number

    postgres_connections.pooled_connection(_URL, workload="background")  # makes the pool
    pool = postgres_connections._pools[(_URL, "background")]
    maximum = pool.max_size
    assert maximum == 4
    pool.resize(0, dead)  # no spare beside the lent ones
    threads = start(dead, lent, give_back)
    wait_for(lent, dead)
    pool.resize(0, maximum)
    for connection in lent:
        connection.closed = True
    connect = driver.connect

    def counted_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        seen.append((pool.get_stats()["pool_size"], sum(not each.closed for each in driver.connections)))
        return connection

    monkeypatch.setattr(driver, "connect", counted_connect)
    driver.delay = 0.05  # so that their attempts overlap

    threads += start(6, served, finish)
    wait_for(served, maximum - dead)
    give_back.set()
    wait_for(served, maximum)
    returned_dead = pool.get_stats().get("returns_bad", 0)
    finish.set()
    for thread in threads:
        thread.join(10)

    assert len(served) == 6
    assert not any(connection in lent for connection in served)
    assert returned_dead == dead, "a dead connection was put back"
    assert max(size for size, _live in seen) <= maximum
    assert max(live for _size, live in seen) <= maximum
