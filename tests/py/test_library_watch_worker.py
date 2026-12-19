"""The library watcher hosted by the worker (background-worker design, slice 5)."""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_a_worker_publication_reaches_web_after_commit_as_if_web_had_published_it():
    from music_app.services.library_watch_worker import commit_announcement_fields, web_watch_announcements
    from music_app.services.targeted_library_reconciliation import TargetedReconciliationResult

    published = TargetedReconciliationResult(
        revision=41, affected_album_keys=("broadcast::tender buttons",), active_track_paths=("/m/a/01.flac",),
        new_track_paths=("/m/a/01.flac",), paths_complete=True,
    )
    received: list[TargetedReconciliationResult] = []
    handlers = web_watch_announcements(received.append, lambda *_args, **_kwargs: None)

    # The announcement crosses NOTIFY as JSON.
    handlers["watch_commit"](json.loads(json.dumps(commit_announcement_fields(published))))

    assert received == [published]


def test_a_worker_watcher_request_reaches_web_cover_inventory_with_its_paths():
    from music_app.services.library_watch_worker import WorkerLibraryWatch, web_watch_announcements

    announced: list[dict[str, object]] = []
    watch = WorkerLibraryWatch({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    watch._announce = lambda kind, **fields: announced.append(json.loads(json.dumps({"kind": kind, **fields})))
    watch._announce_cover_paths([Path("/m/a/cover.jpg")], subtree_paths=[Path("/m/b")], context_changed=False)

    invalidated: list[tuple[list[object], dict[str, object]]] = []
    handlers = web_watch_announcements(lambda _result: None,
                                       lambda paths, **context: invalidated.append((paths, context)))
    handlers[announced[0]["kind"]](announced[0])

    assert invalidated == [([str(Path("/m/a/cover.jpg"))], {"subtree_paths": [str(Path("/m/b"))],
                                                            "context_changed": False})]


@pytest.mark.parametrize("config", [{}, {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x",
                                         "SHARED_LIBRARY_BROWSE_ONLY": True}])
def test_the_worker_does_not_watch_without_a_database_or_in_a_browse_only_install(config):
    from music_app.services.library_watch_worker import build_worker_library_watch

    assert build_worker_library_watch(SimpleNamespace(config=config, logger=None)) is None


# -- one watcher per library (real Postgres) ------------------------------------------------------------------


@pytest.fixture
def database_url(monkeypatch) -> str:
    from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

    _setup_url, url = _dedicated_database_urls_or_skip(monkeypatch)
    return url


class _Host:
    def __init__(self, name: str, events: list[str]):
        self.name, self.events = name, events

    def start(self, *, supervise):
        self.events.append(f"{self.name} start supervise={supervise}")

    def stop_supervisor(self):
        self.events.append(f"{self.name} stop")

    def stop_folder_check(self):
        pass

    def stop_watcher(self):
        pass


def _watch(database_url: str, name: str, events: list[str], lock_key: int):
    from music_app.services.library_watch_worker import WorkerLibraryWatch

    watch = WorkerLibraryWatch({"ALBUM_HAVEN_APP_DATABASE_URL": database_url}, lock_key=lock_key,
                               retry_seconds=0.05)
    watch._build_host = lambda: _Host(name, events)
    return watch


def _wait_until(condition, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        time.sleep(0.02)


def test_two_workers_with_the_watch_role_run_one_watcher_and_the_second_takes_over_when_the_first_stops(
        database_url):
    lock_key = uuid.uuid4().int & 0x3FFF_FFFF_FFFF_FFFF
    events: list[str] = []
    first = _watch(database_url, "first", events, lock_key).start()
    _wait_until(first.watching.is_set)
    second = _watch(database_url, "second", events, lock_key).start()
    try:
        time.sleep(0.5)  # ten lock attempts
        assert not second.watching.is_set()
        assert events == ["first start supervise=True"]

        first.stop()
        _wait_until(second.watching.is_set)
        assert events == ["first start supervise=True", "first stop", "second start supervise=True"]
    finally:
        first.stop()
        second.stop()


def test_a_killed_worker_lock_connection_lets_another_worker_watch(database_url):
    """A worker that dies loses its session, and so the lock: the waiting worker watches."""
    import psycopg

    lock_key = uuid.uuid4().int & 0x3FFF_FFFF_FFFF_FFFF
    events: list[str] = []
    with psycopg.connect(database_url, autocommit=True) as dead_worker:
        dead_worker.execute("select pg_advisory_lock(%s)", (lock_key,))
        survivor = _watch(database_url, "survivor", events, lock_key).start()
        try:
            time.sleep(0.3)
            assert not survivor.watching.is_set()
            dead_worker.close()
            _wait_until(survivor.watching.is_set)
        finally:
            survivor.stop()
    assert events[0] == "survivor start supervise=True"


# -- bounded contract ----------------------------------------------------------------------------------------

LOCK_LOOP = "py:services/library_watch_worker.py#WorkerLibraryWatch._run"


def test_waiting_for_the_watcher_lock_keeps_one_session_connection_however_long_it_waits(monkeypatch):
    """While another worker watches, each lock attempt is one statement on the same session connection: the
    wait never opens a connection per attempt (BI-05/BI-15)."""
    from music_app.services import postgres_connections
    from music_app.services.library_watch_worker import WorkerLibraryWatch
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair

    def run(attempts: int) -> OperationCounts:
        counts = OperationCounts()
        watch = WorkerLibraryWatch({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, retry_seconds=0)

        class Rows:
            def __init__(self, held):
                self.held = held

            def fetchone(self):
                return {"held": self.held}

        class Connection:
            autocommit = False

            def execute(self, _sql, _params=()):
                counts.sql_statements += 1
                if counts.sql_statements >= attempts:
                    watch._stop.set()  # the other worker still holds the lock when this one stops
                return Rows(False)

        class Lease:
            def __enter__(self):
                counts.pool_leases += 1
                return Connection()

            def __exit__(self, *_exc):
                return False

        monkeypatch.setattr(postgres_connections, "session_connection", lambda _url: Lease())
        watch._run()
        assert not watch.watching.is_set()
        return counts

    measure_scale_pair(
        interaction_id=LOCK_LOOP,
        small=20,
        large=1_000,
        run=run,
        budgets={"pool_leases": 1, "sql_statements": 1_000},
        growth=("pool_leases", 0),
    )
