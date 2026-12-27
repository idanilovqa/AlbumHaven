"""The runner hosts services only in the worker process: thread owners, and asyncio owners on its own loop."""

from __future__ import annotations

import asyncio
import threading

import pytest

from music_app.worker import kinds
from music_app.worker.jobs import Job
from music_app.worker.runner import BackgroundRunner, HostedService, JobKind, Registry


class _Instances:
    def register(self, *args, **kwargs): pass
    def mark_ready(self, *args, **kwargs): pass
    def heartbeat(self, *args, **kwargs): pass
    def mark_stopping(self, *args, **kwargs): pass
    def deregister(self, *args, **kwargs): pass
    def prune_stale(self): return 0
    def mark_unclean_stops(self, *args, **kwargs): return []
    def live_web_versions(self): return []


class _Store:
    def recover_expired_leases(self): return 0
    def prune_finished(self): return 0


class _ThreadOwner:
    def __init__(self, events):
        self.events = events

    def start(self):
        self.events.append(("thread-start", threading.current_thread().name))

    def stop(self):
        self.events.append(("thread-stop", None))


class _LoopOwner:
    """Like the welcome mail worker: start() needs a running loop, stop() is a coroutine."""

    def __init__(self, events):
        self.events = events
        self.stopping = asyncio.Event()
        self.task = None

    def start(self):
        self.task = asyncio.get_running_loop().create_task(self.stopping.wait())
        self.events.append(("loop-start", threading.current_thread().name))

    async def stop(self):
        self.stopping.set()
        await self.task
        self.events.append(("loop-stop", self.task.done()))


def _runner(mode, events, roles=("maintenance", "integrations")):
    registry = Registry()
    registry.add_service(HostedService("thread-owner", "maintenance", lambda runner: _ThreadOwner(events)))
    registry.add_service(HostedService("loop-owner", "integrations", lambda runner: _LoopOwner(events), on_loop=True))
    registry.add_service(HostedService("turned-off", "maintenance", lambda runner: None))
    registry.add_service(HostedService("other-lane", "scan", lambda runner: _ThreadOwner(events)))
    return BackgroundRunner({}, registry=registry, roles=roles, mode=mode, store=_Store(), instances=_Instances(),
                            heartbeat_seconds=0.05, maintenance_seconds=60)


def test_a_lane_goes_on_when_the_end_of_a_job_could_not_be_stored():
    ran = threading.Event()

    class Unreachable(_Store):
        """Postgres is out of reach just when the first job ends."""
        def __init__(self): self.jobs = [_job(1), _job(2)]
        def claim(self, *args, **kwargs): return self.jobs.pop(0) if self.jobs else None
        def heartbeat(self, *args, **kwargs): return None
        def succeed(self, job, progress=None):
            if job.id == 1:
                raise ConnectionError("no connection")
            ran.set()

    def _job(number):
        return Job(id=number, kind="test.job", dedupe_key=None, payload={}, attempts=1, max_attempts=5, lease_owner="")

    registry = Registry()
    registry.add_kind(JobKind("test.job", "maintenance", lambda context: None))
    runner = BackgroundRunner({}, registry=registry, roles=("maintenance",), mode="worker", store=Unreachable(),
                              instances=_Instances(), heartbeat_seconds=0.05, maintenance_seconds=60, poll_seconds=0.05)
    runner.start()
    try:
        assert ran.wait(10)
    finally:
        runner.stop(timeout_seconds=5)


def test_the_worker_hosts_thread_and_asyncio_services_of_its_lanes_and_stops_them():
    events: list = []
    runner = _runner("worker", events)
    runner.start()
    try:
        assert [name for name, _ in events] == ["thread-start", "loop-start"]
        assert events[1][1] == "albumhaven-worker-asyncio"
        assert [service.name for service, _ in runner.services] == ["thread-owner", "loop-owner"]
    finally:
        runner.stop(timeout_seconds=5)
    assert events[2:] == [("loop-stop", True), ("thread-stop", None)]
    assert not runner._loop_thread.is_alive() and runner._loop.is_closed()


@pytest.mark.parametrize("mode", ["inprocess", "web"])
def test_web_process_runners_host_no_services_because_the_lifespan_owns_them(mode):
    events: list = []
    runner = _runner(mode, events)
    runner.start()
    runner.stop(timeout_seconds=5)
    assert events == [] and runner.services == [] and runner._loop is None


def test_the_status_check_runs_at_each_heartbeat_and_a_failing_one_ends_nothing():
    checks: list = []
    twice = threading.Event()

    def check():
        checks.append(threading.current_thread().name)
        if len(checks) == 2:
            twice.set()
        raise RuntimeError("no database")

    runner = BackgroundRunner({}, registry=Registry(), roles=(), mode="web", store=_Store(), instances=_Instances(),
                              status_check=check, heartbeat_seconds=0.05)
    runner.start()
    try:
        assert twice.wait(10)
        assert set(checks) == {"albumhaven-worker-maintenance"}
    finally:
        runner.stop(timeout_seconds=5)


def test_a_service_that_fails_to_start_is_logged_and_the_rest_start():
    events: list = []
    registry = Registry()

    def broken(runner):
        raise RuntimeError("no")

    registry.add_service(HostedService("broken", "maintenance", broken))
    registry.add_service(HostedService("fine", "maintenance", lambda runner: _ThreadOwner(events)))
    runner = BackgroundRunner({}, registry=registry, roles=("maintenance",), mode="worker", store=_Store(),
                              instances=_Instances(), heartbeat_seconds=0.05)
    runner.start()
    runner.stop(timeout_seconds=5)
    assert [service.name for service, _ in runner.services] == ["fine"]


def test_the_worker_hosts_the_postgres_only_owners_and_the_library_watcher_and_keeps_musicbrainz_in_web():
    registry = Registry()
    kinds.register(registry)
    assert {name: (service.lane, service.on_loop) for name, service in registry.services.items()} == {
        "cover-provider-cache-prune": ("maintenance", False),
        "loose-track-store": ("projections", False),
        "welcome-mail": ("integrations", True),
        "library-watch": ("watch", False),
        "lastfm-retry": ("integrations", False),
        "lastfm-catalogue": ("lastfm", False),
        "lastfm-fingerprints": ("maintenance", False),
        "musicbrainz-attention-backfill": ("maintenance", False),
        "musicbrainz-artist-sync": ("integrations", False),
        "cover-source-identity": ("covers", False),
    }
    assert {name: kind.lane for name, kind in registry.kinds.items()
            if name.startswith(("lastfm.", "library.folder", "musicbrainz."))} == {
        "musicbrainz.artist_sync.wake": "integrations",
        "lastfm.submit": "integrations",
        "lastfm.check": "integrations",
        "lastfm.history_import": "integrations",
        "lastfm.match": "integrations",
        "lastfm.love_send": "integrations",
        "lastfm.catalogue_schedule": "lastfm",
        "lastfm.catalogue_page": "lastfm",
        "lastfm.song_lookup": "lastfm",
        "lastfm.song_lengths": "lastfm",
        "lastfm.fingerprints": "maintenance",
        "library.folder-file-counts": "scan",
    }


@pytest.mark.parametrize(("mode", "starts_here"), [("inprocess", True), ("worker", False)])
def test_the_web_lifespan_starts_the_moved_owners_only_while_it_hosts_background_work(monkeypatch, mode, starts_here):
    from tests.py.runtime_testing import stub_targeted_reconciliation_repository

    stub_targeted_reconciliation_repository(monkeypatch)
    from music_app import create_asgi_app
    from music_app.services import (
        auth_welcome_worker, cover_provider_cache, exception_overrides, lastfm_catalogue_refresh, lastfm_retry, library_roots,
        library_watch_host, loose_track_store, ordered_cover_sources, runtime_shutdown, scan_cache_persistence, state,
    )
    from music_app.services.library_reconciliation import LibraryWatchService

    class TargetedRepositoryStub:
        backend = "postgres"

    started: list[str] = []
    monkeypatch.setattr(LibraryWatchService, "start", lambda self: started.append("watcher"))
    host_start = library_watch_host.LibraryWatchHost.start
    watch_starts: list[bool] = []

    def recording_start(self, *, supervise, watch=True):
        watch_starts.append(watch)
        # Without a database here web never supervises; worker mode never asks it to.
        assert supervise is False
        host_start(self, supervise=supervise, watch=watch)

    monkeypatch.setattr(library_watch_host.LibraryWatchHost, "start", recording_start)
    monkeypatch.setattr(library_watch_host.LibraryWatchHost, "catch_up_persisted_problems",
                        lambda self: started.append("problem-catch-up"))
    monkeypatch.setenv("ALBUM_HAVEN_BACKGROUND_MODE", mode)
    monkeypatch.setattr(state, "hydrate_runtime_library_state_on_startup", lambda _runtime: True)
    monkeypatch.setattr(state, "ensure_runtime_relation_projection_ready", lambda _runtime: {}, raising=False)
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda runtime: started.append("lastfm"))
    monkeypatch.setattr(lastfm_retry, "stop_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(lastfm_catalogue_refresh, "start_web_catalogue_schedule",
                        lambda _config: started.append("lastfm-catalogue"))
    monkeypatch.setattr(runtime_shutdown, "request_runtime_shutdown", lambda _runtime: None)
    monkeypatch.setattr(scan_cache_persistence, "select_scan_cache_adapter", lambda _config: TargetedRepositoryStub())
    monkeypatch.setattr(library_roots, "get_library_roots", lambda config: [{
        "id": "worker-mode-root", "path": str(config["MUSIC_DIR"]), "layout_mode": "artist", "category": "main_library",
    }])
    monkeypatch.setattr(exception_overrides, "load_exception_overrides", lambda _config: {})
    monkeypatch.setattr(cover_provider_cache.CoverProviderCachePruner, "start", lambda self: started.append("prune"))
    monkeypatch.setattr(loose_track_store.LooseTrackStoreOwner, "start", lambda self: started.append("loose"))
    monkeypatch.setattr(auth_welcome_worker, "start_welcome_retry_worker", lambda app: started.append("welcome"))
    monkeypatch.setattr(ordered_cover_sources.OrderedCoverSourceIdentityOwner, "start",
                        lambda self: started.append("cover-identity"))
    app = create_asgi_app()

    async def exercise_lifespan() -> None:
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(exercise_lifespan())
    # The watcher and its supervisor are the worker's "library-watch" service in worker mode.
    assert watch_starts == [starts_here]
    assert sorted(started) == (
        ["cover-identity", "lastfm", "lastfm-catalogue", "loose", "problem-catch-up", "prune", "watcher", "welcome"] if starts_here else [])


def test_web_wakes_the_workers_artist_sync_with_one_queued_row_and_the_worker_runs_it(monkeypatch):
    import music_app.worker as worker
    from music_app.services import musicbrainz_artist_sync as artist_sync

    queued = []
    monkeypatch.setattr(worker, "enqueue", lambda config, kind, **options: queued.append((kind, options)) or 1)
    artist_sync.ArtistSyncWake({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}).queue_wake()
    assert queued == [("musicbrainz.artist_sync.wake", {"dedupe_key": "all", "max_attempts": 1})]

    class Repository:
        def __init__(self, _config): pass

    monkeypatch.setattr("music_app.services.musicbrainz_enrichment_postgres.MusicBrainzEnrichmentPostgresRepository",
                        Repository)
    monkeypatch.setattr(artist_sync, "_HOSTED", None)
    artist_sync.run_wake_job(None)  # no hosted sync in this process: nothing to wake, nothing raised
    hosted = artist_sync.hosted_artist_sync(type("Runner", (), {"config": {}, "logger": None})())
    assert not hosted._wake.is_set()
    artist_sync.run_wake_job(None)
    assert hosted._wake.is_set()


def test_the_cover_identity_pass_shows_in_webs_library_status_when_the_worker_runs_it(monkeypatch):
    from music_app.services import ordered_cover_sources as sources
    from music_app.services import postgres_connections
    import music_app.worker as worker

    announced = []

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *_exc): return False
        def commit(self): pass

    monkeypatch.setattr(postgres_connections, "leased_connection", lambda *_args, **_kwargs: Connection())
    monkeypatch.setattr(worker, "announce_to_web", lambda _connection, kind, **fields: announced.append((kind, fields)))
    owner = sources.hosted_identity_owner(type("Runner", (), {
        "config": {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, "logger": None})())

    owner._progress(sources.progress_fields(3, 10))

    web_state = {"unrelated": 1}
    handlers = sources.web_announcements(web_state)
    for kind, fields in announced:
        handlers[kind]({**fields, "fields": {**fields["fields"], "file_cache": {"x": 1}}})
    assert web_state == {"unrelated": 1, "cover_identity_in_progress": True, "cover_identity_checked": 3,
                         "cover_identity_total": 10}, "only the status fields are copied"
