"""Worker mode: after a full rescan the watcher's recovery reaches the watcher, which runs in a worker.

The scan runs in a worker's scan lane; the watcher runs in the worker that holds the watcher lock, here a
second runner, as a second worker process would be: the two share only the database. Web's own watch host is
built but never watches in this mode.
"""
from __future__ import annotations

import logging
import threading
import time
from types import SimpleNamespace

import pytest

from music_app.services import library_watch_worker
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_library_scan_job_postgres import _wait, _walk, _web_and_worker, worker_scan  # noqa: F401


class RecordingEventSource:
    """Stands in for the filesystem event source: records what its watch service asks of it."""

    supports_live_events = True
    created: list["RecordingEventSource"] = []
    start_error: Exception | None = None  # set by a test: every later start fails

    def __init__(self, roots):
        self.calls: list[str] = []
        self.is_alive = False
        self.lock = threading.Lock()
        RecordingEventSource.created.append(self)

    def _record(self, call: str) -> None:
        with self.lock:
            self.calls.append(call)

    def start(self, _on_event) -> None:
        self._record("start")
        if RecordingEventSource.start_error is not None:
            raise RecordingEventSource.start_error
        self.is_alive = True

    def stop(self, timeout=None) -> None:
        self._record("stop")
        self.is_alive = False

    def replace_roots(self, _roots) -> None:
        self._record("replace_roots")


@pytest.fixture
def watching(worker_scan, monkeypatch):  # noqa: F811
    """The fixture's library with a worker that watches it (through a recording event source) and web's idle
    watch host: (fixture, web_state, kept, worker's source, web's source, health service, start/stop helpers)."""
    from music_app.services import library_reconciliation
    from music_app.services.library_watch_health import LibraryWatchHealthService, PostgresLibraryWatchHealthStore
    from music_app.services.library_watch_host import LibraryWatchHost
    from music_app.worker import build_runner

    fixture, web_state, kept = worker_scan
    monkeypatch.setattr(RecordingEventSource, "created", [])
    monkeypatch.setattr(RecordingEventSource, "start_error", None)
    monkeypatch.setattr(library_reconciliation, "WatchdogLibraryEventSource", RecordingEventSource)
    monkeypatch.setattr(library_watch_worker, "_WATCHING", None)
    runners = []

    def start_watching_worker():
        runner = build_runner(dict(fixture.config), mode="worker", roles=("watch",))
        runners.append(runner)
        runner.start()
        assert _wait(library_watch_worker.watching_here, 60), "the worker's watcher started"
        return RecordingEventSource.created[0]

    web_runtime = SimpleNamespace(
        config=fixture.config, logger=logging.getLogger("web"), library_state=web_state,
        library_watch_health_service=LibraryWatchHealthService(PostgresLibraryWatchHealthStore(fixture.config)),
    )
    web_host = LibraryWatchHost(web_runtime, after_commit=lambda _r: None, invalidate_cover_paths=lambda *_a, **_k: None)
    try:
        yield SimpleNamespace(
            fixture=fixture, web_state=web_state, kept=kept, health=web_runtime.library_watch_health_service,
            start_watching_worker=start_watching_worker, web_host=web_host, runners=runners,
        )
    finally:
        for runner in runners:
            runner.stop(timeout_seconds=30)
        for stop in (web_host.stop_supervisor, web_host.stop_folder_check, web_host.stop_watcher):
            try:
                stop()
            except Exception:  # noqa: BLE001 - a host that was never built has nothing to stop
                pass


def _problem(watching, root_index):
    from music_app.services.library_event_coordinator import CoordinatorProblem

    watching.health.record_problem(CoordinatorProblem("reconciliation_failed", watching.fixture.roots[root_index]["id"]))


def _problem_roots(watching):
    return sorted(problem.root_id for problem in watching.health.load_problems())


def _recover_jobs(watching):
    from tests.e2e.support import isolatedPostgres

    with isolatedPostgres._connect(watching.fixture.setup_url) as connection:
        return [dict(row) for row in connection.execute(
            "select id, state, attempts, payload from ops.background_jobs where kind = %s order by id",
            (library_watch_worker.WATCH_RECOVER_JOB_KIND,)).fetchall()]


def test_live_after_a_full_rescan_in_worker_mode_the_workers_watcher_is_re_armed_before_the_page_turns_healthy(
        watching, monkeypatch):
    from music_app.services import state as state_service

    fixture, web_state = watching.fixture, watching.web_state
    worker_source = watching.start_watching_worker()
    watching.web_host.build()
    watching.web_host.start(supervise=False, watch=False)
    web_source = RecordingEventSource.created[1]
    # The watcher lost track of this root: the page shows "Library watcher needs attention".
    # The other root's folder does not exist, so the watcher's first catch-up records a problem of its own for it,
    # whenever it gets there. Recorded after the scan started, that one rightly outlives the recovery.
    root_id = fixture.roots[0]["id"]
    _problem(watching, 0)
    assert root_id in _problem_roots(watching)
    before_scan = len(worker_source.calls)

    _walk(monkeypatch, fixture, {watching.kept["path"]: watching.kept})
    web, worker, _heard = _web_and_worker(fixture.config, web_state)
    watching.runners.extend([worker, web])
    assert state_service.start_background_refresh_for_state(
        web_state, fixture.config, logging.getLogger("web"), force=True, scan_mode="manual_full_rescan")
    assert _wait(lambda: web_state["scan_outcome"] == "completed" and not web_state["scan_in_progress"]), (
        web_state["scan_outcome"], web_state["last_error"])
    assert _wait(lambda: root_id not in _problem_roots(watching), 30), (
        f"the recovery cleared the problem: {_problem_roots(watching)} {_recover_jobs(watching)}")

    after_scan = worker_source.calls[before_scan:]
    assert web_source.calls.count("start") == 0, "web never watches in worker mode"
    assert "replace_roots" in after_scan and after_scan[-1] == "start", (
        "the page says healthy, but the worker's watcher was not re-armed by the recovery: "
        f"its event source saw {after_scan!r} after the scan started; web's idle one saw {web_source.calls!r}"
    )
    assert web_source.calls == [], "the recovery is not web's any more"
    [job] = _recover_jobs(watching)
    assert (job["state"], job["attempts"]) == ("succeeded", 1)


def test_live_a_recovery_whose_re_arm_fails_keeps_the_problem_recorded(watching):
    worker_source = watching.start_watching_worker()
    _problem(watching, 0)
    RecordingEventSource.start_error = OSError("the root cannot be attached")

    library_watch_worker.recover_after_scan(
        watching.fixture.config, scan_mode="manual_full_rescan", scan_started_at=time.time() + 5,
        observed_root_ids={root["id"] for root in watching.fixture.roots})

    assert _wait(lambda: _recover_jobs(watching)[0]["attempts"] >= 1 and _recover_jobs(watching)[0]["state"] != "running", 30)
    [job] = _recover_jobs(watching)
    assert job["state"] == "retry_wait", "the failed recovery is retried, not dropped"
    assert "replace_roots" in worker_source.calls
    # The page keeps today's "needs attention" for the root: nothing was cleared. (The watcher that cannot
    # start may record problems of its own for other roots meanwhile; those are not this test's.)
    assert watching.fixture.roots[0]["id"] in _problem_roots(watching)


def test_live_a_late_recovery_leaves_the_problems_recorded_after_its_scan_started(watching):
    watching.start_watching_worker()
    _problem(watching, 0)
    time.sleep(1.1)
    scan_started_at = time.time()
    time.sleep(1.1)
    _problem(watching, 1)  # recorded after that scan started: a later scan's finding

    library_watch_worker.recover_after_scan(
        watching.fixture.config, scan_mode="manual_full_rescan", scan_started_at=scan_started_at,
        observed_root_ids={root["id"] for root in watching.fixture.roots})

    assert _wait(lambda: _recover_jobs(watching)[0]["state"] == "succeeded", 30), _recover_jobs(watching)
    assert _problem_roots(watching) == [watching.fixture.roots[1]["id"]]


def test_live_two_scan_ends_leave_one_waiting_recovery_and_a_handed_back_one_runs_exactly_once(watching):
    from music_app.worker import job_store

    config = watching.fixture.config
    roots = {root["id"] for root in watching.fixture.roots}
    # Nobody watches yet: both scan ends wait as one row, with the later scan's fields.
    library_watch_worker.recover_after_scan(config, scan_mode="manual_full_rescan",
                                                           scan_started_at=10.0, observed_root_ids=roots)
    library_watch_worker.recover_after_scan(config, scan_mode="manual_full_rescan",
                                                            scan_started_at=20.0, observed_root_ids=roots)
    [job] = _recover_jobs(watching)
    assert (job["state"], job["attempts"], job["payload"]["scan_started_at"]) == ("queued", 0, 20.0)

    # A worker claimed it and was stopped before it ran: handed back, no attempt spent.
    store = job_store(config)
    claimed = store.claim([library_watch_worker.WATCH_RECOVER_JOB_KIND], "a-worker-that-stops")
    assert claimed is not None and _recover_jobs(watching)[0]["state"] == "running"
    assert store.release(claimed) is True
    [job] = _recover_jobs(watching)
    assert (job["state"], job["attempts"]) == ("queued", 0)

    worker_source = watching.start_watching_worker()
    assert _wait(lambda: _recover_jobs(watching)[0]["state"] == "succeeded", 30), _recover_jobs(watching)
    time.sleep(6)  # longer than a lane's poll: nothing claims it a second time
    assert worker_source.calls.count("replace_roots") == 1
    [job] = _recover_jobs(watching)
    assert (job["state"], job["attempts"]) == ("succeeded", 1)


def test_live_where_no_watcher_is_configured_the_scan_end_clears_the_problem_and_queues_nothing(watching):
    """A browse-only install hosts no watcher anywhere: nothing could claim a recovery, so the scan's end
    clears what it resolved, as in process."""
    config = {**watching.fixture.config, "SHARED_LIBRARY_BROWSE_ONLY": True}
    _problem(watching, 0)

    library_watch_worker.recover_after_scan(
        config, scan_mode="manual_full_rescan", scan_started_at=time.time() + 5,
        observed_root_ids={root["id"] for root in watching.fixture.roots})

    assert _problem_roots(watching) == []
    assert _recover_jobs(watching) == []


RECOVER = "py:services/library_watch_worker.py#run_recover_job"


def test_live_the_recovery_costs_the_same_however_large_the_library_is(watching, monkeypatch):
    """Bounded contract of the recovery job: its statements and leases follow the configured roots (two here),
    never the library's tracks."""
    from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair
    from tests.py.live_route_scans import add_filler_tracks, counting_postgres

    fixture = watching.fixture
    # The watching worker's host without the worker's loops, so only the job's own work is counted.
    watching.web_host.build()
    watching.web_host.start(supervise=False, watch=True)
    watching.web_host.root_overlap_check.join(30)
    watch = library_watch_worker.WorkerLibraryWatch(fixture.config)
    watch.host = watching.web_host
    monkeypatch.setattr(library_watch_worker, "_WATCHING", watch)

    def run(tracks: int) -> OperationCounts:
        add_filler_tracks(fixture, tracks)
        _problem(watching, 0)
        context = SimpleNamespace(
            job=SimpleNamespace(payload={"scan_mode": "manual_full_rescan", "scan_started_at": time.time() + 5,
                                         "observed_root_ids": [root["id"] for root in fixture.roots]}),
            stop_requested=lambda: False,
        )
        counts = OperationCounts()
        with counting_postgres(monkeypatch, counts):
            library_watch_worker.run_recover_job(context)
        assert _problem_roots(watching) == [], "the measured recovery re-armed the watcher and cleared the problem"
        return counts

    entry = _checked_in_entries()[RECOVER]
    measure_scale_pair(
        interaction_id=RECOVER, small=entry["cardinalities"]["small"], large=entry["cardinalities"]["production"],
        run=run, budgets=entry["budgets"], growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )
