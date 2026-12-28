"""A root that could not be read when the watcher started is probed again every minute (owner Q57 part B,
2026-12-21). After the 12-20 reboot five roots were not mounted yet at 03:10; they stayed unwatched and their
"Some library changes may have been missed" warnings stayed set although the drives came back. Now a root that is
readable again is added to the running watcher and caught up on its own, which clears its warning. Nothing here
starts a full scan (owner, 2026-12-09)."""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

from music_app.services.library_watch import (
    LibraryEventKind,
    LibraryWatchService,
    WatchdogLibraryEventSource,
)
from music_app.services.library_watch_supervisor import LibraryWatchSupervisor
from music_app.services.targeted_reconciliation_scheduler import (
    LibraryCatchUpRootsFailedError,
    LibraryRootUnavailableError,
    TargetedReconciliationScheduler,
)

LOGGER = logging.getLogger("test-watch-root-reprobe")


def _polling_observer():
    from watchdog.observers.polling import PollingObserver

    return PollingObserver(timeout=0.1)


def _wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_a_root_missing_at_start_is_watched_once_it_can_be_read(tmp_path: Path):
    present, late = tmp_path / "present", tmp_path / "late"
    present.mkdir()
    events = []
    source = WatchdogLibraryEventSource(
        [{"id": "present", "path": str(present)}, {"id": "late", "path": str(late)}],
        observer_factory=_polling_observer,
    )
    watcher = LibraryWatchService(source, events.append)
    try:
        assert watcher.start()
        assert [(event.kind, event.root_id) for event in events] == [(LibraryEventKind.ROOT_UNAVAILABLE, "late")]
        assert watcher.skipped_root_ids == frozenset({"late"})
        assert watcher.attach_recovered_roots() == frozenset()

        late.mkdir()
        assert watcher.attach_recovered_roots() == frozenset({"late"})
        assert watcher.skipped_root_ids == frozenset()
        assert watcher.attach_recovered_roots() == frozenset()
        assert watcher.is_alive

        (late / "01.flac").write_bytes(b"x")
        assert _wait_for(lambda: any(event.root_id == "late" and event.path.name == "01.flac" for event in events))
    finally:
        watcher.stop()


def test_a_restart_forgets_roots_that_are_readable_again_and_keeps_the_rest(tmp_path: Path):
    late = tmp_path / "late"
    source = WatchdogLibraryEventSource([{"id": "late", "path": str(late)}], observer_factory=_polling_observer)
    watcher = LibraryWatchService(source, lambda _event: None)
    try:
        watcher.start()
        assert watcher.skipped_root_ids == frozenset({"late"})
        watcher.restart()
        assert watcher.skipped_root_ids == frozenset({"late"})
        late.mkdir()
        watcher.restart()
        assert watcher.skipped_root_ids == frozenset()
    finally:
        watcher.stop()
    assert watcher.attach_recovered_roots() == frozenset(), "A stopped watcher attaches nothing."


class _Watcher:
    supports_live_events = True
    wants_running = True
    is_alive = True

    def __init__(self, recovered=(), skipped=()):
        self.recovered = frozenset(recovered)
        self.skipped_root_ids = frozenset(skipped)
        self.probes = 0

    def attach_recovered_roots(self):
        self.probes += 1
        recovered, self.recovered = self.recovered, frozenset()
        self.skipped_root_ids -= recovered
        return recovered


def _supervisor(watcher, recoveries, retries, clock=lambda: 0.0):
    return LibraryWatchSupervisor(
        watch_service=watcher,
        catch_up=lambda _include: None,
        automatic_recovery=lambda: True,
        report_missed_changes=lambda root_ids=None: None,
        logger=LOGGER,
        clock=clock,
        request_root_recovery=recoveries.append,
        retry_failed_root_recovery=retries.append,
    )


def test_each_check_catches_up_only_the_roots_that_came_back_and_retries_failed_ones_every_fifteen_minutes():
    recoveries, retries = [], []
    now = [0.0]
    watcher = _Watcher(recovered={"late"}, skipped={"late", "offline"})
    supervisor = _supervisor(watcher, recoveries, retries, clock=lambda: now[0])

    for now[0] in (0.0, 60.0, 840.0, 900.0):
        supervisor.tick()

    assert watcher.probes == 4
    assert recoveries == [frozenset({"late"})]
    # A failed whole-root catch-up is retried with the 15-minute catch-up, never every minute; roots still
    # unreadable are left to the probe, since a catch-up of them would only fail again.
    assert retries == [frozenset({"offline"}), frozenset({"offline"})]


def test_a_dead_watcher_is_restarted_before_any_root_is_probed():
    recoveries, retries = [], []
    watcher = _Watcher(recovered={"late"})
    watcher.is_alive = False
    watcher.restart = lambda: setattr(watcher, "is_alive", True) or True
    supervisor = _supervisor(watcher, recoveries, retries)

    supervisor.tick()

    assert watcher.probes == 0 and recoveries == [] and retries == []


def test_a_root_catch_up_that_failed_outside_the_lane_is_retried_in_it():
    """One that failed at the app's start was recorded as a problem, and nothing repeated it until the next start."""
    calls: list[frozenset[str]] = []
    scheduler = TargetedReconciliationScheduler(
        reconcile=lambda _request: None, catch_up=calls.append,
        record_problem=lambda _problem: None, clear_recovered=lambda _roots: None,
    )
    try:
        scheduler.remember_failed_catch_ups(frozenset({"main"}))
        assert calls == [], "the retry decides when, and whether the root can be read"
        assert scheduler.retry_failed_catch_ups(exclude=frozenset()) == frozenset({"main"})
        assert scheduler.wait_for_idle(timeout=2)
        assert calls == [frozenset({"main"})]
        assert scheduler.retry_failed_catch_ups(exclude=frozenset()) == frozenset()
    finally:
        scheduler.shutdown(wait=True, timeout=2)


def test_a_root_that_keeps_failing_is_retried_less_often_and_logs_its_stack_once(caplog):
    """One file that can never be read fails its root for good, and each retry lists the whole root."""
    calls: list[int] = []
    state = {"fails": True, "away": False}

    def catch_up(root_ids):
        calls.append(ticks)
        if state["fails"]:
            raise LibraryCatchUpRootsFailedError(failed=root_ids, unavailable=frozenset())

    scheduler = TargetedReconciliationScheduler(
        reconcile=lambda _request: None, catch_up=catch_up,
        record_problem=lambda _problem: None, clear_recovered=lambda _roots: None,
    )

    def tick(count):
        nonlocal ticks
        for _ in range(count):
            ticks += 1
            scheduler.retry_failed_catch_ups(exclude=frozenset(), readable=lambda _root: not state["away"])
            assert scheduler.wait_for_idle(timeout=2)

    ticks = 0
    try:
        with caplog.at_level(logging.INFO, logger="music_app"):
            scheduler.request_catch_up(frozenset({"main"}))
            assert scheduler.wait_for_idle(timeout=2)
            tick(15)
        assert calls == [0, 1, 3, 7, 11, 15], "15 minutes, 30 minutes, then every hour"
        failures = [record for record in caplog.records if "catch-up failed" in record.getMessage()]
        assert [bool(record.exc_info) for record in failures] == [True, False, False, False, False, False]

        state["away"] = True
        tick(1)
        state["away"] = False
        tick(1)
        assert calls[-1] == 17, "a drive that was away is tried as soon as it can be read"

        state["fails"] = False
        tick(1)
        assert calls[-1] == 18
        tick(1)
        assert calls[-1] == 18, "it succeeded"
        state["fails"] = True
        scheduler.request_catch_up(frozenset({"main"}))
        assert scheduler.wait_for_idle(timeout=2)
        tick(1)
        assert calls[-2:] == [19, 20], "after a success the short wait is back"
    finally:
        scheduler.shutdown(wait=True, timeout=2)


def test_failed_root_catch_ups_are_retried_without_waiting_for_an_event():
    """Before, a root whose catch-up failed was retried only when a later event named it, and a root the watcher
    could not schedule sends none."""
    calls: list[frozenset[str]] = []
    cleared: list[frozenset[str]] = []
    available = {"late": False}

    def catch_up(root_ids):
        calls.append(root_ids)
        if not available["late"]:
            raise LibraryRootUnavailableError("late")

    scheduler = TargetedReconciliationScheduler(
        reconcile=lambda _request: None, catch_up=catch_up,
        record_problem=lambda _problem: None, clear_recovered=cleared.append,
    )
    try:
        scheduler.request_catch_up(frozenset({"late"}))
        assert scheduler.wait_for_idle(timeout=2)
        assert scheduler.retry_failed_catch_ups(exclude=frozenset({"late"})) == frozenset()
        assert scheduler.wait_for_idle(timeout=2) and len(calls) == 1

        available["late"] = True
        assert scheduler.retry_failed_catch_ups(exclude=frozenset()) == frozenset({"late"})
        assert scheduler.wait_for_idle(timeout=2)
        assert calls == [frozenset({"late"}), frozenset({"late"})]
        assert cleared == [frozenset({"late"})]
        assert scheduler.retry_failed_catch_ups(exclude=frozenset()) == frozenset()
    finally:
        scheduler.shutdown(wait=True, timeout=2)


def test_a_failed_root_that_is_gone_again_is_not_retried_until_it_can_be_read():
    """A root that was watched and then went away is no skipped root, yet each retry would reserve every file of
    it and fail again: it waits until its directory can be read (one check per failed root per retry)."""
    calls: list[frozenset[str]] = []
    readable = {"flap": False}
    probes: list[str] = []

    def catch_up(root_ids):
        calls.append(root_ids)
        if not readable["flap"]:
            raise LibraryRootUnavailableError("flap")

    def can_read(root_id):
        probes.append(root_id)
        return readable[root_id]

    scheduler = TargetedReconciliationScheduler(
        reconcile=lambda _request: None, catch_up=catch_up,
        record_problem=lambda _problem: None, clear_recovered=lambda _roots: None,
    )
    try:
        scheduler.request_catch_up(frozenset({"flap"}))
        assert scheduler.wait_for_idle(timeout=2)
        for _ in range(3):
            assert scheduler.retry_failed_catch_ups(exclude=frozenset(), readable=can_read) == frozenset()
        assert scheduler.wait_for_idle(timeout=2) and calls == [frozenset({"flap"})] and probes == ["flap"] * 3

        readable["flap"] = True
        assert scheduler.retry_failed_catch_ups(exclude=frozenset(), readable=can_read) == frozenset({"flap"})
        assert scheduler.wait_for_idle(timeout=2) and calls == [frozenset({"flap"})] * 2
    finally:
        scheduler.shutdown(wait=True, timeout=2)
