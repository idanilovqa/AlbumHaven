"""A background worker's own connection stays open between its passes (postgres_connections.kept_connection),
and the Problematic Files maintenance pass uses it without keeping its evaluation lock."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from psycopg.pq import TransactionStatus

from music_app.services import postgres_connections
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


class _Connection:
    def __init__(self):
        self.closed, self.dropped = False, False
        self.info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)
        self.ended = threading.Event()

    def close(self):
        self.closed = True
        self.ended.set()


@pytest.fixture
def opened(monkeypatch):
    monkeypatch.setattr(postgres_connections, "_may_be_dropped", lambda connection: connection.closed or connection.dropped)
    connections = []

    def connect():
        connections.append(_Connection())
        return connections[-1]

    connections_opened = SimpleNamespace(
        all=connections, run=lambda: postgres_connections.kept_connection("a worker", connect))
    yield connections_opened
    postgres_connections.close_pools()


def test_the_next_pass_finds_the_connection_open(opened):
    with opened.run() as first:
        pass
    with opened.run() as second:
        assert not first.closed

    assert second is first and len(opened.all) == 1


def test_two_passes_at_once_never_share_a_connection_and_one_is_kept(opened):
    with opened.run() as first, opened.run() as second:
        assert first is not second

    assert [first.closed, second.closed] == [True, False], "the pass that ended first left its connection"


def test_a_connection_the_server_dropped_is_replaced_before_the_pass_begins(opened):
    with opened.run() as first:
        pass
    first.dropped = True

    with opened.run() as second:
        assert second is not first and first.closed


def test_a_failed_pass_closes_its_connection_and_is_not_run_again(opened):
    ran = []
    with pytest.raises(RuntimeError, match="the pass failed"), opened.run() as first:
        ran.append(first)
        raise RuntimeError("the pass failed")

    assert ran == [first] and first.closed and len(opened.all) == 1


def test_a_pass_that_leaves_a_transaction_open_closes_its_connection(opened):
    with opened.run() as first:
        first.info.transaction_status = TransactionStatus.INTRANS

    assert first.closed


def test_a_quiet_spell_closes_the_connection(opened, monkeypatch):
    monkeypatch.setattr(postgres_connections, "_MAX_IDLE_SECONDS", 0.05)
    with opened.run() as first:
        pass

    assert first.ended.wait(10)
    with opened.run() as second:
        assert second is not first


def test_closing_the_pools_closes_it_also_when_a_pass_is_still_running(opened):
    with opened.run() as kept:
        pass
    postgres_connections.close_pools()
    assert kept.closed

    with opened.run() as running:
        postgres_connections.close_pools()
        assert not running.closed, "the pass ends on its own"
    assert running.closed


def test_index_passes_share_one_connection_and_leave_no_lock_on_it(watcher_repair_inventory, monkeypatch, caplog):
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from tests.e2e.support import isolatedPostgres

    fixture = watcher_repair_inventory
    monkeypatch.setenv("ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED", "1")
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    fixture.seed(fixture.entry("Artist/Album/01.flac", artist="Artist", album="Album"))
    repository = PostgresLibraryBrowseRepository(fixture.config)
    monkeypatch.setattr(problematic_index, "_WARMED", {repository._database_url})
    open_worker, processes = problematic_index._worker_connection, []

    def counted_worker(worker_repository):
        connection = open_worker(worker_repository)
        processes.append(connection.info.backend_pid)
        return connection

    monkeypatch.setattr(problematic_index, "_worker_connection", counted_worker)

    def read(sql, *params):
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            return list(connection.execute(sql, params).fetchone().values())[0]

    def run_pass():
        """A pass over every album, marked anew."""
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            connection.execute("select library.mark_problematic_album_dirty(library_id, id) from library.local_albums")
        problematic_index._maintain(repository)
        assert problematic_index._RETRY_NOT_BEFORE.get(repository._database_url) is None, "the pass failed"
        assert read("select count(*) from library.problematic_index_dirty_albums") == 0
        assert read("select count(*) from pg_locks where locktype = 'advisory' and classid = %s and granted",
                    problematic_index._LOCK_NAMESPACE) == 0, "the lock is free between passes"

    run_pass()
    run_pass()
    assert len(processes) == 1
    assert read("select count(*) from pg_stat_activity where pid = %s", processes[0]) == 1

    assert read("select pg_terminate_backend(%s, 10000)", processes[0]) is True
    run_pass()
    assert len(processes) == 2 and processes[1] != processes[0]
    assert "maintenance failed" not in caplog.text

    kept = postgres_connections._kept[repository._database_url, "problematic-index"][0]
    postgres_connections.close_pools()
    assert kept.closed
