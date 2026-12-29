"""A job that takes longer than its lease stays with the lane working on it."""
from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timedelta, timezone

import pytest

from music_app.services import enrichment_job_leases as leases
from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentWorker

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)


class _Connection:
    def __init__(self) -> None:
        self.calls = []
        self.rowcount = 1

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return False

    def execute(self, sql, params):
        self.calls.append((" ".join(sql.split()), params))
        return self


def _worker(processor, renewals, *, concurrency=1):
    return MusicBrainzEnrichmentWorker(processor=processor, worker_id="worker-a", batch_size=1, poll_seconds=30,
                                       concurrency=concurrency, leases=renewals, renew_seconds=0.01)


class _LongJob:
    """Claims job 17 and works until its lease was renewed (or tried) twice."""

    def __init__(self) -> None:
        self.renewed = threading.Semaphore(0)
        self.in_work = []

    def process_next(self, *, worker_id):
        leases.job_claimed({"id": 17})
        self.in_work.append(leases.jobs_in_work())
        assert self.renewed.acquire(timeout=30) and self.renewed.acquire(timeout=30)
        return {"processed": True, "state": "succeeded"}


@pytest.mark.parametrize("failing", [False, True])
def test_a_lease_is_renewed_while_its_job_is_in_work_and_a_failed_renewal_does_not_end_the_job(failing):
    processor = _LongJob()

    class Renewals:
        def renew(self, *, worker_id, now):
            assert worker_id == "worker-a" and now.tzinfo is not None
            processor.renewed.release()
            if failing:
                raise RuntimeError("private detail")

    summary = asyncio.run(_worker(processor, Renewals()).run_once())

    assert summary["succeeded"] == summary["processed"] == 1
    assert processor.in_work == [[17]]
    assert leases.jobs_in_work() == []


def test_a_job_whose_lane_gave_up_is_no_longer_in_work():
    class Failing:
        def process_next(self, *, worker_id):
            leases.job_claimed({"id": 17})
            raise RuntimeError("the database went away")

    with pytest.raises(RuntimeError):
        asyncio.run(_worker(Failing(), None).run_once())
    assert leases.jobs_in_work() == []


def test_a_step_still_working_after_its_pass_was_cancelled_keeps_its_job_when_the_lanes_name_is_used_again():
    release, started, ended = threading.Event(), threading.Event(), threading.Event()

    class Processor:
        def process_next(self, *, worker_id):
            leases.job_claimed({"id": 17})
            started.set()
            assert release.wait(30)
            ended.set()
            return {"processed": False}

    class Idle:
        seen = None

        def process_next(self, *, worker_id):
            Idle.seen = leases.jobs_in_work()
            return {"processed": False}

    async def scenario():
        cancelled = asyncio.create_task(_worker(Processor(), None, concurrency=1).run_once())
        while not started.is_set():
            await asyncio.sleep(0.01)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        await _worker(Idle(), None, concurrency=2).run_once()
        after = leases.jobs_in_work()
        release.set()
        while not ended.is_set() or leases.jobs_in_work():
            await asyncio.sleep(0.01)
        return after

    assert asyncio.run(asyncio.wait_for(scenario(), 60)) == [17]
    assert Idle.seen == [17]


def test_only_the_steps_own_jobs_are_renewed_and_nothing_is_sent_without_one():
    connection = _Connection()
    repository = leases.EnrichmentLeaseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
                                                  connect=lambda _url: connection)
    leases.job_claimed({"id": 19})
    with leases.lane_at_work():
        leases.job_claimed({"id": 18})
        with leases.lane_at_work():
            leases.job_claimed(None)
            assert repository.renew(worker_id="worker-a-lane0", now=NOW) == 0 and connection.calls == []
            leases.job_claimed({"id": 17})
            assert leases.jobs_in_work() == [17, 18]

            assert repository.renew(worker_id="worker-a-lane0", now=NOW) == 1

    ((sql, params),) = connection.calls
    assert "state = 'leased' and lease_owner = %(worker_id)s" in sql
    assert params == {"job_ids": [17], "worker_id": "worker-a-lane0", "lease_expires_at": NOW + timedelta(minutes=10)}
    assert leases.jobs_in_work() == []


def test_a_lane_that_fails_leaves_no_job_of_another_lane_behind():
    """The pass ends with the failure, but only once the other lanes ended the jobs they were at; none takes another."""
    failed, taken, ended = threading.Event(), [], []

    class Lanes:
        def process_next(self, *, worker_id):
            taken.append(worker_id)
            if worker_id == "worker-a-lane0":
                failed.set()
                raise RuntimeError("the database went away")
            assert failed.wait(30)
            threading.Event().wait(0.2)
            ended.append(worker_id)
            return {"processed": True, "state": "succeeded"}

    worker = MusicBrainzEnrichmentWorker(processor=Lanes(), worker_id="worker-a", batch_size=5, concurrency=3)
    with pytest.raises(RuntimeError, match="went away"):
        asyncio.run(worker.run_once())
    assert sorted(taken) == [f"worker-a-lane{lane}" for lane in range(3)]
    assert sorted(ended) == ["worker-a-lane1", "worker-a-lane2"]
