from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import logging
from pathlib import Path
import re
import runpy
import subprocess
import sys
import threading
import types

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION
from tests.py.asgi_testing import create_test_asgi_app
from tests.py.asgi_testing import run_asgi_request
from tests.py.asgi_testing import collect_route_methods as _collect_route_methods
from tests.py.asgi_testing import collect_route_paths as _collect_route_paths
from tests.py.asgi_testing import runtime_app_from_asgi_app


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class _FatalFlaskContextAccess:
    def __init__(self, runtime) -> None:
        self._runtime = runtime

    def __getattr__(self, name: str):
        if name in {"app_context", "test_request_context"}:
            raise AssertionError("Last.fm retry worker must not access Flask context methods")
        return getattr(self._runtime, name)


@pytest.fixture(autouse=True)
def _stub_relation_projection_startup(monkeypatch):
    from music_app.services import (
        exception_overrides,
        library_roots,
        scan_cache_persistence,
        state,
    )

    class _TargetedRepositoryStub:
        backend = "postgres"

    def ensure_ready(runtime, **_kwargs):
        runtime.library_state["relation_projection_ready"] = True
        runtime.library_state["relation_projection_rebuild_reason"] = "healthy"
        return {"ready": True, "relation_views": runtime.library_state.get("relation_views", {})}

    monkeypatch.setattr(state, "ensure_runtime_relation_projection_ready", ensure_ready)
    monkeypatch.setattr(state, "recover_runtime_library_persistence_on_startup", lambda _runtime: None)
    monkeypatch.setattr(
        scan_cache_persistence,
        "select_scan_cache_adapter",
        lambda _config: _TargetedRepositoryStub(),
    )
    monkeypatch.setattr(
        library_roots,
        "get_library_roots",
        lambda config: [{
            "id": "app-factory-root",
            "path": str(config["MUSIC_DIR"]),
            "layout_mode": "artist",
            "category": "main_library",
        }],
    )
    monkeypatch.setattr(
        exception_overrides,
        "load_exception_overrides",
        lambda _config: {},
    )


@pytest.fixture(autouse=True)
def _disable_preview_storage_database_by_default(monkeypatch):
    from music_app.services import generated_preview_storage_postgres

    monkeypatch.setattr(
        generated_preview_storage_postgres,
        "is_generated_preview_storage_postgres_available",
        lambda _config: False,
    )


@pytest.fixture(autouse=True)
def correction_refreshes(monkeypatch):
    """The databases whose stored corrections an app start refreshed; none is really refreshed, nor stays
    enabled for a later test."""
    from music_app.services import musicbrainz_corrections_postgres as corrections

    refreshed = []
    monkeypatch.setattr(corrections, "_REFRESH_ENABLED", set())
    monkeypatch.setattr(corrections, "_REFRESH_RUNNING", {})
    monkeypatch.setattr(corrections, "_ON_CHANGE", {})
    monkeypatch.setattr(corrections, "sleep", lambda _seconds: None)
    monkeypatch.setattr(corrections.MusicBrainzCorrectionsPostgresRepository, "refresh",
                        lambda self, **_options: refreshed.append(self._database_url) or 0)
    return refreshed


@pytest.fixture(autouse=True)
def _preserve_process_global_executors(monkeypatch):
    from music_app.services import runtime_shutdown

    monkeypatch.setattr(runtime_shutdown, "request_runtime_shutdown", lambda _runtime: None)


@pytest.fixture
def app(tmp_path, monkeypatch):
    return runtime_app_from_asgi_app(create_test_asgi_app(tmp_path, monkeypatch))


def test_retained_dependency_manifests_do_not_declare_flask():
    manifest_paths = [REPOSITORY_ROOT / "requirements.txt", REPOSITORY_ROOT / "requirements-runtime.txt"]
    forbidden_package = canonicalize_name("flask")
    offenders: list[str] = []

    for manifest_path in manifest_paths:
        for raw_line in manifest_path.read_text(encoding="utf-8").splitlines():
            requirement_line = raw_line.strip()
            if not requirement_line or requirement_line.startswith(("#", "-")):
                continue
            requirement_line = requirement_line.split(" #", maxsplit=1)[0].rstrip()
            if canonicalize_name(Requirement(requirement_line).name) == forbidden_package:
                offenders.append(str(manifest_path.relative_to(REPOSITORY_ROOT)))

    assert offenders == [], f"Flask dependency still declared by: {offenders!r}"


def test_active_python_surfaces_do_not_import_flask():
    tracked_files_result = subprocess.run(
        ["git", "ls-files", "--", "*.py"],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert tracked_files_result.returncode == 0, (
        "Unable to enumerate tracked root-level Python modules.\n"
        f"stdout:\n{tracked_files_result.stdout}\n"
        f"stderr:\n{tracked_files_result.stderr}"
    )
    source_paths = sorted(
        REPOSITORY_ROOT / relative_path
        for relative_path in map(Path, tracked_files_result.stdout.splitlines())
        if relative_path.parent == Path(".")
    )
    for source_root in (
        REPOSITORY_ROOT / "music_app",
        REPOSITORY_ROOT / "scripts",
        REPOSITORY_ROOT / "tests" / "py",
        REPOSITORY_ROOT / "tests" / "e2e" / "support",
    ):
        source_paths.extend(sorted(source_root.rglob("*.py")))

    offenders: list[str] = []
    for source_path in source_paths:
        source_tree = ast.parse(
            source_path.read_text(encoding="utf-8-sig"),
            filename=str(source_path),
        )
        for node in ast.walk(source_tree):
            if isinstance(node, ast.Import):
                imported_modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                imported_modules = [node.module]
            else:
                continue

            for module in imported_modules:
                if module == "flask" or module.startswith("flask."):
                    relative_path = source_path.relative_to(REPOSITORY_ROOT)
                    offenders.append(f"{relative_path}:{node.lineno}: {module}")

    assert offenders == [], f"Flask imports remain in active Python surfaces: {offenders!r}"


def test_asgi_factory_imports_and_initializes_when_flask_imports_are_blocked():
    child_script = """
import sys


class RejectFlaskImports:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "flask" or fullname.startswith("flask."):
            raise ImportError(f"blocked Flask import: {fullname}")
        return None


sys.meta_path.insert(0, RejectFlaskImports())

import music_app

asgi_app = music_app.create_asgi_app()

from fastapi import FastAPI

assert isinstance(asgi_app, FastAPI)
assert asgi_app.state.config["APP_NAME"] == asgi_app.title
assert asgi_app.state.config["APP_VERSION"] == asgi_app.version
assert asgi_app.state.library_state["scan_phase"] == "idle"
assert not hasattr(asgi_app.state, "flask_app")
print("ASGI factory initialized without Flask imports")
"""

    result = subprocess.run(
        [sys.executable, "-c", child_script],
        cwd=REPOSITORY_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, (
        "Fresh-process ASGI factory check failed with Flask imports blocked.\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )
    assert result.stdout.strip() == "ASGI factory initialized without Flask imports"


def test_asgi_route_and_app_factory_tests_do_not_import_flask_fixtures():
    forbidden_import = ".".join(("tests", "py", "flask_fixtures"))
    test_paths = [
        "tests/py/test_api_read_asgi_routes.py",
        "tests/py/test_api_wave_a_asgi_routes.py",
        "tests/py/test_api_wave_b_asgi_routes.py",
        "tests/py/test_api_wave_c_asgi_routes.py",
        "tests/py/test_api_wave_d_asgi_routes.py",
        "tests/py/test_web_asgi_routes.py",
        "tests/py/test_app_factory.py",
    ]

    offenders = [
        test_path
        for test_path in test_paths
        if forbidden_import in Path(test_path).read_text(encoding="utf-8")
    ]

    assert offenders == [], f"{forbidden_import} still imported by: {offenders!r}"


def test_runtime_app_scaffold_does_not_fabricate_flask_context_methods():
    scaffold_source = Path("tests/py/asgi_testing.py").read_text(encoding="utf-8")

    assert "app_context=" not in scaffold_source
    assert "test_request_context=" not in scaffold_source


@pytest.fixture
def migrated_empty_library(monkeypatch):
    from tests.py.runtime_testing import stub_migrated_empty_library

    stub_migrated_empty_library(monkeypatch)


def _run_asgi_http_get(app, path: str) -> tuple[int, dict[str, str], bytes]:
    return run_asgi_request(app, "GET", path, stays_connected=True)


def _hold_the_warm_up_thread_at_its_start(monkeypatch):
    """Holds the warm-up thread at its first statement until the returned release is called (30 s at most), so
    a test decides whether the lifespan's own start-up calls run before or after the thread's work."""
    import music_app

    released = threading.Event()
    startup_timing = music_app._startup_timing

    def held_at_start(logger, stage):
        if stage == "warmup-started":
            released.wait(30)
        startup_timing(logger, stage)

    monkeypatch.setattr(music_app, "_startup_timing", held_at_start)
    return released.set


def _run_asgi_lifespan(app, *, warm_up_finishes_first: bool = False) -> list[dict[str, object]]:
    """With `warm_up_finishes_first`, shutdown is sent only once the warm-up thread has ended: the lifespan
    never waits for that thread, so a test of what the thread did must."""
    async def call() -> list[dict[str, object]]:
        sent: list[dict[str, object]] = []
        events = iter(
            [
                {"type": "lifespan.startup"},
                {"type": "lifespan.shutdown"},
            ]
        )

        async def receive() -> dict[str, object]:
            event = next(events)
            if warm_up_finishes_first and event["type"] == "lifespan.shutdown":
                worker = app.state.library_warmup_thread._worker
                await asyncio.to_thread(worker.join, 30)
                assert not worker.is_alive(), "the warm-up thread did not end"
            return event

        async def send(message: dict[str, object]) -> None:
            sent.append(message)

        await app({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send)
        return sent

    return asyncio.run(call())


def test_music_app_package_source_has_no_flask_factory_markers():
    package_path = Path(__file__).resolve().parents[2] / "music_app" / "__init__.py"
    package_source = package_path.read_text(encoding="utf-8")
    package_tree = ast.parse(package_source)
    imported_modules = {
        alias.name
        for node in ast.walk(package_tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    imported_modules.update(
        node.module
        for node in ast.walk(package_tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    )
    defined_functions = {
        node.name
        for node in ast.walk(package_tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    assert not any(
        module == "flask" or module.startswith("flask.")
        for module in imported_modules
    )
    assert {"create_app", "_create_flask_app"}.isdisjoint(defined_functions)


def test_asgi_runner_uses_import_factory_target_when_reloader_enabled(monkeypatch):
    monkeypatch.setenv("MUSIC_APP_TLS_MODE", "off")
    calls: list[dict[str, object]] = []

    fake_uvicorn = types.SimpleNamespace(
        run=lambda app, **kwargs: calls.append({"app": app, **kwargs})
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setenv("MUSIC_APP_SERVER", "asgi")
    monkeypatch.setenv("MUSIC_APP_RELOADER", "1")
    monkeypatch.setenv("MUSIC_APP_PORT", "5123")

    try:
        runpy.run_module("app", run_name="__main__")
    except SystemExit as exc:
        assert exc.code == 0

    assert calls == [
        {
            "app": "music_app:create_asgi_app",
            "host": "0.0.0.0",
            "port": 5123,
            "reload": True,
            "factory": True,
        }
    ]


def test_asgi_runner_is_default_server_kind(monkeypatch):
    monkeypatch.setenv("MUSIC_APP_TLS_MODE", "off")
    calls: list[dict[str, object]] = []

    fake_uvicorn = types.SimpleNamespace(
        run=lambda app, **kwargs: calls.append({"app": app, **kwargs})
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.delenv("MUSIC_APP_SERVER", raising=False)
    monkeypatch.delenv("MUSIC_APP_RELOADER", raising=False)
    monkeypatch.setenv("MUSIC_APP_PORT", "5124")

    try:
        runpy.run_module("app", run_name="__main__")
    except SystemExit as exc:
        assert exc.code == 0

    assert calls == [
        {
            "app": "music_app:create_asgi_app",
            "host": "0.0.0.0",
            "port": 5124,
            "reload": False,
            "factory": True,
        }
    ]


def test_create_asgi_app_initializes_fastapi_runtime_state_without_flask_bridge():
    from config import APP_NAME, APP_VERSION
    from music_app import create_asgi_app

    asgi_app = create_asgi_app()

    assert asgi_app.title == APP_NAME
    assert asgi_app.version == APP_VERSION
    assert not hasattr(asgi_app.state, "flask_app")
    assert asgi_app.state.config["APP_NAME"] == APP_NAME
    assert asgi_app.state.config["APP_VERSION"] == APP_VERSION
    assert asgi_app.state.library_state["scan_phase"] == "idle"
    assert asgi_app.state.logger.propagate is True
    assert logging.getLogger().handlers


def test_create_asgi_app_exposes_static_mount_and_template_lookup():
    from music_app import create_asgi_app

    asgi_app = create_asgi_app()

    assert any(getattr(route, "path", "") == "/static" for route in asgi_app.routes)
    template = asgi_app.state.templates.get_template("index.html")
    assert template.name == "index.html"

    status, headers, body = _run_asgi_http_get(asgi_app, "/static/styles.css")
    assert status == 200
    assert headers["content-type"].startswith("text/css")
    assert b"css/runtime/" in body


def test_asgi_factory_does_not_export_flask_bridge_factories():
    import music_app

    assert not hasattr(music_app, "create_app")
    assert not hasattr(music_app, "_create_flask_app")
    assert not hasattr(music_app, "create_asgi_app_for_bridge")


def test_legacy_library_settings_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_library_settings_routes") is None


def test_legacy_album_note_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_album_note_routes") is None


def test_legacy_album_opinion_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_album_opinion_routes") is None


def test_legacy_playlist_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_playlist_routes") is None


def test_legacy_resource_page_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_resource_page_routes") is None


def test_legacy_discovery_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_discovery_routes") is None


def test_legacy_virtual_artist_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_virtual_artist_routes") is None


def test_legacy_track_preferences_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_track_preferences_routes") is None


def test_legacy_move_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_move_routes") is None


def test_legacy_utility_read_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_utility_read_routes") is None


def test_legacy_rules_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_rules_routes") is None


def test_legacy_edit_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_edit_routes") is None


def test_legacy_cover_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_cover_routes") is None


def test_legacy_loop_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_loop_routes") is None


def test_legacy_playback_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_playback_routes") is None


def test_legacy_read_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_read_routes") is None


def test_legacy_api_blueprint_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api") is None


def test_legacy_web_route_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.web") is None


def test_legacy_api_transport_helper_module_is_removed():
    assert importlib.util.find_spec("music_app.routes.api_transport_helpers") is None


def test_shared_pytest_conftest_does_not_export_flask_app_or_client_fixtures():
    from tests.py import conftest

    assert not hasattr(conftest, "app")
    assert not hasattr(conftest, "client")


def test_app_entrypoint_exports_fastapi_app(monkeypatch):
    import importlib
    import sys

    from fastapi import FastAPI

    sys.modules.pop("app", None)
    entrypoint = importlib.import_module("app")

    assert isinstance(entrypoint.app, FastAPI)


@pytest.mark.parametrize("warm_up_runs_first", [True, False])
def test_create_asgi_app_lifespan_starts_retry_worker_and_shutdown(monkeypatch, warm_up_runs_first):
    """The lifespan starts the warm-up thread and goes on without waiting for it: its own calls come in their
    order, and the thread's hydration happens once, before or after the retry worker starts."""
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, runtime_shutdown, state

    calls: list[tuple[str, object]] = []
    release_warm_up = _hold_the_warm_up_thread_at_its_start(monkeypatch)
    if warm_up_runs_first:
        release_warm_up()
    monkeypatch.setattr(
        state,
        "hydrate_runtime_library_state_on_startup",
        lambda app: calls.append(("hydrate", app)) or True,
    )
    monkeypatch.setattr(
        lastfm_retry,
        "start_lastfm_retry_worker",
        lambda app: calls.append(("startup", app)) or release_warm_up(),
    )
    monkeypatch.setattr(
        lastfm_retry,
        "stop_lastfm_retry_worker",
        lambda app: calls.append(("stop", app)) or True,
    )
    monkeypatch.setattr(
        runtime_shutdown,
        "request_runtime_shutdown",
        lambda app: calls.append(("shutdown", app)) or True,
    )

    asgi_app = create_asgi_app()
    assert not hasattr(asgi_app.state, "flask_app")

    assert calls == []

    messages = _run_asgi_lifespan(asgi_app, warm_up_finishes_first=True)

    assert messages == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    names = [name for name, _runtime in calls]
    assert [name for name in names if name != "hydrate"] == ["startup", "stop", "shutdown"]
    assert names.count("hydrate") == 1 and names.index("hydrate") < names.index("stop")
    for _name, runtime in calls:
        assert runtime.config is asgi_app.state.config
        assert runtime.logger is asgi_app.state.logger
        assert runtime.library_state is asgi_app.state.library_state


def test_create_asgi_app_lifespan_requests_warmup_stop_before_worker_shutdown(
    monkeypatch,
):
    import music_app
    from music_app.services import lastfm_retry, runtime_shutdown

    calls = []

    class WarmupHandle:
        def request_stop(self):
            pass

        async def stop(self):
            calls.append("warmup-stop")

    monkeypatch.setattr(
        music_app,
        "_start_library_warmup",
        lambda *_args, **_kwargs: WarmupHandle(),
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
        lambda _runtime: calls.append("runtime-stop"),
    )

    assert _run_asgi_lifespan(music_app.create_asgi_app()) == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    assert calls == ["warmup-stop", "lastfm-stop", "runtime-stop"]


def test_create_asgi_app_lifespan_starts_and_stops_cover_preview_backfill(
    monkeypatch,
):
    import music_app
    from music_app.services import cover_preview_backfill

    calls = []

    class FakeBackfill:
        def __init__(self, config, *, logger):
            calls.append(("create", config, logger))

        def start(self):
            calls.append(("start",))

        def stop(self):
            calls.append(("stop",))

        def note_foreground_activity(self):
            calls.append(("activity",))

    monkeypatch.setattr(
        cover_preview_backfill,
        "CoverPreviewBackfill",
        FakeBackfill,
    )

    asgi_app = music_app.create_asgi_app()
    messages = _run_asgi_lifespan(asgi_app)

    assert messages == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    assert [call[0] for call in calls] == ["create", "start", "stop"]
    assert calls[0][1] is asgi_app.state.config
    assert calls[0][2] is asgi_app.state.logger


@pytest.mark.parametrize("move_pending", [False, True])
def test_create_asgi_app_lifespan_exposes_preview_inventory_recorder(
    move_pending,
    monkeypatch, tmp_path
):
    import music_app
    from music_app.services import generated_preview_relocation
    from music_app.services import generated_preview_storage_postgres

    recorded = []
    writing, release = threading.Event(), threading.Event()

    class FakeRepository:
        def __init__(self, config):
            self.config = config

        def load_state(self):
            return {
                "mode": "custom",
                "active_root": str(tmp_path / "Generated"),
                "operation_state": "idle",
            }

        def record_inventory(self, **metadata):
            writing.set()
            assert release.wait(30)
            recorded.append(metadata)
            return {**metadata, "move_pending": move_pending}

    class FakeWorker:
        def __init__(self, repository, *, logger, on_state, flush_recordings=None, **_kwargs):
            self.on_state = on_state
            self.flush_recordings = flush_recordings
            self.wake_count = 0

        def start(self):
            return None

        def wake(self):
            self.wake_count += 1

        async def stop(self, *, timeout_seconds=30.0):
            return None

    monkeypatch.setattr(
        generated_preview_storage_postgres,
        "is_generated_preview_storage_postgres_available",
        lambda _config: True,
    )
    monkeypatch.setattr(
        generated_preview_storage_postgres,
        "PostgresGeneratedPreviewStorageRepository",
        FakeRepository,
    )
    monkeypatch.setattr(
        generated_preview_relocation,
        "GeneratedPreviewRelocationWorker",
        FakeWorker,
    )

    asgi_app = music_app.create_asgi_app()
    source_path = tmp_path / "Music" / "Artist" / "Album" / "cover.jpg"
    preview_path = (
        tmp_path / "Generated" / "v1" / "cover_variants" / "aa" / "aabb.jpg"
    )
    preview_path.parent.mkdir(parents=True)
    preview_path.write_bytes(b"preview")
    recorded_while_running = []

    async def show_a_cover_then_stop() -> None:
        async with asgi_app.router.lifespan_context(asgi_app):
            recorder = asgi_app.state.generated_preview_inventory_recorder
            assert asgi_app.state.config["_GENERATED_PREVIEW_INVENTORY_QUEUE"] is recorder
            # The row's write is held open: the cover's thread must go on without it.
            await asyncio.wait_for(asyncio.to_thread(recorder, source_path, preview_path), timeout=10)
            assert await asyncio.to_thread(writing.wait, 10)
            recorded_while_running.extend(recorded)
            release.set()

    try:
        asyncio.run(show_a_cover_then_stop())
    finally:
        release.set()
    assert asgi_app.state.generated_preview_storage_policy.snapshot.mode == "custom"
    assert recorded_while_running == []
    assert len(recorded) == 1, "the stop writes what is still queued"

    # The move's own search records directly: it stages those rows right afterwards.
    asgi_app.state.config["_GENERATED_PREVIEW_INVENTORY_RECORDER"](
        source_path, preview_path
    )
    assert len(recorded) == 2
    assert asgi_app.state.generated_preview_relocation.flush_recordings is not None
    # Only a move that is pending gives the worker something to do.
    assert asgi_app.state.generated_preview_relocation.wake_count == (2 if move_pending else 0)
    assert recorded[0]["managed_relative_path"] == "v1/cover_variants/aa/aabb.jpg"


@pytest.mark.parametrize("active_relocation", [True, False, "queued_after_start"])
def test_preview_relocation_coordinates_cover_backfill_start(
    monkeypatch, tmp_path, active_relocation
):
    import music_app
    from music_app.services import cover_preview_backfill
    from music_app.services import generated_preview_relocation
    from music_app.services import generated_preview_storage_postgres

    queued = {
        "mode": "custom",
        "active_root": str(tmp_path / "Generated"),
        "requested_mode": "album_folders",
        "requested_root": None,
        "operation_state": "queued",
    }
    completed = {
        "mode": "album_folders",
        "active_root": None,
        "requested_mode": None,
        "requested_root": None,
        "operation_state": "completed",
    }
    calls = []

    class FakeRepository:
        def __init__(self, _config):
            pass

        def load_state(self):
            return queued if active_relocation is True else completed

    class FakeBackfill:
        def __init__(self, _config, *, logger):
            self.logger = logger

        def start(self):
            calls.append("backfill-start")

        def stop(self):
            calls.append("backfill-stop")

        def note_foreground_activity(self):
            pass

        def inventory_existing_previews(self):
            return 0

    class FakeWorker:
        def __init__(self, _repository, *, on_state, **_kwargs):
            self.on_state = on_state

        def start(self):
            calls.append("worker-start")
            if active_relocation is True:
                self.on_state(queued)
                assert "backfill-start" not in calls
                calls.append("worker-queued")
            elif active_relocation == "queued_after_start":
                self.on_state(queued)
                calls.append("worker-queued")
            self.on_state(completed)
            calls.append("worker-completed")

        async def stop(self, *, timeout_seconds=30.0):
            calls.append(("worker-stop", timeout_seconds))

    monkeypatch.setattr(
        generated_preview_storage_postgres,
        "is_generated_preview_storage_postgres_available",
        lambda _config: True,
    )
    monkeypatch.setattr(
        generated_preview_storage_postgres,
        "PostgresGeneratedPreviewStorageRepository",
        FakeRepository,
    )
    monkeypatch.setattr(
        cover_preview_backfill,
        "CoverPreviewBackfill",
        FakeBackfill,
    )
    monkeypatch.setattr(
        generated_preview_relocation,
        "GeneratedPreviewRelocationWorker",
        FakeWorker,
    )

    messages = _run_asgi_lifespan(music_app.create_asgi_app())

    assert messages[-1] == {"type": "lifespan.shutdown.complete"}
    assert calls.count("backfill-start") == (
        2 if active_relocation == "queued_after_start" else 1
    )
    if active_relocation is True:
        assert calls.index("backfill-start") > calls.index("worker-queued")
    elif active_relocation == "queued_after_start":
        assert calls.index("backfill-stop") < calls.index("worker-queued")
    assert calls.index(("worker-stop", 30.0)) < max(
        index for index, call in enumerate(calls) if call == "backfill-stop"
    )


def test_status_poll_does_not_interrupt_cover_preview_backfill(monkeypatch):
    import music_app

    asgi_app = music_app.create_asgi_app()
    activities = []
    asgi_app.state.cover_preview_backfill = type(
        "Backfill",
        (),
        {"note_foreground_activity": lambda self: activities.append("activity")},
    )()

    status, _headers, _body = run_asgi_request(asgi_app, "GET", "/status")

    assert status == 200
    assert activities == []


def test_dynamic_request_interrupts_cover_preview_backfill(monkeypatch):
    import music_app

    asgi_app = music_app.create_asgi_app()
    activities = []
    asgi_app.state.cover_preview_backfill = type(
        "Backfill",
        (),
        {"note_foreground_activity": lambda self: activities.append("activity")},
    )()

    status, _headers, _body = run_asgi_request(asgi_app, "GET", "/not-found")

    assert status == 404
    assert activities == ["activity"]


@pytest.mark.parametrize("route, counts_as_use", [
    ("/utilities/cover-lookup/gallery/listing-version", False),
    ("/utilities/cover-lookup/gallery", True),
])
def test_only_an_open_lookups_folder_check_leaves_background_folder_reads_running(route, counts_as_use):
    import music_app

    asgi_app = music_app.create_asgi_app()
    activities = []
    asgi_app.state.local_cover_inventory = types.SimpleNamespace(
        note_foreground_activity=lambda: activities.append("activity"),
    )

    run_asgi_request(asgi_app, "POST", route, json_body={})

    assert bool(activities) is counts_as_use


def test_library_warmup_stop_during_postgres_prewarm_skips_relation_projection():
    from music_app import _start_library_warmup

    prewarm_started = threading.Event()
    release_prewarm = threading.Event()
    stop_returned = threading.Event()
    stop_errors = []
    relation_calls = []
    existing_thread_ids = {thread.ident for thread in threading.enumerate()}
    runtime = types.SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        logger=logging.getLogger("test-library-warmup-stop"),
        library_state={},
    )

    def prewarm(_database_url):
        prewarm_started.set()
        assert release_prewarm.wait(timeout=5)

    handle = _start_library_warmup(
        runtime,
        lambda _runtime: (_ for _ in ()).throw(AssertionError("hydrate must not run")),
        lambda _runtime: relation_calls.append("relations"),
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("scan must not start")
        ),
        prewarm,
    )
    assert prewarm_started.wait(timeout=2)
    warmup_thread = next(
        thread
        for thread in threading.enumerate()
        if thread.name == "albumhaven-library-warmup"
        and thread.ident not in existing_thread_ids
    )

    def request_stop():
        try:
            handle.request_stop()
        except BaseException as exc:
            stop_errors.append(exc)
        finally:
            stop_returned.set()

    stop_request = threading.Thread(target=request_stop, daemon=True)
    stop_request.start()
    request_was_nonblocking = stop_returned.wait(timeout=1)
    release_prewarm.set()

    warmup_thread.join(timeout=2)
    stop_request.join(timeout=2)
    assert request_was_nonblocking, "request_stop blocked on the warmup worker"
    assert not warmup_thread.is_alive()
    assert stop_errors == []
    assert relation_calls == []


def test_a_stop_of_the_start_up_work_is_the_stop_the_connection_warm_up_waits_with():
    from music_app import _start_library_warmup

    stop = threading.Event()
    runtime = types.SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        logger=logging.getLogger("test-library-warmup-shared-stop"),
        library_state={},
    )
    handle = _start_library_warmup(
        runtime, lambda _runtime: None, lambda _runtime, **_kwargs: None, lambda *_args, **_kwargs: None,
        lambda _database_url: stop.wait(30), stop_requested=stop,
    )

    asyncio.run(handle.stop(timeout_seconds=5))

    assert stop.is_set()


def test_postgres_pool_prewarm_never_delays_startup_recovery_and_stop_waits_for_it():
    from music_app import _start_library_warmup

    release_prewarm = threading.Event()
    recovered = threading.Event()
    runtime = types.SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        logger=logging.getLogger("test-library-warmup-prewarm"),
        library_state={},
    )

    handle = _start_library_warmup(
        runtime,
        lambda _runtime: (_ for _ in ()).throw(AssertionError("hydrate must not run")),
        lambda _runtime, **_kwargs: None,
        lambda *_args, **_kwargs: None,
        lambda _database_url: release_prewarm.wait(timeout=5),
        recover_persistence=lambda _runtime: recovered.set(),
    )
    try:
        # The first-request warm-up takes seconds; recovery starts without waiting for it.
        assert recovered.wait(timeout=2)
        prewarm = next(thread for thread in threading.enumerate() if thread.name == "albumhaven-postgres-prewarm")
        assert prewarm.is_alive()
    finally:
        release_prewarm.set()
        asyncio.run(handle.stop(timeout_seconds=5))
    assert not prewarm.is_alive()


def test_postgres_relation_warmup_waits_for_startup_grace(monkeypatch):
    import music_app

    monkeypatch.setattr(music_app, "_POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0.05)
    relation_started = threading.Event()
    runtime = types.SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        logger=logging.getLogger("test-library-warmup-grace"),
        library_state={},
    )

    handle = music_app._start_library_warmup(
        runtime,
        lambda _runtime: (_ for _ in ()).throw(AssertionError("hydrate must not run")),
        lambda _runtime, **_kwargs: relation_started.set(),
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("scan must not start")
        ),
        lambda _database_url: None,
    )
    try:
        assert not relation_started.wait(timeout=0.01)
        assert relation_started.wait(timeout=0.5)
    finally:
        asyncio.run(handle.stop())


def test_postgres_relation_warmup_skips_its_grace_while_the_root_gallery_is_unpublished(monkeypatch):
    """FTC-OPS-015: every root page and tree read answers pending until the warm-up first publishes the gallery, so
    an unpublished gallery starts it at once; a published one keeps the grace, as does a failed check."""
    import music_app

    monkeypatch.setattr(music_app, "_POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 30.0)
    runtime = types.SimpleNamespace(logger=logging.getLogger("test-library-warmup-unpublished"))

    def failed_check(_runtime):
        raise RuntimeError("database unavailable")

    assert music_app._relation_warmup_delay_seconds(runtime, lambda _runtime: True) == 0.0
    assert music_app._relation_warmup_delay_seconds(runtime, lambda _runtime: False) == 30.0
    assert music_app._relation_warmup_delay_seconds(runtime, failed_check) == 30.0
    assert music_app._relation_warmup_delay_seconds(runtime, None) == 30.0

    relation_started = threading.Event()
    runtime = types.SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        logger=logging.getLogger("test-library-warmup-unpublished"),
        library_state={},
    )
    handle = music_app._start_library_warmup(
        runtime,
        lambda _runtime: (_ for _ in ()).throw(AssertionError("hydrate must not run")),
        lambda _runtime, **_kwargs: relation_started.set(),
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("scan must not start")),
        lambda _database_url: None,
        gallery_header_missing=lambda _runtime: True,
    )
    try:
        assert relation_started.wait(timeout=5)
    finally:
        asyncio.run(handle.stop())


@pytest.mark.usefixtures("migrated_empty_library")
def test_create_asgi_app_lifespan_starts_when_background_relation_projection_fails(monkeypatch):
    monkeypatch.setattr(
        "music_app.services.state.hydrate_runtime_scan_metadata_on_startup",
        lambda _runtime: None,
    )
    from config import Config
    from music_app import create_asgi_app
    from music_app.services import (
        cover_preview_backfill,
        lastfm_retry,
        postgres_connections,
        state,
    )

    monkeypatch.setattr(state, "hydrate_runtime_library_state_on_startup", lambda _runtime: True)
    monkeypatch.setattr(
        state,
        "ensure_runtime_relation_projection_ready",
        lambda _runtime, **_kwargs: (_ for _ in ()).throw(RuntimeError("projection failed")),
    )
    retry_calls = []

    monkeypatch.setattr(
        Config,
        "ALBUM_HAVEN_APP_DATABASE_URL",
        "postgresql://album_haven_app@localhost/app",
    )
    monkeypatch.setattr(
        postgres_connections,
        "prewarm_connection_pool",
        lambda _database_url, **_kwargs: None,
    )
    monkeypatch.setattr(cover_preview_backfill.CoverPreviewBackfill, "start", lambda _self: None)
    monkeypatch.setattr(cover_preview_backfill.CoverPreviewBackfill, "stop", lambda _self: None)
    monkeypatch.setattr(
        lastfm_retry,
        "start_lastfm_retry_worker",
        lambda _runtime: retry_calls.append("started"),
    )

    assert _run_asgi_lifespan(create_asgi_app()) == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    assert retry_calls == ["started"]


@pytest.mark.usefixtures("migrated_empty_library")
@pytest.mark.parametrize("enrichment", [False, True])
def test_an_app_start_settles_the_waiting_corrections_with_enrichment_on_or_off(
        monkeypatch, correction_refreshes, enrichment):
    from config import Config
    from music_app import create_asgi_app
    from music_app.services import (
        cover_preview_backfill,
        lastfm_retry,
        musicbrainz_corrections_postgres as corrections,
        musicbrainz_enrichment_triggers,
        postgres_connections,
        state,
    )

    database_url = "postgresql://album_haven_app@127.0.0.1:1/app"
    monkeypatch.setattr(Config, "ALBUM_HAVEN_APP_DATABASE_URL", database_url)
    monkeypatch.setattr(Config, "MUSICBRAINZ_ENRICHMENT_ENABLED", enrichment)
    monkeypatch.setattr(Config, "MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED", False, raising=False)
    monkeypatch.setattr(musicbrainz_enrichment_triggers, "schedule_startup_backfill", lambda _scheduler: None)
    monkeypatch.setattr(state, "hydrate_runtime_scan_metadata_on_startup", lambda _runtime: None)
    monkeypatch.setattr(state, "hydrate_runtime_library_state_on_startup", lambda _runtime: True)
    monkeypatch.setattr(state, "ensure_runtime_relation_projection_ready", lambda _runtime, **_kwargs: None)
    monkeypatch.setattr(postgres_connections, "prewarm_connection_pool", lambda _database_url, **_kwargs: None)
    monkeypatch.setattr(cover_preview_backfill.CoverPreviewBackfill, "start", lambda _self: None)
    monkeypatch.setattr(cover_preview_backfill.CoverPreviewBackfill, "stop", lambda _self: None)
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda _runtime: None)
    import music_app

    waits = []
    monkeypatch.setattr(corrections, "sleep", waits.append)

    assert _run_asgi_lifespan(create_asgi_app()) == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]

    for _ in range(100):
        if not corrections._REFRESH_RUNNING:
            break
        threading.Event().wait(0.05)
    assert correction_refreshes == [database_url]
    # After the first pages, like the relation warm-up.
    assert waits == [music_app._POSTGRES_RELATION_WARMUP_DELAY_SECONDS] and waits[0] >= 5
    # A later tag change is followed too, and the changed albums' caches are dropped.
    assert corrections._REFRESH_ENABLED == {database_url}
    assert set(corrections._ON_CHANGE) == {database_url}


@pytest.mark.usefixtures("migrated_empty_library")
def test_postgres_lifespan_cancels_relation_projection_warmup_before_shutdown(
    monkeypatch, unreachable_postgres_pool,
):
    monkeypatch.setattr(
        "music_app.services.state.hydrate_runtime_scan_metadata_on_startup",
        lambda _runtime: None,
    )
    import music_app
    from config import Config
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, postgres_connections, runtime_shutdown, state

    calls = []
    projection_started = threading.Event()
    projection_finished = threading.Event()
    shutdown_requested = threading.Event()
    original_request_stop = music_app._LibraryWarmupHandle.request_stop
    monkeypatch.setattr(music_app, "_POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0)

    def request_stop(handle):
        # Shutdown must find the projection running: a stop before it starts is a different case.
        assert projection_started.wait(timeout=5)
        shutdown_requested.set()
        original_request_stop(handle)

    def warm_projection(_runtime, *, cancel_requested, yield_to_requests):
        assert yield_to_requests, "the start-up warm-up steps aside for requests (11-30)"
        calls.append("relations")
        projection_started.set()
        try:
            assert cancel_requested.wait(timeout=5)
        finally:
            projection_finished.set()
        raise InterruptedError("relation projection readiness cancelled")

    monkeypatch.setattr(
        Config,
        "ALBUM_HAVEN_APP_DATABASE_URL",
        "postgresql://album_haven_app@localhost/app",
    )
    monkeypatch.setattr(
        state,
        "hydrate_runtime_library_state_on_startup",
        lambda _runtime: calls.append("hydrate") or True,
    )
    monkeypatch.setattr(
        state,
        "ensure_runtime_relation_projection_ready",
        warm_projection,
    )
    monkeypatch.setattr(
        state,
        "start_background_refresh_for_state",
        lambda *_args, **_kwargs: calls.append("scan"),
    )
    monkeypatch.setattr(
        postgres_connections,
        "prewarm_connection_pool",
        lambda database_url, **_kwargs: calls.append(("prewarm", database_url)),
        raising=False,
    )
    monkeypatch.setattr(
        lastfm_retry,
        "start_lastfm_retry_worker",
        lambda _runtime: calls.append("lastfm"),
    )
    monkeypatch.setattr(lastfm_retry, "stop_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(runtime_shutdown, "request_runtime_shutdown", lambda _runtime: None)
    monkeypatch.setattr(music_app._LibraryWarmupHandle, "request_stop", request_stop)

    # This case owns relation-worker cancellation; unrelated cover I/O must
    # not contact the deliberately nonexistent database or delay teardown.
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill
    monkeypatch.setattr(CoverPreviewBackfill, "start", lambda _self: None)
    monkeypatch.setattr(CoverPreviewBackfill, "stop", lambda _self: None)

    asgi_app = create_asgi_app()

    messages = []
    lifespan_finished = threading.Event()

    def run_lifespan():
        try:
            messages.extend(_run_asgi_lifespan(asgi_app))
        finally:
            lifespan_finished.set()

    lifespan_thread = threading.Thread(target=run_lifespan)
    lifespan_thread.start()
    try:
        assert projection_started.wait(timeout=2)
        assert shutdown_requested.wait(timeout=2)
        assert lifespan_finished.wait(timeout=2)
        # The pool prewarm runs on its own thread, beside the start-up work; lifespan starts the
        # Last.fm worker on its own thread, so its place among the warm-up calls is unordered.
        assert ("prewarm", "postgresql://album_haven_app@localhost/app") in calls
        assert [call for call in calls if call[0] != "prewarm" and call != "lastfm"] == ["relations"]
        assert calls.count("lastfm") == 1
        assert asgi_app.state.library_warmup_thread is not None
        assert asgi_app.state.library_warmup_thread.daemon is True
        assert projection_finished.is_set()
    finally:
        lifespan_thread.join(timeout=2)

    assert projection_finished.is_set()
    assert not lifespan_thread.is_alive()
    assert messages == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]


@pytest.mark.usefixtures("migrated_empty_library")
def test_postgres_lifespan_logs_pool_prewarm_failure_and_continues_relations(
    monkeypatch,
    caplog,
):
    import music_app
    from config import Config
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, postgres_connections, runtime_shutdown, state

    monkeypatch.setattr(state, "hydrate_runtime_scan_metadata_on_startup", lambda _runtime: None)
    calls = []
    database_url = "postgresql://album_haven_app@localhost/app"
    monkeypatch.setattr(music_app, "_POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0)

    warmed_workloads = []

    def fail_prewarm(url, *, warmers, **_options):
        calls.append(("prewarm", url))
        warmed_workloads.extend(warmers)
        raise RuntimeError("pool unavailable")

    monkeypatch.setattr(Config, "ALBUM_HAVEN_APP_DATABASE_URL", database_url)
    monkeypatch.setattr(
        postgres_connections,
        "prewarm_connection_pool",
        fail_prewarm,
        raising=False,
    )
    monkeypatch.setattr(
        state,
        "hydrate_runtime_library_state_on_startup",
        lambda _runtime: calls.append("hydrate") or True,
    )
    monkeypatch.setattr(
        state,
        "ensure_runtime_relation_projection_ready",
        lambda _runtime, **_kwargs: calls.append("relations"),
    )
    monkeypatch.setattr(
        state,
        "start_background_refresh_for_state",
        lambda *_args, **_kwargs: calls.append("scan"),
    )
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(lastfm_retry, "stop_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(runtime_shutdown, "request_runtime_shutdown", lambda _runtime: None)
    from music_app.services import gc_policy
    warmup_finished = threading.Event()
    monkeypatch.setattr(
        gc_policy, "freeze_startup_objects",
        lambda: calls.append("freeze") or warmup_finished.set(),
    )
    # Shutdown stops the warm-up thread wherever it is; this case owns the full warm-up
    # sequence, so shutdown waits for it instead of racing it.
    original_request_stop = music_app._LibraryWarmupHandle.request_stop

    def request_stop_after_warmup(handle):
        assert warmup_finished.wait(timeout=5)
        original_request_stop(handle)

    monkeypatch.setattr(music_app._LibraryWarmupHandle, "request_stop", request_stop_after_warmup)

    with caplog.at_level(logging.ERROR):
        messages = _run_asgi_lifespan(create_asgi_app())

    assert messages == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    assert ("prewarm", database_url) in calls
    assert [call for call in calls if call != ("prewarm", database_url)] == ["relations", "freeze"]
    # Every request-path pool, and a user's save (FTC-TAGS-032P), runs its first reads on each warm connection.
    assert sorted(warmed_workloads) == [
        "browse", "cover-references", "cover_inventory", "default", "save", "track-references"]
    assert "Postgres connection pool prewarm failed." in caplog.text


@pytest.mark.parametrize("warm_up_runs_first", [True, False])
def test_create_asgi_app_lifespan_marks_empty_startup_scan_pending_without_starting_it(monkeypatch, warm_up_runs_first):
    """The warm-up thread marks the cold scan pending whether it hydrates before or after the lifespan's own
    start-up calls; the lifespan does not wait for it."""
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, runtime_shutdown, state

    calls = []
    release_warm_up = _hold_the_warm_up_thread_at_its_start(monkeypatch)
    if warm_up_runs_first:
        release_warm_up()
    monkeypatch.setattr(
        state,
        "hydrate_runtime_library_state_on_startup",
        lambda app: calls.append(("hydrate", app)) or False,
    )
    monkeypatch.setattr(
        state,
        "start_background_refresh_for_state",
        lambda library_state, config, logger, *, force=False, scan_mode="background": calls.append(
            ("scan", library_state, config, logger, force, scan_mode)
        ),
    )
    monkeypatch.setattr(
        lastfm_retry, "start_lastfm_retry_worker", lambda app: calls.append(("start", app)) or release_warm_up(),
    )
    monkeypatch.setattr(lastfm_retry, "stop_lastfm_retry_worker", lambda app: calls.append(("stop", app)))
    monkeypatch.setattr(runtime_shutdown, "request_runtime_shutdown", lambda app: calls.append(("shutdown", app)))

    asgi_app = create_asgi_app()

    assert _run_asgi_lifespan(asgi_app, warm_up_finishes_first=True) == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    names = [call[0] for call in calls]
    assert [name for name in names if name != "hydrate"] == ["start", "stop", "shutdown"]
    assert names.count("hydrate") == 1 and names.index("hydrate") < names.index("stop")
    assert asgi_app.state.library_state["cold_scan_pending"] is True
    assert asgi_app.state.library_state["cold_scan_handoff_status"] == "pending"


@pytest.mark.parametrize(
    ("repair_required", "expected_scan_calls"),
    [
        (True, [(True, "background")]),
        (False, []),
    ],
)
def test_create_asgi_app_lifespan_schedules_only_incomplete_hydrated_metadata_repair(
    monkeypatch,
    repair_required,
    expected_scan_calls,
):
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, runtime_shutdown, state

    def hydrate(runtime):
        runtime.library_state["file_cache"] = {
            "C:/Generated/Artist/Album/song.mp3": {
                "path": "C:/Generated/Artist/Album/song.mp3",
                "metadata_schema_version": (
                    None if repair_required else FILE_METADATA_SCHEMA_VERSION
                ),
            }
        }
        runtime.library_state["albums"] = [object()]
        runtime.library_state["scan_metadata_repair_required"] = repair_required
        return True

    scan_calls = []
    monkeypatch.setattr(state, "hydrate_runtime_library_state_on_startup", hydrate)
    monkeypatch.setattr(
        state,
        "ensure_runtime_relation_projection_ready",
        lambda _runtime, **_kwargs: {"ready": True},
    )
    monkeypatch.setattr(
        state,
        "start_background_refresh_for_state",
        lambda _library_state, _config, _logger, *, force=False, scan_mode="background": scan_calls.append(
            (force, scan_mode)
        ),
    )
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(lastfm_retry, "stop_lastfm_retry_worker", lambda _runtime: None)
    monkeypatch.setattr(runtime_shutdown, "request_runtime_shutdown", lambda _runtime: None)

    assert _run_asgi_lifespan(create_asgi_app()) == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    assert scan_calls == expected_scan_calls


@pytest.mark.parametrize("root_query", [{}, {"surface": "albums"}], ids=["home", "albums"])
@pytest.mark.usefixtures("migrated_empty_library")
def test_empty_postgres_startup_submits_one_scan_and_keeps_root_and_status_available(monkeypatch, root_query):
    from config import Config
    from music_app import create_asgi_app
    from music_app.routes import web_asgi
    from music_app.services import lastfm_retry, postgres_connections, runtime_shutdown, state
    from music_app.services.library_roots import normalize_persisted_library_root_settings

    class MissingSnapshotAdapter:
        backend = "postgres"

        @staticmethod
        def load_snapshot_strict(_root_identity):
            return {}, 0.0, {}, 0.0, None

    class FakePsycopg:
        @staticmethod
        def connect(*_args, **_kwargs):
            raise AssertionError("empty Postgres startup test must not open a database connection")

    class FakePostgresLibraryRootSettingsStore:
        def __init__(self, config):
            self._config = config

        def load_settings(self):
            return normalize_persisted_library_root_settings(
                {
                    "main_library_roots": [
                        {
                            "id": "startup-main",
                            "path": str(Path(self._config["MUSIC_DIR"]).expanduser().resolve(strict=False)),
                            "layout_mode": "artist",
                        }
                    ]
                }
            )

    monkeypatch.setattr(
        "music_app.routes.api_read_asgi_routes.load_database_identity_status",
        lambda *_args, **_kwargs: {},
    )
    submissions = []
    monkeypatch.setattr(
        Config,
        "ALBUM_HAVEN_APP_DATABASE_URL",
        "postgresql://album_haven_app@localhost/app",
    )
    monkeypatch.setattr("music_app.services.library_roots_postgres.psycopg", FakePsycopg())
    # The placeholder database is unreachable, so prewarming would wait out the pool timeout.
    monkeypatch.setattr(postgres_connections, "prewarm_connection_pool", lambda _database_url, **_kwargs: None)
    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresLibraryRootSettingsStore,
    )
    monkeypatch.setattr(state, "select_scan_cache_adapter", lambda _config: MissingSnapshotAdapter())
    monkeypatch.setattr(state, "load_exception_overrides", lambda _config: {})
    monkeypatch.setattr(
        "music_app.services.tag_edit_recovery.reconcile_unfinished_tag_edit_intents_on_startup",
        lambda _runtime: {
            "completed": 0,
            "rolled_back": 0,
            "reconciled_external": 0,
            "failed": 0,
        },
    )
    monkeypatch.setattr(
        state._SCAN_EXECUTOR,
        "submit",
        lambda function, *args, **kwargs: submissions.append((function, args, kwargs)),
    )
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda _app: None)
    monkeypatch.setattr(lastfm_retry, "stop_lastfm_retry_worker", lambda _app: None)
    monkeypatch.setattr(runtime_shutdown, "request_runtime_shutdown", lambda _app: None)
    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(
        web_asgi,
        "PostgresLibraryBrowseRepository",
        lambda _config: types.SimpleNamespace(
            build_root_startup_preview_payload=lambda **_kwargs: {
                "artists_sidebar": [],
                "artist_groups": [],
                "artist_count": 0,
                "album_count": 0,
                "selected_artist": "",
                "payload_tier": "sidebar",
                "gallery_display_mode": "covers",
            },
            build_root_sidebar_payload=lambda **_kwargs: {
                "artists_sidebar": [],
                "artist_count": 0,
                "album_count": 0,
                "selected_artist": "",
                "payload_tier": "sidebar",
                "gallery_display_mode": "covers",
            },
        ),
    )

    asgi_app = create_asgi_app()

    assert _run_asgi_lifespan(asgi_app) == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    assert submissions == []
    assert asgi_app.state.library_state["cold_scan_pending"] is False
    root_status, _root_headers, root_body = run_asgi_request(
        asgi_app,
        "GET",
        "/albums" if root_query else "/",
    )
    status_status, _status_headers, status_body = _run_asgi_http_get(asgi_app, "/status")

    assert root_status == 200
    assert asgi_app.state.library_state["cold_scan_handoff_status"] == "started"
    assert b"window.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__" in root_body
    assert b'"scanInProgress": true' in root_body
    assert b'"scanPhase": "discovering"' in root_body
    assert status_status == 200
    assert json.loads(status_body)["scan_in_progress"] is True
    assert len(submissions) == 1
    submitted_function, submitted_args, submitted_kwargs = submissions[0]
    assert submitted_function is state._refresh_library_worker
    assert submitted_args == (
        asgi_app.state.library_state,
        asgi_app.state.config,
        asgi_app.state.logger,
        False,
    )
    assert submitted_kwargs == {}


@pytest.mark.parametrize(
    ("hydrated", "state_patch"),
    [
        (True, {}),
        (False, {"albums": [{"key": "persisted-album"}]}),
        (False, {"file_cache": {"D:/Music/track.flac": {"title": "Track"}}}),
        (False, {"scan_in_progress": True, "scan_phase": "reading", "scan_mode": "background"}),
        (False, {"last_error": "Postgres startup inventory failed"}),
    ],
    ids=[
        "durable-inventory-hydrated",
        "runtime-albums-nonempty",
        "runtime-file-cache-nonempty",
        "scan-already-active",
        "startup-failure-visible",
    ],
)
def test_create_asgi_app_lifespan_does_not_start_duplicate_or_masked_scan(
    monkeypatch,
    hydrated,
    state_patch,
):
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, runtime_shutdown, state

    scan_calls = []

    def hydrate(runtime):
        runtime.library_state.update(state_patch)
        return hydrated

    monkeypatch.setattr(state, "hydrate_runtime_library_state_on_startup", hydrate)
    monkeypatch.setattr(
        state,
        "start_background_refresh_for_state",
        lambda *args, **kwargs: scan_calls.append((args, kwargs)),
    )
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda _app: None)
    monkeypatch.setattr(lastfm_retry, "stop_lastfm_retry_worker", lambda _app: None)
    monkeypatch.setattr(runtime_shutdown, "request_runtime_shutdown", lambda _app: None)

    asgi_app = create_asgi_app()

    assert _run_asgi_lifespan(asgi_app) == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    assert scan_calls == []
    for key, value in state_patch.items():
        assert asgi_app.state.library_state[key] == value


def test_create_asgi_app_lifespan_reports_background_hydration_exception_without_blocking_startup(
    monkeypatch,
):
    from music_app import create_asgi_app
    from music_app.services import lastfm_retry, state

    failure = RuntimeError("strict Postgres query failed")
    hydration_attempted = threading.Event()
    retry_calls = []
    scan_calls = []

    def fail_hydration(_app):
        hydration_attempted.set()
        raise failure

    monkeypatch.setattr(state, "hydrate_runtime_library_state_on_startup", fail_hydration)
    monkeypatch.setattr(
        state,
        "start_background_refresh_for_state",
        lambda *args, **kwargs: scan_calls.append((args, kwargs)),
    )
    monkeypatch.setattr(lastfm_retry, "start_lastfm_retry_worker", lambda app: retry_calls.append(app))

    asgi_app = create_asgi_app()

    assert _run_asgi_lifespan(asgi_app) == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    assert hydration_attempted.wait(timeout=2)
    assert len(retry_calls) == 1
    assert scan_calls == []


def _fake_lastfm_retry_pass(lastfm_retry, monkeypatch, retry):
    """Makes the worker see waiting listens and run ``retry`` as its pass."""
    monkeypatch.setattr(lastfm_retry, "lastfm_api_enabled", lambda _config: True)
    monkeypatch.setattr(lastfm_retry, "has_sendable_scrobbles", lambda _config: True)
    monkeypatch.setattr(lastfm_retry, "retry_pending_lastfm_scrobbles", retry)


def _empty_lastfm_retry_pass():
    from music_app.services.lastfm_retry import LastfmRetryPass

    return LastfmRetryPass(summary={
        "pending_before": 0, "attempted": 0, "succeeded": 0, "failed": 0, "pending_after": 0,
    })


def test_lastfm_retry_worker_stops_on_request(app, monkeypatch):
    from music_app.services import lastfm_retry

    attempts = 0
    attempted = threading.Event()

    def fake_retry(_config):
        nonlocal attempts
        attempts += 1
        attempted.set()
        return _empty_lastfm_retry_pass()

    monkeypatch.setattr(lastfm_retry, "_IDLE_CHECK_SECONDS", 0.01)
    _fake_lastfm_retry_pass(lastfm_retry, monkeypatch, fake_retry)
    app.config["TESTING"] = False

    try:
        lastfm_retry.start_lastfm_retry_worker(app)
        assert attempted.wait(timeout=1)

        assert lastfm_retry.stop_lastfm_retry_worker(app, wait=True, timeout=1) is True
        assert lastfm_retry._WORKER_THREAD is None
        assert attempts >= 1
    finally:
        lastfm_retry.stop_lastfm_retry_worker(wait=True, timeout=1)


def test_lastfm_retry_worker_restarts_after_signal_only_stop(app, monkeypatch):
    from music_app.services import lastfm_retry

    attempts = 0
    attempted = threading.Event()

    def fake_retry(_config):
        nonlocal attempts
        attempts += 1
        attempted.set()
        return _empty_lastfm_retry_pass()

    monkeypatch.setattr(lastfm_retry, "_IDLE_CHECK_SECONDS", 1)
    _fake_lastfm_retry_pass(lastfm_retry, monkeypatch, fake_retry)
    app.config["TESTING"] = False

    try:
        lastfm_retry.start_lastfm_retry_worker(app)
        assert attempted.wait(timeout=1)
        first_thread = lastfm_retry._WORKER_THREAD

        assert lastfm_retry.stop_lastfm_retry_worker(app) is True
        attempted.clear()
        lastfm_retry.start_lastfm_retry_worker(app)

        assert attempted.wait(timeout=1)
        assert lastfm_retry._WORKER_THREAD is not first_thread
        assert attempts >= 2
    finally:
        lastfm_retry.stop_lastfm_retry_worker(wait=True, timeout=1)


class _OnePassEvent:
    """Stands in for both worker events: the first wait ends the worker."""

    def __init__(self) -> None:
        self.stopped = False
        self.waited: float | None = None

    def is_set(self) -> bool:
        return self.stopped

    def set(self) -> None:
        self.stopped = True

    def clear(self) -> None:
        pass

    def wait(self, timeout: float | None = None) -> bool:
        self.waited = timeout
        self.stopped = True
        return True


class _SynchronousThread:
    def __init__(self, *, target, name: str, daemon: bool) -> None:
        self.target = target
        self.name = name
        self.daemon = daemon

    def is_alive(self) -> bool:
        return False

    def start(self) -> None:
        self.target()

    def join(self, timeout: float | None = None) -> None:
        return None


def test_lastfm_retry_worker_pass_uses_captured_config_without_app_context(app, monkeypatch):
    from music_app.services import lastfm_retry

    retry_calls: list[object] = []
    log_calls: list[dict[str, object]] = []
    threads: list[_SynchronousThread] = []
    event = _OnePassEvent()

    def fake_retry(config):
        retry_calls.append(config)
        result = _empty_lastfm_retry_pass()
        result.summary.update({"pending_before": 1, "attempted": 1, "succeeded": 1})
        return result

    def fake_log_app_event(config, logger, action, **kwargs):
        log_calls.append({"config": config, "logger": logger, "action": action, **kwargs})

    def make_thread(*, target, name: str, daemon: bool) -> _SynchronousThread:
        thread = _SynchronousThread(target=target, name=name, daemon=daemon)
        threads.append(thread)
        return thread

    monkeypatch.setattr(lastfm_retry.threading, "Event", lambda: event)
    monkeypatch.setattr(lastfm_retry.threading, "Thread", make_thread)
    monkeypatch.setattr(lastfm_retry, "_IDLE_CHECK_SECONDS", 12.5)
    _fake_lastfm_retry_pass(lastfm_retry, monkeypatch, fake_retry)
    monkeypatch.setattr(lastfm_retry, "log_app_event", fake_log_app_event)
    app.config["TESTING"] = False
    guarded_app = _FatalFlaskContextAccess(app)

    try:
        lastfm_retry.start_lastfm_retry_worker(guarded_app)
    finally:
        lastfm_retry.stop_lastfm_retry_worker(guarded_app, wait=True, timeout=1)

    assert retry_calls == [app.config]
    assert log_calls == [
        {
            "config": app.config,
            "logger": app.logger,
            "action": "Last.fm retry pass completed",
            "attempted": 1,
            "succeeded": 1,
            "failed": 0,
            "pending_after": 0,
        }
    ]
    # Nothing is left waiting, so the worker sleeps until woken or its idle check.
    assert event.waited == pytest.approx(12.5, abs=1)
    assert threads[0].name == "albumhaven-lastfm-retry"
    assert threads[0].daemon is True


def test_lastfm_retry_worker_exception_logging_uses_captured_config_without_app_context(app, monkeypatch):
    from music_app.services import lastfm_retry

    log_calls: list[dict[str, object]] = []

    def fail_retry(_config):
        raise RuntimeError("retry exploded")

    def fake_log_app_event(config, logger, action, **kwargs):
        log_calls.append({"config": config, "logger": logger, "action": action, **kwargs})

    event = _OnePassEvent()
    monkeypatch.setattr(lastfm_retry.threading, "Event", lambda: event)
    monkeypatch.setattr(lastfm_retry.threading, "Thread", _SynchronousThread)
    _fake_lastfm_retry_pass(lastfm_retry, monkeypatch, fail_retry)
    monkeypatch.setattr(lastfm_retry, "log_app_event", fake_log_app_event)
    app.config["TESTING"] = False
    guarded_app = _FatalFlaskContextAccess(app)

    try:
        lastfm_retry.start_lastfm_retry_worker(guarded_app)
    finally:
        lastfm_retry.stop_lastfm_retry_worker(guarded_app, wait=True, timeout=1)

    assert log_calls == [
        {
            "config": app.config,
            "logger": app.logger,
            "action": "Last.fm retry worker failed",
            "level": "error",
            "error": "retry exploded",
        }
    ]


def test_create_asgi_app_serves_status_without_http_flask_bridge():
    from music_app import create_asgi_app

    asgi_app = create_asgi_app()
    route_paths = _collect_route_paths(asgi_app)

    status, headers, body = _run_asgi_http_get(asgi_app, "/status")
    docs_status, _docs_headers, _docs_body = _run_asgi_http_get(asgi_app, "/docs")
    openapi_status, _openapi_headers, _openapi_body = _run_asgi_http_get(
        asgi_app, "/openapi.json"
    )

    assert "/status" in route_paths
    assert status == 200
    assert docs_status == 404
    assert openapi_status == 404
    assert headers["content-type"].startswith("application/json")
    payload = json.loads(body)
    assert payload["scan_in_progress"] is False
    assert payload["scan_phase"] == "idle"


def test_route_collection_walks_router_and_nested_mount_shapes():
    nested_route = types.SimpleNamespace(path="/status")
    nested_mount = types.SimpleNamespace(path="/api", app=types.SimpleNamespace(routes=[nested_route]))
    synthetic_app = types.SimpleNamespace(router=types.SimpleNamespace(routes=[nested_mount]))

    assert _collect_route_paths(synthetic_app) == ["/api", "/api/status"]


def test_route_method_collection_uses_prefixed_nested_paths():
    nested_route = types.SimpleNamespace(path="/status", methods={"GET"})
    nested_mount = types.SimpleNamespace(path="/api", app=types.SimpleNamespace(routes=[nested_route]))
    synthetic_app = types.SimpleNamespace(router=types.SimpleNamespace(routes=[nested_mount]))

    assert _collect_route_methods(synthetic_app) == {"/api/status": {"GET"}}


def test_postgres_warmup_loads_scan_timestamp_without_inventory_hydration(monkeypatch):
    import asyncio
    from music_app import _start_library_warmup

    monkeypatch.setattr("music_app._POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0)
    completed = threading.Event()
    calls = []
    runtime = types.SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://test/isolated"},
        logger=logging.getLogger("test-metadata-only-warmup"),
        library_state={"last_scan": 0.0, "file_cache": {}},
    )

    def load_metadata(app):
        calls.append("metadata")
        app.library_state["last_scan"] = 1609459200.0

    def ensure_relations(app, **_options):
        from datetime import datetime

        calls.append("relations")
        assert app.library_state["last_scan"] == 1609459200.0
        assert isinstance(app.relation_projection_startup_started_at, datetime)
        completed.set()

    def unexpected_inventory_hydration(_app):
        raise AssertionError("PostgreSQL startup must not load full inventory")

    handle = _start_library_warmup(
        runtime, unexpected_inventory_hydration, ensure_relations,
        unexpected_inventory_hydration, lambda _url: None,
        hydrate_metadata=load_metadata,
    )
    try:
        assert completed.wait(5)
        assert calls == ["metadata", "relations"]
        assert runtime.library_state["file_cache"] == {}
    finally:
        asyncio.run(handle.stop())


def test_postgres_warmup_metadata_failure_does_not_skip_relation_initialization(monkeypatch):
    import asyncio
    from music_app import _start_library_warmup

    monkeypatch.setattr("music_app._POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0)
    completed = threading.Event()
    runtime = types.SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://test/isolated"},
        logger=logging.getLogger("test-metadata-failure-warmup"), library_state={},
    )

    def broken_metadata(_runtime):
        raise RuntimeError("metadata unavailable")

    handle = _start_library_warmup(
        runtime, lambda _app: None, lambda *_args, **_kwargs: completed.set(),
        lambda _app: None, lambda _url: None, hydrate_metadata=broken_metadata,
    )
    try:
        assert completed.wait(2), "Optional timestamp failure must not skip relation initialization"
    finally:
        asyncio.run(handle.stop())


def test_postgres_warmup_runs_recovery_before_metadata_without_full_hydration(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from music_app import _start_library_warmup

    monkeypatch.setattr("music_app._POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0)
    calls = []
    runtime = SimpleNamespace(config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated/test"}, logger=Mock())
    handle = _start_library_warmup(
        runtime,
        lambda _runtime: calls.append("full_hydrate"),
        lambda _runtime, **_kwargs: calls.append("relations"),
        lambda *_args, **_kwargs: calls.append("scan"),
        lambda _url: calls.append("prewarm"),
        hydrate_metadata=lambda _runtime: calls.append("metadata"),
        recover_persistence=lambda _runtime: calls.append("recovery"),
        freeze_startup_objects=lambda: calls.append("freeze"),
    )
    asyncio.run(handle.stop(timeout_seconds=2))
    assert "prewarm" in calls
    # Start-up objects are frozen once warm-up is done, so later full collections skip them.
    assert [call for call in calls if call != "prewarm"] == ["recovery", "metadata", "relations", "freeze"]


@pytest.mark.parametrize("outdated", [True, False])
def test_postgres_warmup_rereads_files_stored_by_an_older_metadata_reader(monkeypatch, outdated):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from music_app import _start_library_warmup

    monkeypatch.setattr("music_app._POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0)
    calls = []
    runtime = SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated/test"},
        logger=Mock(), library_state={},
    )
    handle = _start_library_warmup(
        runtime,
        lambda _runtime: calls.append("full_hydrate"),
        lambda _runtime, **_kwargs: calls.append("relations"),
        lambda _state, _config, _logger, **kwargs: calls.append(("scan", kwargs)),
        lambda _url: None,
        metadata_repair_required=lambda _runtime: calls.append("check") or outdated,
    )
    handle._worker.join(timeout=2)
    assert not handle._worker.is_alive()
    expected_scan = [("scan", {"force": True, "scan_mode": "background"})] if outdated else []
    assert calls == ["relations", "check", *expected_scan]


def test_postgres_warmup_still_repairs_metadata_when_the_relation_journal_is_retained(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from music_app import _start_library_warmup

    monkeypatch.setattr("music_app._POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0)
    calls = []

    def retained_journal(_runtime, **_kwargs):
        calls.append("relations")
        raise RuntimeError("Legacy publication differs from the scoped source rebuild; journal retained.")

    runtime = SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated/test"},
        logger=Mock(), library_state={},
    )
    handle = _start_library_warmup(
        runtime,
        lambda _runtime: None,
        retained_journal,
        lambda _state, _config, _logger, **kwargs: calls.append(("scan", kwargs)),
        lambda _url: None,
        metadata_repair_required=lambda _runtime: calls.append("check") or True,
    )
    handle._worker.join(timeout=2)
    assert not handle._worker.is_alive()
    assert calls == ["relations", "check", ("scan", {"force": True, "scan_mode": "background"})]
    runtime.logger.exception.assert_called_once_with("Postgres relation warm-up failed.")

@pytest.mark.parametrize("lease_held_elsewhere", [True, False])
def test_postgres_metadata_repair_scan_runs_once_across_instances_sharing_a_database(monkeypatch, lease_held_elsewhere):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from music_app import _start_library_warmup

    monkeypatch.setattr("music_app._POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0)
    calls = []
    lease = SimpleNamespace(release=lambda: calls.append("release"))
    runtime = SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated/test"},
        logger=Mock(), library_state={},
    )
    handle = _start_library_warmup(
        runtime,
        lambda _runtime: None,
        lambda _runtime, **_kwargs: None,
        lambda _state, _config, _logger, **_kwargs: calls.append("scan"),
        lambda _url: None,
        metadata_repair_required=lambda _runtime: True,
        acquire_metadata_repair_lease=lambda _runtime: None if lease_held_elsewhere else lease,
    )
    handle._worker.join(timeout=2)
    assert not handle._worker.is_alive()
    assert calls == ([] if lease_held_elsewhere else ["scan", "release"])


def test_lifespan_compiles_templates_without_rendering_before_first_request(monkeypatch):
    from jinja2 import DictLoader, Template
    from music_app import create_asgi_app

    app = create_asgi_app()
    environment = app.state.templates.env
    environment.loader = DictLoader({
        "index.html": "{% include 'fragment.html' %}",
        "fragment.html": "{{ viewer }}",
    })
    def unexpected_render(*_args, **_kwargs):
        raise AssertionError("Startup must compile templates without rendering request data")
    with monkeypatch.context() as startup_patch:
        startup_patch.setattr(Template, "render", unexpected_render)
        assert _run_asgi_lifespan(app) == [
            {"type": "lifespan.startup.complete"},
            {"type": "lifespan.shutdown.complete"},
        ]
    def unexpected_compile(*_args, **_kwargs):
        raise AssertionError("First request should reuse templates compiled at startup")
    monkeypatch.setattr(environment, "compile", unexpected_compile)
    assert environment.get_template("index.html").render(viewer="first viewer") == "first viewer"


def test_lifespan_template_warmup_preserves_template_reload():
    from jinja2 import DictLoader
    from music_app import create_asgi_app

    app = create_asgi_app()
    environment = app.state.templates.env
    source = {"index.html": "before"}
    environment.loader = DictLoader(source)
    assert environment.auto_reload is True
    assert _run_asgi_lifespan(app)[0] == {"type": "lifespan.startup.complete"}
    before = environment.get_template("index.html")
    source["index.html"] = "after"
    after = environment.get_template("index.html")
    assert after is not before
    assert after.render() == "after"


def test_the_browse_warm_up_never_builds_the_root_gallery_page_or_the_full_sidebar(monkeypatch):
    # 11-28: the root page and the whole artist sidebar on every warm connection slowed the first request.
    from music_app.services import library_browse_postgres as browse
    from music_app.services.postgres_first_requests import first_request_warmers

    whole_library = []
    for name in (
        "build_root_startup_preview_payload", "build_root_sidebar_payload", "build_projected_root_sidebar_payload",
        "build_root_counts_payload", "build_library_loose_tracks_payload",
    ):
        monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, name,
                            lambda _self, *_args, _name=name, **_kwargs: whole_library.append(_name))
    zero_row = []
    for name in ("build_search_payload", "build_selected_artist_payload", "build_cover_state_entries_by_paths"):
        monkeypatch.setattr(browse.PostgresLibraryBrowseRepository, name,
                            lambda _self, *args, _name=name, **kwargs: zero_row.append((_name, args, kwargs)))

    first_request_warmers({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated/test"})["browse"](
        lambda *_args, **_kwargs: None
    )

    assert whole_library == []
    assert [name for name, _args, _kwargs in zero_row] == [
        "build_cover_state_entries_by_paths", "build_selected_artist_payload", "build_search_payload",
    ]
    selected = zero_row[1][2]["query_params"]
    assert "root_sidebar" not in selected, "the selected-artist read never builds the whole sidebar"


def test_library_warmup_preloads_tag_formats_before_it_reports_complete(monkeypatch):
    # FTC-TAGS-032P: the first save after a start imported every mutagen format inside its media writes.
    import music_app
    from music_app import _start_library_warmup

    monkeypatch.setattr(music_app, "_POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0.0)
    runtime = types.SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        logger=logging.getLogger("test-library-warmup-tag-formats"),
        library_state={},
    )
    seen = []

    handle = _start_library_warmup(
        runtime,
        lambda _runtime: (_ for _ in ()).throw(AssertionError("hydrate must not run")),
        lambda _runtime, cancel_requested=None, yield_to_requests=False: seen.append("relations"),
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("scan must not start")),
        lambda _database_url: None,
        preload_tag_formats=lambda: seen.append(("formats", runtime.library_state.get("startup_warmup_complete"))),
    )
    handle._worker.join(timeout=5)

    assert not handle._worker.is_alive()
    assert seen == [("formats", None), "relations"]
    assert runtime.library_state["startup_warmup_complete"] is True


@pytest.mark.parametrize("fails", (False, True))
def test_library_warmup_loads_the_cover_certificates_after_the_relations(monkeypatch, fails):
    """The first remote cover after a start would otherwise wait for them, and the first page must not."""
    import music_app
    from music_app import _start_library_warmup

    monkeypatch.setattr(music_app, "_POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0.0)
    seen = []
    runtime = types.SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        logger=logging.getLogger("test-library-warmup-certificates"),
        library_state={},
    )

    def load():
        seen.append(("certificates", runtime.library_state.get("startup_warmup_complete")))
        if fails:
            raise OSError("the certificate file cannot be read now")

    handle = _start_library_warmup(
        runtime,
        lambda _runtime: None,
        lambda _runtime, **_options: seen.append(("relations", None)),
        lambda *_args, **_options: None,
        lambda _database_url: None,
        freeze_startup_objects=lambda: seen.append(("frozen", None)) or 0,
        preload_cover_certificates=load,
    )
    handle._worker.join(timeout=5)

    assert not handle._worker.is_alive()
    assert seen == [("relations", None), ("certificates", None), ("frozen", None)]
    assert runtime.library_state["startup_warmup_complete"] is True


def test_preload_tag_formats_imports_the_formats_mutagen_file_loads_lazily():
    script = (
        "import sys\n"
        "from music_app.services.metadata import preload_tag_formats\n"
        "lazy = ('mutagen.mp3', 'mutagen.asf', 'mutagen.flac', 'mutagen.easymp4', 'mutagen.mp4')\n"
        "assert not any(name in sys.modules for name in lazy), [n for n in lazy if n in sys.modules]\n"
        "preload_tag_formats()\n"
        "assert all(name in sys.modules for name in lazy), [n for n in lazy if n not in sys.modules]\n"
    )
    result = subprocess.run([sys.executable, "-c", script], cwd=str(Path(__file__).resolve().parents[2]),
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr


def test_library_warmup_marks_startup_warmup_complete_only_after_its_last_step(monkeypatch, caplog):
    import music_app
    from music_app import _start_library_warmup

    monkeypatch.setattr(music_app, "_POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0.0)
    runtime = types.SimpleNamespace(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app"},
        logger=logging.getLogger("test-library-warmup-complete"),
        library_state={},
    )
    seen_during = []

    def ensure_relations(_runtime, cancel_requested=None, yield_to_requests=False):
        seen_during.append(("relations", runtime.library_state.get("startup_warmup_complete")))

    def freeze_startup_objects():
        seen_during.append(("freeze", runtime.library_state.get("startup_warmup_complete")))
        return 0

    handle = _start_library_warmup(
        runtime,
        lambda _runtime: (_ for _ in ()).throw(AssertionError("hydrate must not run")),
        ensure_relations,
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("scan must not start")),
        lambda _database_url: None,
        freeze_startup_objects=freeze_startup_objects,
    )
    with caplog.at_level(logging.INFO, logger=runtime.logger.name):
        handle._worker.join(timeout=5)

    assert not handle._worker.is_alive()
    assert seen_during == [("relations", None), ("freeze", None)]
    assert runtime.library_state["startup_warmup_complete"] is True
    frozen_lines = [record.getMessage() for record in caplog.records if "Start-up objects frozen" in record.getMessage()]
    assert len(frozen_lines) == 1
    assert re.fullmatch(r"Start-up objects frozen for garbage collection: 0 elapsed_ms=\d+", frozen_lines[0])
