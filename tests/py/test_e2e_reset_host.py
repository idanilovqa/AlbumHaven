"""The harness's E2E reset host serves fresh apps in one process; production cannot reach it (P9-CI-031)."""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.routing import _endpoint_context_cache

from music_app.services import process_state_registry, runtime_shutdown
from tests.e2e.support import e2eResetHost
from tests.e2e.support.e2eResetHost import (
    E2E_QUIESCE_PATH,
    E2E_RESET_PATHS,
    E2E_RESET_TOKEN_ENV,
    E2E_RESET_TOKEN_HEADER,
    E2E_RESUME_PATH,
    E2EResetHost,
)
from tests.py.asgi_testing import EventLoopWatchdog, collect_route_methods, decode_json, run_asgi_request, run_asgi_request_async

TOKEN = "e2e-reset-test-token"
ROOT = Path(__file__).resolve().parents[2]
HEADERS = {E2E_RESET_TOKEN_HEADER: TOKEN}


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv(E2E_RESET_TOKEN_ENV, TOKEN)
    monkeypatch.setattr(process_state_registry, "_RESETS", {})
    # The ASGI test client's watchdog thread and heartbeat task are this test server's own, as
    # AnyIO's workers are a server's.
    monkeypatch.setattr(e2eResetHost, "_SERVER_THREAD_PREFIXES",
                        (*e2eResetHost._SERVER_THREAD_PREFIXES, "asgi-event-loop-watchdog"))
    monkeypatch.setattr(e2eResetHost, "_is_server_task",
                        lambda task: getattr(task.get_coro(), "cr_code", None) is EventLoopWatchdog._beat.__code__)
    yield TOKEN
    # A failed round trip must not leave this process's executors shut down for later tests. A shut-down
    # executor's idle workers end only once each takes its stop signal, so reopening waits for them first.
    with runtime_shutdown._EXECUTOR_REGISTRY_LOCK:
        stopped_workers = [thread for executor in runtime_shutdown._REGISTERED_EXECUTORS if executor._shutdown
                           for thread in tuple(executor._threads)]
    # Threads only: holding the executors themselves would keep the stopped app's alive past reopening.
    for thread in stopped_workers:
        thread.join(30)
    del stopped_workers
    e2eResetHost.reopen_without_stopped_apps()


# A module-level owner the stand-in apps hand their leaked work to, as an app could hand a worker to
# a module's own state: it outlives the app, so the leak check must still count it.
_MODULE_OWNED: list[object] = []


async def _idle() -> None:
    await asyncio.Event().wait()


class StubApps:
    """Builds small apps whose lifespans start a thread, a task and an executor and stop them
    with the production shutdown call, as the real app's lifespan does."""

    def __init__(self) -> None:
        self.built = 0
        self.leak_thread = False
        self.leak_task = False
        self.release = threading.Event()

    def __call__(self) -> FastAPI:
        self.built += 1
        generation, stubs = self.built, self

        @asynccontextmanager
        async def lifespan(app):
            stop = threading.Event()
            worker = threading.Thread(target=(stubs.release if stubs.leak_thread else stop).wait,
                                      name=f"stub-worker-{generation}", daemon=True)
            worker.start()
            task = asyncio.get_running_loop().create_task(_idle(), name=f"stub-task-{generation}")
            if stubs.leak_thread or stubs.leak_task:
                _MODULE_OWNED.extend((worker, task))
            app.state.executor = runtime_shutdown.create_daemon_executor(
                max_workers=1, thread_name_prefix=f"stub-executor-{generation}")
            yield
            stop.set()
            if not stubs.leak_task:
                task.cancel()
            runtime_shutdown.request_runtime_shutdown()

        app = FastAPI(lifespan=lifespan)

        @app.get("/generation")
        def read_generation():
            return {"generation": generation, "ran": app.state.executor.submit(lambda: True).result(5)}

        app.state.library_state = {"albums": []}
        return app


async def _lifespan(host, *messages):
    """Runs the host's lifespan through `messages`, then leaves it waiting for the next one."""
    inbox: asyncio.Queue = asyncio.Queue()
    sent: list[str] = []
    for message in messages:
        inbox.put_nowait({"type": message})

    async def send(message):
        sent.append(message["type"])

    task = asyncio.get_running_loop().create_task(host({"type": "lifespan"}, inbox.get, send))
    while len(sent) < len(messages) and not task.done():
        await asyncio.sleep(0.01)
    return task, inbox, sent


async def _shutdown(task, inbox, sent):
    inbox.put_nowait({"type": "lifespan.shutdown"})
    await task
    assert sent[-1] == "lifespan.shutdown.complete"


async def _post(host, path, headers=HEADERS):
    status, _headers, body = await run_asgi_request_async(host, "POST", path, headers=headers)
    return status, decode_json(body) if body.startswith(b"{") else body


async def _get(host, path="/generation"):
    status, _headers, body = await run_asgi_request_async(host, "GET", path)
    return status, decode_json(body) if status == 200 else body


@pytest.mark.parametrize("token_set", [False, True])
def test_no_app_serves_the_reset_paths(monkeypatch, token_set):
    from music_app import create_asgi_app

    if token_set:
        monkeypatch.setenv(E2E_RESET_TOKEN_ENV, TOKEN)
    else:
        monkeypatch.delenv(E2E_RESET_TOKEN_ENV, raising=False)
    app = create_asgi_app()

    assert not {path for path in collect_route_methods(app) if path.startswith("/__e2e/")}
    for path in sorted(E2E_RESET_PATHS):
        status, _headers, _body = run_asgi_request(app, "POST", path, headers=HEADERS)
        assert status == 404


def test_the_host_refuses_to_exist_without_the_token(monkeypatch):
    monkeypatch.delenv(E2E_RESET_TOKEN_ENV, raising=False)

    with pytest.raises(RuntimeError, match=E2E_RESET_TOKEN_ENV):
        E2EResetHost(StubApps())


def _production_sources() -> list[Path]:
    """The package and every launcher: the root entrypoints and each script that starts the app."""
    launchers = [script for script in sorted((ROOT / "scripts").rglob("*.py"))
                 if any(name in script.read_text(encoding="utf-8") for name in ("create_asgi_app", "uvicorn"))]
    return [*sorted(ROOT.glob("*.py")), *launchers, *sorted((ROOT / "music_app").rglob("*.py"))]


def test_no_production_source_builds_the_host_or_reopens_the_runtime():
    """Only the harness's host, which needs the token, reopens a shut-down runtime and drains its
    executors; no launcher and nothing the package runs does, and none names the reset."""
    definitions = ROOT / "music_app" / "services" / "runtime_shutdown.py"
    sources = _production_sources()
    assert {ROOT / "app.py", ROOT / "start_https.py", ROOT / "scripts" / "render_capabilities_demo.py",
            definitions} <= set(sources)
    for source in sources:
        text = source.read_text(encoding="utf-8")
        assert "tests.e2e" not in text and "E2EResetHost" not in text, source
        assert E2E_RESET_TOKEN_ENV not in text and "/__e2e/" not in text, source
        if source != definitions:
            assert "reopen_runtime(" not in text and "drain_registered_executors(" not in text, source


@pytest.mark.parametrize("supplied", [None, "", "wrong-token", TOKEN + "x"])
def test_a_reset_request_without_the_exact_token_is_forbidden(token, supplied):
    stubs = StubApps()

    async def scenario():
        host = E2EResetHost(stubs)
        lifespan = await _lifespan(host, "lifespan.startup")
        for path in (E2E_QUIESCE_PATH, E2E_RESUME_PATH):
            assert (await _post(host, path, {} if supplied is None else {E2E_RESET_TOKEN_HEADER: supplied}))[0] == 403
        assert (await _get(host))[1]["generation"] == 1
        await _shutdown(*lifespan)

    asyncio.run(scenario())


def test_quiesce_stops_the_app_and_resume_serves_a_new_one(token, monkeypatch):
    # Executors that earlier tests of this process closed are forgotten by a resume too, so they are not counted.
    monkeypatch.setattr(runtime_shutdown, "_REGISTERED_EXECUTORS", [])
    stubs = StubApps()
    owned = ["stale"]
    process_state_registry.register_process_state("test.owned", owned.clear)

    async def scenario():
        host = E2EResetHost(stubs)
        lifespan = await _lifespan(host, "lifespan.startup")
        assert await _get(host) == (200, {"generation": 1, "ran": True})
        assert (await _post(host, E2E_RESUME_PATH))[0] == 409

        executors = len(runtime_shutdown._REGISTERED_EXECUTORS)
        for generation in (2, 3):
            status, body = await _post(host, E2E_QUIESCE_PATH)
            assert status == 200 and body["status"] == "quiesced", body
            assert runtime_shutdown.runtime_shutdown_requested()
            assert (await _get(host))[0] == 503
            closed = []

            async def record(message):
                closed.append(message)

            await host({"type": "websocket", "path": "/ws"}, asyncio.Queue().get, record)
            assert closed == [{"type": "websocket.close", "code": 1013}]
            assert (await _post(host, E2E_QUIESCE_PATH))[0] == 409
            owned.append("stale")

            status, body = await _post(host, E2E_RESUME_PATH)
            assert status == 200 and body["status"] == "resumed" and body["reset"] == ["test.owned"]
            # Both requests that met the hold, the GET and the websocket, are reported.
            assert body["held"] == 2
            assert owned == []
            assert not runtime_shutdown.runtime_shutdown_requested()
            # The new app's executor runs work; the stopped app's executor is forgotten, not reopened.
            assert await _get(host) == (200, {"generation": generation, "ran": True})
            assert len(runtime_shutdown._REGISTERED_EXECUTORS) == executors
        await _shutdown(*lifespan)

    asyncio.run(scenario())
    # The last app's shutdown signals its threads and does not wait (wait=False, as production's): each
    # ends once it wakes, which a loaded machine can delay past this line.
    for thread in [thread for thread in threading.enumerate() if thread.name.startswith("stub-")]:
        thread.join(5)
    assert not [thread for thread in threading.enumerate() if thread.name.startswith("stub-")]


@pytest.mark.parametrize("leak", ["thread", "task"])
def test_quiesce_fails_while_the_stopped_app_left_work_running(token, monkeypatch, leak):
    stubs = StubApps()
    setattr(stubs, f"leak_{leak}", True)
    monkeypatch.setattr(e2eResetHost, "_SETTLE_TIMEOUT_SECONDS", 0.5)

    async def scenario():
        host = E2EResetHost(stubs)
        lifespan = await _lifespan(host, "lifespan.startup")
        status, body = await _post(host, E2E_QUIESCE_PATH)
        assert status == 500
        detail = body["detail"]
        assert detail["error"] == "The stopped app left work running."
        if leak == "thread":
            assert detail["threads"] == ["stub-worker-1"] and detail["tasks"] == []
        else:
            assert detail["threads"] == [] and detail["tasks"][0].endswith("(stub-task-1)")
        stubs.release.set()
        _MODULE_OWNED.clear()
        for task in asyncio.all_tasks():
            if task.get_name() == "stub-task-1":
                task.cancel()
        await _shutdown(*lifespan)

    asyncio.run(scenario())


def test_around_the_apps_own_shutdown_and_start_the_host_reads_no_file_and_no_row(token, monkeypatch):
    """The app's shutdown and start are production code with their own bounded-interaction entries;
    the host adds a fixed amount of work whatever the library holds."""
    import psycopg

    from music_app.services import postgres_connections
    from tests.py.bounded_interactions import OperationCounts
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    # As in a new process: no earlier test's reset has made FastAPI remember the two handlers.
    for handler in (e2eResetHost.quiesce_for_e2e_reset, e2eResetHost.resume_after_e2e_reset):
        _endpoint_context_cache.pop(id(handler), None)
    stubs = StubApps()
    process_state_registry.register_process_state("test.owned", lambda: None)

    def run(albums: int) -> dict[str, int]:
        counts = OperationCounts()

        def counted(original, metric):
            def call(*args, **kwargs):
                counts.count(metric)
                return original(*args, **kwargs)
            return call

        async def scenario():
            host = E2EResetHost(stubs)
            lifespan = await _lifespan(host, "lifespan.startup")
            host._app.state.library_state = {"albums": [{"album_id": index} for index in range(albums)]}
            with monkeypatch.context() as patch, count_filesystem_and_media(monkeypatch, counts):
                patch.setattr(psycopg, "connect", counted(psycopg.connect, "sql_statements"))
                for name in ("pooled_connection", "leased_connection", "session_connection"):
                    patch.setattr(postgres_connections, name, counted(getattr(postgres_connections, name), "pool_leases"))
                for path in (E2E_QUIESCE_PATH, E2E_RESUME_PATH):
                    status, body = await _post(host, path)
                    assert status == 200, body
            await _shutdown(*lifespan)

        asyncio.run(scenario())
        # The host's final shutdown is a process exit; the next run starts as a new process would.
        runtime_shutdown.reopen_runtime()
        return {metric: getattr(counts, metric) for metric in (
            "filesystem_enumerations", "stat_calls", "open_calls", "sql_statements", "pool_leases")}

    assert run(1) == run(40_000) == dict.fromkeys(
        ("filesystem_enumerations", "stat_calls", "open_calls", "sql_statements", "pool_leases"), 0)
