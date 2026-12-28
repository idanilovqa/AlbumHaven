from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
from threading import Event, Thread

import sys

import pytest

from tests.py.asgi_testing import decode_json, run_asgi_request


def _health_module():
    return importlib.import_module("music_app.services.library_watch_health")


def test_destructive_publication_rejects_failed_pending_health_write():
    from contextlib import nullcontext
    health = _health_module()
    connection = _HealthConnection()
    store = health.PostgresLibraryWatchHealthStore(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"}, connect=lambda _url: connection,
    )
    service = health.LibraryWatchHealthService(store)
    store.upsert = lambda _problem: (_ for _ in ()).throw(OSError("store unavailable"))
    with pytest.raises(OSError):
        service.record_event(health.LibraryEvent(health.LibraryEventKind.OVERFLOW, "destination", Path("C:/Music")))
    # Missing boundary must fail the regression, without relying on a missing import.
    guard = getattr(service, "publication_guard", lambda *_args: nullcontext())
    entered = False
    try:
        with guard(connection, ("source", "destination")):
            entered = True
    except RuntimeError:
        pass
    assert not entered, "a pending failed health write must prevent destructive publication"


def test_earlier_health_write_does_not_remove_later_failed_pending_event():
    health = _health_module()
    first_started = Event()
    release_first = Event()
    calls = 0

    class InterleavedStore:
        def upsert(self, _problem):
            nonlocal calls
            calls += 1
            if calls == 1:
                first_started.set()
                assert release_first.wait(2)
                return
            raise RuntimeError("second write failed")

        def load(self):
            return []

    service = health.LibraryWatchHealthService(InterleavedStore())
    event = health.LibraryEvent(
        health.LibraryEventKind.OVERFLOW,
        "main-root",
        Path("C:/Music"),
    )
    first = Thread(target=service.record_event, args=(event,))
    second_pending = Event()
    failures = []

    class ObservedPending(dict):
        def __setitem__(self, key, value):
            super().__setitem__(key, value)
            if first_started.is_set():
                second_pending.set()

    service._pending = ObservedPending()

    def record_second():
        try:
            service.record_event(event)
        except RuntimeError as error:
            failures.append(str(error))

    first.start()
    second = Thread(target=record_second)
    try:
        assert first_started.wait(2)
        second.start()
        assert second_pending.wait(2)
        assert not service.root_allows_destructive_reconciliation("main-root")
    finally:
        release_first.set()
        first.join(2)
        if second.ident is not None:
            second.join(2)

    assert not first.is_alive() and not second.is_alive()
    assert failures == ["second write failed"]
    assert [problem.root_id for problem in service.load_problems()] == ["main-root"]
    assert not service.root_allows_destructive_reconciliation("main-root")


def test_delayed_older_insertion_preserves_newer_failed_health_after_scan():
    from datetime import datetime, timedelta, timezone
    health = _health_module()
    captured, release = Event(), Event()
    older = datetime(2026, 9, 10, tzinfo=timezone.utc)
    newer = older + timedelta(seconds=20)
    failures = []
    calls = 0

    def now():
        nonlocal calls
        calls += 1
        if calls == 1:
            captured.set()
            assert release.wait(2)
            return older
        return newer

    connection = _HealthConnection()
    store = health.PostgresLibraryWatchHealthStore(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"}, connect=lambda _url: connection)
    original_upsert = store.upsert

    def upsert(problem):
        if problem.detected_at == newer.isoformat():
            raise OSError("newer write failed")
        original_upsert(problem)

    store.upsert = upsert
    service = health.LibraryWatchHealthService(store, now=now)
    event = health.LibraryEvent(health.LibraryEventKind.OVERFLOW, "main-root", Path("C:/Music"))

    def record_older():
        try:
            service.record_event(event)
        except BaseException as error:
            failures.append(error)

    worker = Thread(target=record_older)
    worker.start()
    try:
        assert captured.wait(2)
        with pytest.raises(OSError, match="newer write failed"):
            service.record_event(event)
    finally:
        release.set()
        worker.join(2)
    assert not worker.is_alive() and failures == []
    service.clear_after_scan(scan_mode="manual_full_rescan", observed_root_ids=["main-root"],
        scan_started_at=older + timedelta(seconds=10))
    assert [problem.detected_at for problem in service.load_problems()] == [newer.isoformat()]
    assert not service.root_allows_destructive_reconciliation("main-root")
    with pytest.raises(health.LibraryRootUnhealthyError):
        with service.publication_guard(connection, ["main-root"]):
            pytest.fail("newer failed warning must hold destructive publication")


def test_recovery_publication_guard_allows_warning_from_before_reconciliation():
    from datetime import datetime, timedelta, timezone

    health = _health_module()
    warning_at = datetime(2026, 9, 10, tzinfo=timezone.utc)
    connection = _HealthConnection()
    service = health.LibraryWatchHealthService(
        health.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _url: connection,
        ),
        now=lambda: warning_at,
    )
    service.record_event(
        health.LibraryEvent(
            health.LibraryEventKind.OVERFLOW,
            "main-root",
            Path("C:/Music"),
        )
    )

    guard = service.recovery_publication_guard(
        warning_at + timedelta(seconds=1)
    )
    entered = False
    with guard(connection, ["main-root"]):
        entered = True

    assert entered


@pytest.mark.parametrize(("kind", "publishes"), [("OVERFLOW", True), ("ROOT_UNAVAILABLE", False)])
def test_recovery_publication_guard_publishes_over_a_newer_overflow_only(kind, publishes):
    # sandbox2 2026-11-04: N: overflowed every ~27 min while its catch-up took
    # longer, so every catch-up was discarded and nothing ever published.
    from datetime import datetime, timedelta, timezone

    health = _health_module()
    reconciliation_started_at = datetime(2026, 9, 10, tzinfo=timezone.utc)
    connection = _HealthConnection()
    service = health.LibraryWatchHealthService(
        health.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _url: connection,
        ),
        now=lambda: reconciliation_started_at + timedelta(seconds=1),
    )
    service.record_event(
        health.LibraryEvent(
            getattr(health.LibraryEventKind, kind),
            "main-root",
            Path("C:/Music"),
        )
    )

    guard = service.recovery_publication_guard(reconciliation_started_at)
    if publishes:
        with guard(connection, ["main-root"]):
            pass
        service.clear_after_reconciliation(
            observed_root_ids=["main-root"], reconciliation_started_at=reconciliation_started_at,
        )
        assert [problem.state for problem in service.load_problems()] == ["overflow"], (
            "the newer overflow stays and schedules another catch-up"
        )
    else:
        with pytest.raises(health.LibraryRootUnhealthyError):
            with guard(connection, ["main-root"]):
                pytest.fail("a root that became unavailable must block recovery publication")


@pytest.mark.skipif(sys.platform != "win32", reason="ReadDirectoryChangesW filter")
def test_windows_watch_ignores_last_access_notifications():
    from watchdog.observers import winapi

    from music_app.services import library_watch

    library_watch._ignore_last_access_notifications()

    assert not winapi.WATCHDOG_FILE_NOTIFY_FLAGS & winapi.FILE_NOTIFY_CHANGE_LAST_ACCESS
    assert winapi.WATCHDOG_FILE_NOTIFY_FLAGS & winapi.FILE_NOTIFY_CHANGE_LAST_WRITE
    assert winapi.WATCHDOG_FILE_NOTIFY_FLAGS & winapi.FILE_NOTIFY_CHANGE_FILE_NAME


def test_reconciliation_clear_removes_older_warning_and_preserves_newer_warning():
    from datetime import datetime, timedelta, timezone

    health = _health_module()
    warning_at = datetime(2026, 9, 10, tzinfo=timezone.utc)
    reconciliation_started_at = warning_at + timedelta(seconds=1)
    current_time = warning_at
    connection = _HealthConnection()
    service = health.LibraryWatchHealthService(
        health.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _url: connection,
        ),
        now=lambda: current_time,
    )
    service.record_event(
        health.LibraryEvent(
            health.LibraryEventKind.OVERFLOW,
            "recovered-root",
            Path("C:/Music/Recovered"),
        )
    )
    service.record_event(
        health.LibraryEvent(
            health.LibraryEventKind.OVERFLOW,
            "concurrent-root",
            Path("C:/Music/Concurrent"),
        )
    )
    current_time = reconciliation_started_at + timedelta(seconds=1)
    service.record_event(
        health.LibraryEvent(
            health.LibraryEventKind.ROOT_UNAVAILABLE,
            "concurrent-root",
            Path("C:/Music/Concurrent"),
        )
    )

    assert service.clear_after_reconciliation(
        observed_root_ids=["recovered-root", "concurrent-root"],
        reconciliation_started_at=reconciliation_started_at,
    ) == 1
    assert [problem.root_id for problem in service.load_problems()] == [
        "concurrent-root"
    ]
    assert service.load_problems()[0].state == "root_unavailable"


@pytest.mark.parametrize("warning_kind", ["root_unavailable", "reconciliation_failed"])
def test_new_warning_after_recovery_is_preserved_with_the_same_clock_tick(warning_kind):
    from datetime import datetime, timezone
    from music_app.services.library_event_coordinator import CoordinatorProblem

    health = _health_module()
    connection = _HealthConnection()
    store = health.PostgresLibraryWatchHealthStore(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
        connect=lambda _url: connection,
    )
    tick = datetime(2026, 9, 10, tzinfo=timezone.utc)
    service = health.LibraryWatchHealthService(store, now=lambda: tick)
    service.record_event(health.LibraryEvent(health.LibraryEventKind.OVERFLOW, "main", Path("C:/Music")))
    assert service.clear_after_scan(scan_mode="manual_full_rescan", observed_root_ids=["main"]) == 1
    assert service.root_allows_destructive_reconciliation("main")

    if warning_kind == "root_unavailable":
        service.record_event(health.LibraryEvent(health.LibraryEventKind.ROOT_UNAVAILABLE, "main", Path("C:/Music")))
    else:
        service.record_problem(CoordinatorProblem("reconciliation_failed", "main"))

    assert not service.root_allows_destructive_reconciliation("main")
    [problem] = service.load_problems()
    assert (problem.state, problem.detected_at) == (warning_kind, tick.isoformat())
    with pytest.raises(health.LibraryRootUnhealthyError):
        with service.publication_guard(connection, ["main"]):
            pytest.fail("a new warning must block destructive publication")


@pytest.mark.parametrize("cutoff_offset_seconds", [0, 1], ids=["same-tick", "later-cutoff"])
@pytest.mark.parametrize("pause_at", ["before_pending", "before_persistence"])
@pytest.mark.parametrize("clear_fails", [False, True], ids=["recovered", "recovery-failed"])
def test_recovery_cutoff_rejects_delayed_old_records_only_after_success(pause_at, clear_fails, cutoff_offset_seconds):
    from datetime import datetime, timedelta, timezone
    from threading import Lock, current_thread
    health = _health_module()
    paused, release = Event(), Event()
    old = datetime(2026, 9, 10, tzinfo=timezone.utc)
    connection = _HealthConnection()
    store = health.PostgresLibraryWatchHealthStore(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"}, connect=lambda _url: connection)

    def now():
        if pause_at == "before_pending":
            paused.set()
            assert release.wait(2)
        return old

    service = health.LibraryWatchHealthService(store, now=now)

    class GatedPersistence:
        def __init__(self):
            self.lock = Lock()

        def __enter__(self):
            if pause_at == "before_persistence" and current_thread().name == "delayed-health":
                paused.set()
                assert release.wait(2)
            self.lock.acquire()

        def __exit__(self, *_args):
            self.lock.release()

    service._persistence_lock = GatedPersistence()
    if clear_fails:
        store.clear = lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("clear failed"))
    failures = []

    def record():
        try:
            service.record_event(health.LibraryEvent(health.LibraryEventKind.OVERFLOW, "main", Path("C:/Music")))
        except BaseException as error:
            failures.append(error)

    writer = Thread(target=record, name="delayed-health")
    writer.start()
    try:
        assert paused.wait(2)
        if clear_fails:
            with pytest.raises(OSError, match="clear failed"):
                service.clear_after_scan(scan_mode="manual_full_rescan", observed_root_ids=["main"],
                    scan_started_at=old + timedelta(seconds=cutoff_offset_seconds))
        else:
            service.clear_after_scan(scan_mode="manual_full_rescan", observed_root_ids=["main"],
                scan_started_at=old + timedelta(seconds=cutoff_offset_seconds))
    finally:
        release.set()
        writer.join(2)
    assert not writer.is_alive() and failures == []
    assert [problem.root_id for problem in service.load_problems()] == (["main"] if clear_fails else [])
    assert service.root_allows_destructive_reconciliation("main") is (not clear_fails)


def test_recovery_waits_for_inflight_health_write_then_clears_it():
    from datetime import datetime, timedelta, timezone
    from threading import Lock, current_thread
    health = _health_module()
    writing, release, recovery_waiting = Event(), Event(), Event()
    old = datetime(2026, 9, 10, tzinfo=timezone.utc)
    connection = _HealthConnection()
    store = health.PostgresLibraryWatchHealthStore(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"}, connect=lambda _url: connection)
    original_upsert = store.upsert

    def blocked_upsert(problem):
        writing.set()
        assert release.wait(2)
        original_upsert(problem)

    store.upsert = blocked_upsert
    service = health.LibraryWatchHealthService(store, now=lambda: old)

    class ObservedPersistence:
        def __init__(self):
            self.lock = Lock()

        def __enter__(self):
            if current_thread().name == "health-recovery":
                recovery_waiting.set()
            self.lock.acquire()

        def __exit__(self, *_args):
            self.lock.release()

    service._persistence_lock = ObservedPersistence()
    failures = []

    def invoke(action):
        try:
            action()
        except BaseException as error:
            failures.append(error)

    writer = Thread(target=invoke, args=(lambda: service.record_event(
        health.LibraryEvent(health.LibraryEventKind.OVERFLOW, "main", Path("C:/Music"))),))
    recovery = Thread(target=invoke, name="health-recovery", args=(lambda: service.clear_after_scan(
        scan_mode="manual_full_rescan", observed_root_ids=["main"], scan_started_at=old + timedelta(seconds=1)),))
    writer.start()
    try:
        assert writing.wait(2)
        recovery.start()
        assert recovery_waiting.wait(2)
        assert not service.root_allows_destructive_reconciliation("main")
    finally:
        release.set()
        writer.join(2)
        if recovery.ident is not None:
            recovery.join(2)
    assert not writer.is_alive() and not recovery.is_alive() and failures == []
    assert service.load_problems() == []
    assert service.root_allows_destructive_reconciliation("main")


class _Rows:
    def __init__(self, rows):
        self._rows = list(rows)

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _HealthConnection:
    def __init__(self):
        self.problems: dict[str, dict[str, object]] = {}
        self.executed: list[tuple[str, dict[str, object]]] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql, params=None):
        normalized = " ".join(str(sql).split()).casefold()
        received = dict(params or {})
        self.executed.append((normalized, received))
        if "watch_health_upsert" in normalized:
            self.problems[str(received["root_id"])] = {
                "state": str(received["state"]),
                "detected_at": str(received["detected_at_text"]),
            }
            for key in ("event_id", "observed_at"):
                if key in received:
                    self.problems[str(received["root_id"])][key] = received[key]
            return _Rows([])
        if "watch_health_clear" in normalized:
            detected_before = str(received.get("detected_before") or "")
            for root_id in received["root_ids"]:
                problem = self.problems.get(str(root_id))
                if problem is None:
                    continue
                if detected_before and str(problem.get("observed_at") or problem["detected_at"]) > detected_before:
                    continue
                self.problems.pop(str(root_id), None)
            return _Rows([])
        if "watch_health_load" in normalized:
            return _Rows([{"library_watch_health": dict(self.problems)}])
        raise AssertionError(f"Unexpected health SQL: {normalized}")


def test_recovered_same_clock_warning_has_a_new_durable_dismissal_token():
    from datetime import datetime, timezone
    from music_app.services.library_warning_dismissals import warning_token

    health = _health_module()
    connection = _HealthConnection()
    tick = datetime(2026, 9, 10, tzinfo=timezone.utc)

    def new_service():
        return health.LibraryWatchHealthService(
            health.PostgresLibraryWatchHealthStore(
                {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
                connect=lambda _url: connection,
            ), now=lambda: tick,
        )

    def token(service):
        from music_app.services.allowed_actions import AllowedActions
        from music_app.services.view_payloads import project_library_watch_health
        return warning_token(project_library_watch_health(service.load_problems(), AllowedActions(())))

    service = new_service()
    event = health.LibraryEvent(health.LibraryEventKind.OVERFLOW, "main", Path("C:/Music"))
    service.record_event(event)
    from uuid import UUID
    first_event_id = connection.problems["main"]["event_id"]
    assert str(UUID(first_event_id)) == first_event_id
    acknowledged_token = token(service)
    assert token(new_service()) == acknowledged_token, "reload must preserve an existing acknowledgement identity"
    assert service.clear_after_scan(scan_mode="manual_full_rescan", observed_root_ids=["main"]) == 1
    service.record_event(event)
    assert connection.problems["main"]["event_id"] != first_event_id
    repeated_token = token(service)
    assert repeated_token != acknowledged_token, "a distinct same-clock warning must resurface after acknowledgement"
    assert token(new_service()) == repeated_token, "the replacement identity must survive a fresh repository/service"


def _clocked_service(connection, clock):
    health = _health_module()
    return health.LibraryWatchHealthService(
        health.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _url: connection,
        ),
        now=lambda: clock[0],
    )


def _dismissal_token(service):
    from music_app.services.allowed_actions import AllowedActions
    from music_app.services.library_warning_dismissals import warning_token
    from music_app.services.view_payloads import project_library_watch_health

    return warning_token(project_library_watch_health(service.load_problems(), AllowedActions(())))


def test_the_same_problem_recorded_again_keeps_its_identity_so_a_dismissal_stays():
    # FTC-SETTINGS-I01 (run 49982287889): a second failed catch-up of the same unavailable root minted a new
    # identity, so the warning the user had just dismissed came back for a problem that never changed.
    from datetime import datetime, timedelta, timezone

    health = _health_module()
    connection = _HealthConnection()
    clock = [datetime(2026, 12, 17, tzinfo=timezone.utc)]
    service = _clocked_service(connection, clock)
    service.record_problem(type("Problem", (), {"code": "root_unavailable", "root_id": "main-2"})())
    first = dict(connection.problems["main-2"])
    dismissed = _dismissal_token(service)
    for seconds in (0, 1, 30):
        clock[0] += timedelta(seconds=seconds)
        service.record_problem(type("Problem", (), {"code": "root_unavailable", "root_id": "main-2"})())
        assert (connection.problems["main-2"]["detected_at"], connection.problems["main-2"]["event_id"]) == (
            first["detected_at"], first["event_id"],
        )
        assert _dismissal_token(service) == dismissed
        assert _dismissal_token(_clocked_service(connection, clock)) == dismissed
    [problem] = service.load_problems()
    assert problem.observed_at == clock[0].isoformat(), "the repeat is still the latest time the problem was seen"
    service.record_event(health.LibraryEvent(health.LibraryEventKind.OVERFLOW, "main-2", Path("C:/Music")))
    assert connection.problems["main-2"]["event_id"] != first["event_id"]
    assert _dismissal_token(service) != dismissed, "a changed problem is a new warning"


def test_a_problem_that_recovers_and_fails_again_is_a_new_warning():
    from datetime import datetime, timedelta, timezone

    connection = _HealthConnection()
    clock = [datetime(2026, 12, 17, tzinfo=timezone.utc)]
    service = _clocked_service(connection, clock)
    unavailable = type("Problem", (), {"code": "root_unavailable", "root_id": "main-2"})()
    service.record_problem(unavailable)
    dismissed = _dismissal_token(service)
    clock[0] += timedelta(seconds=1)
    assert service.clear_after_reconciliation(observed_root_ids=["main-2"], reconciliation_started_at=clock[0]) == 1
    clock[0] += timedelta(seconds=1)
    service.record_problem(unavailable)
    assert connection.problems["main-2"]["detected_at"] == clock[0].isoformat()
    assert _dismissal_token(service) != dismissed


def test_a_recovery_older_than_the_latest_repeat_neither_clears_nor_publishes_over_it():
    # The identity stays from the first failure, but recovery cut-offs still read the latest time it was seen.
    from datetime import datetime, timedelta, timezone

    health = _health_module()
    connection = _HealthConnection()
    first_at = datetime(2026, 12, 17, tzinfo=timezone.utc)
    clock = [first_at]
    service = _clocked_service(connection, clock)
    unavailable = type("Problem", (), {"code": "root_unavailable", "root_id": "main-2"})()
    service.record_problem(unavailable)
    recovery_started_at = first_at + timedelta(seconds=1)
    clock[0] = first_at + timedelta(seconds=2)
    service.record_problem(unavailable)
    assert connection.problems["main-2"]["detected_at"] == first_at.isoformat()
    with pytest.raises(health.LibraryRootUnhealthyError):
        with service.recovery_publication_guard(recovery_started_at)(connection, ["main-2"]):
            pass
    assert service.clear_after_reconciliation(
        observed_root_ids=["main-2"], reconciliation_started_at=recovery_started_at,
    ) == 0
    assert [problem.root_id for problem in service.load_problems()] == ["main-2"]


def test_legacy_health_without_event_identity_remains_readable_and_stable():
    from music_app.services.library_warning_dismissals import warning_token

    health = _health_module()
    connection = _HealthConnection()
    connection.problems["legacy-root"] = {"state": "overflow", "detected_at": "2026-09-10T00:00:00+00:00"}
    tokens = []
    for _ in range(2):
        store = health.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _url: connection,
        )
        [problem] = store.load()
        assert (problem.root_id, problem.state, problem.detected_at) == (
            "legacy-root", "overflow", "2026-09-10T00:00:00+00:00",
        )
        tokens.append(warning_token({"state": "warning", "problems": [problem.as_public_dict()]}))
    assert tokens == ["7e6f8fac103a94d5ab7e07922ed27a4f7405502bd337563fdc4ed3374be6584c"] * 2


def test_overflow_and_disconnect_persist_one_problem_for_the_same_root():
    module = _health_module()
    connection = _HealthConnection()
    store = module.PostgresLibraryWatchHealthStore(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
        connect=lambda _database_url: connection,
    )
    service = module.LibraryWatchHealthService(store)

    service.record_event(
        module.LibraryEvent(
            module.LibraryEventKind.OVERFLOW,
            "main-root",
            Path("C:/Private Music/Artist/Album/01.flac"),
            observed_at=1_725_000_000.0,
        )
    )
    service.record_event(
        module.LibraryEvent(
            module.LibraryEventKind.ROOT_UNAVAILABLE,
            "main-root",
            Path("C:/Private Music"),
            observed_at=1_725_000_100.0,
        )
    )

    problems = service.load_problems()
    assert len(problems) == 1
    assert problems[0].root_id == "main-root"
    assert problems[0].state == "root_unavailable"
    assert problems[0].message == "Some library changes may have been missed."
    assert service.root_allows_destructive_reconciliation("main-root") is False
    assert "Private Music" not in json.dumps(problems[0].as_public_dict())


def test_non_health_events_do_not_create_operational_problems():
    module = _health_module()
    connection = _HealthConnection()
    service = module.LibraryWatchHealthService(
        module.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _database_url: connection,
        )
    )

    recorded = service.record_event(
        module.LibraryEvent(
            module.LibraryEventKind.MODIFIED,
            "main-root",
            Path("C:/Private Music/Artist/Album/01.flac"),
            observed_at=1_725_000_000.0,
        )
    )

    assert recorded is False
    assert service.load_problems() == []


def test_successful_manual_full_scan_clears_only_observed_recovered_roots():
    module = _health_module()
    connection = _HealthConnection()
    service = module.LibraryWatchHealthService(
        module.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _database_url: connection,
        )
    )
    for root_id in ("main-root", "archive-root"):
        service.record_event(
            module.LibraryEvent(
                module.LibraryEventKind.ROOT_UNAVAILABLE,
                root_id,
                Path(f"C:/Private/{root_id}"),
                observed_at=1_725_000_000.0,
            )
        )

    assert service.clear_after_scan(
        scan_mode="background",
        observed_root_ids={"main-root"},
    ) == 0
    assert service.clear_after_scan(
        scan_mode="manual_full_rescan",
        observed_root_ids={"main-root"},
    ) == 1

    remaining = service.load_problems()
    assert [problem.root_id for problem in remaining] == ["archive-root"]
    assert service.root_allows_destructive_reconciliation("main-root") is True
    assert service.root_allows_destructive_reconciliation("archive-root") is False
    clear_params = next(
        params
        for sql, params in connection.executed
        if "watch_health_clear" in sql
    )
    assert clear_params["root_ids"] == ["main-root"]


def test_exhausted_stable_write_persists_warning_and_blocks_destructive_work_until_full_scan(
    tmp_path,
):
    from music_app.services.allowed_actions import AllowedActions
    from music_app.services.library_event_coordinator import LibraryEventCoordinator
    from music_app.services.library_reconciliation import LibraryEvent, LibraryEventKind
    from music_app.services.view_payloads import project_library_watch_health

    module = _health_module()
    connection = _HealthConnection()
    service = module.LibraryWatchHealthService(
        module.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _database_url: connection,
        )
    )
    coordinator = LibraryEventCoordinator(
        emit_request=lambda _request: None,
        emit_problem=service.record_problem,
        stat_path=lambda _path: (_ for _ in ()).throw(PermissionError("busy")),
        wait=lambda _seconds: None,
        max_stable_attempts=2,
    )

    coordinator.accept(
        LibraryEvent(
            LibraryEventKind.CREATED,
            "main-root",
            tmp_path / "Artist" / "Album" / "01.flac",
        )
    )
    coordinator.flush()

    [problem] = service.load_problems()
    assert problem.root_id == "main-root"
    assert problem.state == "stable_write_unavailable"
    projected = project_library_watch_health(
        [problem],
        AllowedActions(("library.refresh",)),
    )
    assert projected["state"] == "warning"
    assert projected["problems"][0]["message"] == (
        "Some library changes may have been missed."
    )
    assert projected["problems"][0]["allowed_actions"] == {
        "library.refresh": True
    }
    assert service.root_allows_destructive_reconciliation("main-root") is False

    assert service.clear_after_scan(
        scan_mode="background",
        observed_root_ids={"main-root"},
    ) == 0
    assert service.root_allows_destructive_reconciliation("main-root") is False

    assert service.clear_after_scan(
        scan_mode="manual_full_rescan",
        observed_root_ids={"main-root"},
    ) == 1
    assert service.load_problems() == []
    assert service.root_allows_destructive_reconciliation("main-root") is True


def test_reconciliation_failure_persists_path_free_warning_until_manual_full_scan():
    from music_app.services.allowed_actions import AllowedActions
    from music_app.services.library_event_coordinator import CoordinatorProblem
    from music_app.services.view_payloads import project_library_watch_health

    module = _health_module()
    connection = _HealthConnection()
    service = module.LibraryWatchHealthService(
        module.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _database_url: connection,
        )
    )

    assert service.record_problem(
        CoordinatorProblem("reconciliation_failed", "main-root")
    ) is True

    [problem] = service.load_problems()
    assert problem.root_id == "main-root"
    assert problem.state == "reconciliation_failed"
    assert service.root_allows_destructive_reconciliation("main-root") is False
    projected = project_library_watch_health(
        [problem],
        AllowedActions(("library.refresh",)),
    )
    assert projected == {
        "state": "warning",
        "problems": [
            {
                "state": "reconciliation_failed",
                "root_key": module.opaque_root_key("main-root"),
                "detected_at": problem.detected_at,
                "event_id": problem.event_id,
                "message": "Some library changes may have been missed.",
                "allowed_actions": {"library.refresh": True},
            }
        ],
    }
    assert "main-root" not in json.dumps(projected)

    assert service.clear_after_scan(
        scan_mode="background",
        observed_root_ids={"main-root"},
    ) == 0
    assert service.root_allows_destructive_reconciliation("main-root") is False
    assert service.clear_after_scan(
        scan_mode="manual_full_rescan",
        observed_root_ids={"main-root"},
    ) == 1
    assert service.load_problems() == []
    assert service.root_allows_destructive_reconciliation("main-root") is True


def test_reconciliation_admission_overflow_blocks_destructive_work_until_manual_full_scan():
    from music_app.services.library_event_coordinator import CoordinatorProblem

    module = _health_module()
    connection = _HealthConnection()
    service = module.LibraryWatchHealthService(
        module.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _database_url: connection,
        )
    )

    assert service.record_problem(CoordinatorProblem("overflow", "main-root")) is True
    [problem] = service.load_problems()
    assert problem.root_id == "main-root"
    assert problem.state == "overflow"
    assert service.root_allows_destructive_reconciliation("main-root") is False

    assert service.clear_after_scan(
        scan_mode="manual_full_rescan",
        observed_root_ids={"main-root"},
    ) == 1
    assert service.root_allows_destructive_reconciliation("main-root") is True


@pytest.mark.parametrize("reconciliation_health", ["stable_write_unavailable", "healthy", "cancelled", None])
def test_app_wires_coordinator_and_reconciliation_problems_to_persistent_watcher_health(
    monkeypatch, tmp_path, reconciliation_health,
):
    from types import SimpleNamespace
    from music_app.services import library_watch_host
    from music_app import create_asgi_app
    from music_app.services import (
        lastfm_retry,
        exception_overrides,
        library_event_coordinator,
        library_reconciliation,
        library_roots,
        library_watch_health,
        runtime_shutdown,
        scan_cache_persistence,
        state,
        targeted_library_reconciliation,
    )

    callbacks = {}
    recorded = []
    reconciled = []
    watcher_cover_refreshes = []
    recovery_calls = []

    class HealthService:
        def __init__(self, _store):
            self._unhealthy_roots = {"main-root", "removed-root"}

        def load_problems(self):
            return [SimpleNamespace(root_id=root_id) for root_id in self._unhealthy_roots]

        def record_event(self, event):
            recovery_calls.append(("event", event.root_id))
            self._unhealthy_roots.add(event.root_id)
            return True

        def recovery_publication_guard(self, started_at):
            assert started_at
            return self.publication_guard

        def clear_after_reconciliation(self, *, observed_root_ids, reconciliation_started_at):
            assert reconciliation_started_at
            recovery_calls.append(("clear", observed_root_ids))
            self._unhealthy_roots.difference_update(observed_root_ids)

        def record_problem(self, problem):
            recorded.append(problem)
            self._unhealthy_roots.add(problem.root_id)
            return True

        def root_allows_destructive_reconciliation(self, root_id):
            return root_id not in self._unhealthy_roots

        def publication_guard(self, _connection, _root_ids):
            from contextlib import nullcontext
            return nullcontext()

    class CompletedFuture:
        def __init__(self, result=None, error=None):
            self._result = result
            self._error = error

        def result(self):
            if self._error is not None:
                raise self._error
            return self._result

        def add_done_callback(self, callback):
            callback(self)

    class InlineExecutor:
        def submit(self, function, *args):
            if args[0].root_id == "overflow-source":
                return None
            try:
                return CompletedFuture(result=function(*args))
            except Exception as exc:
                return CompletedFuture(error=exc)

        def shutdown(self, **_kwargs):
            return None

    class CapturingCoordinator:
        def __init__(self, **kwargs):
            callbacks.update(kwargs)

        def accept(self, _event):
            return True

        def stop(self):
            return True

    class WatchService:
        def __init__(self, _source, _emit_event):
            pass

        def start(self):
            return True

        def stop(self):
            return True

        def replace_roots(self, _roots):
            if any(root.get("id") == "attach-failed" for root in _roots):
                raise OSError("watch attachment unavailable")
            return None

    class TargetedReconciler:
        def __init__(self, *_args, **kwargs):
            self.after_commit = kwargs["after_commit"]

        def reconcile(
            self, request, *, root_healthy, publication_guard=None, reuse_unchanged_entries=False,
            publish_only_changes=False, interrupted=None,
        ):
            if publication_guard is not None:
                assert root_healthy
                assert reuse_unchanged_entries, "catch-ups skip unchanged files like a full scan"
                assert publish_only_changes, "catch-ups publish only the albums that changed"
                assert interrupted() is False, "catch-ups yield to a running full scan (fe89d9a7f)"
                assert request.paths == request.deleted_subtrees == frozenset({tmp_path})
                recovery_calls.append(("recover", request.root_id))
                return SimpleNamespace(health="healthy")
            if request.root_id == "offline-root":
                # An unreadable root's albums are marked missing as unreachable (015ee71f0).
                assert request.paths == frozenset()
                assert request.deleted_subtrees == frozenset({tmp_path / "disconnected"})
            if request.root_id == "failed-root":
                raise RuntimeError("database temporarily unavailable")
            reconciled.append((request.root_id, root_healthy))
            if request.root_id == "sampling-source":
                return SimpleNamespace(health=reconciliation_health)
            if request.root_id == "healthy-source":
                result = SimpleNamespace(
                    revision=12,
                    affected_album_keys=("artist::new album",),
                    active_track_paths=(
                        "C:/Existing Album/01.flac",
                        "C:/Destination/01.flac",
                    ),
                    new_track_paths=("C:/Destination/01.flac",),
                    paths_complete=True,  # a watcher pass names every path it changed (93f3dd072)
                    health="healthy",
                )
                self.after_commit(result)
                return result
            return root_healthy

        def replace_roots(self, _roots):
            return None

        def stop(self):
            return None

    class ScanCacheRepository:
        backend = "postgres"

    monkeypatch.setattr(
        library_watch_health,
        "LibraryWatchHealthService",
        HealthService,
    )
    monkeypatch.setattr(
        library_event_coordinator,
        "LibraryEventCoordinator",
        CapturingCoordinator,
    )
    monkeypatch.setattr(library_reconciliation, "LibraryWatchService", WatchService)
    monkeypatch.setattr(
        library_reconciliation,
        "WatchdogLibraryEventSource",
        lambda _roots: object(),
    )
    monkeypatch.setattr(
        targeted_library_reconciliation,
        "TargetedLibraryReconciler",
        TargetedReconciler,
    )
    monkeypatch.setattr(
        library_roots,
        "get_library_roots",
        lambda _config: (
            {"id": "main-root", "path": str(tmp_path)},
            {"id": "offline-root", "path": str(tmp_path / "disconnected")},
        ),
    )
    monkeypatch.setattr(
        scan_cache_persistence,
        "select_scan_cache_adapter",
        lambda _config: ScanCacheRepository(),
    )
    monkeypatch.setattr(
        exception_overrides,
        "load_exception_overrides",
        lambda _config: {},
    )
    monkeypatch.setattr(
        state,
        "hydrate_runtime_library_state_on_startup",
        lambda _runtime: True,
    )
    monkeypatch.setattr(
        state,
        "ensure_runtime_relation_projection_ready",
        lambda _runtime: None,
    )
    monkeypatch.setattr(
        state,
        "queue_watcher_cover_refresh_for_track_paths_for_state",
        lambda _library_state,
        _config,
        _logger,
        track_paths,
        *,
        affected_album_keys: watcher_cover_refreshes.append(
            (set(track_paths), set(affected_album_keys))
        ),
    )
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(lastfm_retry, "stop_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(
        runtime_shutdown,
        "request_runtime_shutdown",
        lambda _runtime: True,
    )
    monkeypatch.setattr(
        runtime_shutdown,
        "create_daemon_executor",
        lambda **_kwargs: InlineExecutor(),
    )
    monkeypatch.setattr(
        library_watch_host,
        "BoundedExecutorAdmission",
        lambda executor, **_kwargs: executor,
    )

    app = create_asgi_app()

    async def stop_inventory():
        return None

    # The cover inventory is Postgres-backed and is not the health wiring under test.
    app.state.local_cover_inventory = SimpleNamespace(
        start=lambda: None,
        stop=stop_inventory,
        invalidate_paths=lambda _paths, **_options: None,
        note_foreground_activity=lambda: None,
    )
    problem = library_event_coordinator.CoordinatorProblem(
        "stable_write_unavailable",
        "main-root",
    )
    destination_problem = library_event_coordinator.CoordinatorProblem(
        "stable_write_unavailable",
        "destination-root",
    )

    async def exercise_problem_callback():
        async with app.router.lifespan_context(app):
            assert recovery_calls == [
                ("recover", "main-root"), ("clear", frozenset({"main-root"})),
            ]
            from music_app.services.library_watch import LibraryEvent, LibraryEventKind
            callbacks["emit_health_event"](LibraryEvent(
                kind=LibraryEventKind.OVERFLOW, root_id="main-root", path=tmp_path,
            ))
            assert recovery_calls[-3:] == [
                ("event", "main-root"), ("recover", "main-root"),
                ("clear", frozenset({"main-root"})),
            ]
            before_recovery = list(recovery_calls)
            callbacks["emit_health_event"](LibraryEvent(
                kind=LibraryEventKind.ROOT_UNAVAILABLE,
                root_id="offline-root", path=tmp_path / "disconnected",
            ))
            assert recovery_calls == [*before_recovery, ("event", "offline-root")]
            assert recorded[-1].root_id == "offline-root"
            assert recorded[-1].code == "root_unavailable"
            with pytest.raises(OSError):
                app.state.replace_library_watch_roots([{"id": "attach-failed", "path": "C:/Unattached"}])
            assert recorded[-1].root_id == "attach-failed"
            assert recorded[-1].code == "reconciliation_failed"
            recorded.clear()
            callbacks["emit_problem"](problem)
            callbacks["emit_problem"](destination_problem)
            callbacks["emit_request"](
                library_event_coordinator.TargetedReconciliationRequest(
                    root_id="main-root"
                )
            )
            callbacks["emit_request"](
                library_event_coordinator.TargetedReconciliationRequest(
                    root_id="healthy-source",
                    moves=(
                        library_event_coordinator.TargetedMove(
                            source=Path("C:/Source/replacement.tmp"),
                            destination=Path("C:/Destination/01.flac"),
                            source_root_id="healthy-source",
                            destination_root_id="destination-root",
                        ),
                    ),
                )
            )
            callbacks["emit_request"](
                library_event_coordinator.TargetedReconciliationRequest(
                    root_id="failed-root",
                    moves=(
                        library_event_coordinator.TargetedMove(
                            source=Path("C:/Failed/replacement.tmp"),
                            destination=Path("C:/Failed Destination/01.flac"),
                            source_root_id="failed-root",
                            destination_root_id="failed-destination-root",
                        ),
                    ),
                )
            )
            callbacks["emit_request"](
                library_event_coordinator.TargetedReconciliationRequest(
                    root_id="overflow-source",
                    moves=(
                        library_event_coordinator.TargetedMove(
                            source=Path("C:/Overflow/replacement.tmp"),
                            destination=Path("C:/Overflow Destination/01.flac"),
                            source_root_id="overflow-source",
                            destination_root_id="overflow-destination-root",
                        ),
                    ),
                )
            )
            callbacks["emit_request"](
                library_event_coordinator.TargetedReconciliationRequest(
                    root_id="sampling-source",
                    moves=(library_event_coordinator.TargetedMove(
                        source=Path("C:/Sampling Source/01.flac"),
                        destination=Path("C:/Sampling Destination/01.flac"),
                        source_root_id="sampling-source",
                        destination_root_id="sampling-destination",
                    ),),
                )
            )
            callbacks["emit_request"](
                library_event_coordinator.TargetedReconciliationRequest(
                    root_id="sampling-destination",
                )
            )

    asyncio.run(exercise_problem_callback())

    assert recorded[0] == problem
    assert watcher_cover_refreshes == [
        (
            {"C:/Destination/01.flac"},
            {"artist::new album"},
        )
    ]
    assert reconciled == [
        ("offline-root", True),
        ("main-root", False),
        ("healthy-source", False),
        ("sampling-source", True),
        ("sampling-destination", reconciliation_health != "stable_write_unavailable"),
    ]
    assert {
        item.root_id for item in recorded
        if item.root_id.startswith("sampling-") and item.code == "stable_write_unavailable"
    } == (
        {"sampling-source", "sampling-destination"}
        if reconciliation_health == "stable_write_unavailable" else set()
    )
    assert any(
        item.root_id == "failed-root" and item.code == "reconciliation_failed"
        for item in recorded
    )
    assert any(
        item.root_id == "failed-destination-root"
        and item.code == "reconciliation_failed"
        for item in recorded
    )
    assert {
        item.root_id
        for item in recorded
        if item.code == "overflow"
    } == {"overflow-source", "overflow-destination-root"}


def test_manual_recovery_does_not_clear_health_detected_after_scan_started():
    module = _health_module()
    connection = _HealthConnection()
    service = module.LibraryWatchHealthService(
        module.PostgresLibraryWatchHealthStore(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
            connect=lambda _database_url: connection,
        ),
        now=lambda: module.datetime.fromisoformat(
            "2026-09-04T12:00:10+00:00"
        ),
    )
    service.record_event(
        module.LibraryEvent(
            module.LibraryEventKind.OVERFLOW,
            "main-root",
            Path("C:/Private Music"),
        )
    )

    assert service.clear_after_scan(
        scan_mode="manual_full_rescan",
        observed_root_ids={"main-root"},
        scan_started_at="2026-09-04T12:00:00+00:00",
    ) == 0
    assert [problem.root_id for problem in service.load_problems()] == [
        "main-root"
    ]


def test_postgres_health_queries_use_library_metadata_without_path_columns():
    module = _health_module()
    sql = " ".join(
        (
            module._UPSERT_LIBRARY_WATCH_HEALTH_SQL,
            module._LOAD_LIBRARY_WATCH_HEALTH_SQL,
            module._CLEAR_LIBRARY_WATCH_HEALTH_SQL,
        )
    ).casefold()

    assert "library.libraries" in sql
    assert "library_watch_health" in sql
    assert "metadata" in sql
    assert "private_path" not in sql
    assert "local_track_files" not in sql


def test_postgres_health_upsert_keeps_the_newest_detected_timestamp():
    module = _health_module()
    sql = " ".join(module._UPSERT_LIBRARY_WATCH_HEALTH_SQL.split()).casefold()

    # Newest wins by when the problem was last seen; a legacy entry without observed_at compares its detected_at.
    assert "#>> array['library_watch_health', %(root_id)s::text, 'detected_at']" in sql
    assert "#>> array['library_watch_health', %(root_id)s::text, 'observed_at'], '')," in sql
    assert ")::timestamptz <= %(observed_at)s::timestamptz" in sql


def test_problematic_files_endpoint_includes_path_free_operational_health_when_album_list_is_empty(
    monkeypatch,
):
    from music_app import create_asgi_app
    from music_app.routes import api_read_asgi_routes
    from music_app.services.allowed_actions import AllowedActions

    class FakeHealthService:
        def load_problems(self):
            return [
                {
                    "root_id": "C:/Private Music/Main Library",
                    "state": "overflow",
                    "detected_at": "2026-09-04T12:00:00+00:00",
                }
            ]

    class EmptyPostgresLibrary:
        """The Postgres library with no problematic album: the list route's only source (audit 2026-12-09 L20)."""

        def __init__(self, _config):
            pass

        def build_problematic_files_page(self, **_page):
            return {"count": 0, "items": [], "initial_detail": None}

    app = create_asgi_app()
    app.state.library_watch_health_service = FakeHealthService()
    monkeypatch.setattr(
        api_read_asgi_routes,
        "select_runtime_persistence_adapter",
        lambda *_args, **_kwargs: type(
            "Selection", (), {"effective_backend": "postgres"}
        )(),
    )
    monkeypatch.setattr(api_read_asgi_routes, "PostgresLibraryBrowseRepository", EmptyPostgresLibrary)
    monkeypatch.setattr(api_read_asgi_routes, "load_problematic_artist_items", lambda _request, **_page: [])
    monkeypatch.setattr(
        api_read_asgi_routes,
        "allowed_actions_for_request",
        lambda _request, _actions: AllowedActions(("library.refresh",)),
    )

    status, _headers, body = run_asgi_request(
        app,
        "GET",
        "/utilities/problematic-files",
    )

    payload = decode_json(body)
    assert status == 200
    assert payload["items"] == []
    assert payload["operational_count"] == 1
    assert payload["operational_items"][0]["message"] == (
        "Some library changes may have been missed."
    )
    assert payload["operational_items"][0]["allowed_actions"] == {
        "library.refresh": True
    }
    assert "Private Music" not in json.dumps(payload)


def test_manual_recovery_clears_observed_health_and_reattaches_current_roots():
    from music_app.services.library_watch_host import recover_library_watch_after_manual_scan as _recover_library_watch_after_manual_scan

    calls = []

    class Health:
        def clear_after_scan(
            self,
            *,
            scan_mode,
            scan_started_at,
            observed_root_ids,
        ):
            calls.append(
                (
                    "clear",
                    scan_mode,
                    scan_started_at,
                    set(observed_root_ids),
                )
            )
            return 1

    class Replaceable:
        def __init__(self, name):
            self.name = name

        def replace_roots(self, roots):
            calls.append((self.name, tuple(roots)))

    roots = (
        {"id": "main-root", "path": "C:/Music"},
        {"id": "archive-root", "path": "D:/Archive"},
    )

    cleared = _recover_library_watch_after_manual_scan(
        health_service=Health(),
        targeted_reconciler=Replaceable("reconciler"),
        watch_service=Replaceable("watcher"),
        root_definitions=roots,
        scan_mode="manual_full_rescan",
        scan_started_at="2026-09-04T11:59:00+00:00",
        observed_root_ids={"main-root"},
    )

    assert cleared == 1
    assert calls[0] == (
        "clear",
        "manual_full_rescan",
        "2026-09-04T11:59:00+00:00",
        {"main-root"},
    )
    assert calls[1] == ("reconciler", roots)
    assert calls[2] == ("watcher", roots)

@pytest.mark.parametrize("as_mapping", [False, True])
def test_public_health_projection_preserves_same_clock_event_identity(as_mapping):
    from music_app.services.allowed_actions import AllowedActions
    from music_app.services.library_warning_dismissals import warning_token
    from music_app.services.view_payloads import project_library_watch_health

    health = _health_module()
    tokens = []
    for event_id in ("52bbe3c4-cdd0-42cc-a742-a4c1d722fb1f", "ae42b32c-ad81-4059-ba51-ea6e9d6684ad"):
        fields = {"root_id": "C:/Private Music/Main", "state": "overflow",
                  "detected_at": "2026-09-10T00:00:00+00:00", "event_id": event_id}
        problem = fields if as_mapping else health.LibraryWatchHealthProblem(**fields)
        projected = project_library_watch_health([problem], AllowedActions(()))
        assert projected["problems"][0]["event_id"] == event_id
        assert projected["problems"][0]["allowed_actions"] == {}
        assert "Private Music" not in json.dumps(projected)
        tokens.append(warning_token(projected))
    assert tokens[0] != tokens[1]


def test_a_forced_full_scan_clears_the_roots_it_observed():
    health = _health_module()
    connection = _HealthConnection()
    store = health.PostgresLibraryWatchHealthStore(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"},
        connect=lambda _url: connection,
    )
    service = health.LibraryWatchHealthService(store)
    service.record_event(health.LibraryEvent(health.LibraryEventKind.OVERFLOW, "main", Path("C:/Music")))
    assert service.clear_after_scan(scan_mode="background", observed_root_ids=["main"]) == 0
    assert service.clear_after_scan(scan_mode=health.FORCED_FULL_SCAN_MODE, observed_root_ids=["main"]) == 1
    assert service.root_allows_destructive_reconciliation("main")


def _held_recovery_publication(service, connection, root_id):
    """Holds a recovery publication open in its own thread until `release` is set, as a whole-root catch-up does."""
    from datetime import datetime, timedelta, timezone

    entered, release = Event(), Event()

    def publish():
        guard = service.recovery_publication_guard(datetime.now(timezone.utc) + timedelta(seconds=1))
        with guard(connection, [root_id]):
            entered.set()
            release.wait(10)

    publisher = Thread(target=publish, daemon=True)
    publisher.start()
    assert entered.wait(5), "the recovery publication did not start"
    return publisher, release


def _health_service():
    health = _health_module()
    connection = _HealthConnection()
    store = health.PostgresLibraryWatchHealthStore(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://health-test"}, connect=lambda _url: connection,
    )
    return health, connection, health.LibraryWatchHealthService(store)


def test_status_reads_watcher_health_while_a_recovery_publication_runs():
    # FTC-LIBROOTS-027 (run 51353201199): /status waited 5-16 s for a whole-root catch-up, since its health read took
    # the lock the publication holds. Status only observes: it reads the health a publication has not changed.
    health, connection, service = _health_service()
    service.record_event(health.LibraryEvent(health.LibraryEventKind.OVERFLOW, "other-root", Path("C:/Other")))
    publisher, release = _held_recovery_publication(service, connection, "main-root")
    read = {}
    reader = Thread(target=lambda: read.setdefault("problems", service.load_problems()), daemon=True)
    reader.start()
    reader.join(2)
    release.set()
    publisher.join(5)
    assert not reader.is_alive(), "the health read waited for the publication"
    assert [problem.root_id for problem in read["problems"]] == ["other-root"]


def test_status_sees_a_warning_persisted_between_its_two_reads():
    # The health read takes the pending warnings, then the stored ones: a warning a writer upserts and pops between
    # the two reads is in one of them (read the other way round, it was in neither).
    health = _health_module()
    warning = health.LibraryWatchHealthProblem(
        root_id="main-root", state="overflow", detected_at="2026-12-23T00:00:00+00:00", event_id="warning",
        observed_at="2026-12-23T00:00:00+00:00",
    )

    class PersistingDuringTheRead:
        rows: list = []

        def load(self):
            stored = list(self.rows)
            self.rows.append(service._pending.pop("main-root"))  # the writer persists it while the store is read
            return stored

    service = health.LibraryWatchHealthService(PersistingDuringTheRead())
    service._pending["main-root"] = warning
    assert service.load_problems() == [warning]

def test_a_warning_recorded_during_a_publication_still_lands_after_it():
    # Unchanged by the status read: a warning arriving mid-publication waits for it to end, so the publication's
    # decision and its commit see the same health (it is recorded, and refuses the next publication, after that).
    health, connection, service = _health_service()
    publisher, release = _held_recovery_publication(service, connection, "main-root")
    recorder = Thread(
        target=lambda: service.record_event(
            health.LibraryEvent(health.LibraryEventKind.OVERFLOW, "main-root", Path("C:/Music"))),
        daemon=True,
    )
    recorder.start()
    recorder.join(0.3)
    assert recorder.is_alive(), "the warning was recorded inside the publication"
    assert service.load_problems() == []
    release.set()
    publisher.join(5)
    recorder.join(5)
    assert [problem.root_id for problem in service.load_problems()] == ["main-root"]
    assert service.root_allows_destructive_reconciliation("main-root") is False
