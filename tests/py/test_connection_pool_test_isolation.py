"""A connection pool one test opens never outlives that test.

Since the warm pools keep a minimum of connections (0e94e587f), a pool's worker threads reconnect in
the background. A pool left open by one test then connected during a later test that refuses every
connection (CI run 46212860478: test_cover_worker_bounded_contracts.py saw 'pool-1-worker-2').
The workers only fail to connect: the address is a local listener that drops every connection at once, so
no server is reached. A closed port is not enough on Windows, where a connection to it waits out the pool's
15 s connect timeout, longer than a pool's close waits for its workers.
"""
import socket
import threading

import pytest

from music_app.services import postgres_connections


@pytest.fixture(scope="module")
def unreachable():
    """Outlives each test's pool teardown, so a closing pool's workers still fail fast."""
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(0.2)
    stopped = threading.Event()

    def refuse():
        while not stopped.is_set():
            try:
                connection, _address = listener.accept()
            except OSError:
                continue
            connection.close()

    thread = threading.Thread(target=refuse, name="refusing-listener", daemon=True)
    thread.start()
    yield f"postgresql://pool_isolation@127.0.0.1:{listener.getsockname()[1]}/pool_isolation"
    stopped.set()
    thread.join()
    listener.close()


def _pool_threads() -> list[str]:
    return sorted(thread.name for thread in threading.enumerate()
                  if thread.name.startswith("pool-") and thread.is_alive())


def test_a_warm_pool_keeps_reconnecting_workers_while_its_test_runs(unreachable):
    # What a warm workload's first lease does: open the pool, then keep its minimum of connections.
    postgres_connections.pooled_connection(unreachable, workload="browse")
    pool = postgres_connections._pools[(unreachable, "browse")]
    pool.resize(postgres_connections.POOL_MIN_CONNECTIONS, pool.max_size)

    assert not pool.closed
    assert any(name.startswith(f"{pool.name}-worker-") for name in _pool_threads())


def test_no_pool_or_pool_thread_from_an_earlier_test_is_alive_when_a_test_starts():
    assert postgres_connections._pools == {}
    assert _pool_threads() == []
