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


def test_counting_window_holds_the_gallery_projection_work_it_queues_until_it_ends(monkeypatch):
    """The relation drain a save queues is its own entry. It once raced the counted request, so part of it was
    counted into the route, a few rows more or fewer on each run; it now waits until the window has closed."""
    import threading

    from music_app.services import gallery_projection_postgres, postgres_connections, tag_edit_catch_up

    @contextmanager
    def lease(*_args, **_kwargs):
        yield _Connection()

    drained = threading.Event()

    def drain(_config, **_kwargs):
        with postgres_connections._lease_connection() as connection:
            connection.execute("set local statement_timeout = 1000")
        drained.set()

    monkeypatch.setattr(postgres_connections, "_lease_connection", lease)
    monkeypatch.setattr(tag_edit_catch_up, "retry_waiting_catch_ups", lambda: None)
    monkeypatch.setattr(gallery_projection_postgres, "drain_journaled_relations", drain)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://counting-window-test/held"}
    counts = OperationCounts()
    with counting_postgres(monkeypatch, counts):
        gallery_projection_postgres.queue_journaled_relation_drain(config)
        assert not drained.wait(timeout=1), "the queued drain ran inside the counted window"

    assert drained.wait(timeout=30), "the held drain never ran after the window"
    assert counts.sql_statements == 0


def test_settle_maintenance_vacuums_and_analyzes_outside_a_transaction(monkeypatch):
    import psycopg

    from tests.e2e.support import isolatedPostgres

    connected, statements = [], []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, statement, params=None):
            statements.append(statement)

    monkeypatch.setattr(psycopg, "connect", lambda url, **kwargs: connected.append((url, kwargs)) or Connection())
    isolatedPostgres.settle_maintenance("postgresql://setup@localhost/album_haven_test")

    # VACUUM cannot run in a transaction block; it sets the visibility map that an analyze alone leaves to
    # autovacuum's timer.
    assert connected == [("postgresql://setup@localhost/album_haven_test", {"autocommit": True})]
    assert statements == ["vacuum (analyze)"]

