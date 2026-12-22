"""A Postgres lease that waited names its pool and who held the connections, and nothing of what they ran."""
import asyncio
import logging
from contextlib import contextmanager

import pytest
from starlette.concurrency import run_in_threadpool

from music_app.services import foreground_requests, postgres_connections

URL = "postgresql://someone:a-secret@db.invalid/library"


class Pool:
    """Lends at once, except where the test makes the clock pass during a checkout."""

    timeout = 30

    def __init__(self, clock, **options):
        self.clock, self.min_size, self.max_size = clock, options["min_size"], options["max_size"]

    @contextmanager
    def connection(self, timeout=None):
        self.clock.now += self.clock.checkout_seconds
        if self.clock.times_out:
            raise postgres_connections.PoolTimeout("no connection")
        yield object()

    def get_stats(self):
        return {"pool_size": 8, "requests_waiting": 3}

    def close(self):
        pass

    def resize(self, min_size, max_size=None):
        self.min_size = min_size


class Clock:
    now, checkout_seconds, times_out = 100.0, 0.0, False


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(postgres_connections, "ConnectionPool", lambda **options: Pool(clock, **options))
    monkeypatch.setattr(postgres_connections, "perf_counter", lambda: clock.now)
    monkeypatch.setattr(postgres_connections, "_pools", {})
    monkeypatch.setattr(postgres_connections, "_lease_holders", {})
    return clock


def in_request(path, work):
    """Run `work` in the threadpool of a request for `path`, as a route does."""
    async def app(_scope, _receive, send):
        await run_in_threadpool(work)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def nothing(*_args):
        return None

    scope = {"type": "http", "method": "GET", "path": path, "query_string": b"artist=Private%20Name"}
    asyncio.run(foreground_requests.ForegroundRequestMiddleware(app)(scope, nothing, nothing))


def slow_leases(caplog):
    return [record.getMessage() for record in caplog.records if "Slow Postgres lease" in record.getMessage()]


def test_a_lease_that_waited_names_its_pool_its_borrower_and_the_holders(clock, caplog):
    caplog.set_level(logging.WARNING)

    def borrow_beside_a_holder():
        clock.now += 1.25
        clock.checkout_seconds = 2.2
        with postgres_connections.pooled_connection(URL):
            pass

    def hold():
        with postgres_connections.pooled_connection(URL):
            # Another request's thread, so it borrows from the same pool and not from a nested lease's.
            postgres_connections._held.clear()
            in_request("/utilities/integrations", borrow_beside_a_holder)
            postgres_connections._held[postgres_connections.get_ident()] = 1

    in_request("/album-details", hold)

    [message] = slow_leases(caplog)
    assert message == (
        "Slow Postgres lease workload=default wait_ms=2200 borrower=GET /utilities/integrations pool_size=8 pool_max=8 "
        "waiting=3 held_by=['GET /album-details for 1250 ms']"
    )
    assert "secret" not in caplog.text and "Private" not in caplog.text
    assert postgres_connections._lease_holders == {}


def test_a_wait_that_ends_without_a_connection_is_named_too(clock, caplog):
    clock.checkout_seconds, clock.times_out = 2.0, True
    with pytest.raises(postgres_connections.PoolTimeout), postgres_connections.pooled_connection(URL):
        pass
    [message] = slow_leases(caplog)
    assert "wait_ms=2000 borrower=MainThread" in message and message.endswith("held_by=[]")


def test_quick_leases_and_the_start_up_warm_up_log_nothing(clock, caplog):
    clock.checkout_seconds = 0.4
    with postgres_connections.pooled_connection(URL):
        pass
    clock.checkout_seconds = 3.0
    postgres_connections.prewarm_connection_pool(URL)
    assert slow_leases(caplog) == []
    assert postgres_connections._lease_holders == {}
