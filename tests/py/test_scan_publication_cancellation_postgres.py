"""A cancelled scan's publication on real Postgres: it stops before its commit, leaves the database exactly as the
commit guard's own refusal leaves it, and its cancel reaches only its own statement."""
from __future__ import annotations

import threading
import time

import pytest

from music_app.services import scan_cache_persistence
from music_app.services.publication_cancellation import PublicationCancellation
from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
from tests.e2e.support import isolatedPostgres
from tests.py import test_edits_always_save_postgres as edits
from tests.py.test_edits_always_save_postgres import library  # noqa: F401
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

# The cancel must end a blocked publication well inside this; a publication that ignored it would wait for the
# lock holder, which these tests keep until the publication has ended.
CANCEL_BOUND_SECONDS = 5.0
LOCKS = {
    "inventory publication": scan_cache_persistence._inventory_publication_advisory_lock_sql,
    "relation projection": scan_cache_persistence.relation_projection_advisory_lock_sql,
}


class ScanWasCancelled(RuntimeError):
    pass


def _refuse_commit(_commit):
    """What the scan's commit guard does for a cancelled scan: it raises and never commits."""
    raise ScanWasCancelled()


def _adapter(fixture):
    """The app's adapter on connections of its own, each counting the cancels sent to it."""
    connections = []

    def connect(database_url):
        connection = isolatedPostgres._connect(database_url)
        cancel = connection.cancel
        connection.cancel_requests = 0

        def counted_cancel():
            connection.cancel_requests += 1
            return cancel()

        connection.cancel = counted_cancel
        connections.append(connection)
        return connection

    return PostgresScanCacheAdapter(fixture.config, connect=connect), connections


def _changed_entries(fixture):
    """The fixture's album retitled, and a second album: a publication that writes artists, albums, tracks and
    files."""
    entries = [{**entry, "title": f"Retitled {index}"} for index, entry in enumerate(fixture.tracks)]
    entries.append(fixture.entry("Guest/Second Album/01.flac", artist="Guest", album="Second Album"))
    return {entry["path"]: entry for entry in entries}


def _publish(fixture, adapter, **options):
    return adapter.save_snapshot(
        _changed_entries(fixture), "watcher-repair", 2.0,
        observed_library_root_ids={root["id"] for root in fixture.roots}, rebuild_relation_projection=True,
        **options,
    )


def _database_state(fixture):
    """Every row of every table of the app's schemas, table by table."""
    tables = edits._rows(fixture, """
        select schemaname, tablename from pg_tables
        where schemaname in ('library', 'ops', 'app', 'auth') order by schemaname, tablename
    """)
    state = {}
    for table in tables:
        name = f'"{table["schemaname"]}"."{table["tablename"]}"'
        state[name] = sorted(
            str(row["row"]) for row in edits._rows(fixture, f"select t::text as row from {name} as t")
        )
    return state


def _waiting_backends(fixture):
    return [row["pid"] for row in edits._rows(
        fixture, "select pid from pg_locks where locktype = 'advisory' and not granted")]


def _wait_until(condition, what):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def _publish_in_thread(fixture, adapter, **options):
    outcome = {}

    def run():
        try:
            outcome["result"] = _publish(fixture, adapter, **options)
        except BaseException as exc:  # noqa: BLE001 - the test asserts which
            outcome["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


def test_a_publication_cancelled_between_its_steps_leaves_what_the_commit_guard_leaves(library):  # noqa: F811
    before = _database_state(library)

    # Today's cancel: the publication does all its work and its commit guard refuses the commit.
    guard_adapter, _connections = _adapter(library)
    with pytest.raises(ScanWasCancelled):
        _publish(library, guard_adapter, publication_commit_guard=_refuse_commit)
    after_commit_guard_cancel = _database_state(library)

    # The early cancel, at each point where the publication asks: none of them leaves anything else.
    points = 0
    while True:
        asked = {"count": 0}

        def cancelled_from(point=points):
            asked["count"] += 1
            return asked["count"] > point

        adapter, connections = _adapter(library)
        cancellation = PublicationCancellation(cancelled_from, ScanWasCancelled)
        committed = []
        try:
            _publish(library, adapter, cancellation=cancellation,
                     publication_commit_guard=lambda commit: committed.append(commit()))
        except ScanWasCancelled:
            assert committed == []
            assert _database_state(library) == after_commit_guard_cancel, f"cancelled at point {points}"
            assert connections[0].cancel_requests == 0  # nobody requested: the check alone ended it
            points += 1
            continue
        break

    assert after_commit_guard_cancel == before
    assert points >= 10, "the publication asks between its steps"
    assert committed, "a publication nobody cancels commits"
    assert _database_state(library) != before


@pytest.mark.parametrize("lock", sorted(LOCKS))
def test_a_requested_cancel_ends_a_wait_on_each_publication_lock(library, lock):  # noqa: F811
    before = _database_state(library)
    state = {"cancelled": False}
    cancellation = PublicationCancellation(lambda: state["cancelled"], ScanWasCancelled)
    adapter, connections = _adapter(library)

    with isolatedPostgres._connect(library.runtime_url) as holder:
        holder.execute(LOCKS[lock]())
        thread, outcome = _publish_in_thread(library, adapter, cancellation=cancellation,
                                             publication_commit_guard=lambda commit: commit())
        _wait_until(lambda: _waiting_backends(library), f"the publication to wait for the {lock} lock")
        state["cancelled"] = True  # the scan is cancelled first, then its publication is asked to stop
        requested_at = time.monotonic()
        cancellation.request()
        thread.join(CANCEL_BOUND_SECONDS)
        ended_after = time.monotonic() - requested_at
        assert not thread.is_alive(), "the publication still waits for the lock"

    assert isinstance(outcome.get("error"), ScanWasCancelled), outcome
    assert ended_after < CANCEL_BOUND_SECONDS
    assert connections[0].cancel_requests == 1
    assert _database_state(library) == before
    # A late request, after the publication ended, sends nothing.
    cancellation.request()
    assert connections[0].cancel_requests == 1


def test_a_statement_cancelled_by_someone_else_keeps_its_own_error(library):  # noqa: F811
    import psycopg

    cancellation = PublicationCancellation(lambda: False, ScanWasCancelled)
    adapter, _connections = _adapter(library)

    with isolatedPostgres._connect(library.runtime_url) as holder:
        holder.execute(LOCKS["inventory publication"]())
        thread, outcome = _publish_in_thread(library, adapter, cancellation=cancellation,
                                             publication_commit_guard=lambda commit: commit())
        [waiting] = _wait_until(lambda: _waiting_backends(library), "the publication to wait for the lock")
        with isolatedPostgres._connect(library.runtime_url) as same_role:  # a role may cancel its own queries
            same_role.execute("select pg_cancel_backend(%s)", (waiting,))
        thread.join(CANCEL_BOUND_SECONDS)
        assert not thread.is_alive()

    assert isinstance(outcome.get("error"), psycopg.errors.QueryCanceled), outcome


def test_a_request_after_the_commit_sends_nothing_and_the_publication_stays(library):  # noqa: F811
    before = _database_state(library)
    state = {"cancelled": False}
    cancellation = PublicationCancellation(lambda: state["cancelled"], ScanWasCancelled)
    adapter, connections = _adapter(library)

    def commit_then_cancel(commit):
        commit()
        state["cancelled"] = True  # the scan's cancel takes the lock this guard holds, so it comes after
        cancellation.request()

    _publish(library, adapter, cancellation=cancellation, publication_commit_guard=commit_then_cancel)

    assert connections[0].cancel_requests == 0
    assert _database_state(library) != before


def test_a_publication_with_a_cancellation_nobody_uses_sends_the_same_statements(library):  # noqa: F811
    def statements(**options):
        adapter, connections = _adapter(library)
        sent = []

        original_connect = adapter._connect

        def recording_connect(database_url):
            connection = original_connect(database_url)
            execute = connection.execute

            def recorded(query, *args, **kwargs):
                sent.append(str(query))
                return execute(query, *args, **kwargs)

            connection.execute = recorded
            return connection

        adapter._connect = recording_connect
        with pytest.raises(ScanWasCancelled):
            _publish(library, adapter, publication_commit_guard=_refuse_commit, **options)
        return sent

    without = statements()
    with_unused = statements(cancellation=PublicationCancellation(lambda: False, ScanWasCancelled))

    assert with_unused == without
    assert len(without) > 10
