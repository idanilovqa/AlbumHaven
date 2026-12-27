"""The Postgres job table (`ops.background_jobs`, migration 0367): enqueue, claim, lease, finish.

Every statement here is keyed or uses a partial index; none reads more than the rows it changes, so queue
size never shows in a request's or a lane's cost. A route only ever calls `enqueue` (one upsert).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime

LEASE_SECONDS = 60.0
FINISHED_ROW_RETENTION_SECONDS = 3 * 24 * 3600
PRUNE_BATCH_SIZE = 500
_MAX_ERROR_CHARS = 2000
_MAX_PROGRESS_BYTES = 1800

Connect = Callable[[], AbstractContextManager]


@dataclass(frozen=True)
class Job:
    id: int
    kind: str
    dedupe_key: str | None
    payload: Mapping[str, object]
    attempts: int
    max_attempts: int
    lease_owner: str
    lease_expires_at: datetime | None = None
    progress: Mapping[str, object] = field(default_factory=dict)


class LeaseLost(RuntimeError):
    """The job's lease went to another worker (it expired); this worker must stop the job."""


def _job(row: Mapping[str, object]) -> Job:
    return Job(
        id=int(row["id"]),
        kind=str(row["kind"]),
        dedupe_key=row.get("dedupe_key"),
        payload=dict(row.get("payload") or {}),
        attempts=int(row.get("attempts") or 0),
        max_attempts=int(row.get("max_attempts") or 1),
        lease_owner=str(row.get("lease_owner") or ""),
        lease_expires_at=row.get("lease_expires_at"),
        progress=dict(row.get("progress") or {}),
    )


def _bounded_progress(progress: Mapping[str, object]) -> str:
    encoded = json.dumps(dict(progress), separators=(",", ":"), default=str)
    if len(encoded.encode("utf-8")) > _MAX_PROGRESS_BYTES:
        raise ValueError("Job progress is a small summary (processed, total, phase), never a list of items.")
    return encoded


class JobStore:
    """The job table, through a connection factory that leases from the shared pool."""

    def __init__(self, connect: Connect):
        self._connect = connect

    def enqueue(
        self,
        kind: str,
        *,
        dedupe_key: str | None = None,
        payload: Mapping[str, object] | None = None,
        priority: int = 100,
        delay_seconds: float = 0.0,
        max_attempts: int = 5,
    ) -> int:
        """Queues a job, or merges into the one waiting with the same kind and key (one statement).

        A merge keeps the earlier due time and the more urgent priority and takes the newer payload."""
        encoded = json.dumps(dict(payload or {}), separators=(",", ":"), default=str)
        with self._connect() as connection:
            row = connection.execute(
                """
                insert into ops.background_jobs (kind, dedupe_key, payload, priority, run_after, max_attempts)
                values (%s, %s, %s::jsonb, %s, now() + make_interval(secs => %s), %s)
                on conflict (kind, dedupe_key) where state in ('queued', 'retry_wait') and dedupe_key is not null
                do update set
                  payload = excluded.payload,
                  priority = least(ops.background_jobs.priority, excluded.priority),
                  run_after = least(ops.background_jobs.run_after, excluded.run_after),
                  state = 'queued',
                  updated_at = now()
                returning id
                """,
                (kind, dedupe_key, encoded, int(priority), max(0.0, float(delay_seconds)), int(max_attempts)),
            ).fetchone()
            connection.commit()
        return int(row["id"])

    def claim(self, kinds: Iterable[str], owner: str, *, lease_seconds: float = LEASE_SECONDS) -> Job | None:
        """Leases the next due waiting job of these kinds; two workers never get the same one."""
        kinds = sorted(set(kinds))
        if not kinds:
            return None
        with self._connect() as connection:
            row = connection.execute(
                """
                update ops.background_jobs as job set
                  state = 'running',
                  attempts = job.attempts + 1,
                  lease_owner = %s,
                  lease_expires_at = now() + make_interval(secs => %s),
                  heartbeat_at = now(),
                  started_at = coalesce(job.started_at, now()),
                  updated_at = now()
                where job.id = (
                  select id from ops.background_jobs
                  where state in ('queued', 'retry_wait') and run_after <= now() and kind = any(%s)
                  order by priority, run_after, id
                  for update skip locked
                  limit 1
                )
                returning job.*
                """,
                (owner, float(lease_seconds), kinds),
            ).fetchone()
            connection.commit()
        return _job(row) if row else None

    def heartbeat(
        self,
        job: Job,
        *,
        progress: Mapping[str, object] | None = None,
        lease_seconds: float = LEASE_SECONDS,
    ) -> None:
        """Extends the lease (and records progress); raises LeaseLost when another worker or a later attempt
        holds it now. Every state change is fenced by owner and attempt, so a stalled attempt whose lease ran out
        cannot touch the job once it is leased again, even by the same worker."""
        with self._connect() as connection:
            row = connection.execute(
                """
                update ops.background_jobs set
                  lease_expires_at = now() + make_interval(secs => %s),
                  heartbeat_at = now(),
                  progress = coalesce(%s::jsonb, progress),
                  updated_at = now()
                where id = %s and state = 'running' and lease_owner = %s and attempts = %s
                returning id
                """,
                (float(lease_seconds), None if progress is None else _bounded_progress(progress), job.id, job.lease_owner, job.attempts),
            ).fetchone()
            connection.commit()
        if row is None:
            raise LeaseLost(f"Job {job.id} ({job.kind}) is no longer leased by {job.lease_owner}.")

    def succeed(self, job: Job, *, progress: Mapping[str, object] | None = None) -> bool:
        return self._finish(job, "succeeded", progress=progress)

    def cancel(self, job: Job) -> bool:
        return self._finish(job, "cancelled")

    def _finish(self, job: Job, state: str, *, progress=None, error: str | None = None) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                update ops.background_jobs set
                  state = %s, lease_owner = null, lease_expires_at = null,
                  progress = coalesce(%s::jsonb, progress), last_error = coalesce(%s, last_error),
                  finished_at = now(), updated_at = now(),
                  expires_at = now() + make_interval(secs => %s)
                where id = %s and state = 'running' and lease_owner = %s and attempts = %s
                returning id
                """,
                (state, None if progress is None else _bounded_progress(progress), error,
                 FINISHED_ROW_RETENTION_SECONDS, job.id, job.lease_owner, job.attempts),
            ).fetchone()
            connection.commit()
        return row is not None

    def cancel_kind(self, kind: str, *, keep_waiting: Iterable[str] = ()) -> int:
        """Cancels the running job of `kind` and those waiting, except waiting ones whose dedupe key is in
        `keep_waiting` (one statement). A running job's worker loses its lease: its next heartbeat or job-state
        read tells it to stop."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                update ops.background_jobs set
                  state = 'cancelled', lease_owner = null, lease_expires_at = null,
                  finished_at = now(), updated_at = now(), expires_at = now() + make_interval(secs => %s)
                where kind = %s and (
                  state = 'running'
                  or (state in ('queued', 'retry_wait') and coalesce(dedupe_key, '') <> all(%s))
                )
                returning id
                """,
                (FINISHED_ROW_RETENTION_SECONDS, kind, list(keep_waiting)),
            ).fetchall()
            connection.commit()
        return len(rows)

    def release(self, job: Job) -> bool:
        """Hands a job back without spending an attempt (a cooperative stop between batches)."""
        with self._connect() as connection:
            row = self._requeue(connection, job, delay_seconds=0.0, error=None, spend_attempt=False)
            connection.commit()
        return row is not None

    def fail(self, job: Job, error: str, *, retry_delay_seconds: float) -> str | None:
        """Records a failed attempt: retried after the delay while attempts remain, else failed for good.

        A job that already has a waiting twin (an enqueue arrived while it ran) gives way to the twin."""
        error = str(error or "")[:_MAX_ERROR_CHARS] or "failed"
        with self._connect() as connection:
            if job.attempts >= job.max_attempts or self._has_waiting_twin(connection, job):
                row = connection.execute(
                    """
                    update ops.background_jobs set
                      state = 'failed', lease_owner = null, lease_expires_at = null, last_error = %s,
                      finished_at = now(), updated_at = now(), expires_at = now() + make_interval(secs => %s)
                    where id = %s and state = 'running' and lease_owner = %s and attempts = %s
                    returning state
                    """,
                    (error, FINISHED_ROW_RETENTION_SECONDS, job.id, job.lease_owner, job.attempts),
                ).fetchone()
            else:
                row = self._requeue(connection, job, delay_seconds=retry_delay_seconds, error=error, spend_attempt=True)
            connection.commit()
        return None if row is None else str(row["state"])

    @staticmethod
    def _has_waiting_twin(connection, job: Job) -> bool:
        if job.dedupe_key is None:
            return False
        return connection.execute(
            """
            select 1 from ops.background_jobs
            where kind = %s and dedupe_key = %s and state in ('queued', 'retry_wait') limit 1
            """,
            (job.kind, job.dedupe_key),
        ).fetchone() is not None

    def _requeue(self, connection, job: Job, *, delay_seconds: float, error: str | None, spend_attempt: bool):
        if self._has_waiting_twin(connection, job):
            # The newer request supersedes this one; it runs next with the newer payload.
            return connection.execute(
                """
                update ops.background_jobs set
                  state = 'cancelled', lease_owner = null, lease_expires_at = null, last_error = coalesce(%s, last_error),
                  finished_at = now(), updated_at = now(), expires_at = now() + make_interval(secs => %s)
                where id = %s and state = 'running' and lease_owner = %s and attempts = %s
                returning state
                """,
                (error, FINISHED_ROW_RETENTION_SECONDS, job.id, job.lease_owner, job.attempts),
            ).fetchone()
        return connection.execute(
            """
            update ops.background_jobs set
              state = %s, lease_owner = null, lease_expires_at = null,
              attempts = attempts - %s, last_error = coalesce(%s, last_error),
              run_after = now() + make_interval(secs => %s), updated_at = now()
            where id = %s and state = 'running' and lease_owner = %s and attempts = %s
            returning state
            """,
            ("retry_wait" if spend_attempt else "queued", 0 if spend_attempt else 1, error,
             max(0.0, float(delay_seconds)), job.id, job.lease_owner, job.attempts),
        ).fetchone()

    def recover_expired_leases(self, *, limit: int = 50) -> int:
        """Returns jobs whose worker stopped heartbeating to the queue (their attempt counts), or fails
        those out of attempts. Bounded per call; uses the running-lease index."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                with expired as (
                  select id, kind, dedupe_key, attempts, max_attempts from ops.background_jobs
                  where state = 'running' and lease_expires_at < now()
                  order by lease_expires_at, id
                  for update skip locked
                  limit %s
                ), decided as (
                  select expired.id, case
                    when expired.attempts >= expired.max_attempts then 'failed'
                    when expired.dedupe_key is not null and exists (
                      select 1 from ops.background_jobs twin
                      where twin.kind = expired.kind and twin.dedupe_key = expired.dedupe_key
                        and twin.state in ('queued', 'retry_wait')
                    ) then 'cancelled'
                    else 'queued' end as next_state
                  from expired
                )
                update ops.background_jobs as job set
                  state = decided.next_state,
                  last_error = coalesce(job.last_error, 'The worker running it stopped (lease expired).'),
                  lease_owner = null, lease_expires_at = null, updated_at = now(),
                  finished_at = case when decided.next_state <> 'queued' then now() end,
                  expires_at = case when decided.next_state <> 'queued' then now() + make_interval(secs => %s) end
                from decided
                where job.id = decided.id
                returning job.id
                """,
                (int(limit), FINISHED_ROW_RETENTION_SECONDS),
            ).fetchall()
            connection.commit()
        return len(rows)

    def prune_finished(self, *, limit: int = PRUNE_BATCH_SIZE) -> int:
        with self._connect() as connection:
            rows = connection.execute(
                """
                delete from ops.background_jobs
                where id in (
                  select id from ops.background_jobs
                  where expires_at is not null and expires_at < now()
                  order by expires_at, id
                  limit %s
                )
                returning id
                """,
                (int(limit),),
            ).fetchall()
            connection.commit()
        return len(rows)

    def live_jobs(self, *, limit: int = 50) -> list[dict[str, object]]:
        """The running jobs, then the waiting ones that are next, at most `limit`, for /status. Each part reads its
        own partial index only up to the limit, so a long queue neither hides a running job nor costs more."""
        columns = """id, kind, state, attempts, max_attempts, progress, last_error, run_after,
                       started_at, heartbeat_at, lease_owner"""
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                (select {columns} from ops.background_jobs
                 where state = 'running' order by lease_expires_at, id limit %(limit)s)
                union all
                (select {columns} from ops.background_jobs
                 where state in ('queued', 'retry_wait') order by priority, run_after, id limit %(limit)s)
                """,
                {"limit": int(limit)},
            ).fetchall()
        return sorted(map(dict, rows), key=lambda row: row["state"] != "running")[:int(limit)]

    def live_job(self, kind: str) -> dict[str, object] | None:
        """One kind's waiting or running job, the running one first (live-kind index)."""
        with self._connect() as connection:
            row = connection.execute(
                """
                select id, state, progress from ops.background_jobs
                where kind = %s and state in ('queued', 'running', 'retry_wait')
                order by state = 'running' desc, id
                limit 1
                """,
                (kind,),
            ).fetchone()
        return dict(row) if row else None

    def latest_keyed_job(self, kind: str, key_prefix: str) -> dict[str, object] | None:
        """One kind's job whose key starts with `key_prefix`: the running one, else a waiting one, else the newest
        finished one (index 0383; the rows of one prefix are few, since finished rows are pruned)."""
        pattern = key_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with self._connect() as connection:
            row = connection.execute(
                """
                select id, state, last_error from ops.background_jobs
                where kind = %s and dedupe_key like %s
                order by state = 'running' desc, state in ('queued', 'retry_wait') desc, id desc
                limit 1
                """,
                (kind, pattern),
            ).fetchone()
        return dict(row) if row else None

    def job_state(self, job_id: int) -> dict[str, object] | None:
        with self._connect() as connection:
            row = connection.execute(
                "select id, kind, state, attempts, progress, last_error from ops.background_jobs where id = %s",
                (int(job_id),),
            ).fetchone()
        return dict(row) if row else None
