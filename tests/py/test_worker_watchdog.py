"""The worker watchdog (owner Q34, 2026-12-21): when the worker's library watcher cannot recover, restart the worker
only, after three failed checks one minute apart; then wait 5, 15 and 60 minutes between restarts, at most three in
six hours, then alert and leave /health to report it. A restart checks the pid is still the worker it started."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from music_app.worker import supervisor as supervisor_module
from music_app.worker.supervisor import WorkerSupervisor, WorkerWatchdog
from tests.py.test_worker_supervisor import _CHILD, _pids, _wait

REPO_ROOT = Path(__file__).resolve().parents[2]
LOGGER = logging.getLogger("test-worker-watchdog")
MINUTE = 60.0


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _watchdog(failing, clock, restarts, *, restart_succeeds=True):
    def restart():
        restarts.append(clock.now)
        return restart_succeeds

    return WorkerWatchdog(needs_restart=lambda _pid: failing[0], restart=restart, logger=LOGGER, clock=clock)


def _check_every_minute(watchdog, clock, minutes, pid=1):
    for _ in range(minutes):
        watchdog.check(pid)
        clock.now += MINUTE


def test_three_failed_checks_in_a_row_restart_the_worker_and_a_recovery_resets_the_count():
    clock, restarts, failing = _Clock(), [], [True]
    watchdog = _watchdog(failing, clock, restarts)

    _check_every_minute(watchdog, clock, 2)
    failing[0] = False
    _check_every_minute(watchdog, clock, 1)
    failing[0] = True
    _check_every_minute(watchdog, clock, 2)
    assert restarts == []

    _check_every_minute(watchdog, clock, 1)
    assert restarts == [5 * MINUTE]


def test_an_unknown_answer_counts_neither_way():
    clock, restarts, answers = _Clock(), [], iter([True, None, True, True])
    watchdog = WorkerWatchdog(needs_restart=lambda _pid: next(answers), restart=lambda: restarts.append(clock.now) or True,
                              logger=LOGGER, clock=clock)

    _check_every_minute(watchdog, clock, 4)

    assert restarts == [3 * MINUTE]


def test_restarts_back_off_5_15_60_minutes_and_stop_at_three_in_six_hours_with_one_alert(caplog):
    clock, restarts, failing = _Clock(), [], [True]
    watchdog = _watchdog(failing, clock, restarts)
    caplog.set_level(logging.ERROR)

    _check_every_minute(watchdog, clock, 6 * 60 - 10)

    first = 2 * MINUTE
    # Three failed checks before each restart, and the wait after the previous restart.
    assert restarts == [first, first + 5 * MINUTE, first + 5 * MINUTE + 15 * MINUTE]
    assert watchdog.owns_recovery is False
    assert caplog.text.count("library watcher") == 1
    assert "restarts" in caplog.text

    # Six hours after the first restart it may restart again.
    clock.now = first + 6 * 3600.0
    _check_every_minute(watchdog, clock, 3)
    assert len(restarts) == 4 and watchdog.owns_recovery is True


def test_a_refused_restart_is_not_counted_as_one():
    clock, restarts, failing = _Clock(), [], [True]
    watchdog = _watchdog(failing, clock, restarts, restart_succeeds=False)

    _check_every_minute(watchdog, clock, 5)

    assert restarts == [2 * MINUTE, 3 * MINUTE, 4 * MINUTE]
    assert watchdog.owns_recovery is True


def test_the_supervisor_restarts_its_own_worker_after_failed_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor_module, "RESTART_DELAYS", (0.2, 0.2))
    monkeypatch.setattr(supervisor_module, "WATCHDOG_CHECK_SECONDS", 0.2)
    pids = tmp_path / "pids"
    checked = []

    def needs_restart(pid):
        checked.append(pid)
        return len(_pids(pids)) == 1  # only the first worker's watcher is stuck

    supervisor = WorkerSupervisor(
        source=REPO_ROOT, command=[sys.executable, "-c", _CHILD, str(pids), "120"],
        identity_marker=str(pids), needs_restart=needs_restart,
    ).start()
    try:
        assert _wait(lambda: len(_pids(pids)) >= 2), "the stuck worker was not restarted"
        first, second = _pids(pids)[:2]
        assert first != second and set(checked[:3]) == {first}
        assert supervisor.starts == 2
    finally:
        supervisor.stop(timeout_seconds=10)


def test_the_supervisor_never_signals_a_pid_that_is_no_longer_its_worker(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(supervisor_module, "WATCHDOG_CHECK_SECONDS", 0.2)
    pids = tmp_path / "pids"
    supervisor = WorkerSupervisor(
        source=REPO_ROOT, command=[sys.executable, "-c", _CHILD, str(pids), "120"],
        identity_marker="-m music_app.worker",  # the stand-in's command line does not carry it
        needs_restart=lambda _pid: True,
    ).start()
    caplog.set_level(logging.ERROR)
    try:
        assert _wait(lambda: "not its worker" in caplog.text, timeout=10)
        # The refusal can come before the stand-in has started far enough to write its pid.
        assert _wait(lambda: _pids(pids) == [supervisor.pid], timeout=10)
        assert supervisor.starts == 1
    finally:
        supervisor.stop(timeout_seconds=10)


def test_a_stop_that_has_begun_suspends_the_watchdog(tmp_path, monkeypatch):
    """Once a deploy or service stop has begun, a watchdog restart sends no signal of its own; the stop owns the
    worker from then on and the loop starts no new one."""
    pids = tmp_path / "pids"
    signals = []
    supervisor = WorkerSupervisor(
        source=REPO_ROOT, command=[sys.executable, "-c", _CHILD, str(pids), "120"],
        identity_marker=str(pids), needs_restart=lambda _pid: None,
    ).start()
    try:
        assert _wait(lambda: supervisor.pid is not None and len(_pids(pids)) == 1, timeout=30)
        monkeypatch.setattr(WorkerSupervisor, "_signal_stop", lambda self, process, *args: signals.append(process.pid))
        supervisor._stop.set()

        assert supervisor._restart_worker() is False
        assert signals == []
    finally:
        monkeypatch.undo()
        supervisor.stop(timeout_seconds=10)
    assert supervisor.starts == 1


def test_health_leaves_a_stuck_worker_watcher_to_the_watchdog_until_it_gives_up(monkeypatch):
    from music_app.worker.status import worker_problem
    from tests.py.test_library_watch_worker import _live_rows, _worker_row

    config = {"ALBUM_HAVEN_BACKGROUND_MODE": "worker", "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}
    monkeypatch.setenv("ALBUM_HAVEN_BACKGROUND_MODE", "worker")
    stuck = [_worker_row({"watching": True, "watcher_status": "unrecoverable", "requires_restart": True})]
    watchdog = WorkerWatchdog(needs_restart=lambda _pid: True, restart=lambda: True, logger=LOGGER)
    monkeypatch.setattr(supervisor_module, "_active_watchdog", watchdog)

    _live_rows(monkeypatch, stuck)
    assert worker_problem(config) is None

    monkeypatch.setattr(watchdog, "_alerted", True)
    _live_rows(monkeypatch, stuck)
    assert worker_problem(config) == "library_watcher"
