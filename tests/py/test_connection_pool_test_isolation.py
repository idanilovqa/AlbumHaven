"""A connection pool one test opens never outlives that test.

Since the warm pools keep a minimum of connections (0e94e587f), a pool's worker threads reconnect in
the background. A pool left open by one test then connected during a later test that refuses every
connection (CI run 46212860478: test_cover_worker_bounded_contracts.py saw 'pool-1-worker-2').
Port 1 is closed, so the workers only fail to connect; the guard admits it and no server is reached.
"""
import threading

from music_app.services import postgres_connections

_UNREACHABLE = "postgresql://pool_isolation@127.0.0.1:1/pool_isolation"


def _pool_threads() -> list[str]:
    return sorted(thread.name for thread in threading.enumerate()
                  if thread.name.startswith("pool-") and thread.is_alive())


def test_a_warm_pool_keeps_reconnecting_workers_while_its_test_runs():
    # What a warm workload's first lease does: open the pool, then keep its minimum of connections.
    postgres_connections.pooled_connection(_UNREACHABLE, workload="browse")
    pool = postgres_connections._pools[(_UNREACHABLE, "browse")]
    pool.resize(postgres_connections.POOL_MIN_CONNECTIONS, pool.max_size)

    assert not pool.closed
    assert any(name.startswith(f"{pool.name}-worker-") for name in _pool_threads())


def test_no_pool_or_pool_thread_from_an_earlier_test_is_alive_when_a_test_starts():
    assert postgres_connections._pools == {}
    assert _pool_threads() == []
