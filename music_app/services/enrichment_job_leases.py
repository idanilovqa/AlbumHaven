"""Who holds an enrichment job while it is worked on (``ops.metadata_enrichment_jobs``).

A claimed job is leased for some minutes, so that a job of a process that died is claimed again. A job may
take longer than its lease: the worker renews the lease while the job is in work, and this process remembers
the jobs it has in work, so none of its own lanes claims one of them again, even when a renewal failed. A job
whose lane gave up on an error is no longer in work: its lease runs out and it is claimed again."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
from threading import Lock
from typing import Any

from music_app.services.postgres_connections import pooled_connection

RENEWED_LEASE = timedelta(minutes=10)
RENEW_SECONDS = 60.0

_lock = Lock()
# The jobs of every step a lane of this process is at. A step, not its lane's name, holds its jobs: every pass uses
# the names again, and one that was cancelled may have left a step at work.
_steps: list[set[int]] = []
_step: ContextVar[set[int] | None] = ContextVar("enrichment_step", default=None)


@contextmanager
def lane_at_work() -> Iterator[None]:
    """One step of a lane, its threads included: the jobs it claims (``job_claimed``) are in work until it ends."""
    jobs: set[int] = set()
    with _lock:
        _steps.append(jobs)
    token = _step.set(jobs)
    try:
        yield
    finally:
        _step.reset(token)
        with _lock:
            _steps[:] = [step for step in _steps if step is not jobs]


def job_claimed(job: Mapping[str, object] | None) -> None:
    jobs = _step.get()
    if job and jobs is not None:
        with _lock:
            jobs.add(int(job["id"]))


def jobs_in_work() -> list[int]:
    """The jobs every lane of this process has in work."""
    with _lock:
        return sorted(set().union(*_steps))


class EnrichmentLeaseRepository:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or (lambda url: pooled_connection(url, workload="background"))

    def renew(self, *, worker_id: str, now: datetime) -> int:
        """Renew the leases of the jobs the present step has in work and its lane still holds; how many."""
        with _lock:
            job_ids = sorted(_step.get() or ())
        if not job_ids:
            return 0
        with self._connect(self._database_url) as connection:
            return connection.execute(
                """
                update ops.metadata_enrichment_jobs
                set lease_expires_at = greatest(lease_expires_at, %(lease_expires_at)s)
                where id = any(%(job_ids)s::bigint[]) and state = 'leased' and lease_owner = %(worker_id)s
                """,
                {"job_ids": job_ids, "worker_id": worker_id, "lease_expires_at": now + RENEWED_LEASE},
            ).rowcount

    def end(self, *, worker_id: str, now: datetime, classification: str, safe_error: str) -> list[dict[str, object]]:
        """End the jobs the present step has in work and its lane still holds as "exhausted"; their id and kind."""
        with _lock:
            job_ids = sorted(_step.get() or ())
        if not job_ids:
            return []
        with self._connect(self._database_url) as connection:
            return [dict(row) for row in connection.execute(
                """
                update ops.metadata_enrichment_jobs
                set state = 'exhausted', lease_owner = null, lease_expires_at = null,
                    provider_classification = %(classification)s, provider_observed_at = %(now)s,
                    last_error = %(safe_error)s, updated_at = %(now)s, completed_at = %(now)s
                where id = any(%(job_ids)s::bigint[]) and state = 'leased' and lease_owner = %(worker_id)s
                returning id, job_kind
                """,
                {"job_ids": job_ids, "worker_id": worker_id, "now": now, "classification": classification,
                 "safe_error": safe_error[:1024]},
            ).fetchall()]
