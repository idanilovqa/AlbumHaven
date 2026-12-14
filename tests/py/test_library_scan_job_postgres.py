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


@pytest.fixture
def worker_scan(watcher_repair_inventory, monkeypatch):
    from music_app.services import library_scan_job, state as state_service
    from music_app.services.library_scan_job import SCAN_RUNS_IN_WORKER_KEY, WorkerScanControl

    monkeypatch.setenv("ALBUM_HAVEN_BACKGROUND_MODE", "worker")
    fixture = watcher_repair_inventory
    fixture.config["CACHE_MAX_AGE_SECONDS"] = 0
    kept = fixture.entry("Owner/Kept/01.flac", album="Kept")
    fixture.seed(kept)
    # The scan's cover lookup would ask remote providers; it is not under test.
    monkeypatch.setattr(state_service, "_start_scan_cover_lookup", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(library_scan_job, "_WORKER_STATE", None)
    web_state = state_service.empty_library_state()
    web_state[SCAN_RUNS_IN_WORKER_KEY] = WorkerScanControl(fixture.config, logging.getLogger("web"))
    yield fixture, web_state, kept


def _walk(monkeypatch, fixture, scanned, *, hold=None):
    """The scanner's walk, reporting `scanned` (all changed); with `hold`, it waits after its first folder until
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
                             frozenset({path}))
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
        for kind, handler in library_scan_job.web_announcements(web_state, config, _CACHE_LOCK).items()
    }
    web = build_runner(config, mode="web", roles=(), announcements=announcements)
    only_scans = Registry()
    only_scans.add_kind(load_registry().kinds[library_scan_job.SCAN_JOB_KIND])
    worker = build_runner(config, mode="worker", roles=("scan",), registry=only_scans)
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
    assert added["path"] in library_scan_job._WORKER_STATE["file_cache"], "the file cache lives in the worker"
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
        assert _wait(lambda: library_scan_job._WORKER_STATE["scan_outcome"] == "cancelled", 30), (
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
