"""Bounded-interaction contracts of the background runner (design slice 1), on real Postgres."""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager

import pytest

from tests.py.bounded_interactions import CountingConnection, OperationCounts, _checked_in_entries, measure_scale_pair
from music_app.worker.process_identity import process_identity as _REAL_PROCESS_IDENTITY
from tests.py.test_background_jobs_postgres import runtime_url  # noqa: F401 (live fixture)

LISTENER = "py:worker/listener.py#JobNotificationListener._run"
MAINTENANCE = "py:worker/runner.py#BackgroundRunner._maintain"
SUPERVISOR = "py:worker/supervisor.py#WorkerSupervisor._supervise"


def _measure(interaction_id, run):
    entry = _checked_in_entries()[interaction_id]
    measure_scale_pair(
        interaction_id=interaction_id,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )


def test_the_job_listener_holds_one_session_lease_however_many_notifications_arrive(runtime_url, monkeypatch):
    import psycopg

    from music_app.services import postgres_connections
    from music_app.worker import listener as listener_module

    real_session_connection = postgres_connections.session_connection

    def run(notifications: int) -> OperationCounts:
        counts = OperationCounts()

        @contextmanager
        def counted_session_connection(url):
            counts.pool_leases += 1
            with real_session_connection(url) as lease:
                lease.autocommit = True
                yield CountingConnection(lease, counts)

        monkeypatch.setattr(postgres_connections, "session_connection", counted_session_connection)
        woken: list[str] = []
        all_woken = threading.Event()

        class _Runner:
            logger = logging.getLogger("test.listener")
            announcements = {}

            def claims_jobs(self):
                return True

            def wake_all(self):
                pass

            def wake_kind(self, kind):
                woken.append(kind)
                if len(woken) >= notifications:
                    all_woken.set()

        listener = listener_module.JobNotificationListener(_Runner(), runtime_url).start()
        try:
            assert listener.listening.wait(15)
            with psycopg.connect(runtime_url) as sender:
                sender.execute(
                    "select pg_notify('album_haven_jobs', 'kind-' || n) from generate_series(1, %s) as n", (notifications,),
                )
            assert all_woken.wait(60), f"{len(woken)} of {notifications} notifications woke a lane"
        finally:
            listener.stop(15)
        counts.worker_wakes = len(woken)
        return counts

    _measure(LISTENER, run)


def _counted_probes(monkeypatch, counts):
    """Counts each process identity probe (on Linux it reads /proc) as one open."""
    from music_app.worker import process_identity

    def probe(pid):
        counts.open_calls += 1
        return _REAL_PROCESS_IDENTITY(pid)

    monkeypatch.setattr(process_identity, "process_identity", probe)


def test_one_maintenance_pass_probes_at_most_32_processes_however_many_rows_stopped(runtime_url, monkeypatch):
    """Owner Q57 part A: the unclean-stop check reads one bounded page of open rows and probes each pid once."""
    import socket
    import subprocess
    import sys
    import uuid
    from datetime import datetime, timedelta, timezone

    import psycopg
    from psycopg.rows import dict_row

    from music_app.worker.instances import WorkerInstances
    from music_app.worker.jobs import JobStore
    from music_app.worker.runner import BackgroundRunner, Registry

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(30)
    host = socket.gethostname()[:255] or "localhost"

    def run(rows: int) -> OperationCounts:
        counts = OperationCounts()
        _counted_probes(monkeypatch, counts)
        prefix = f"t{uuid.uuid4().hex[:10]}"
        with psycopg.connect(runtime_url) as connection:
            connection.execute(
                """
                insert into ops.worker_instances (instance_id, mode, pid, host, code_version, process_started_at,
                                                  heartbeat_at)
                select %s || '-' || n, 'worker', %s, %s, 'test', %s, now() - interval '10 seconds'
                from generate_series(1, %s) as n
                """,
                (prefix, child.pid, host, datetime.now(timezone.utc) - timedelta(days=1), rows),
            )
        connect = lambda: CountingConnection(psycopg.connect(runtime_url, row_factory=dict_row), counts)
        instances = WorkerInstances(connect)
        runner = BackgroundRunner(
            {"APP_VERSION": f"v-{prefix}"}, registry=Registry(), roles=(), mode="worker", store=JobStore(connect),
            instances=instances, heartbeat_seconds=0.01, maintenance_seconds=3600.0,
        )
        runner.instance_id = f"worker-{prefix}-me"
        real_prune = instances.prune_stale

        def prune_then_stop():
            try:
                return real_prune()
            finally:
                runner.stopping.set()

        monkeypatch.setattr(instances, "prune_stale", prune_then_stop)
        try:
            runner._maintain()
        finally:
            with psycopg.connect(runtime_url) as connection:
                connection.execute("delete from ops.worker_instances where instance_id like %s", (prefix + "-%",))
        return counts

    _measure(MAINTENANCE, run)


def test_the_worker_supervisor_probes_its_worker_only_per_start_and_restart_however_many_checks_run(
    tmp_path, monkeypatch,
):
    """Owner Q34: a day of watchdog checks (one a minute) probes the worker's identity once per start and once
    per restart; the backoff keeps restarts from following the checks."""
    import sys
    import threading
    from pathlib import Path

    from music_app.worker import supervisor as supervisor_module
    from music_app.worker.supervisor import WorkerSupervisor
    from tests.py.test_worker_supervisor import _CHILD

    monkeypatch.setattr(supervisor_module, "RESTART_DELAYS", (0.05,))
    monkeypatch.setattr(supervisor_module, "WATCHDOG_CHECK_SECONDS", 0.005)
    source = Path(__file__).resolve().parents[2]

    def run(checks: int) -> OperationCounts:
        counts = OperationCounts()
        _counted_probes(monkeypatch, counts)
        pids = tmp_path / f"pids-{checks}"
        seen = [0]
        done = threading.Event()

        def needs_restart(_pid):
            seen[0] += 1
            if seen[0] >= checks:
                done.set()
            return True

        supervisor = WorkerSupervisor(
            source=source, command=[sys.executable, "-c", _CHILD, str(pids), "120"],
            identity_marker=str(pids), needs_restart=needs_restart,
        ).start()
        try:
            assert done.wait(120), f"{seen[0]} of {checks} watchdog checks ran"
            deadline = time.monotonic() + 30
            while supervisor.starts < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert supervisor.starts == 2, "the stuck worker was restarted exactly once"
        finally:
            supervisor.stop(timeout_seconds=10)
        return counts

    _measure(SUPERVISOR, run)
