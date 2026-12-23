"""A process that died without its graceful stop is found and its jobs queued again (migration 0460, owner Q57,
2026-12-21): on its own host by pid and OS start time once two heartbeats are missed, on any host by a heartbeat
older than 90 s. Only a process proven gone has its leases ended early; a stalled one keeps them until they run
out, and a stale attempt can no longer change its job once the job is leased again.

Each test owns its instance ids and job kinds (a unique prefix) and asserts only on its own rows.
"""

from __future__ import annotations

import socket
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from tests.py.test_background_jobs_postgres import connect, prefix, runtime_url, store  # noqa: F401 (live fixtures)

HOST = socket.gethostname()[:255] or "localhost"
# The start time recorded for a pid that has exited: should the OS hand the pid on, the new process differs.
LONG_AGO = datetime.now(timezone.utc) - timedelta(days=1)


@pytest.fixture
def instances(connect):
    from music_app.worker.instances import WorkerInstances

    return WorkerInstances(connect)


def _insert(connect, instance_id, *, pid, host=HOST, started_at=None, heartbeat_age_seconds=0.0, mode="worker"):
    with connect() as connection:
        connection.execute(
            """
            insert into ops.worker_instances (instance_id, mode, pid, host, roles, code_version, process_started_at,
                                              heartbeat_at)
            values (%s, %s, %s, %s, '{}', 'test', %s, now() - make_interval(secs => %s))
            """,
            (instance_id, mode, pid, host, started_at, heartbeat_age_seconds),
        )
        connection.commit()


def _unclean_at(connect, instance_id):
    with connect() as connection:
        return connection.execute(
            "select unclean_stop_at from ops.worker_instances where instance_id = %s", (instance_id,),
        ).fetchone()["unclean_stop_at"]


def _exited_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(30)
    return child.pid


def test_registration_records_the_process_start_time(instances, connect, prefix):
    from music_app.worker.process_identity import current_process_started_at

    instance_id = f"worker-{prefix}-self"
    instances.register(instance_id, mode="worker", roles=("maintenance",), code_version="test")
    with connect() as connection:
        row = connection.execute(
            "select process_started_at from ops.worker_instances where instance_id = %s", (instance_id,),
        ).fetchone()

    assert row["process_started_at"] is not None
    assert abs(row["process_started_at"] - current_process_started_at()) <= timedelta(seconds=1)


def test_a_process_gone_from_this_host_is_marked_at_once_and_its_jobs_are_queued_again(
    instances, store, connect, prefix,
):
    dead = f"worker-{prefix}-dead"
    _insert(connect, dead, pid=_exited_pid(), started_at=LONG_AGO, heartbeat_age_seconds=35)
    job_id = store.enqueue(f"{prefix}.leased")
    job = store.claim([f"{prefix}.leased"], dead)
    assert job is not None and job.id == job_id

    marked = instances.mark_unclean_stops(f"worker-{prefix}-me")

    assert dead in marked and _unclean_at(connect, dead) is not None
    assert store.recover_expired_leases() >= 1
    with connect() as connection:
        row = connection.execute("select state, lease_owner from ops.background_jobs where id = %s", (job_id,)).fetchone()
    assert row["state"] == "queued" and row["lease_owner"] is None
    assert dead not in {row["instance_id"] for row in instances.live(fresh_only=True)}


def test_a_reused_pid_is_not_the_process_that_registered(instances, connect, prefix):
    import os

    from music_app.worker.process_identity import current_process_started_at

    reused = f"worker-{prefix}-reused"
    _insert(connect, reused, pid=os.getpid(), started_at=current_process_started_at() - timedelta(minutes=10),
            heartbeat_age_seconds=35)

    assert reused in instances.mark_unclean_stops(f"worker-{prefix}-me")


def test_a_live_process_and_the_caller_itself_are_left_alone(instances, connect, prefix):
    import os

    from music_app.worker.process_identity import current_process_started_at

    live = f"web-{prefix}-live"
    me = f"worker-{prefix}-me"
    _insert(connect, live, pid=os.getpid(), started_at=current_process_started_at(), mode="web",
            heartbeat_age_seconds=35)
    _insert(connect, me, pid=_exited_pid(), started_at=None)

    marked = instances.mark_unclean_stops(me)

    assert live not in marked and me not in marked
    assert _unclean_at(connect, live) is None and _unclean_at(connect, me) is None


def test_another_host_is_judged_by_heartbeat_age_only(instances, connect, prefix):
    fresh = f"worker-{prefix}-remote-fresh"
    stale = f"worker-{prefix}-remote-stale"
    _insert(connect, fresh, pid=_exited_pid(), started_at=LONG_AGO, host=f"elsewhere-{prefix}", heartbeat_age_seconds=10)
    _insert(connect, stale, pid=_exited_pid(), started_at=LONG_AGO, host=f"elsewhere-{prefix}", heartbeat_age_seconds=120)

    marked = instances.mark_unclean_stops(f"worker-{prefix}-me")

    assert stale in marked and fresh not in marked


def test_a_marked_row_is_not_marked_again_and_the_check_is_bounded(instances, connect, prefix):
    rows = [f"worker-{prefix}-old-{index}" for index in range(3)]
    for index, instance_id in enumerate(rows):
        _insert(connect, instance_id, pid=_exited_pid(), started_at=LONG_AGO, heartbeat_age_seconds=20 * 3600 + index)

    first = instances.mark_unclean_stops(f"worker-{prefix}-me", limit=2)
    assert len(first) <= 2
    marked = set(first)
    for _ in range(10):
        more = instances.mark_unclean_stops(f"worker-{prefix}-me", limit=2)
        assert len(more) <= 2 and not marked.intersection(more)
        marked.update(more)
        if set(rows) <= marked:
            break

    assert set(rows) <= marked


def test_a_gone_pid_with_a_fresh_heartbeat_is_left_alone(instances, connect, prefix):
    """Another machine with this host name, or another pid namespace, still heartbeats: the pid probe alone
    never marks it."""
    beating = f"worker-{prefix}-beating"
    _insert(connect, beating, pid=_exited_pid(), started_at=LONG_AGO, heartbeat_age_seconds=5)

    assert beating not in instances.mark_unclean_stops(f"worker-{prefix}-me")
    assert _unclean_at(connect, beating) is None


def test_a_stalled_row_is_marked_but_its_leases_run_out_on_their_own(instances, store, connect, prefix):
    stalled = f"worker-{prefix}-stalled"
    _insert(connect, stalled, pid=_exited_pid(), started_at=LONG_AGO, host=f"elsewhere-{prefix}",
            heartbeat_age_seconds=120)
    job = store.claim([f"{prefix}.stalled"], stalled) if store.enqueue(f"{prefix}.stalled") else None
    assert job is not None

    assert stalled in instances.mark_unclean_stops(f"worker-{prefix}-me")

    store.recover_expired_leases()
    with connect() as connection:
        row = connection.execute(
            "select state, lease_owner, lease_expires_at > now() as leased from ops.background_jobs where id = %s",
            (job.id,),
        ).fetchone()
    assert row["state"] == "running" and row["lease_owner"] == stalled and row["leased"]


def test_a_worker_that_wakes_clears_its_mark_with_its_next_heartbeat(instances, connect, prefix):
    woken = f"worker-{prefix}-woken"
    _insert(connect, woken, pid=_exited_pid(), started_at=LONG_AGO, host=f"elsewhere-{prefix}",
            heartbeat_age_seconds=120)
    assert woken in instances.mark_unclean_stops(f"worker-{prefix}-me")

    instances.heartbeat(woken, {})

    assert _unclean_at(connect, woken) is None
    assert woken in {row["instance_id"] for row in instances.live(fresh_only=True)}


def test_a_stale_attempt_cannot_change_its_job_once_its_owner_leases_it_again(store, connect, prefix):
    from music_app.worker.jobs import LeaseLost

    owner = f"worker-{prefix}-owner"
    store.enqueue(f"{prefix}.again")
    stale = store.claim([f"{prefix}.again"], owner)
    with connect() as connection:
        connection.execute(
            "update ops.background_jobs set lease_expires_at = now() - interval '1 second' where id = %s", (stale.id,),
        )
        connection.commit()
    assert store.recover_expired_leases() >= 1
    current = store.claim([f"{prefix}.again"], owner)
    assert current is not None and current.id == stale.id and current.attempts == stale.attempts + 1

    with pytest.raises(LeaseLost):
        store.heartbeat(stale)
    assert store.succeed(stale) is False
    assert store.fail(stale, "late", retry_delay_seconds=0) is None
    assert store.release(stale) is False
    assert store.succeed(current) is True
