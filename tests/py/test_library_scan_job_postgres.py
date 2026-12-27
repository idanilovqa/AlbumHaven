"""Design slice 4: in worker mode the library scan runs in the worker; web queues it and shows its progress.

Web's start queues one `library.scan` job; the worker's scan lane runs the real scan state machine and Postgres
publication on the worker's own library state (hydrated from Postgres), and announces the scan fields web shows.
Cancel in web stops the worker's scan. The walk is synthetic (no media is read); throwaway database only."""
import logging
import threading
import time
from pathlib import Path

import pytest

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from music_app.services import worker_library


@pytest.fixture
def worker_scan(watcher_repair_inventory, monkeypatch):
    from music_app.services import library_scan_job, state as state_service, worker_library
    from music_app.services.library_scan_job import SCAN_RUNS_IN_WORKER_KEY, WorkerScanControl

    from music_app.services.app_logging import ensure_verbose_logging_level

    monkeypatch.setenv("ALBUM_HAVEN_BACKGROUND_MODE", "worker")
    # The worker process sets this up when it starts; the cover planning a scan ends with logs at this level.
    ensure_verbose_logging_level()
    fixture = watcher_repair_inventory
    fixture.config["CACHE_MAX_AGE_SECONDS"] = 0
    fixture.config.setdefault("MUSICBRAINZ_USER_AGENT", "album-haven-tests")  # a cover batch's context reads it
    kept = fixture.entry("Owner/Kept/01.flac", album="Kept")
    fixture.seed(kept)
    # The scan's cover lookup would ask remote providers; it is not under test.
    monkeypatch.setattr(state_service, "_start_scan_cover_lookup", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(worker_library, "_STATE", None)
    monkeypatch.setattr(worker_library, "_ANNOUNCER", None)
    web_state = state_service.empty_library_state()
    web_state[SCAN_RUNS_IN_WORKER_KEY] = WorkerScanControl(fixture.config, logging.getLogger("web"))
    yield fixture, web_state, kept
    worker_library.stop_worker_library()  # the cover announcer this test's scan started


def _walk(monkeypatch, fixture, scanned, *, hold=None, changed=True):
    """The scanner's walk, reporting `scanned` (all changed, or with `changed=False` none, so that no folder is
    published before the scan's final publication); with `hold`, it waits after its first folder until
    the scan is cancelled (as the real walk checks its generation between folders)."""
    from music_app.services import state as state_service
    from music_app.services.library_indexing import ScanCancelled

    def walk(*, config, logger, library_state, publication_state, on_entries_ready, **_options):
        generation = library_state["scan_generation"]
        publication_state["observed_library_root_ids"] = {root["id"] for root in fixture.roots}
        library_state.update({"scan_total": len(scanned), "scan_processed": 0})
        for path, entry in scanned.items():
            library_state["scan_processed"] += 1  # the real walk's progress counters
            on_entries_ready(entry["library_root_id"], {str(Path(path).parent): {path: entry}}, False,
                             frozenset({path} if changed else ()))
            if hold is not None:
                hold.set()
                deadline = time.monotonic() + 60
                while library_state["scan_generation"] == generation and time.monotonic() < deadline:
                    time.sleep(0.02)
                raise ScanCancelled()
        return dict(scanned), 3.0

    monkeypatch.setattr(state_service, "scan_music_incremental", walk)


def _web_and_worker(config, web_state):
    from music_app.services import library_scan_job
    from music_app.services.state import _CACHE_LOCK
    from music_app.worker import Registry, build_runner, load_registry

    heard = []
    announcements = {
        kind: (lambda handler, kind: lambda message: (heard.append(kind), handler(message)))(handler, kind)
        for kind, handler in {
            **library_scan_job.web_announcements(web_state, config, _CACHE_LOCK),
            **worker_library.web_announcements(web_state, _CACHE_LOCK),
        }.items()
    }
    web = build_runner(config, mode="web", roles=(), announcements=announcements)
    scans_and_covers = Registry()
    for kind in (library_scan_job.SCAN_JOB_KIND, worker_library.REFRESH_JOB_KIND, worker_library.CANCEL_JOB_KIND,
                 worker_library.WATCHER_JOB_KIND):
        scans_and_covers.add_kind(load_registry().kinds[kind])
    worker = build_runner(config, mode="worker", roles=("scan", "covers"), registry=scans_and_covers)
    web.start()
    deadline = time.monotonic() + 10
    while not web._listener.listening.is_set() and time.monotonic() < deadline:
        time.sleep(0.05)
    worker.start()
    return web, worker, heard


def _wait(condition, seconds=90):
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.05)
    return condition()


def _titles(fixture):
    from tests.e2e.support import isolatedPostgres

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["private_path"]: row["title"] for row in connection.execute(
            """select files.private_path, tracks.title from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               where not files.scan_cache_stale""").fetchall()}


def test_live_in_worker_mode_web_queues_the_scan_and_shows_the_worker_publishing_it(worker_scan, monkeypatch):
    from music_app.services import library_scan_job, state as state_service
    from music_app.worker import job_store

    fixture, web_state, kept = worker_scan
    added = {**fixture.entry("Newcomer/Arrival/01.flac", artist="Newcomer", album="Arrival"), "album_artist": "Newcomer"}
    _walk(monkeypatch, fixture, {kept["path"]: kept, added["path"]: added})
    web, worker, heard = _web_and_worker(fixture.config, web_state)
    try:
        assert state_service.start_background_refresh_for_state(
            web_state, fixture.config, logging.getLogger("web"), force=True, scan_mode="manual_full_rescan")
        assert web_state["scan_in_progress"] is True, "web shows the scan as started at once"
        finished = _wait(lambda: web_state["scan_outcome"] == "completed" and not web_state["scan_in_progress"])
        assert finished, (web_state["scan_outcome"], web_state["last_error"], heard)
    finally:
        worker.stop(timeout_seconds=30)
        web.stop(timeout_seconds=30)

    assert _titles(fixture)[added["path"]] == "01", "the worker published the album its walk found"
    assert web_state["file_cache"] == {} and web_state["albums"] == [], "web holds no library copy of the scan"
    assert added["path"] in worker_library._STATE["file_cache"], "the file cache lives in the worker"
    assert web_state["scan_total"] == web_state["scan_processed"] > 0, "web shows the worker's counters"
    assert library_scan_job.SCAN_STATE_ANNOUNCEMENT in heard
    store = job_store(fixture.config)
    assert store.live_job(library_scan_job.SCAN_JOB_KIND) is None, "the job finished"


def test_live_in_worker_mode_cancel_in_web_stops_the_worker_scan_before_it_publishes(worker_scan, monkeypatch):
    from music_app.services import library_scan_job, state as state_service
    from music_app.worker import job_store

    fixture, web_state, kept = worker_scan
    added = {**fixture.entry("Newcomer/Arrival/01.flac", artist="Newcomer", album="Arrival"), "album_artist": "Newcomer"}
    walking = threading.Event()
    _walk(monkeypatch, fixture, {added["path"]: added, kept["path"]: kept}, hold=walking)
    web, worker, _heard = _web_and_worker(fixture.config, web_state)
    store = job_store(fixture.config)
    try:
        assert state_service.start_background_refresh_for_state(web_state, fixture.config, logging.getLogger("web"))
        assert walking.wait(60), "the worker's walk started"
        [job] = [row for row in store.live_jobs() if row["kind"] == library_scan_job.SCAN_JOB_KIND]

        assert state_service.cancel_background_refresh_for_state(web_state) is True
        assert web_state["scan_outcome"] == "cancelled" and not web_state["scan_in_progress"]
        assert _wait(lambda: worker_library._STATE["scan_outcome"] == "cancelled", 30), (
            "the worker's scan stopped")
        assert store.job_state(job["id"])["state"] == "cancelled"
        assert _wait(lambda: worker.lanes["scan"].state == "idle", 30)

        # The lane is free again: the next start runs.
        _walk(monkeypatch, fixture, {added["path"]: added, kept["path"]: kept})
        assert state_service.start_background_refresh_for_state(web_state, fixture.config, logging.getLogger("web"))
        assert _wait(lambda: web_state["scan_outcome"] == "completed" and not web_state["scan_in_progress"]), (
            web_state["scan_outcome"], web_state["last_error"])
    finally:
        worker.stop(timeout_seconds=30)
        web.stop(timeout_seconds=30)
    assert _titles(fixture)[added["path"]] == "01"


def test_live_a_worker_stopped_during_the_scans_publication_hands_its_job_back_without_waiting_for_it(
        worker_scan, monkeypatch):
    """The publication's work is thrown away once the scan is stopped (its commit guard); a stop must not wait
    for it. Here the publication cannot even proceed: the test holds the relation lock it needs. Bound: the
    scan job's 1 s look for a stop, one cancelled statement, and the job's release."""
    from music_app.services import library_scan_job, state as state_service
    from music_app.services.relation_projection_postgres import relation_projection_advisory_lock_sql
    from music_app.worker import job_store
    from tests.e2e.support import isolatedPostgres

    fixture, web_state, kept = worker_scan
    added = {**fixture.entry("Newcomer/Arrival/01.flac", artist="Newcomer", album="Arrival"), "album_artist": "Newcomer"}
    # No folder publishes during the walk: the only publication is the scan's final one.
    _walk(monkeypatch, fixture, {kept["path"]: kept, added["path"]: added}, changed=False)
    store = job_store(fixture.config)

    def waiting_for_the_lock():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return connection.execute(
                "select 1 from pg_locks where locktype = 'advisory' and not granted").fetchone() is not None

    web, worker, _heard = _web_and_worker(fixture.config, web_state)
    stopped_in = None
    with isolatedPostgres._connect(fixture.runtime_url) as holder:
        holder.execute(relation_projection_advisory_lock_sql())
        try:
            assert state_service.start_background_refresh_for_state(
                web_state, fixture.config, logging.getLogger("web"), force=True, scan_mode="manual_full_rescan")
            assert _wait(waiting_for_the_lock, 60), "the scan's publication waits for the relation lock"
            [job] = [row for row in store.live_jobs() if row["kind"] == library_scan_job.SCAN_JOB_KIND]
            assert store.job_state(job["id"])["attempts"] == 1

            started = time.monotonic()
            worker.stop(timeout_seconds=30)
            stopped_in = time.monotonic() - started
            released = store.job_state(job["id"])
        finally:
            worker.stop(timeout_seconds=30)
            web.stop(timeout_seconds=30)

    assert stopped_in < 5, f"the worker's stop waited {stopped_in:.1f} s for a publication it throws away"
    assert (released["state"], released["attempts"]) == ("queued", 0), "handed back, no attempt spent"
    assert worker_library._STATE["scan_outcome"] == "cancelled"
    assert added["path"] not in _titles(fixture), "nothing of the stopped publication was committed"


def _fetch_covers_from_web(fixture, web_state):
    from music_app.services import state as state_service
    from music_app.services.cover_refresh_runtime import start_manual_cover_refresh_request

    def never(*_args, **_kwargs):
        raise AssertionError("web plans and runs no cover batch in worker mode")

    return start_manual_cover_refresh_request(
        cache_lock=state_service._CACHE_LOCK, config=fixture.config, logger=logging.getLogger("web"),
        get_state=lambda: web_state, get_file_cache_snapshot=never, submit_cover_job=never,
        refresh_unsuccessful_cover_artwork=never, force_search=True, defer_preparation=True,
    )


def test_live_in_worker_mode_fetch_covers_asked_during_a_scan_runs_in_the_worker_when_the_scan_ends(
    worker_scan, monkeypatch,
):
    """Web kept the request in its own memory, where the worker's scan never saw it and the next scan
    announcement erased it: the batch the user asked for never ran."""
    from music_app.services import state as state_service
    from music_app.services.library_scan_job import SCAN_JOB_KIND
    from music_app.services.worker_library import COVERS_RUN_IN_WORKER_KEY, WorkerCoverControl
    from music_app.worker import job_store

    fixture, web_state, kept = worker_scan
    web_state[COVERS_RUN_IN_WORKER_KEY] = WorkerCoverControl(fixture.config)
    walking, release = threading.Event(), threading.Event()
    planned = []

    def walk(*, config, logger, library_state, publication_state, on_entries_ready, **_options):
        publication_state["observed_library_root_ids"] = {root["id"] for root in fixture.roots}
        library_state.update({"scan_total": 1, "scan_processed": 1})
        on_entries_ready(kept["library_root_id"], {str(Path(kept["path"]).parent): {kept["path"]: kept}}, False,
                         frozenset({kept["path"]}))
        walking.set()
        assert release.wait(60)
        return {kept["path"]: kept}, 3.0

    monkeypatch.setattr(state_service, "scan_music_incremental", walk)
    # The batch's own plan: no album needs a cover here, and no provider is asked.
    monkeypatch.setattr(state_service, "unsuccessful_cover_candidate_entries",
                        lambda config: planned.append(threading.current_thread().name) or {})
    web, worker, heard = _web_and_worker(fixture.config, web_state)
    try:
        assert state_service.start_background_refresh_for_state(web_state, fixture.config, logging.getLogger("web"))
        assert walking.wait(60), "the worker's walk started"

        result = _fetch_covers_from_web(fixture, web_state)

        assert result["started"] is True and result["queued_after_indexing"] is True
        assert _wait(lambda: worker_library._STATE.get("pending_cover_refresh_after_scan") is True, 30), (
            "the worker's own state holds the request, where its scan reads it")
        assert planned == [], "nothing is planned while the scan runs"
        release.set()
        assert _wait(lambda: web_state["scan_outcome"] == "completed" and not web_state["scan_in_progress"]), (
            web_state["scan_outcome"], web_state["last_error"])
        assert _wait(lambda: planned and not web_state["covers_in_progress"]
                     and not web_state["pending_cover_refresh_after_scan"], 60), (planned, heard[-5:])
        # Checked while the worker still runs: a scan job that failed would wait here for its retry.
        assert _wait(lambda: job_store(fixture.config).live_job(SCAN_JOB_KIND) is None, 30), "the scan's job finished"
    finally:
        release.set()
        worker.stop(timeout_seconds=30)
        web.stop(timeout_seconds=30)

    # As in process, the batch a scan left pending is planned by that scan's own thread as it ends.
    assert planned[0] == "albumhaven-lane-scan", "the batch was planned in the worker, by the scan that ended"
    assert worker_library._STATE["covers_outcome"] != "failed", worker_library._STATE["covers_last_error"]
    assert worker_library.COVER_STATE_ANNOUNCEMENT in heard
    assert web_state["file_cache"] == {} and web_state["albums"] == []


def test_live_in_worker_mode_cancel_in_web_stops_the_workers_cover_batch(worker_scan, monkeypatch):
    from music_app.services import state as state_service
    from music_app.services.worker_library import COVERS_RUN_IN_WORKER_KEY, WorkerCoverControl
    from music_app.services.cover_refresh_runtime import cancel_cover_refresh_status

    fixture, web_state, _kept = worker_scan
    web_state[COVERS_RUN_IN_WORKER_KEY] = WorkerCoverControl(fixture.config)
    planning, stopped = threading.Event(), threading.Event()

    def plan(config):
        # The batch's preparation, held until the run is cancelled (its generation moves).
        generation = worker_library._STATE["cover_generation"]
        planning.set()
        deadline = time.monotonic() + 60
        while worker_library._STATE["cover_generation"] == generation and time.monotonic() < deadline:
            time.sleep(0.02)
        stopped.set()
        return {}

    monkeypatch.setattr(state_service, "unsuccessful_cover_candidate_entries", plan)
    web, worker, _heard = _web_and_worker(fixture.config, web_state)
    try:
        result = _fetch_covers_from_web(fixture, web_state)
        assert result["started"] is True and result["queued_after_indexing"] is False
        assert web_state["covers_in_progress"] is True, "web shows the batch preparing at once"
        assert planning.wait(60), "the worker's batch started"
        assert _fetch_covers_from_web(fixture, web_state)["already_running"] is True

        status = cancel_cover_refresh_status(get_state=lambda: web_state, cache_lock=state_service._CACHE_LOCK)

        assert status == {"cancelled": True, "covers_in_progress": False}
        assert stopped.wait(30), "the worker's batch saw the cancel"
        assert _wait(lambda: worker_library._STATE["covers_outcome"] == "cancelled"
                     and not worker_library._STATE["covers_in_progress"], 30)
        assert _wait(lambda: web_state["covers_outcome"] == "cancelled" and not web_state["covers_in_progress"], 30)
    finally:
        worker.stop(timeout_seconds=30)
        web.stop(timeout_seconds=30)


@pytest.mark.parametrize("published_meanwhile", (False, True))
def test_live_the_worker_scan_reads_the_stored_library_once_and_again_only_after_a_publication(
    worker_scan, monkeypatch, published_meanwhile,
):
    """The job loads the library and its scan starts from that. Only what was published since that load makes it read
    again, and the scan then starts from the new read."""
    from music_app.services import state as state_service
    from music_app.services.library_roots import library_root_cache_identity
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    fixture, web_state, kept = worker_scan
    observed = {root["id"] for root in fixture.roots}
    fixture.adapter.save_snapshot({kept["path"]: kept}, library_root_cache_identity(fixture.config), 1.0,
                                  observed_library_root_ids=observed)
    saved = {**fixture.entry("Newcomer/Arrival/01.flac", artist="Newcomer", album="Arrival"), "album_artist": "Newcomer"}
    _walk(monkeypatch, fixture, {kept["path"]: kept, saved["path"]: saved}, changed=False)
    walk, started_from = state_service.scan_music_incremental, []
    monkeypatch.setattr(state_service, "scan_music_incremental", lambda **options: (
        started_from.append(set(options["publication_state"]["file_cache"])), walk(**options))[1])
    read, reads = PostgresScanCacheAdapter.load_snapshot_strict, []
    monkeypatch.setattr(PostgresScanCacheAdapter, "load_snapshot_strict", lambda adapter, identity: (
        reads.append(identity), read(adapter, identity))[1])
    announce = worker_library.announce_cover_state

    def between_the_load_and_the_scan(*args):
        if published_meanwhile:
            fixture.adapter.persist_targeted_inventory_mutation(
                root_id=fixture.roots[0]["id"], active_file_entries={saved["path"]: saved})
        return announce(*args)

    monkeypatch.setattr(worker_library, "announce_cover_state", between_the_load_and_the_scan)
    web, worker, heard = _web_and_worker(fixture.config, web_state)
    try:
        assert state_service.start_background_refresh_for_state(
            web_state, fixture.config, logging.getLogger("web"), force=True, scan_mode="manual_full_rescan")
        assert _wait(lambda: web_state["scan_outcome"] == "completed" and not web_state["scan_in_progress"]), (
            web_state["scan_outcome"], web_state["last_error"], heard)
    finally:
        worker.stop(timeout_seconds=30)
        web.stop(timeout_seconds=30)

    assert len(reads) == (2 if published_meanwhile else 1)
    assert started_from == [{kept["path"], saved["path"]} if published_meanwhile else {kept["path"]}]


def test_live_web_ends_the_scan_whose_job_failed_without_an_announcement(worker_scan):
    """The worker claims the job and dies for good before its scan says anything; only the row knows."""
    from music_app.services import library_scan_job, state as state_service
    from music_app.services.state import _CACHE_LOCK
    from music_app.worker import build_runner, connection_factory, job_store
    from music_app.worker.instances import WorkerInstances

    fixture, web_state, _kept = worker_scan
    instances = WorkerInstances(connection_factory(fixture.config))
    instances.register("scan-worker", mode="worker", roles=("scan",), code_version="tests")
    instances.mark_ready("scan-worker", {})
    web = build_runner(fixture.config, mode="web", roles=(),
                       announcements=library_scan_job.web_announcements(web_state, fixture.config, _CACHE_LOCK),
                       status_check=library_scan_job.scan_status_check(web_state, _CACHE_LOCK))
    web.heartbeat_seconds = 0.2
    web.start()
    try:
        assert state_service.start_background_refresh_for_state(
            web_state, fixture.config, logging.getLogger("web"), force=True, scan_mode="manual_full_rescan")
        job = job_store(fixture.config).claim([library_scan_job.SCAN_JOB_KIND], "scan-worker")
        time.sleep(1)
        assert web_state["scan_in_progress"] is True, "its job runs"
        job_store(fixture.config)._finish(job, "failed", error="RuntimeError: the library could not be loaded")
        assert _wait(lambda: not web_state["scan_in_progress"], seconds=10), "web shows a scan nobody runs"
    finally:
        web.stop(timeout_seconds=30)
    assert web_state["scan_outcome"] == "failed"
    assert web_state["last_error"] == "The scan stopped before it finished."
