"""Two lanes and a job that outlasts its lease, on real isolated PostgreSQL, for every kind of job in the queue.

Each test owns a freshly migrated isolated database; no provider is asked."""
from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.discogs_artist_identity_postgres import DiscogsArtistIdentityPostgresRepository
from music_app.services.enrichment_job_leases import EnrichmentLeaseRepository
from music_app.services.musicbrainz_album_discogs_lookup_postgres import AlbumDiscogsLookupPostgresRepository
from music_app.services.musicbrainz_discogs_fallback_postgres import DiscogsFallbackPostgresRepository
from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository
from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentWorker
from music_app.services.musicbrainz_release_identity_postgres import MusicBrainzReleaseIdentityPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import _seed

LEASE = timedelta(seconds=1)
REPOSITORIES = {
    "musicbrainz_artist_enrichment": MusicBrainzEnrichmentPostgresRepository,
    **{repository.job_kind: repository for repository in (
        MusicBrainzReleaseIdentityPostgresRepository, DiscogsFallbackPostgresRepository,
        AlbumDiscogsLookupPostgresRepository, DiscogsArtistIdentityPostgresRepository)},
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _queued(monkeypatch, kind):
    """The seeded database with one queued job of ``kind``: (database URL, its repository)."""
    setup_url, _releases, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.execute(
            "insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, target_kind, job_kind, reason,"
            " state, next_attempt_at) select library_id, id, 'artist', %s, 'periodic_scan', 'queued',"
            " now() - interval '1 minute' from library.local_artists where id = %s", (kind, ids["amber"]))
    return setup_url, REPOSITORIES[kind]({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
                                         connect=lambda _url: isolatedPostgres._connect(setup_url))


def _job(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        (job,) = connection.execute("select * from ops.metadata_enrichment_jobs").fetchall()
    return job


def _finish(repository, job, worker_id) -> bool:
    values = {"job_id": job["id"], "worker_id": worker_id, "state": "succeeded", "classification": "found",
              "observed_at": _now(), "safe_error": None}
    if isinstance(repository, MusicBrainzEnrichmentPostgresRepository):
        return repository.complete_job(**values, preserve_existing=True)
    return repository.finish(**values)


class _SlowJob:
    """One lane works on the job past its lease; the other keeps asking for work until it is done."""

    def __init__(self, repository) -> None:
        self.repository = repository
        self.claimed = []
        self.finished = []
        self.done = threading.Event()

    def process_next(self, *, worker_id):
        while True:
            job = self.repository.claim_due_job(worker_id=worker_id, now=_now(), lease_duration=LEASE)
            if job:
                break
            if self.done.wait(0.1):
                return {"processed": False, "state": "idle"}
        self.claimed.append(job["attempt_count"])
        if len(self.claimed) == 1:
            time.sleep(LEASE.total_seconds() + 1)
        self.finished.append(_finish(self.repository, job, worker_id))
        self.done.set()
        return {"processed": True, "state": "succeeded"}


@pytest.mark.parametrize("renewing", [True, False], ids=["renewed", "renewal_fails"])
@pytest.mark.parametrize("kind", sorted(REPOSITORIES))
def test_a_job_that_outlasts_its_lease_is_processed_once_and_ends_once(monkeypatch, kind, renewing):
    setup_url, repository = _queued(monkeypatch, kind)
    seen = []

    class Leases(EnrichmentLeaseRepository):
        def renew(self, *, worker_id, now):
            if not renewing:
                raise RuntimeError("the database went away")
            renewed = super().renew(worker_id=worker_id, now=now)
            if renewed:
                seen.append(_job(setup_url)["lease_expires_at"] - now)
            return renewed

    slow = _SlowJob(repository)
    worker = MusicBrainzEnrichmentWorker(
        processor=slow, worker_id="lease-test", batch_size=1, poll_seconds=30, concurrency=2, renew_seconds=0.3,
        leases=Leases({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url},
                      connect=lambda _url: isolatedPostgres._connect(setup_url)))

    summary = asyncio.run(worker.run_once())

    assert (slow.claimed, slow.finished, summary["succeeded"]) == ([1], [True], 1)
    job = _job(setup_url)
    assert (job["state"], job["attempt_count"], job["lease_owner"]) == ("succeeded", 1, None)
    assert bool(seen) is renewing and all(left == timedelta(minutes=10) for left in seen)


_TWICE = """create temporary table stored (id integer primary key);
    insert into stored values (1), (1) on conflict (id) do update set id = excluded.id"""


@pytest.mark.parametrize(("refused_sql", "rule"), [
    ("update ops.metadata_enrichment_jobs set attempt_count = -1",
     "CheckViolation: metadata_enrichment_jobs_attempt_count_check"),
    (_TWICE, "CardinalityViolation")], ids=["rule", "one_row_twice"])
@pytest.mark.parametrize("kind", sorted(REPOSITORIES))
def test_a_job_whose_data_the_database_refuses_ends_by_its_rule_and_the_lane_goes_on(
        monkeypatch, caplog, kind, refused_sql, rule):
    setup_url, repository = _queued(monkeypatch, kind)

    def connect(_url=None):
        return isolatedPostgres._connect(setup_url)

    class Refused:
        steps = 0

        def process_next(self, *, worker_id):
            self.steps += 1
            if not repository.claim_due_job(worker_id=worker_id, now=_now(), lease_duration=LEASE):
                return {"processed": False, "state": "idle"}
            with connect() as connection:  # A real refusal, by the job table itself.
                connection.execute(refused_sql)

    refused = Refused()
    summary = asyncio.run(MusicBrainzEnrichmentWorker(
        processor=refused, worker_id="lease-test",
        leases=EnrichmentLeaseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=connect)).run_once())

    assert (refused.steps, summary["processed"], summary["exhausted"]) == (2, 1, 1), "the lane asked for the next job"
    job = _job(setup_url)
    assert (job["state"], job["provider_classification"], job["last_error"], job["lease_owner"]) == (
        "exhausted", "data_refused", rule, None)
    assert rule in caplog.text and "Failing row" not in caplog.text
    assert repository.claim_due_job(worker_id="lease-test", now=_now() + 2 * LEASE, lease_duration=LEASE) is None


@pytest.mark.parametrize("kind", sorted(REPOSITORIES))
def test_a_job_its_lane_gave_up_or_another_process_left_is_claimed_again_once_its_lease_ran_out(monkeypatch, kind):
    setup_url, repository = _queued(monkeypatch, kind)

    class GivesUp:
        def process_next(self, *, worker_id):
            assert repository.claim_due_job(worker_id=worker_id, now=_now(), lease_duration=LEASE)
            raise RuntimeError("the database went away")

    with pytest.raises(RuntimeError):
        asyncio.run(MusicBrainzEnrichmentWorker(processor=GivesUp(), worker_id="lease-test").run_once())

    assert repository.claim_due_job(worker_id="lease-test", now=_now(), lease_duration=LEASE) is None
    again = repository.claim_due_job(worker_id="lease-test", now=_now() + 2 * LEASE, lease_duration=LEASE)
    assert again["attempt_count"] == 2 and _finish(repository, again, "lease-test")
    assert _job(setup_url)["state"] == "succeeded"
