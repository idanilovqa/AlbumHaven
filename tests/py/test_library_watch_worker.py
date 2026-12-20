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


def test_a_root_saved_in_settings_reaches_the_worker_watcher_within_a_round(monkeypatch):
    """Web reconciles a Settings root change itself; the worker's watcher reads the roots each keep-alive round
    and replaces its own only when they changed."""
    from music_app.services import library_roots
    from music_app.services.library_watch_worker import WorkerLibraryWatch

    saved = [[{"id": "main", "path": "/m"}]]
    monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [dict(root) for root in saved[0]])
    replaced: list[list[dict[str, object]]] = []
    watch = WorkerLibraryWatch({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, retry_seconds=0)
    host = _Host("worker", [])
    host.replace_roots = replaced.append
    watch._build_host = lambda: host
    rounds = []

    class LockConnection:
        def execute(self, _sql, _params=()):
            rounds.append(1)
            if len(rounds) == 2:
                saved[0] = [{"id": "main", "path": "/m"}, {"id": "test", "path": "/t"}]
            if len(rounds) == 4:
                watch._stop.set()

    watch._watch(LockConnection())

    assert replaced == [[{"id": "main", "path": "/m"}, {"id": "test", "path": "/t"}]]


WATCH_LOOP = "py:services/library_watch_worker.py#WorkerLibraryWatch._watch"


def test_each_watch_round_is_a_keep_alive_and_one_roots_read_and_replaces_roots_only_on_change(monkeypatch):
    """However long the worker watches, a round costs the lock's keep-alive and one settings read; the roots
    are replaced (the bounded Settings path) once, when they change."""
    from music_app.services import library_roots
    from music_app.services.library_watch_worker import WorkerLibraryWatch
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair

    def run(rounds: int) -> OperationCounts:
        counts = OperationCounts()
        saved = [[{"id": "main", "path": "/m"}]]

        def roots(_config):
            counts.sql_statements += 1
            return [dict(root) for root in saved[0]]

        monkeypatch.setattr(library_roots, "get_library_roots", roots)
        watch = WorkerLibraryWatch({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, retry_seconds=0)
        host = _Host("worker", [])
        host.replace_roots = lambda _roots: setattr(counts, "builder_calls", counts.builder_calls + 1)
        watch._build_host = lambda: host
        done = [0]

        class LockConnection:
            def execute(self, _sql, _params=()):
                counts.sql_statements += 1
                done[0] += 1
                if done[0] == rounds // 2:
                    saved[0] = [{"id": "main", "path": "/m"}, {"id": "test", "path": "/t"}]
                if done[0] == rounds:
                    watch._stop.set()

        watch._watch(LockConnection())
        return counts

    measure_scale_pair(
        interaction_id=WATCH_LOOP,
        small=20,
        large=1_000,
        run=run,
        budgets={"sql_statements": 2_001, "builder_calls": 1},
        growth=("builder_calls", 0),
    )


# -- health and admin status from the worker row ---------------------------------------------------------------


def _worker_row(watch: dict[str, object] | None) -> dict[str, object]:
    lanes = {"watch": {"state": "idle"}}
    if watch is not None:
        lanes["_services"] = {"library-watch": watch}
    return {"mode": "worker", "stopping_at": None, "heartbeat_age_seconds": 1.0, "lanes": lanes}


def _live_rows(monkeypatch, rows):
    from music_app.worker import status

    monkeypatch.setattr(status, "_process_started", 0.0)
    monkeypatch.setattr(status, "_health_cache", {})
    monkeypatch.setattr(status.WorkerInstances, "live", lambda self, fresh_only=False: rows)


def test_health_reports_the_worker_watcher_that_cannot_restart_as_web_did(monkeypatch):
    from music_app.worker.status import worker_problem

    config = {"ALBUM_HAVEN_BACKGROUND_MODE": "worker", "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}
    monkeypatch.setenv("ALBUM_HAVEN_BACKGROUND_MODE", "worker")
    _live_rows(monkeypatch, [_worker_row({"watching": True, "watcher_status": "unrecoverable",
                                          "requires_restart": True})])
    assert worker_problem(config) == "library_watcher"

    _live_rows(monkeypatch, [_worker_row({"watching": True, "watcher_status": "running", "requires_restart": False}),
                             _worker_row(None)])
    assert worker_problem(config) is None


@pytest.mark.parametrize(("rows", "expected"), [
    ([_worker_row({"watching": False, "watcher_status": None, "requires_restart": False}),
      _worker_row({"watching": True, "watcher_status": "running", "requires_restart": False})], "running"),
    ([_worker_row({"watching": False, "watcher_status": None, "requires_restart": False})], "waiting_for_lock"),
    ([_worker_row(None)], "not_supervised"),
])
def test_admin_reads_the_watching_worker_status(monkeypatch, rows, expected):
    from music_app.worker.status import worker_library_watch_status

    _live_rows(monkeypatch, rows)
    assert worker_library_watch_status({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}) == expected


def test_the_worker_row_carries_the_watcher_health():
    from music_app.services.library_watch_worker import WorkerLibraryWatch
    from music_app.worker.runner import BackgroundRunner

    watch = WorkerLibraryWatch({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    watch.host = SimpleNamespace(supervisor=SimpleNamespace(status="unrecoverable", requires_server_restart=True))
    watch.watching.set()
    runner = SimpleNamespace(lanes={}, version_skew=None,
                             services=[(SimpleNamespace(name="library-watch"), watch)])

    assert BackgroundRunner.lane_states(runner)["_services"] == {
        "library-watch": {"watching": True, "watcher_status": "unrecoverable", "requires_restart": True},
    }


def test_the_worker_folder_check_progress_reaches_web_library_status_once_per_batch():
    from music_app.services.library_watch_worker import _FolderCheckProgress, web_watch_announcements

    announced: list[dict[str, object]] = []
    progress = _FolderCheckProgress(lambda kind, **fields: announced.append(json.loads(json.dumps(
        {"kind": kind, **fields}))))
    progress.update({"folder_check_in_progress": True, "folder_check_phase": "walk",
                     "folder_check_processed": 40, "folder_check_total": 900})

    web_state: dict[str, object] = {"scan_in_progress": False}
    handlers = web_watch_announcements(lambda _result: None, lambda *_args, **_kwargs: None, web_state)
    for message in announced:
        handlers[message["kind"]](message)

    assert len(announced) == 1
    assert web_state == {"scan_in_progress": False, "folder_check_in_progress": True, "folder_check_phase": "walk",
                         "folder_check_processed": 40, "folder_check_total": 900}


def test_a_worker_row_left_by_a_killed_process_is_never_read_as_running(database_url):
    """A process killed before its graceful stop leaves its row (production had one 12.5 h without a heartbeat):
    readers that decide whether a worker runs see only fresh rows, /status lists the dead one as stale, and the
    dead row never pushes a live one past the read's limit."""
    import psycopg
    from psycopg.rows import dict_row

    from music_app.worker.instances import WorkerInstances

    prefix = f"t{uuid.uuid4().hex[:10]}"
    dead_watch = {"_services": {"library-watch": {"watching": True, "watcher_status": "unrecoverable",
                                                  "requires_restart": True}}}

    def connect():
        return psycopg.connect(database_url, row_factory=dict_row)

    with connect() as connection:
        for index in range(40):  # more dead rows than the read's limit
            connection.execute(
                "insert into ops.worker_instances (instance_id, mode, pid, host, code_version, lanes, heartbeat_at) "
                "values (%s, 'worker', 10252, 'test', '0.12.157', %s::jsonb, now() - interval '12 hours 30 minutes')",
                (f"{prefix}-dead-{index:02d}", json.dumps(dead_watch)),
            )
        connection.commit()
    instances = WorkerInstances(connect)
    instances.register(f"{prefix}-live", mode="worker", roles=("watch",), code_version="0.12.176")
    try:
        fresh = {row["instance_id"] for row in instances.live(fresh_only=True)}
        listed = {row["instance_id"] for row in instances.live()}
        assert f"{prefix}-live" in fresh
        assert not {instance for instance in fresh if instance.startswith(f"{prefix}-dead")}
        assert f"{prefix}-live" in listed  # newest heartbeat first: forty dead rows do not hide it
    finally:
        with connect() as connection:
            connection.execute("delete from ops.worker_instances where instance_id like %s", (prefix + "-%",))
            connection.commit()
