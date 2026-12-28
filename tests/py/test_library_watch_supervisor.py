from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from music_app.services import library_watch_supervisor as supervision
from music_app.services.library_watch_supervisor import LibraryWatchSupervisor

LOGGER = logging.getLogger("test-watch-supervisor")


class FakeWatcher:
    def __init__(self, *, alive=True, revives_on=1, supported=True, wants_running=True):
        # revives_on: the restart attempt that brings it back; None never does.
        self.is_alive = alive
        self.revives_on = revives_on
        self.supports_live_events = supported
        self.wants_running = wants_running
        self.restarts = 0

    def restart(self):
        self.restarts += 1
        if self.revives_on is not None and self.restarts >= self.revives_on:
            self.is_alive = True
        return True


class Harness:
    def __init__(self, watcher, *, recovery=True, catch_up_error=None):
        self.now = 0.0
        self.catch_ups: list[bool] = []
        self.missed = 0
        self.missed_roots: list[object] = []
        self.recovery = recovery

        def report_missed_changes(root_ids=None):
            self.missed += 1
            self.missed_roots.append(root_ids)

        def catch_up(include_journal_less_roots):
            self.catch_ups.append(include_journal_less_roots)
            if catch_up_error:
                raise catch_up_error

        self.watcher = watcher
        self.supervisor = LibraryWatchSupervisor(
            watch_service=watcher,
            catch_up=catch_up,
            automatic_recovery=lambda: self.recovery,
            report_missed_changes=report_missed_changes,
            logger=LOGGER,
            clock=lambda: self.now,
            backoff_seconds=(60.0, 120.0),
        )

    def tick_at(self, now):
        self.now = now
        self.supervisor.tick()


def test_a_dead_watcher_is_restarted_and_followed_by_a_full_catch_up():
    harness = Harness(FakeWatcher(alive=False))

    harness.tick_at(0)

    assert harness.watcher.restarts == 1
    assert harness.supervisor.status == supervision.HEALTHY
    # After a restart the catch-up also re-checks drives without a readable journal.
    assert harness.catch_ups == [True]
    assert harness.missed == 0


def test_failed_restarts_back_off_and_then_ask_for_a_server_restart():
    harness = Harness(FakeWatcher(alive=False, revives_on=None))

    harness.tick_at(0)
    assert harness.supervisor.status == supervision.RECOVERING
    harness.tick_at(30)  # inside the 60 s backoff: no attempt
    assert harness.watcher.restarts == 1
    harness.tick_at(60)
    assert harness.watcher.restarts == 2
    harness.tick_at(180)
    assert harness.watcher.restarts == 3

    assert harness.supervisor.status == supervision.UNRECOVERABLE
    assert harness.supervisor.requires_server_restart is True
    assert harness.missed == 1
    harness.tick_at(10_000)  # no more attempts: the server restart takes over
    assert harness.watcher.restarts == 3


def test_a_watcher_revived_on_a_later_attempt_resets_the_backoff():
    harness = Harness(FakeWatcher(alive=False, revives_on=2))

    harness.tick_at(0)
    harness.tick_at(60)

    assert harness.supervisor.status == supervision.HEALTHY
    assert harness.supervisor.requires_server_restart is False
    assert harness.catch_ups == [True]


def test_with_recovery_off_nothing_restarts_and_missed_changes_are_reported_once():
    harness = Harness(FakeWatcher(alive=False), recovery=False)

    harness.tick_at(0)
    harness.tick_at(60)

    assert harness.watcher.restarts == 0
    assert harness.supervisor.status == supervision.STOPPED_RECOVERY_OFF
    assert harness.supervisor.requires_server_restart is False
    assert harness.missed == 1


def test_a_healthy_watcher_gets_a_journal_catch_up_every_fifteen_minutes():
    harness = Harness(FakeWatcher())

    harness.tick_at(0)
    harness.tick_at(60)
    harness.tick_at(supervision.CATCH_UP_SECONDS)

    assert harness.catch_ups == [False, False]
    assert harness.watcher.restarts == 0


def test_a_failed_catch_up_reports_missed_changes_and_keeps_supervising():
    harness = Harness(FakeWatcher(), catch_up_error=RuntimeError("database unavailable"))

    harness.tick_at(0)

    assert harness.missed == 1
    assert harness.missed_roots == [None]  # nothing says which root: every root may have missed changes
    assert harness.supervisor.status == supervision.HEALTHY


@pytest.mark.parametrize("error", [
    RuntimeError("database unavailable"), supervision.LibraryRootCatchUpError(frozenset({"d-music"})),
])
def test_a_start_up_catch_up_whose_failure_cannot_be_recorded_does_not_end_the_supervision(error):
    """The computer ran short of resources: the first catch-up failed and the database could not be reached to say so.
    The error ended the supervisor's thread, so no catch-up ran until the next start. The next pass runs,
    and includes the drives without a readable journal: nothing else would remember that they were not read."""
    from threading import Event

    passes, second_ended = [], Event()

    def catch_up(include_journal_less_roots):
        passes.append(include_journal_less_roots)
        if len(passes) == 1:
            raise error
        second_ended.set()

    def report_missed_changes(_root_ids=None):
        raise ConnectionError("database unavailable")

    supervisor = LibraryWatchSupervisor(
        watch_service=FakeWatcher(), catch_up=catch_up, automatic_recovery=lambda: True,
        report_missed_changes=report_missed_changes, logger=LOGGER, check_seconds=0.01, catch_up_seconds=0.0,
    )
    supervisor.start()
    try:
        assert second_ended.wait(5.0), "the supervisor's thread ended with the first catch-up"
    finally:
        supervisor.stop(timeout=5.0)

    assert passes[:2] == [True, True]
    assert passes[2:] == [False] * len(passes[2:])


def test_a_recorded_failure_of_the_start_up_catch_up_is_not_repeated_by_the_next_pass():
    harness = Harness(FakeWatcher(), catch_up_error=RuntimeError("disk error"))

    harness.supervisor._run_catch_up(include_journal_less_roots=True)
    harness.tick_at(supervision.CATCH_UP_SECONDS)

    assert harness.catch_ups == [True, False]
    assert harness.missed == 2


def test_a_catch_up_failing_for_one_root_reports_only_that_root():
    """Sandbox1, 2026-12-07: one root's failed catch-up marked all six roots failed."""
    harness = Harness(FakeWatcher(), catch_up_error=supervision.LibraryRootCatchUpError(frozenset({"d-music"})))

    harness.tick_at(0)

    assert harness.missed_roots == [frozenset({"d-music"})]
    assert harness.supervisor.status == supervision.HEALTHY


def test_platforms_without_live_updates_are_left_alone():
    harness = Harness(FakeWatcher(alive=False, supported=False))

    harness.tick_at(0)

    assert harness.watcher.restarts == 0
    assert harness.catch_ups == []
    assert harness.supervisor.status == supervision.UNSUPPORTED


def test_a_watcher_stopped_on_purpose_is_not_restarted():
    harness = Harness(FakeWatcher(alive=False, wants_running=False))

    harness.tick_at(0)

    assert harness.watcher.restarts == 0
    assert harness.supervisor.status == supervision.HEALTHY


def test_the_thread_runs_the_startup_catch_up_and_stops():
    harness = Harness(FakeWatcher())
    harness.supervisor._check_seconds = 3600

    harness.supervisor.start()
    harness.supervisor.stop(timeout=5)

    assert harness.catch_ups[:1] == [True]


@pytest.mark.parametrize("enabled, runs", [(True, [True]), (False, [])])
def test_the_app_skips_the_catch_up_only_when_it_is_turned_off(monkeypatch, enabled, runs):
    from music_app.services import library_watch_host
    from music_app.services import (
        library_change_catch_up,
        library_watch_recovery_postgres,
        library_watch_supervisor,
    )

    calls = []
    captured = {}

    class CatchUp:
        def __init__(self, **_kwargs):
            pass

        def run(self, *, include_journal_less_roots):
            calls.append(include_journal_less_roots)

    class Supervisor:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self):
            pass

    monkeypatch.setattr(library_change_catch_up, "LibraryChangeCatchUp", CatchUp)
    monkeypatch.setattr(library_watch_supervisor, "LibraryWatchSupervisor", Supervisor)
    monkeypatch.setattr(
        library_watch_recovery_postgres, "LibraryWatchRecoveryRepository", lambda _config: SimpleNamespace(
            load_checkpoints=dict, save_checkpoint=lambda *_args: None,
        ),
    )
    _no_folder_check_thread(monkeypatch)
    runtime = SimpleNamespace(
        config={"ALBUM_HAVEN_LIBRARY_CHANGE_CATCH_UP": enabled},
        library_state={}, logger=None, library_watch_service=None,
    )

    library_watch_host.start_library_watch_supervisor(
        runtime, targeted_reconciler=None, catch_up_library_roots=None,
        persist_library_watch_problem=None,
    )
    captured["catch_up"](True)

    assert calls == runs


def test_the_app_hands_the_supervisor_its_root_recovery_lanes(monkeypatch):
    """Owner Q57, 2026-12-21: roots readable again and failed root catch-ups reach the serial recovery lane."""
    from music_app.services import library_watch_host
    from music_app.services import library_watch_recovery_postgres, library_watch_supervisor

    captured = {}

    class Supervisor:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self):
            pass

    monkeypatch.setattr(library_watch_supervisor, "LibraryWatchSupervisor", Supervisor)
    monkeypatch.setattr(
        library_watch_recovery_postgres, "LibraryWatchRecoveryRepository", lambda _config: SimpleNamespace(
            load_checkpoints=dict, save_checkpoint=lambda *_args: None,
        ),
    )
    _no_folder_check_thread(monkeypatch)
    recovered, retried = [], []
    library_watch_host.start_library_watch_supervisor(
        SimpleNamespace(config={}, library_state={}, logger=None, library_watch_service=None),
        targeted_reconciler=None, catch_up_library_roots=None, persist_library_watch_problem=None,
        request_root_recovery=recovered.append, retry_failed_root_recovery=retried.append,
    )

    captured["request_root_recovery"](frozenset({"late"}))
    captured["retry_failed_root_recovery"](frozenset({"offline"}))
    assert recovered == [frozenset({"late"})] and retried == [frozenset({"offline"})]


def _no_folder_check_thread(monkeypatch):
    from music_app.services import library_folder_check

    monkeypatch.setattr(library_folder_check.LibraryFolderCheck, "start", lambda self: None)


@pytest.mark.parametrize("reason", ["history_lost", "journal_reset", "too_many_changes", "read_failed", "uncertain"])
def test_no_watcher_catch_up_path_starts_a_full_scan(monkeypatch, tmp_path, reason):
    """Owner, 2026-12-09: when the journal cannot be trusted, the app's catch-up requests the
    background folder check of that drive's roots; it never starts a library scan."""
    from music_app.services import library_watch_host
    from music_app.services import (
        library_change_catch_up,
        library_folder_check_postgres,
        library_roots,
        library_watch_recovery_postgres,
        library_watch_supervisor,
        state,
    )
    from music_app.services.ntfs_change_journal import (
        ChangedFolders,
        ChangeJournalUnavailable,
        JournalCursor,
        volume_key,
    )

    full_scans = []
    monkeypatch.setattr(state, "start_background_refresh_for_state", lambda *a, **k: full_scans.append(k) or True)
    volume = volume_key(tmp_path) or "D:"
    saved_checkpoints = {}
    monkeypatch.setattr(
        library_watch_recovery_postgres, "LibraryWatchRecoveryRepository", lambda _config: SimpleNamespace(
            load_checkpoints=lambda: {volume: JournalCursor(7, 1)},
            save_checkpoint=saved_checkpoints.__setitem__,
        ),
    )
    requested = []
    monkeypatch.setattr(
        library_folder_check_postgres, "LibraryFolderCheckRepository",
        lambda _config: SimpleNamespace(request=requested.append),
    )
    monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [{"id": "main", "path": str(tmp_path)}])

    class Journal:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def cursor(self):
            return JournalCursor(7, 99)

        def changed_folders(self, since, scope=None):
            if reason == "uncertain":
                return ChangedFolders(uncertain=True, cursor=JournalCursor(7, 99))
            raise ChangeJournalUnavailable(reason)

    real_catch_up = library_change_catch_up.LibraryChangeCatchUp

    class CatchUpOnWindows(real_catch_up):
        def __init__(self, **kwargs):
            super().__init__(**kwargs, open_journal=lambda _volume: Journal(), platform="win32")

    captured = {}

    class Supervisor:
        stopping = False

        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self):
            pass

    monkeypatch.setattr(library_change_catch_up, "LibraryChangeCatchUp", CatchUpOnWindows)
    monkeypatch.setattr(library_watch_supervisor, "LibraryWatchSupervisor", Supervisor)
    _no_folder_check_thread(monkeypatch)
    runtime = SimpleNamespace(
        config={}, library_state={}, logger=LOGGER, library_watch_service=None,
    )

    library_watch_host.start_library_watch_supervisor(
        runtime, targeted_reconciler=None, catch_up_library_roots=lambda _ids: None,
        persist_library_watch_problem=None,
    )
    report = captured["catch_up"](False)

    assert full_scans == []
    assert requested == [["main"]]
    assert report.folder_check_root_ids == ["main"]
    assert saved_checkpoints == {volume: JournalCursor(7, 99)}


def test_the_journal_catch_up_leaves_a_root_with_known_problems_to_its_whole_root_recovery(monkeypatch):
    """Sandbox1, 2026-12-07: a root still marked by a watcher problem refused the journal catch-up's
    reconciliation, which then failed and marked every root failed. That root's whole-root recovery
    (requested at startup) owns it: the journal catch-up asks for it and goes on; a root's real failure
    marks that root alone."""
    from music_app.services import library_watch_host
    from music_app.services import (
        library_change_catch_up,
        library_watch_recovery_postgres,
        library_watch_supervisor,
    )

    captured, recoveries, problems = {}, [], []

    class CatchUp:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    class Supervisor:
        def __init__(self, **kwargs):
            captured["report_missed_changes"] = kwargs["report_missed_changes"]

        def start(self):
            pass

    class Reconciler:
        def reconcile(self, request, *, root_healthy):
            assert root_healthy, "a root with known problems is never reconciled here"
            return SimpleNamespace(health="invalid_path" if request.root_id == "bad" else "healthy")

    monkeypatch.setattr(library_change_catch_up, "LibraryChangeCatchUp", CatchUp)
    monkeypatch.setattr(library_watch_supervisor, "LibraryWatchSupervisor", Supervisor)
    monkeypatch.setattr(
        library_watch_recovery_postgres, "LibraryWatchRecoveryRepository", lambda _config: SimpleNamespace(
            load_checkpoints=dict, save_checkpoint=lambda *_args: None,
        ),
    )
    from music_app.services import library_roots
    monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [
        {"id": "d-music", "path": "D:/Music"}, {"id": "bad", "path": "N:/Bad"}, {"id": "n-music", "path": "N:/Music"},
    ])
    runtime = SimpleNamespace(
        config={}, library_state={}, logger=None, library_watch_service=None,
        library_watch_health_service=SimpleNamespace(
            root_allows_destructive_reconciliation=lambda root_id: root_id != "d-music",
        ),
    )

    _no_folder_check_thread(monkeypatch)
    library_watch_host.start_library_watch_supervisor(
        runtime, targeted_reconciler=Reconciler(), catch_up_library_roots=None,
        persist_library_watch_problem=problems.append, request_root_recovery=recoveries.append,
    )
    folders = frozenset({library_change_catch_up.Path("D:/Music/Album")})

    captured["reconcile"]("d-music", folders, folders)
    captured["reconcile"]("n-music", folders, folders)
    with pytest.raises(library_watch_supervisor.LibraryRootCatchUpError) as failed:
        captured["reconcile"]("bad", folders, folders)
    captured["report_missed_changes"](failed.value.root_ids)

    assert recoveries == [frozenset({"d-music"})]
    assert [(problem.code, problem.root_id) for problem in problems] == [("reconciliation_failed", "bad")]
    problems.clear()
    captured["report_missed_changes"]()
    assert sorted(problem.root_id for problem in problems) == ["bad", "d-music", "n-music"]


def _whole_root_catch_up(monkeypatch, catch_up_library_roots, remembered=None):
    """The supervisor's whole-root catch-up, as the journal catch-up calls it."""
    from music_app.services import library_watch_host
    from music_app.services import (
        library_change_catch_up,
        library_watch_recovery_postgres,
        library_watch_supervisor,
    )

    captured = {}

    class CatchUp:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(library_change_catch_up, "LibraryChangeCatchUp", CatchUp)
    monkeypatch.setattr(library_watch_supervisor, "LibraryWatchSupervisor",
                        lambda **_kwargs: SimpleNamespace(start=lambda: None, stopping=False))
    monkeypatch.setattr(
        library_watch_recovery_postgres, "LibraryWatchRecoveryRepository", lambda _config: SimpleNamespace(
            load_checkpoints=dict, save_checkpoint=lambda *_args: None,
        ),
    )
    runtime = SimpleNamespace(config={}, library_state={}, logger=LOGGER, library_watch_service=None)
    _no_folder_check_thread(monkeypatch)
    library_watch_host.start_library_watch_supervisor(
        runtime, targeted_reconciler=None, catch_up_library_roots=catch_up_library_roots,
        persist_library_watch_problem=None,
        remember_failed_root_recovery=(remembered if remembered is not None else []).append,
    )
    return captured["reconcile_whole_roots"]


def test_a_deadlocked_whole_root_catch_up_is_tried_again(monkeypatch):
    """Sandbox1, 2026-12-09: the startup catch-up of one journal-less root lost a Postgres deadlock; every root
    was marked as having missed changes, and a duplicate-copy delete on another root was refused 28 minutes later."""
    import psycopg

    calls = []

    def catch_up_library_roots(root_ids, *, stopping):
        calls.append(root_ids)
        if len(calls) == 1:
            raise psycopg.errors.DeadlockDetected("deadlock detected")

    _whole_root_catch_up(monkeypatch, catch_up_library_roots)(frozenset({"soulseek"}))

    assert calls == [frozenset({"soulseek"})] * 2


@pytest.mark.parametrize("error, marked", [
    ("runtime", {"soulseek", "hoard"}),
    ("deadlock", {"soulseek", "hoard"}),
    ("roots", {"soulseek"}),
])
def test_a_failed_whole_root_catch_up_marks_only_the_roots_it_caught_up(monkeypatch, error, marked):
    import psycopg
    from music_app.services.targeted_reconciliation_scheduler import LibraryCatchUpRootsFailedError

    def catch_up_library_roots(_root_ids, *, stopping):
        if error == "deadlock":
            raise psycopg.errors.DeadlockDetected("deadlock detected")
        if error == "roots":
            raise LibraryCatchUpRootsFailedError(failed=frozenset({"soulseek"}), unavailable=frozenset())
        raise RuntimeError("database unavailable")

    remembered = []
    with pytest.raises(supervision.LibraryRootCatchUpError) as failed:
        _whole_root_catch_up(monkeypatch, catch_up_library_roots, remembered)(frozenset({"soulseek", "hoard"}))

    assert failed.value.root_ids == frozenset(marked)
    assert remembered == [frozenset(marked)], "the recovery lane repeats exactly these"


def _threaded_supervisor(catch_up, missed):
    return LibraryWatchSupervisor(
        watch_service=FakeWatcher(), catch_up=catch_up, automatic_recovery=lambda: True,
        report_missed_changes=lambda root_ids=None: missed.append(root_ids), logger=LOGGER,
    )


def test_stop_waits_out_its_whole_join_limit_while_a_catch_up_that_never_looks_for_it_runs():
    """Playback-media on PR Gates, 2026-12-24: the isolated app's stop took 10.2 s in every run. The supervisor's
    thread runs the start-up catch-up itself, so a stop during it waits the whole join limit (10 s in the app)
    and then leaves the thread running; a supervisor between its checks stops at once."""
    from threading import Event
    from time import perf_counter

    entered, release, missed = Event(), Event(), []

    def catch_up(_include_journal_less_roots):
        entered.set()
        release.wait(30.0)

    supervisor = _threaded_supervisor(catch_up, missed)
    supervisor.start()
    thread = supervisor._thread
    try:
        assert entered.wait(5.0)
        started = perf_counter()
        supervisor.stop(timeout=0.4)
        # The wait is the limit itself, less at most one 15.6 ms tick of the Windows timer.
        assert perf_counter() - started >= 0.38
        assert thread.is_alive()
    finally:
        release.set()
        thread.join(5.0)
    assert not thread.is_alive()

    idle = _threaded_supervisor(lambda _include_journal_less_roots: entered.clear(), missed)
    idle.start()
    idle_thread = idle._thread
    while entered.is_set():
        idle_thread.join(0.01)
    started = perf_counter()
    idle.stop(timeout=5.0)
    assert perf_counter() - started < 2.0
    assert not idle_thread.is_alive()


def test_stop_returns_as_soon_as_the_running_catch_up_reaches_its_next_stop_check():
    from threading import Event
    from time import perf_counter

    entered, missed = Event(), []

    def catch_up(_include_journal_less_roots):
        entered.set()
        while not supervisor.stopping:  # the catch-up's own check between its units of work
            entered.wait(0.01)
        raise supervision.LibraryCatchUpStopped()

    supervisor = _threaded_supervisor(catch_up, missed)
    supervisor.start()
    thread = supervisor._thread
    assert entered.wait(5.0)
    started = perf_counter()
    supervisor.stop(timeout=5.0)

    assert perf_counter() - started < 2.0
    assert not thread.is_alive()
    # A stopped catch-up missed nothing it will not read again at the next start: no root is marked.
    assert missed == []


def test_a_stopped_supervisor_runs_the_whole_start_up_catch_up_again_when_started_again():
    from threading import Event

    runs, second_run, missed = [], Event(), []

    def catch_up(include_journal_less_roots):
        runs.append(include_journal_less_roots)
        if len(runs) == 1:
            while not supervisor.stopping:
                second_run.wait(0.01)
            raise supervision.LibraryCatchUpStopped()
        second_run.set()

    supervisor = _threaded_supervisor(catch_up, missed)
    supervisor.start()
    while not runs:
        second_run.wait(0.01)
    supervisor.stop(timeout=5.0)
    supervisor.start()
    try:
        assert second_run.wait(5.0)
    finally:
        supervisor.stop(timeout=5.0)

    assert runs == [True, True]
    assert missed == []


def test_the_whole_root_catch_up_is_told_when_the_supervisor_stops_and_its_stop_marks_no_root(monkeypatch):
    from music_app.services import library_watch_host
    from music_app.services import library_change_catch_up, library_watch_recovery_postgres, library_watch_supervisor

    captured, flags = {}, []
    supervisor = SimpleNamespace(start=lambda: None, stopping=False)

    class CatchUp:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    def catch_up_library_roots(_root_ids, *, stopping):
        flags.append(stopping())
        supervisor.stopping = True
        flags.append(stopping())
        raise supervision.LibraryCatchUpStopped()

    monkeypatch.setattr(library_change_catch_up, "LibraryChangeCatchUp", CatchUp)
    monkeypatch.setattr(library_watch_supervisor, "LibraryWatchSupervisor", lambda **_kwargs: supervisor)
    monkeypatch.setattr(
        library_watch_recovery_postgres, "LibraryWatchRecoveryRepository", lambda _config: SimpleNamespace(
            load_checkpoints=dict, save_checkpoint=lambda *_args: None,
        ),
    )
    _no_folder_check_thread(monkeypatch)
    library_watch_host.start_library_watch_supervisor(
        SimpleNamespace(config={}, library_state={}, logger=LOGGER, library_watch_service=None),
        targeted_reconciler=None, catch_up_library_roots=catch_up_library_roots, persist_library_watch_problem=None,
    )
    supervisor.stopping = False

    with pytest.raises(supervision.LibraryCatchUpStopped):
        captured["reconcile_whole_roots"](frozenset({"soulseek"}))

    assert flags == [False, True]
    assert captured["stopping"]() is True
