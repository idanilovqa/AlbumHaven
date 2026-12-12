"""The E2E reset host serves fresh apps in one process, and only where the harness builds it (P9-CI-031)."""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI

from music_app.routes import e2e_reset_asgi
from music_app.routes.e2e_reset_asgi import (
    E2E_QUIESCE_PATH,
    E2E_RESET_PATHS,
    E2E_RESET_TOKEN_HEADER,
    E2E_RESUME_PATH,
    E2EResetHost,
)
from music_app.services import process_state_registry, runtime_shutdown
from music_app.services.process_state_registry import E2E_RESET_TOKEN_ENV
from tests.py.asgi_testing import collect_route_methods, decode_json, run_asgi_request, run_asgi_request_async

TOKEN = "e2e-reset-test-token"
ROOT = Path(__file__).resolve().parents[2]
HEADERS = {E2E_RESET_TOKEN_HEADER: TOKEN}


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv(E2E_RESET_TOKEN_ENV, TOKEN)
    monkeypatch.setattr(process_state_registry, "_RESETS", {})
    # The ASGI test client's watchdog is this test server's own thread, as AnyIO's workers are a server's.
    monkeypatch.setattr(e2e_reset_asgi, "_SERVER_THREAD_PREFIXES",
                        (*e2e_reset_asgi._SERVER_THREAD_PREFIXES, "asgi-event-loop-watchdog"))
    yield TOKEN
    # A failed round trip must not leave this process's executors shut down for later tests.
    runtime_shutdown.reopen_runtime_after_e2e_reset()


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


def test_a_production_start_refuses_while_the_token_is_set(monkeypatch):
    from music_app import create_asgi_app

    monkeypatch.setenv(E2E_RESET_TOKEN_ENV, TOKEN)
    with pytest.raises(RuntimeError, match=f"{E2E_RESET_TOKEN_ENV} is set: Album Haven refuses to start"):
        create_asgi_app()


@pytest.mark.parametrize("token_set", [False, True])
def test_no_app_serves_the_reset_paths(monkeypatch, token_set):
    from music_app import create_asgi_app

    if token_set:
        monkeypatch.setenv(E2E_RESET_TOKEN_ENV, TOKEN)
    else:
        monkeypatch.delenv(E2E_RESET_TOKEN_ENV, raising=False)
    app = create_asgi_app(allow_e2e_reset=token_set)

    assert not {path for path in collect_route_methods(app) if path.startswith("/__e2e/")}
    for path in sorted(E2E_RESET_PATHS):
        status, _headers, _body = run_asgi_request(app, "POST", path, headers=HEADERS)
        assert status == 404


def test_the_host_refuses_to_exist_without_the_token(monkeypatch):
    monkeypatch.delenv(E2E_RESET_TOKEN_ENV, raising=False)

    with pytest.raises(RuntimeError, match=E2E_RESET_TOKEN_ENV):
        E2EResetHost(StubApps())
    with pytest.raises(RuntimeError, match="Only the E2E reset host"):
        runtime_shutdown.reopen_runtime_after_e2e_reset()


def test_only_the_harness_builds_the_host_or_allows_the_reset():
    sources = [ROOT / "app.py", ROOT / "start_https.py", *sorted((ROOT / "music_app").rglob("*.py"))]
    owner = ROOT / "music_app" / "routes" / "e2e_reset_asgi.py"
    for source in sources:
        if source != owner:
            text = source.read_text(encoding="utf-8")
            assert "E2EResetHost" not in text and "allow_e2e_reset=True" not in text, source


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


def test_quiesce_stops_the_app_and_resume_serves_a_new_one(token):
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
            assert owned == []
            assert not runtime_shutdown.runtime_shutdown_requested()
            # The new app's executor runs work; the stopped app's executor is forgotten, not reopened.
            assert await _get(host) == (200, {"generation": generation, "ran": True})
            assert len(runtime_shutdown._REGISTERED_EXECUTORS) == executors
        await _shutdown(*lifespan)

    asyncio.run(scenario())
    assert not [thread for thread in threading.enumerate() if thread.name.startswith("stub-")]


@pytest.mark.parametrize("leak", ["thread", "task"])
def test_quiesce_fails_while_the_stopped_app_left_work_running(token, monkeypatch, leak):
    stubs = StubApps()
    setattr(stubs, f"leak_{leak}", True)
    monkeypatch.setattr(e2e_reset_asgi, "_APP_PACKAGE", str(Path(__file__).resolve()))
    monkeypatch.setattr(e2e_reset_asgi, "_SETTLE_TIMEOUT_SECONDS", 0.5)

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
        for task in asyncio.all_tasks():
            if task.get_name() == "stub-task-1":
                task.cancel()
        await _shutdown(*lifespan)

    asyncio.run(scenario())


def test_quiesce_and_resume_contract_does_no_library_database_or_filesystem_work(token, monkeypatch):
    """Around the app's own shutdown and start (the production code, measured by its own entries),
    the host does a fixed amount of work whatever the library holds: it reads no file and no row."""
    import psycopg

    from music_app.services import postgres_connections
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    stubs = StubApps()
    process_state_registry.register_process_state("test.owned", lambda: None)

    def run(albums: int) -> OperationCounts:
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
        runtime_shutdown.reopen_runtime_after_e2e_reset()
        return counts

    for interaction_id in (
        "py:routes/e2e_reset_asgi.py#quiesce_for_e2e_reset",
        "py:routes/e2e_reset_asgi.py#resume_after_e2e_reset",
    ):
        measure_scale_pair(
            interaction_id=interaction_id,
            small=1,
            large=40_000,
            run=run,
            budgets={"filesystem_enumerations": 0, "stat_calls": 0, "open_calls": 0,
                     "sql_statements": 0, "pool_leases": 0},
            growth=("stat_calls", 0),
        )
