from __future__ import annotations

import asyncio
from concurrent.futures.thread import _threads_queues
import threading
from pathlib import Path

import pytest

from music_app.services import runtime_shutdown


class RuntimeShutdownApp:
    def __init__(self) -> None:
        self.library_state: dict[str, object] = {}

    def app_context(self):
        raise AssertionError("runtime shutdown must not enter Flask app_context")


@pytest.fixture
def runtime_carrier() -> RuntimeShutdownApp:
    return RuntimeShutdownApp()


@pytest.fixture(autouse=True)
def _stub_asgi_lifespan_persistence(monkeypatch):
    class _TargetedRepositoryStub:
        backend = "postgres"

    monkeypatch.setattr(
        "music_app.services.scan_cache_persistence.select_scan_cache_adapter",
        lambda _config: _TargetedRepositoryStub(),
    )
    monkeypatch.setattr(
        "music_app.services.library_roots.get_library_roots",
        lambda config: [{
            "id": "runtime-shutdown-root",
            "path": str(config["MUSIC_DIR"]),
            "layout_mode": "artist",
            "category": "main_library",
        }],
    )
    monkeypatch.setattr(
        "music_app.services.exception_overrides.load_exception_overrides",
        lambda _config: {},
    )


def test_runtime_shutdown_tests_do_not_use_flask_fixtures_or_app_context():
    source = Path(__file__).read_text(encoding="utf-8")

    forbidden = [
        "tests.py." + "flask_fixtures",
        "app." + "app_context(",
        "from " + "flask",
        "app." + "library_state",
    ]

    assert not [pattern for pattern in forbidden if pattern in source]


@pytest.mark.parametrize("failing_stage", [None, "watcher", "coordinator", "reconciler"])
def test_library_watch_shutdown_closes_a_plain_executor_without_waiting(failing_stage):
    # A startup that failed before the scheduler existed leaves only the bare executor.
    from contextlib import nullcontext
    from music_app.services.library_watch_host import stop_library_watch_runtime as _stop_library_watch_runtime

    calls: list[object] = []

    class Stoppable:
        def __init__(self, name: str) -> None:
            self.name = name

        def stop(self) -> None:
            calls.append(self.name)
            if self.name == failing_stage:
                raise RuntimeError(f"{self.name} failed")

    class Executor:
        def shutdown(self, *, wait: bool, cancel_futures: bool) -> None:
            calls.append(("executor", wait, cancel_futures))

    with pytest.raises(RuntimeError, match=f"{failing_stage} failed") if failing_stage else nullcontext():
        _stop_library_watch_runtime(
            watch_service=Stoppable("watcher"),
            event_coordinator=Stoppable("coordinator"),
            targeted_reconciler=Stoppable("reconciler"),
            targeted_executor=Executor(),
        )

    assert calls == [
        "watcher",
        "coordinator",
        "reconciler",
        ("executor", False, True),
    ]


def _scheduler_for_shutdown(scheduler_type, reconcile, problems):
    return scheduler_type(
        reconcile=reconcile,
        catch_up=lambda _root_ids: None,
        record_problem=problems.append,
        clear_recovered=lambda _root_ids: None,
    )


def test_library_watch_shutdown_lets_an_in_flight_reconciliation_finish_before_executors_close():
    """A reconciliation already publishing at shutdown records no false reconciliation_failed."""
    from music_app.services.library_watch_host import stop_library_watch_runtime as _stop_library_watch_runtime
    from music_app.services.library_event_coordinator import TargetedReconciliationRequest
    from music_app.services.targeted_reconciliation_scheduler import TargetedReconciliationScheduler

    reconciling = threading.Event()
    published = threading.Event()
    after_commit_ran = threading.Event()
    problems: list[object] = []
    shared_pool = runtime_shutdown.create_daemon_executor(
        max_workers=1,
        thread_name_prefix="albumhaven-test-after-commit",
    )

    def reconcile(_request) -> None:
        reconciling.set()
        assert published.wait(timeout=5)
        # The after-commit step queues follow-up work on a shared pool, as
        # problematic_index.queue_maintenance does.
        shared_pool.submit(after_commit_ran.set).result(timeout=5)

    class PublishingScheduler(TargetedReconciliationScheduler):
        def shutdown(self, **kwargs):
            if kwargs.get("wait"):
                # The publication finishes while the shutdown waits for it.
                published.set()
            return super().shutdown(**kwargs)

    scheduler = _scheduler_for_shutdown(PublishingScheduler, reconcile, problems)
    assert scheduler.submit(TargetedReconciliationRequest(root_id="shutdown-root"))
    assert reconciling.wait(timeout=5)

    _stop_library_watch_runtime(
        watch_service=None,
        event_coordinator=None,
        targeted_executor=scheduler,
    )
    # The later "runtime" stage closes the shared pools; a reconciliation that
    # outlived the watcher stop only publishes now.
    shared_pool.shutdown(wait=True)
    published.set()

    assert scheduler.wait_for_idle(timeout=5)
    assert problems == []
    assert after_commit_ran.is_set()


def test_library_watch_shutdown_logs_when_a_reconciliation_outlasts_its_bound(monkeypatch, caplog):
    import logging

    from music_app.services import library_watch_host
    from music_app.services.library_watch_host import stop_library_watch_runtime as _stop_library_watch_runtime
    from music_app.services.library_event_coordinator import TargetedReconciliationRequest
    from music_app.services.targeted_reconciliation_scheduler import TargetedReconciliationScheduler

    monkeypatch.setattr(library_watch_host, "TARGETED_RECONCILIATION_SHUTDOWN_SECONDS", 0.05)
    reconciling = threading.Event()
    release = threading.Event()

    def reconcile(_request) -> None:
        reconciling.set()
        assert release.wait(timeout=5)

    scheduler = _scheduler_for_shutdown(TargetedReconciliationScheduler, reconcile, [])
    assert scheduler.submit(TargetedReconciliationRequest(root_id="slow-root"))
    assert reconciling.wait(timeout=5)

    with caplog.at_level(logging.WARNING, logger="music_app"):
        _stop_library_watch_runtime(
            watch_service=None,
            event_coordinator=None,
            targeted_executor=scheduler,
        )
    release.set()

    assert scheduler.wait_for_idle(timeout=5)
    assert [record.getMessage() for record in caplog.records if record.name == "music_app"] == [
        "Library shutdown did not wait for the running targeted reconciliation: "
        "it outlasted 0.05 s.",
    ]


def test_targeted_reconciliation_admission_bounds_outstanding_work():
    from music_app.services.library_watch_host import BoundedExecutorAdmission as _BoundedExecutorAdmission

    class PendingFuture:
        def __init__(self) -> None:
            self.callbacks = []

        def add_done_callback(self, callback) -> None:
            self.callbacks.append(callback)

        def complete(self) -> None:
            for callback in tuple(self.callbacks):
                callback(self)

    class Executor:
        def __init__(self) -> None:
            self.futures = []

        def submit(self, _function, *_args):
            future = PendingFuture()
            self.futures.append(future)
            return future

        def shutdown(self, **_kwargs) -> None:
            return None

    executor = Executor()
    admission = _BoundedExecutorAdmission(executor, max_outstanding=2)

    assert admission.submit(lambda: None) is executor.futures[0]
    assert admission.submit(lambda: None) is executor.futures[1]
    assert admission.submit(lambda: None) is None

    executor.futures[0].complete()
    assert admission.submit(lambda: None) is executor.futures[2]


def test_create_daemon_executor_uses_daemon_worker_threads():
    executor = runtime_shutdown.create_daemon_executor(
        max_workers=1,
        thread_name_prefix="albumhaven-test-shutdown",
    )
    release_event = threading.Event()
    started_event = threading.Event()

    future = executor.submit(lambda: started_event.set() or release_event.wait(timeout=5))
    assert started_event.wait(timeout=2)
    assert executor._threads
    assert all(thread.daemon for thread in executor._threads)
    assert all(
        thread not in _threads_queues
        for thread in executor._threads
    )

    release_event.set()
    assert future.result(timeout=2) is True
    executor.shutdown(wait=True, cancel_futures=True)


def test_request_runtime_shutdown_cancels_scan_and_cover_work(runtime_carrier, monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(runtime_shutdown, "_RUNTIME_SHUTDOWN_REQUESTED", False)
    monkeypatch.setattr(
        runtime_shutdown,
        "shutdown_registered_executors",
        lambda **kwargs: calls.append(f"shutdown:{kwargs.get('wait')}:{kwargs.get('cancel_futures')}"),
    )

    from music_app.services import cover_refresh_runtime, state as state_module

    monkeypatch.setattr(
        state_module,
        "cancel_background_refresh_for_state",
        lambda library_state: calls.append(f"scan-cancel:{library_state is runtime_carrier.library_state}") or True,
    )
    def cancel_cover(get_state, *, cache_lock):
        assert cache_lock is state_module._CACHE_LOCK
        calls.append("cover-cancel")
        return True
    monkeypatch.setattr(cover_refresh_runtime, "cancel_cover_refresh", cancel_cover)

    library_state = runtime_carrier.library_state
    library_state["relations_in_progress"] = True
    library_state["relations_phase"] = "Building"

    did_shutdown = runtime_shutdown.request_runtime_shutdown(runtime_carrier)

    assert did_shutdown is True
    assert calls == ["scan-cancel:True", "cover-cancel", "shutdown:False:True"]
    assert library_state["relations_in_progress"] is False
    assert library_state["relations_phase"] == "Idle"


def test_request_runtime_shutdown_uses_app_state_without_entering_app_context(runtime_carrier, monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(runtime_shutdown, "_RUNTIME_SHUTDOWN_REQUESTED", False)
    monkeypatch.setattr(
        runtime_shutdown,
        "shutdown_registered_executors",
        lambda **kwargs: calls.append(f"shutdown:{kwargs.get('wait')}:{kwargs.get('cancel_futures')}"),
    )

    from music_app.services import cover_refresh_runtime, state as state_module

    monkeypatch.setattr(
        state_module,
        "cancel_background_refresh_for_state",
        lambda library_state: calls.append(f"scan-cancel:{library_state is runtime_carrier.library_state}") or True,
    )
    monkeypatch.setattr(
        cover_refresh_runtime,
        "cancel_cover_refresh",
        lambda get_state, *, cache_lock: calls.append(f"cover-cancel:{get_state() is runtime_carrier.library_state}") or True,
    )

    library_state = runtime_carrier.library_state
    library_state["relations_in_progress"] = True
    library_state["relations_phase"] = "Building"

    did_shutdown = runtime_shutdown.request_runtime_shutdown(runtime_carrier)

    assert did_shutdown is True
    assert calls == ["scan-cancel:True", "cover-cancel:True", "shutdown:False:True"]
    assert library_state["relations_in_progress"] is False
    assert library_state["relations_phase"] == "Idle"


def test_request_runtime_shutdown_without_app_still_shuts_down_executors(monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(runtime_shutdown, "_RUNTIME_SHUTDOWN_REQUESTED", False)
    monkeypatch.setattr(
        runtime_shutdown,
        "shutdown_registered_executors",
        lambda **kwargs: calls.append(f"shutdown:{kwargs.get('wait')}:{kwargs.get('cancel_futures')}"),
    )

    assert runtime_shutdown.request_runtime_shutdown() is True
    assert calls == ["shutdown:False:True"]


def test_request_runtime_shutdown_swallows_cancellation_errors_and_marks_relations_idle(runtime_carrier, monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(runtime_shutdown, "_RUNTIME_SHUTDOWN_REQUESTED", False)
    monkeypatch.setattr(
        runtime_shutdown,
        "shutdown_registered_executors",
        lambda **kwargs: calls.append("shutdown"),
    )

    from music_app.services import cover_refresh_runtime, state as state_module

    def raise_scan_cancel(_library_state):
        calls.append("scan-cancel")
        raise RuntimeError("scan cancel failed")

    def raise_cover_cancel(_get_state, *, cache_lock):
        calls.append("cover-cancel")
        raise RuntimeError("cover cancel failed")

    monkeypatch.setattr(state_module, "cancel_background_refresh_for_state", raise_scan_cancel)
    monkeypatch.setattr(cover_refresh_runtime, "cancel_cover_refresh", raise_cover_cancel)

    library_state = runtime_carrier.library_state
    library_state["relations_in_progress"] = True
    library_state["relations_phase"] = "Building"

    assert runtime_shutdown.request_runtime_shutdown(runtime_carrier) is True
    assert calls == ["scan-cancel", "cover-cancel", "shutdown"]
    assert library_state["relations_in_progress"] is False
    assert library_state["relations_phase"] == "Idle"


def test_request_runtime_shutdown_is_idempotent(runtime_carrier, monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(runtime_shutdown, "_RUNTIME_SHUTDOWN_REQUESTED", False)
    monkeypatch.setattr(
        runtime_shutdown,
        "shutdown_registered_executors",
        lambda **kwargs: calls.append("shutdown"),
    )

    assert runtime_shutdown.request_runtime_shutdown(runtime_carrier) is True
    assert runtime_shutdown.request_runtime_shutdown(runtime_carrier) is False
    assert calls == ["shutdown"]


def test_asgi_lifespan_awaits_peak_and_pcm_registry_shutdown_before_runtime_shutdown(monkeypatch):
    from tests.py.runtime_testing import stub_targeted_reconciliation_repository

    stub_targeted_reconciliation_repository(monkeypatch)
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, state as state_module

    calls: list[str] = []

    class RegistryDouble:
        active_connection_count = 0
        active_decoder_count = 0

        async def shutdown(self) -> None:
            await asyncio.sleep(0)
            calls.append("pcm-shutdown")

    class WaveformRegistryDouble:
        active_job_count = 0

        async def shutdown(self) -> None:
            await asyncio.sleep(0)
            calls.append("waveform-shutdown")

    monkeypatch.setattr(
        state_module,
        "hydrate_runtime_library_state_on_startup",
        lambda _runtime: True,
    )
    monkeypatch.setattr(
        state_module,
        "ensure_runtime_relation_projection_ready",
        lambda _runtime: None,
    )
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(
        lastfm_retry,
        "stop_lastfm_retry_worker",
        lambda _runtime: calls.append("lastfm-stop"),
    )
    monkeypatch.setattr(
        runtime_shutdown,
        "request_runtime_shutdown",
        lambda _runtime: calls.append("runtime-shutdown"),
    )

    from music_app.services.runtime_asset_versions import runtime_asset_version_cache
    monkeypatch.setattr(runtime_asset_version_cache, "close", lambda: calls.append("asset-cache-close"))
    app = create_asgi_app()
    app.state.playback_pcm_registry = RegistryDouble()
    app.state.waveform_peaks_registry = WaveformRegistryDouble()

    async def scenario() -> None:
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(scenario())

    assert calls == [
        "lastfm-stop",
        "waveform-shutdown",
        "pcm-shutdown",
        "asset-cache-close",
        "runtime-shutdown",
    ]


@pytest.mark.parametrize(
    "failure_stage",
    ["waveform-shutdown", "pcm-shutdown", "runtime-shutdown"],
)
def test_asgi_lifespan_attempts_every_cleanup_stage_before_raising(monkeypatch, failure_stage):
    from tests.py.runtime_testing import stub_targeted_reconciliation_repository

    stub_targeted_reconciliation_repository(monkeypatch)
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, state as state_module

    calls: list[str] = []

    def record_or_raise(stage: str) -> None:
        calls.append(stage)
        if stage == failure_stage:
            raise RuntimeError(f"{stage} failed")

    class RegistryDouble:
        active_connection_count = 0
        active_decoder_count = 0

        async def shutdown(self) -> None:
            await asyncio.sleep(0)
            record_or_raise("pcm-shutdown")

    class WaveformRegistryDouble:
        active_job_count = 0

        async def shutdown(self) -> None:
            await asyncio.sleep(0)
            record_or_raise("waveform-shutdown")

    monkeypatch.setattr(
        state_module,
        "hydrate_runtime_library_state_on_startup",
        lambda _runtime: True,
    )
    monkeypatch.setattr(
        state_module,
        "ensure_runtime_relation_projection_ready",
        lambda _runtime: None,
    )
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(
        lastfm_retry,
        "stop_lastfm_retry_worker",
        lambda _runtime: calls.append("lastfm-stop"),
    )
    monkeypatch.setattr(
        runtime_shutdown,
        "request_runtime_shutdown",
        lambda _runtime: record_or_raise("runtime-shutdown"),
    )

    app = create_asgi_app()
    app.state.playback_pcm_registry = RegistryDouble()
    app.state.waveform_peaks_registry = WaveformRegistryDouble()

    async def scenario() -> None:
        with pytest.raises(RuntimeError, match=f"{failure_stage} failed"):
            async with app.router.lifespan_context(app):
                pass

    asyncio.run(scenario())

    assert calls == [
        "lastfm-stop",
        "waveform-shutdown",
        "pcm-shutdown",
        "runtime-shutdown",
    ]


@pytest.mark.parametrize("startup_fails", [False, True])
def test_asgi_lifespan_owns_welcome_retry_worker_through_shutdown(monkeypatch, startup_fails):
    import sys
    from types import ModuleType, SimpleNamespace
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, library_reconciliation, state as state_module

    calls = []
    async def stop():
        await asyncio.sleep(0)
        calls.append("welcome-stopped")
    def start(app):
        assert app.state.config
        calls.append("welcome-started")
        return SimpleNamespace(stop=stop)
    module = ModuleType("music_app.services.auth_welcome_worker")
    module.start_welcome_retry_worker = start
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(state_module, "hydrate_runtime_library_state_on_startup", lambda _runtime: True)
    monkeypatch.setattr(state_module, "ensure_runtime_relation_projection_ready", lambda _runtime: None)
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(lastfm_retry, "stop_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(runtime_shutdown, "request_runtime_shutdown", lambda _runtime: calls.append("runtime-stopped"))
    class Watch:
        def __init__(self, *_args):
            pass
        def start(self):
            if startup_fails:
                raise RuntimeError("watch startup failed")
        def stop(self):
            pass
    monkeypatch.setattr(library_reconciliation, "LibraryWatchService", Watch)
    app = create_asgi_app()
    async def scenario():
        if startup_fails:
            with pytest.raises(RuntimeError, match="watch startup failed"):
                async with app.router.lifespan_context(app):
                    pass
        else:
            async with app.router.lifespan_context(app):
                assert calls == ["welcome-started"]
    asyncio.run(scenario())
    assert calls == ["welcome-started", "welcome-stopped", "runtime-stopped"]


def test_asgi_lifespan_cleans_started_resources_when_watcher_startup_fails(monkeypatch):
    from music_app import create_asgi_app
    from music_app.services import (
        lastfm_retry,
        library_event_coordinator,
        library_reconciliation,
        runtime_shutdown,
        state as state_module,
    )

    calls: list[str] = []

    class ExecutorDouble:
        def shutdown(self, *, wait: bool, cancel_futures: bool) -> None:
            calls.append(f"executor-stop:{wait}:{cancel_futures}")

    class CoordinatorDouble:
        def __init__(self, **_kwargs) -> None:
            pass

        def accept(self, _event) -> None:
            pass

        def stop(self) -> None:
            calls.append("coordinator-stop")

    class WatchServiceDouble:
        def __init__(self, _source, _accept) -> None:
            pass

        def start(self) -> None:
            calls.append("watch-start")
            raise RuntimeError("watch startup failed")

        def stop(self) -> None:
            calls.append("watch-stop")

    monkeypatch.setattr(
        state_module, "hydrate_runtime_library_state_on_startup", lambda _runtime: True
    )
    monkeypatch.setattr(
        state_module, "ensure_runtime_relation_projection_ready", lambda _runtime: None
    )
    monkeypatch.setattr(
        lastfm_retry,
        "start_lastfm_retry_worker",
        lambda _runtime: calls.append("lastfm-start"),
    )
    monkeypatch.setattr(
        lastfm_retry,
        "stop_lastfm_retry_worker",
        lambda _runtime: calls.append("lastfm-stop"),
    )
    monkeypatch.setattr(
        runtime_shutdown, "create_daemon_executor", lambda **_kwargs: ExecutorDouble()
    )
    monkeypatch.setattr(
        runtime_shutdown,
        "request_runtime_shutdown",
        lambda _runtime: calls.append("runtime-shutdown"),
    )
    monkeypatch.setattr(
        library_event_coordinator, "LibraryEventCoordinator", CoordinatorDouble
    )
    monkeypatch.setattr(library_reconciliation, "LibraryWatchService", WatchServiceDouble)

    app = create_asgi_app()

    async def scenario() -> None:
        with pytest.raises(RuntimeError, match="watch startup failed"):
            async with app.router.lifespan_context(app):
                pass

    asyncio.run(scenario())

    assert calls == [
        "lastfm-start",
        "watch-start",
        "watch-stop",
        "coordinator-stop",
        # The idle scheduler waits for its pool: nothing is running.
        "executor-stop:True:True",
        "lastfm-stop",
        "runtime-shutdown",
    ]


def test_drain_executor_returns_after_the_work_queued_before_it():
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from music_app.services.runtime_shutdown import drain_executor

    release, finished = threading.Event(), []
    executor = ThreadPoolExecutor(max_workers=2)
    try:
        for index in range(3):
            executor.submit(lambda index=index: (release.wait(5), finished.append(index)))
        threading.Timer(0.2, release.set).start()

        drain_executor(executor, 5)

        assert sorted(finished) == [0, 1, 2]
    finally:
        executor.shutdown(wait=True)


def test_drain_executor_waits_for_a_shut_down_executors_running_work():
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from music_app.services.runtime_shutdown import drain_executor

    release, finished = threading.Event(), []
    executor = ThreadPoolExecutor(max_workers=1)
    executor.submit(lambda: (release.wait(5), finished.append("ran")))
    executor.shutdown(wait=False)
    threading.Timer(0.2, release.set).start()

    drain_executor(executor, 5)

    assert finished == ["ran"]
