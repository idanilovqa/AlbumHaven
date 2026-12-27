"""The background job platform on real Postgres (migration 0367, design slice 1).

Each test owns its job kinds (a unique prefix), so tests never see each other's rows.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def runtime_url(monkeypatch) -> str:
    _setup_url, url = _dedicated_database_urls_or_skip(monkeypatch)
    with isolatedPostgres._connect(url) as connection:
        present = connection.execute("select to_regclass('ops.background_jobs') is not null as ok").fetchone()["ok"]
    if not present:
        pytest.fail("Migration 0367 is not applied to the isolated database.", pytrace=False)
    return url


@pytest.fixture
def connect(runtime_url):
    import psycopg
    from psycopg.rows import dict_row

    return lambda: psycopg.connect(runtime_url, row_factory=dict_row)


@pytest.fixture
def prefix(connect):
    value = f"t{uuid.uuid4().hex[:10]}"
    yield value
    with connect() as connection:
        connection.execute("delete from ops.background_jobs where kind like %s", (value + ".%",))
        connection.execute("delete from ops.worker_instances where instance_id like %s", ("%" + value + "%",))


@pytest.fixture
def store(connect):
    from music_app.worker.jobs import JobStore

    return JobStore(connect)


def _row(connect, job_id):
    with connect() as connection:
        return connection.execute("select * from ops.background_jobs where id = %s", (job_id,)).fetchone()


def test_two_concurrent_workers_never_claim_the_same_job(store, prefix):
    kind = f"{prefix}.claim"
    ids = {store.enqueue(kind) for _ in range(40)}
    claimed: dict[str, list[int]] = {"a": [], "b": []}
    barrier = threading.Barrier(2)

    def drain(owner):
        barrier.wait()
        while (job := store.claim([kind], f"{prefix}-{owner}")) is not None:
            claimed[owner].append(job.id)
            store.succeed(job)

    threads = [threading.Thread(target=drain, args=(owner,)) for owner in claimed]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(claimed["a"] + claimed["b"]) == sorted(ids)
    assert not set(claimed["a"]) & set(claimed["b"])


def test_an_enqueue_while_one_waits_merges_and_a_running_job_keeps_one_trailing(store, prefix, connect):
    kind = f"{prefix}.coalesce"
    first = store.enqueue(kind, dedupe_key="album:1", payload={"n": 1}, priority=100)
    second = store.enqueue(kind, dedupe_key="album:1", payload={"n": 2}, priority=10)
    assert first == second
    row = _row(connect, first)
    assert row["payload"] == {"n": 2} and row["priority"] == 10
    other = store.enqueue(kind, dedupe_key="album:2")
    assert other != first

    running = store.claim([kind], f"{prefix}-w")
    trailing = store.enqueue(kind, dedupe_key=running.dedupe_key, payload={"n": 3})
    assert trailing != running.id
    assert store.enqueue(kind, dedupe_key=running.dedupe_key) == trailing
    # A failure of the running job gives way to its waiting twin instead of queueing a second copy.
    assert store.fail(running, "boom", retry_delay_seconds=0) == "failed"


def test_a_killed_worker_job_is_reclaimed_once_after_its_lease_expires(store, prefix, connect, runtime_url):
    kind = f"{prefix}.killed"
    job_id = store.enqueue(kind, max_attempts=3)
    child = subprocess.Popen(
        [sys.executable, "-c", _CLAIM_AND_HANG, runtime_url, kind, f"{prefix}-doomed"],
        cwd=str(REPO_ROOT),
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == f"claimed {job_id}"
    finally:
        child.kill()
        child.wait(30)
    assert _row(connect, job_id)["state"] == "running"
    assert store.claim([kind], f"{prefix}-heir") is None, "A live lease must not be claimed."
    with connect() as connection:  # the dead worker's lease runs out
        connection.execute(
            "update ops.background_jobs set lease_expires_at = now() - interval '1 second' where id = %s", (job_id,))
    assert store.recover_expired_leases() >= 1
    assert _row(connect, job_id)["state"] == "queued"
    heir = store.claim([kind], f"{prefix}-heir")
    assert heir is not None and heir.id == job_id and heir.attempts == 2
    assert store.claim([kind], f"{prefix}-heir") is None
    assert store.succeed(heir)
    row = _row(connect, job_id)
    assert row["state"] == "succeeded" and row["expires_at"] is not None


_CLAIM_AND_HANG = """
import sys, time, psycopg
from psycopg.rows import dict_row
from music_app.worker.jobs import JobStore
url, kind, owner = sys.argv[1:4]
store = JobStore(lambda: psycopg.connect(url, row_factory=dict_row))
job = store.claim([kind], owner)
print(f"claimed {job.id}", flush=True)
time.sleep(600)
"""


def test_a_failed_job_retries_after_its_delay_and_fails_for_good_after_its_attempts(store, prefix, connect):
    kind = f"{prefix}.retry"
    job_id = store.enqueue(kind, max_attempts=2)
    job = store.claim([kind], f"{prefix}-w")
    assert store.fail(job, "first", retry_delay_seconds=30) == "retry_wait"
    assert store.claim([kind], f"{prefix}-w") is None, "Not due before its delay."
    with connect() as connection:
        connection.execute("update ops.background_jobs set run_after = now() where id = %s", (job_id,))
    job = store.claim([kind], f"{prefix}-w")
    assert job.attempts == 2
    assert store.fail(job, "second", retry_delay_seconds=0) == "failed"
    row = _row(connect, job_id)
    assert row["last_error"] == "second" and row["finished_at"] is not None



def test_latest_keyed_job_reads_one_prefix_running_first_then_waiting_then_newest_finished(store, prefix, connect):
    """Migration 0383: a Last.fm account's Submit state is its latest job by key prefix, through the new index."""
    kind = f"{prefix}.keyed"
    assert store.latest_keyed_job(kind, "12:") is None
    failed = store.enqueue(kind, dedupe_key="12:4", max_attempts=1)
    store.fail(store.claim([kind], f"{prefix}-w"), "first failed", retry_delay_seconds=0)
    # Another account's key, and one that only shares the digits ("120:"), are never read for account 12.
    store.enqueue(kind, dedupe_key="120:4")
    store.enqueue(kind, dedupe_key="1_:4")
    assert store.latest_keyed_job(kind, "12:") == {"id": failed, "state": "failed", "last_error": "first failed"}
    assert store.latest_keyed_job(kind, "1_:")["state"] == "queued"
    waiting = store.enqueue(kind, dedupe_key="12:reconnect")
    assert store.latest_keyed_job(kind, "12:")["id"] == waiting
    with connect() as connection:
        connection.execute("update ops.background_jobs set priority = 0 where id = %s", (waiting,))
    running = store.claim([kind], f"{prefix}-w")
    assert running.id == waiting
    later = store.enqueue(kind, dedupe_key="12:5")
    assert store.latest_keyed_job(kind, "12:")["id"] == waiting, "The running job comes before a newer waiting one."
    store.succeed(running)
    assert store.latest_keyed_job(kind, "12:")["id"] == later
    with connect() as connection:
        # A small table is cheapest to scan whole; with scans off the plan shows the index can serve the read.
        connection.execute("set local enable_seqscan = off")
        plan = "\n".join(row["QUERY PLAN"] for row in connection.execute(
            "explain select id from ops.background_jobs where kind = %s and dedupe_key like %s "
            "order by state = 'running' desc, state in ('queued', 'retry_wait') desc, id desc limit 1",
            (kind, "12:%"),
        ).fetchall())
    assert "background_jobs_kind_key_idx" in plan, plan


def test_a_running_job_is_listed_before_a_long_queue_and_the_list_reads_only_its_limit(
    store, prefix, connect, monkeypatch,
):
    from contextlib import contextmanager

    from music_app.worker.jobs import JobStore

    with connect() as connection:
        connection.execute(
            "insert into ops.background_jobs (kind) select %s from generate_series(1, 5000)", (f"{prefix}.waiting",))
    running = store.enqueue(f"{prefix}.running")
    assert store.claim([f"{prefix}.running"], f"{prefix}-w").id == running
    setup_url, _runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("analyze ops.background_jobs")
    rows_read = []

    @contextmanager
    def counted():
        with connect() as connection:
            yield connection
            rows_read.append(connection.execute(
                "select coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) as rows_read"
                " from pg_stat_xact_user_tables where relid = 'ops.background_jobs'::regclass").fetchone()["rows_read"])

    listed = JobStore(counted).live_jobs()

    assert len(listed) == 50
    assert running in [job["id"] for job in listed if job["state"] == "running"]
    assert rows_read[0] <= 100, rows_read


def test_a_released_job_spends_no_attempt(store, prefix):
    kind = f"{prefix}.release"
    store.enqueue(kind)
    job = store.claim([kind], f"{prefix}-w")
    assert store.release(job)
    again = store.claim([kind], f"{prefix}-w")
    assert again.id == job.id and again.attempts == 1


def test_heartbeat_extends_the_lease_and_reports_a_lost_lease(store, prefix, connect):
    from music_app.worker.jobs import LeaseLost

    kind = f"{prefix}.beat"
    store.enqueue(kind)
    job = store.claim([kind], f"{prefix}-w", lease_seconds=1)
    store.heartbeat(job, progress={"processed": 5, "total": 10}, lease_seconds=60)
    row = _row(connect, job.id)
    assert row["progress"] == {"processed": 5, "total": 10}
    with connect() as connection:
        connection.execute("update ops.background_jobs set lease_owner = 'someone-else' where id = %s", (job.id,))
    with pytest.raises(LeaseLost):
        store.heartbeat(job)
    with pytest.raises(ValueError):
        store.heartbeat(job, progress={"items": list(range(1000))})


def test_cancel_kind_cancels_waiting_and_running_jobs_and_the_running_one_loses_its_lease(store, prefix, connect):
    from music_app.worker.jobs import LeaseLost

    kind, other = f"{prefix}.scan", f"{prefix}.other"
    running_id = store.enqueue(kind, dedupe_key="incremental")
    job = store.claim([kind], f"{prefix}-w")
    waiting_id = store.enqueue(kind, dedupe_key="full")
    kept_id = store.enqueue(kind, dedupe_key="roots")
    untouched_id = store.enqueue(other)

    assert store.cancel_kind(kind, keep_waiting=("roots",)) == 2
    assert _row(connect, kept_id)["state"] == "queued", "a waiting job with a kept key still runs"
    assert {_row(connect, job_id)["state"] for job_id in (running_id, waiting_id)} == {"cancelled"}
    assert _row(connect, untouched_id)["state"] == "queued", "another kind is not touched"
    assert _row(connect, running_id)["expires_at"] is not None, "cancelled rows are pruned like finished ones"
    with pytest.raises(LeaseLost):
        store.heartbeat(job)
    assert store.succeed(job) is False, "the stopped worker's finish changes nothing"
    assert store.cancel_kind(kind, keep_waiting=("roots",)) == 0
    assert store.cancel_kind(kind) == 1, "without kept keys every waiting job goes"


def _runner(connect, prefix, registry, *, mode="worker", roles=("maintenance",), poll_seconds=5.0, listen=None, config=None):
    from music_app.worker.instances import WorkerInstances
    from music_app.worker.jobs import JobStore
    from music_app.worker.runner import BackgroundRunner

    runner = BackgroundRunner(
        {"APP_VERSION": f"v-{prefix}", **(config or {})}, registry=registry, roles=roles, mode=mode,
        store=JobStore(connect), instances=WorkerInstances(connect), listen=listen, poll_seconds=poll_seconds,
        heartbeat_seconds=0.2, maintenance_seconds=0.5,
    )
    runner.instance_id = f"{mode}-{prefix}-{uuid.uuid4().hex[:6]}"
    return runner


def test_a_notification_wakes_the_lane_long_before_its_poll(store, prefix, connect, runtime_url):
    from music_app.worker.listener import JobNotificationListener
    from music_app.worker.runner import JobKind, Registry

    done = threading.Event()
    registry = Registry()
    registry.add_kind(JobKind(f"{prefix}.notify", "maintenance", lambda context: done.set()))

    listeners = []
    runner = _runner(connect, prefix, registry, poll_seconds=60.0,
                     listen=lambda r: listeners.append(JobNotificationListener(r, runtime_url).start()) or listeners[-1])
    runner.start()
    try:
        assert listeners[0].listening.wait(10)
        time.sleep(0.3)  # the lane is waiting on its 60 s poll
        started = time.monotonic()
        store.enqueue(f"{prefix}.notify")
        assert done.wait(10)
        assert time.monotonic() - started < 5
    finally:
        runner.stop(timeout_seconds=10)


def test_the_listener_stops_at_once_and_its_notice_leaves_another_listener_listening(runtime_url, connect, prefix, monkeypatch):
    import logging
    from contextlib import contextmanager

    from music_app.services import postgres_connections
    from music_app.worker import listener as listener_module

    real_session_connection = postgres_connections.session_connection

    class _PatientConnection:
        """The listener's own connection, with a LISTEN wait that a stop could not wait out in time."""

        def __init__(self, connection):
            self._connection = connection

        def notifies(self, *, timeout, stop_after):
            return self._connection.notifies(timeout=60.0, stop_after=stop_after)

        def __getattr__(self, name):
            return getattr(self._connection, name)

        def __setattr__(self, name, value):
            if name == "_connection":
                object.__setattr__(self, name, value)
            else:
                setattr(self._connection, name, value)

    @contextmanager
    def patient_session_connection(url):
        with real_session_connection(url) as connection:
            yield _PatientConnection(connection)

    monkeypatch.setattr(postgres_connections, "session_connection", patient_session_connection)

    class _Runner:
        logger = logging.getLogger("test.listener.stop")
        announcements = {}

        def __init__(self):
            self.woken = []
            self.heard = threading.Event()

        def claims_jobs(self):
            return True

        def wake_all(self):
            pass

        def wake_kind(self, kind):
            self.woken.append(kind)
            if kind == f"{prefix}.later":
                self.heard.set()

    stopping, staying = _Runner(), _Runner()
    first = listener_module.JobNotificationListener(stopping, runtime_url).start()
    second = listener_module.JobNotificationListener(staying, runtime_url).start()
    try:
        assert first.listening.wait(15) and second.listening.wait(15)
        started = time.monotonic()
        first.stop(30)
        assert not first._thread.is_alive()
        assert time.monotonic() - started < 10

        with connect() as sender:
            sender.execute("select pg_notify('album_haven_jobs', %s)", (f"{prefix}.later",))
            sender.commit()
        assert staying.heard.wait(15)
        assert second._thread.is_alive()
        # It heard the stop's notice too (other tests' stops may add their own) and took it for no job kind.
        assert listener_module.STOP_PAYLOAD in staying.woken
        # The shutdown order may have closed the pools before the listener stops: the notice still goes out.
        postgres_connections.close_pools()
        started = time.monotonic()
        second.stop(30)
        assert not second._thread.is_alive()
        assert time.monotonic() - started < 10
    finally:
        first.stop(30)
        second.stop(30)


def test_without_notifications_the_poll_still_runs_the_job(store, prefix, connect):
    from music_app.worker.runner import JobKind, Registry

    done = threading.Event()
    registry = Registry()
    registry.add_kind(JobKind(f"{prefix}.poll", "maintenance", lambda context: done.set()))
    runner = _runner(connect, prefix, registry, poll_seconds=1.0, listen=None)
    runner.start()
    try:
        time.sleep(0.2)
        store.enqueue(f"{prefix}.poll")
        assert done.wait(10)
    finally:
        runner.stop(timeout_seconds=10)


def test_stop_returns_a_running_job_to_the_queue_within_the_timeout(store, prefix, connect):
    from music_app.worker.runner import JobKind, Registry

    entered = threading.Event()

    def batches(context):
        entered.set()
        while True:
            context.checkpoint()
            context.progress(phase="batch")
            context.wait(0.05)

    registry = Registry()
    registry.add_kind(JobKind(f"{prefix}.long", "maintenance", batches))
    runner = _runner(connect, prefix, registry, poll_seconds=0.2)
    runner.start()
    job_id = store.enqueue(f"{prefix}.long")
    assert entered.wait(10)
    started = time.monotonic()
    runner.stop(timeout_seconds=30)
    assert time.monotonic() - started < 30
    row = _row(connect, job_id)
    assert row["state"] == "queued" and row["lease_owner"] is None and row["attempts"] == 0
    with connect() as connection:
        assert connection.execute(
            "select count(*) as n from ops.worker_instances where instance_id = %s", (runner.instance_id,),
        ).fetchone()["n"] == 0


def test_a_worker_of_another_version_than_web_claims_nothing(store, prefix, connect):
    from music_app.worker.instances import WorkerInstances
    from music_app.worker.runner import JobKind, Registry

    ran = threading.Event()
    registry = Registry()
    registry.add_kind(JobKind(f"{prefix}.skew", "maintenance", lambda context: ran.set()))
    web = WorkerInstances(connect)
    web_id = f"web-{prefix}"
    web.register(web_id, mode="web", roles=(), code_version=f"other-{prefix}")
    runner = _runner(connect, prefix, registry, poll_seconds=0.2)
    runner.start()
    try:
        store.enqueue(f"{prefix}.skew")
        assert not ran.wait(1.5), "A worker whose version differs from web's must not claim jobs."
        assert runner.version_skew == f"other-{prefix}"
        web.deregister(web_id)
        web.register(web_id, mode="web", roles=(), code_version=f"v-{prefix}")
        assert ran.wait(10)
    finally:
        runner.stop(timeout_seconds=10)
        web.deregister(web_id)


def test_a_failing_handler_is_retried_by_the_runner(store, prefix, connect):
    from music_app.worker.runner import JobKind, Registry

    calls = []

    def flaky(context):
        calls.append(context.job.attempts)
        if len(calls) == 1:
            raise RuntimeError("first attempt fails")

    registry = Registry()
    registry.add_kind(JobKind(f"{prefix}.flaky", "maintenance", flaky, retry_delays=(0.1,)))
    runner = _runner(connect, prefix, registry, poll_seconds=0.2)
    runner.start()
    try:
        job_id = store.enqueue(f"{prefix}.flaky")
        deadline = time.monotonic() + 15
        while _row(connect, job_id)["state"] != "succeeded" and time.monotonic() < deadline:
            time.sleep(0.1)
        assert calls == [1, 2]
        assert _row(connect, job_id)["last_error"].startswith("RuntimeError")
    finally:
        runner.stop(timeout_seconds=10)


def test_prune_deletes_only_expired_finished_rows_in_bounded_batches(store, prefix, connect):
    kind = f"{prefix}.prune"
    finished = []
    for _ in range(3):
        store.enqueue(kind)
        job = store.claim([kind], f"{prefix}-w")
        store.succeed(job)
        finished.append(job.id)
    waiting = store.enqueue(kind)
    with connect() as connection:
        connection.execute("update ops.background_jobs set expires_at = now() - interval '1 second' where id = any(%s)",
                           (finished,))
    assert store.prune_finished(limit=2) == 2
    assert store.prune_finished(limit=2) >= 1
    assert _row(connect, waiting)["state"] == "queued"
    assert all(_row(connect, job_id) is None for job_id in finished)


@pytest.fixture
def own_baseline(monkeypatch):
    """This worker's database to itself, at the prepared baseline (an empty library), whatever earlier tests left.

    The real process runs the startup gate: a library with albums is refused while the duplicate results its cards
    read are not ready, and conftest switches the Problematic Files index off for every test. Albums an earlier test
    left would make the worker refuse to start."""
    setup_url, _runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, _runtime_url)


def test_the_worker_process_registers_runs_and_stops_on_ctrl_break(own_baseline, store, prefix, connect, runtime_url):
    if sys.platform != "win32":
        pytest.skip("The launcher stops the worker with CTRL_BREAK on Windows.")
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT), "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url,
           "ALBUM_HAVEN_BACKGROUND_MODE": "worker", "ALBUM_HAVEN_WORKER_ROLES": "maintenance",
           "ALBUM_HAVEN_CODE_REVISION": f"rev-{prefix}"}
    child = subprocess.Popen(
        [sys.executable, "-m", "music_app.worker", "--normal-priority"], cwd=str(REPO_ROOT), env=env,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 120
        row = None
        while time.monotonic() < deadline and child.poll() is None:
            with connect() as connection:
                row = connection.execute(
                    "select * from ops.worker_instances where code_version = %s and ready_at is not null",
                    (f"rev-{prefix}",),
                ).fetchone()
            if row:
                break
            time.sleep(0.5)
        assert row is not None, child.stderr.read() if child.poll() is not None else "worker never became ready"
        assert row["mode"] == "worker" and row["roles"] == ["maintenance"] and row["pid"] == child.pid
        import signal

        stopped = time.monotonic()
        child.send_signal(signal.CTRL_BREAK_EVENT)
        assert child.wait(40) == 0
        assert time.monotonic() - stopped < 30
        with connect() as connection:
            assert connection.execute(
                "select count(*) as n from ops.worker_instances where code_version = %s", (f"rev-{prefix}",),
            ).fetchone()["n"] == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(30)
