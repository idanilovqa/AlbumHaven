"""Worker mode: after a full rescan the watcher's recovery must reach the watcher, which runs in the worker.

The recovery has three steps (`recover_library_watch_after_manual_scan`): clear the roots' stored watcher
problems, give the reconciler the current roots, and stop, re-root and start the event source again. The scan
runs in a worker's scan lane and announces the recovery to web, whose own watch host is built but never
watching in this mode. The watcher and the scan lane share only the database here, as two worker processes do.
"""
from __future__ import annotations

import logging
import threading
from types import SimpleNamespace

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_library_scan_job_postgres import _wait, _walk, _web_and_worker, worker_scan  # noqa: F401


class RecordingEventSource:
    """Stands in for the filesystem event source: records what its watch service asks of it."""

    supports_live_events = True
    created: list["RecordingEventSource"] = []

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
        self.is_alive = True

    def stop(self, timeout=None) -> None:
        self._record("stop")
        self.is_alive = False

    def replace_roots(self, _roots) -> None:
        self._record("replace_roots")


def _web_watch_host(config, web_state):
    """Web's watch host in worker mode: built, its recovery registered, the watcher itself never started."""
    from music_app.services.library_watch_health import LibraryWatchHealthService, PostgresLibraryWatchHealthStore
    from music_app.services.library_watch_host import LibraryWatchHost

    runtime = SimpleNamespace(
        config=config, logger=logging.getLogger("web"), library_state=web_state,
        library_watch_health_service=LibraryWatchHealthService(PostgresLibraryWatchHealthStore(config)),
    )
    host = LibraryWatchHost(runtime, after_commit=lambda _result: None, invalidate_cover_paths=lambda *_a, **_k: None)
    host.build()
    host.start(supervise=False, watch=False)
    return host, runtime.library_watch_health_service


def test_live_after_a_full_rescan_in_worker_mode_the_workers_watcher_is_re_armed_before_the_page_turns_healthy(
        worker_scan, monkeypatch):  # noqa: F811
    from music_app.services import library_reconciliation, state as state_service
    from music_app.services.library_event_coordinator import CoordinatorProblem
    from music_app.services.library_watch_worker import WorkerLibraryWatch

    fixture, web_state, kept = worker_scan
    monkeypatch.setattr(RecordingEventSource, "created", [])
    monkeypatch.setattr(library_reconciliation, "WatchdogLibraryEventSource", RecordingEventSource)
    root_id = fixture.roots[0]["id"]

    # The worker that watches: its own copy of the configuration, as its own process has.
    watcher = WorkerLibraryWatch(fixture.config, logger=logging.getLogger("worker.watch"), retry_seconds=0.2).start()
    web_host = None
    web, worker, _heard = None, None, None
    try:
        assert watcher.watching.wait(60), "the worker's watcher started"
        [worker_source] = RecordingEventSource.created
        web_host, web_health = _web_watch_host(fixture.config, web_state)
        web_source = RecordingEventSource.created[1]
        # The watcher lost track of this root: the page shows "Library watcher needs attention".
        web_health.record_problem(CoordinatorProblem("reconciliation_failed", root_id))
        assert [problem.root_id for problem in web_health.load_problems()] == [root_id]
        before_scan = len(worker_source.calls)

        _walk(monkeypatch, fixture, {kept["path"]: kept})
        web, worker, _heard = _web_and_worker(fixture.config, web_state)
        assert state_service.start_background_refresh_for_state(
            web_state, fixture.config, logging.getLogger("web"), force=True, scan_mode="manual_full_rescan")
        assert _wait(lambda: web_state["scan_outcome"] == "completed" and not web_state["scan_in_progress"]), (
            web_state["scan_outcome"], web_state["last_error"])
        # The recovery ran somewhere: the stored problem is cleared and the page says healthy.
        assert _wait(lambda: web_health.load_problems() == [], 30), "the scan's recovery cleared the problem"

        after_scan = worker_source.calls[before_scan:]
        assert web_source.calls.count("start") == 0, "web never watches in worker mode"
        assert "replace_roots" in after_scan and after_scan[-1] == "start", (
            "the page says healthy, but the worker's watcher was not re-armed by the recovery: "
            f"its event source saw {after_scan!r} after the scan started; web's idle one saw {web_source.calls!r}"
        )
    finally:
        for runner in (worker, web):
            if runner is not None:
                runner.stop(timeout_seconds=30)
        watcher.stop(15)
        if web_host is not None:
            for stop in (web_host.stop_supervisor, web_host.stop_folder_check, web_host.stop_watcher):
                stop()
