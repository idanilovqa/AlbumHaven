from contextlib import contextmanager

from tests.py.bounded_interactions import OperationCounts
from tests.py.live_route_scans import counting_postgres


class _Connection:
    """A leased connection that answers statements reading no relation, which the scan counter skips."""

    def execute(self, query, params=None):
        return self


def test_counting_window_returns_only_statements_run_inside_it(monkeypatch):
    from music_app.services import postgres_connections

    @contextmanager
    def lease(*_args, **_kwargs):
        yield _Connection()

    monkeypatch.setattr(postgres_connections, "_lease_connection", lease)
    counts = OperationCounts()
    with counting_postgres(monkeypatch, counts):
        # Background work the request queued leases inside the window and keeps the connection.
        with postgres_connections._lease_connection() as background:
            background.execute("set local statement_timeout = 1000")
    background.execute("set local statement_timeout = 2000")

    assert counts.sql_statements == 1
