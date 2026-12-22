"""Bounded-interaction contracts of the background runner (design slice 1), on real Postgres."""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager

import pytest

from tests.py.bounded_interactions import CountingConnection, OperationCounts, _checked_in_entries, measure_scale_pair
from tests.py.test_background_jobs_postgres import runtime_url  # noqa: F401 (live fixture)

LISTENER = "py:worker/listener.py#JobNotificationListener._run"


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
