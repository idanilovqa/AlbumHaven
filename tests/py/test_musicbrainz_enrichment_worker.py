from __future__ import annotations

import asyncio
from importlib import import_module
import inspect
import re
from types import SimpleNamespace

import pytest


def worker_api():
    try:
        return import_module("music_app.services.musicbrainz_enrichment_worker")
    except ModuleNotFoundError:
        pytest.fail("MusicBrainz enrichment worker is not implemented yet", pytrace=False)


class Processor:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def process_next(self, *, worker_id):
        self.calls.append(worker_id)
        if not self.results:
            return {"processed": False, "state": "idle"}
        return self.results.pop(0)


def test_worker_run_once_is_batch_bounded_and_stops_claiming_when_queue_is_empty():
    api = worker_api()
    processor = Processor(
        [
            {"processed": True, "state": "succeeded"},
            {"processed": True, "state": "needs_review"},
            {"processed": False, "state": "idle"},
            {"processed": True, "state": "succeeded"},
        ]
    )

    async def scenario():
        worker = api.MusicBrainzEnrichmentWorker(
            processor=processor,
            worker_id="worker-a",
            batch_size=10,
            poll_seconds=30,
        )
        assert await worker.run_once() == {
            "processed": 2,
            "succeeded": 1,
            "needs_review": 1,
            "retry_wait": 0,
            "exhausted": 0,
            "rate_limited": 0,
        }
        await worker.stop()

    asyncio.run(scenario())
    assert processor.calls == ["worker-a", "worker-a", "worker-a"]


def test_worker_never_processes_more_than_configured_batch_size():
    api = worker_api()
    processor = Processor(
        [{"processed": True, "state": "succeeded"} for _index in range(5)]
    )

    async def scenario():
        worker = api.MusicBrainzEnrichmentWorker(
            processor=processor,
            worker_id="worker-a",
            batch_size=2,
            poll_seconds=30,
        )
        summary = await worker.run_once()
        assert summary["processed"] == 2
        await worker.stop()

    asyncio.run(scenario())
    assert processor.calls == ["worker-a", "worker-a"]
    assert len(processor.results) == 3


def test_rate_limit_result_stops_the_batch_and_applies_shared_cooldown():
    api = worker_api()
    processor = Processor(
        [
            {
                "processed": True,
                "state": "retry_wait",
                "classification": "rate_limited",
                "cooldown_seconds": 120,
            },
            {"processed": True, "state": "succeeded"},
        ]
    )
    delays = []

    async def scenario():
        worker = api.MusicBrainzEnrichmentWorker(
            processor=processor,
            worker_id="worker-a",
            batch_size=10,
            poll_seconds=30,
            set_provider_cooldown=lambda seconds: delays.append(seconds),
        )
        summary = await worker.run_once()
        assert summary["processed"] == 1
        assert summary["retry_wait"] == 1
        await worker.stop()

    asyncio.run(scenario())
    assert processor.calls == ["worker-a"]
    assert delays == [120]


def test_the_loop_claims_nothing_while_a_request_is_in_flight_and_claims_once_it_is_answered(monkeypatch):
    """A start's worker claimed and worked its first batch beside the start's first pages."""
    import threading

    api = worker_api()
    processor = Processor([{"processed": True, "state": "succeeded"}])
    answered, waiting = threading.Event(), threading.Event()

    def wait_between_requests(stop=None):
        waiting.set()
        while not answered.wait(0.01):
            if stop is not None and stop.is_set():
                return

    monkeypatch.setattr(api.foreground_requests, "wait_between_requests", wait_between_requests)

    async def scenario():
        worker = api.MusicBrainzEnrichmentWorker(processor=processor, worker_id="worker-a", batch_size=1, poll_seconds=60)
        worker.start()
        assert await asyncio.to_thread(waiting.wait, 5)
        await asyncio.sleep(0.05)
        assert processor.calls == [], "nothing is claimed while a request is in flight"
        answered.set()
        for _ in range(100):
            if processor.calls:
                break
            await asyncio.sleep(0.02)
        assert processor.calls[:1] == ["worker-a"], "the batch is still claimed"
        await worker.stop()

    asyncio.run(scenario())


def test_worker_start_is_idempotent_and_stop_owns_the_loop_until_exit():
    api = worker_api()
    processor = Processor([])

    async def scenario():
        worker = api.MusicBrainzEnrichmentWorker(
            processor=processor,
            worker_id="worker-a",
            batch_size=1,
            poll_seconds=60,
        )
        worker.start()
        task = worker.task
        worker.start()
        assert worker.task is task
        assert task is not None and not task.done()
        await worker.stop()
        assert worker.task is None
        assert task.done()

    asyncio.run(scenario())


def test_a_woken_worker_starts_its_next_pass_at_once_also_when_woken_during_one():
    api = worker_api()

    async def scenario():
        worker = api.MusicBrainzEnrichmentWorker(processor=Processor([]), worker_id="worker-a", poll_seconds=3600)
        passes = []

        async def run_once():
            passes.append(1)
            if len(passes) == 2:
                worker.wake()
            return {"processed": 0, "rate_limited": 0}

        async def passed(count):
            while len(passes) < count:
                await asyncio.sleep(0.01)

        worker.run_once = run_once
        worker.start()
        await asyncio.wait_for(passed(1), 5)
        await asyncio.sleep(0.05)
        assert len(passes) == 1
        worker.wake()
        await asyncio.wait_for(passed(3), 5)
        await asyncio.wait_for(worker.stop(), 5)
        assert len(passes) == 3

    asyncio.run(scenario())


def test_worker_failure_is_safely_logged_and_does_not_kill_owned_loop():
    api = worker_api()
    calls = []

    class FailingProcessor:
        def process_next(self, *, worker_id):
            calls.append(worker_id)
            if len(calls) == 1:
                raise RuntimeError("private provider payload")
            return {"processed": False, "state": "idle"}

    logged = []

    async def until(predicate):
        async def wait():
            while not predicate():
                await asyncio.sleep(0)

        await asyncio.wait_for(wait(), 2)

    async def scenario():
        worker = api.MusicBrainzEnrichmentWorker(
            processor=FailingProcessor(),
            worker_id="worker-a",
            batch_size=1,
            poll_seconds=0.01,
            logger=SimpleNamespace(warning=lambda message: logged.append(message)),
        )
        worker.start()
        try:
            await until(lambda: len(calls) >= 2)
        finally:
            await worker.stop()

    asyncio.run(scenario())
    assert logged == ["MusicBrainz enrichment pass failed safely (RuntimeError)."]


def test_runtime_start_constructs_exactly_one_enabled_worker_and_stop_clears_it(
    monkeypatch,
):
    api = worker_api()
    started = []
    stopped = []

    async def stop():
        stopped.append(True)

    worker = SimpleNamespace(
        start=lambda: started.append(True),
        stop=stop,
    )
    app = SimpleNamespace(
        state=SimpleNamespace(
            config={
                "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://owned-test",
                "MUSICBRAINZ_ENRICHMENT_ENABLED": True,
            }
        )
    )
    constructed = []

    def make_worker(*, config):
        constructed.append(config)
        return worker

    monkeypatch.setattr(api, "build_musicbrainz_enrichment_worker", make_worker)

    assert api.start_musicbrainz_enrichment_worker(app) is worker
    assert api.start_musicbrainz_enrichment_worker(app) is worker
    assert app.state.musicbrainz_enrichment_worker is worker
    assert constructed == [app.state.config]
    assert started == [True]

    async def scenario():
        assert await api.stop_musicbrainz_enrichment_worker(app) is True

    asyncio.run(scenario())
    assert stopped == [True]
    assert app.state.musicbrainz_enrichment_worker is None


def test_disabled_runtime_does_not_construct_a_worker(monkeypatch):
    api = worker_api()
    app = SimpleNamespace(
        state=SimpleNamespace(
            config={
                "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://owned-test",
                "MUSICBRAINZ_ENRICHMENT_ENABLED": False,
            }
        )
    )
    monkeypatch.setattr(
        api,
        "build_musicbrainz_enrichment_worker",
        lambda **_kwargs: pytest.fail("disabled enrichment constructed a worker"),
    )

    assert api.start_musicbrainz_enrichment_worker(app) is None


def test_runtime_worker_can_be_disabled_without_disabling_management_api(monkeypatch):
    api = worker_api()
    app = SimpleNamespace(
        state=SimpleNamespace(
            config={
                "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://owned-test",
                "MUSICBRAINZ_ENRICHMENT_ENABLED": True,
                "MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED": False,
            }
        )
    )
    monkeypatch.setattr(
        api,
        "build_musicbrainz_enrichment_worker",
        lambda **_kwargs: pytest.fail("disabled worker was constructed"),
    )

    assert api.start_musicbrainz_enrichment_worker(app) is None


def test_lifespan_source_starts_and_stops_the_musicbrainz_worker():
    music_app = import_module("music_app")
    source = inspect.getsource(music_app.create_asgi_app)

    assert "start_musicbrainz_enrichment_worker" in source
    assert "stop_musicbrainz_enrichment_worker" in source
    # The lifespan's own bare `yield` statement, not the word inside another name or argument.
    lifespan_yield = re.search(r"^\s*yield\s*$", source, re.M)
    assert lifespan_yield is not None
    assert source.index("start_musicbrainz_enrichment_worker(") < lifespan_yield.start()


def test_lanes_claim_under_their_own_lease_owner_until_the_queue_is_empty():
    api = worker_api()
    processor = Processor([{"processed": True, "state": "succeeded"}] * 5)

    async def scenario():
        worker = api.MusicBrainzEnrichmentWorker(
            processor=processor, worker_id="worker-a", batch_size=10, poll_seconds=30, concurrency=3,
        )
        summary = await worker.run_once()
        await worker.stop()
        return summary

    summary = asyncio.run(scenario())

    assert summary["processed"] == 5
    assert set(processor.calls) == {"worker-a-lane0", "worker-a-lane1", "worker-a-lane2"}


def test_a_busy_queue_is_claimed_again_without_the_idle_wait():
    api = worker_api()
    processor = Processor([{"processed": True, "state": "succeeded"}] * 3)

    async def scenario():
        worker = api.MusicBrainzEnrichmentWorker(
            processor=processor, worker_id="worker-a", batch_size=1, poll_seconds=30,
        )
        worker.start()
        # Three single-artist batches finish long before one 30 s idle wait could.
        for _ in range(200):
            if len(processor.calls) >= 4:
                break
            await asyncio.sleep(0.01)
        await worker.stop()

    asyncio.run(scenario())
    assert len(processor.calls) >= 4, "the worker waited between busy batches"


def test_only_a_pass_that_processed_work_checks_the_gallery():
    """A match can label a split name, so a busy pass republishes an out-of-date tree; an idle
    pass, which changed nothing, never asks."""
    api = worker_api()
    processor = Processor([{"processed": True, "state": "succeeded"}] * 2)
    checks = []

    async def scenario():
        worker = api.MusicBrainzEnrichmentWorker(
            processor=processor, worker_id="worker-a", batch_size=1, poll_seconds=0.01,
            after_busy_pass=lambda: checks.append(len(processor.calls)),
        )
        worker.start()
        for _ in range(200):
            if len(processor.calls) >= 6:
                break
            await asyncio.sleep(0.01)
        await worker.stop()

    asyncio.run(scenario())
    assert len(processor.calls) >= 6
    assert checks == [1, 2], "one check per busy pass, none for the idle passes"


def test_a_job_that_decided_a_join_applies_it_before_the_jobs_behind_it():
    api = worker_api()
    processor = Processor([{"processed": True, "state": "succeeded"},
                           {"processed": True, "state": "succeeded", "joins": True},
                           *[{"processed": True, "state": "succeeded"}] * 3])
    applied = []
    worker = api.MusicBrainzEnrichmentWorker(
        processor=processor, worker_id="worker-a", batch_size=10, poll_seconds=30,
        after_join=lambda: applied.append(len(processor.calls)))
    asyncio.run(worker.run_once())
    assert applied == [2], "once, right after the job that decided the join"


def test_a_pass_that_applies_joins_is_queued_for_an_album_job_that_decided_one():
    from music_app.services.musicbrainz_release_identity import decided_joins

    assert decided_joins([{"bonus_joins": [{"state": "apart"}, {"state": "joined"}]}])
    assert not decided_joins([{"bonus_joins": [{"state": "apart"}]}, {}, {"bonus_joins": None}])


def test_concurrency_must_be_positive():
    api = worker_api()
    with pytest.raises(ValueError):
        api.MusicBrainzEnrichmentWorker(processor=Processor([]), worker_id="w", concurrency=0)


def test_a_pass_that_processed_work_compares_the_albums_it_marked(monkeypatch):
    """A Discogs release or a repaired year only marks its album; nothing else would read the mark until a save."""
    from music_app.services import musicbrainz_corrections_postgres

    api, started = worker_api(), []
    monkeypatch.setattr(api, "queue_journaled_relation_drain", lambda _config: None)
    monkeypatch.setattr(api, "refresh_gallery_projection_if_out_of_date", lambda _config: None)
    monkeypatch.setattr(musicbrainz_corrections_postgres, "request_correction_refresh",
                        lambda config: started.append(config["ALBUM_HAVEN_APP_DATABASE_URL"]))
    api._publish_after_pass({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://library"})
    assert started == ["postgresql://library"]
