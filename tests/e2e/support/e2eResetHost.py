"""The E2E reset host: one server process serves fresh apps across functional invocations (P9-CI-031).

Harness code only. The harness serves `E2EResetHost` instead of the app. Between two invocations it quiesces the host,
puts the database and media back to their fixture state, and resumes it:

- quiesce holds new requests (503), waits for those in flight, runs the app's own lifespan shutdown
  (the code a production stop runs), cancels the delayed work still waiting, joins every executor's
  workers, and fails if any thread or asyncio task is alive that was not running before the first
  app started (a worker the app handed to a module-level owner counts too);
- resume reopens the runtime the shutdown closed, empties every registered process state
  (`process_state_registry`), and builds a new app with `create_asgi_app` and its own lifespan
  startup, the code a production start runs.

The harness calls quiesce only after an invocation's Playwright run has exited and resume before
the next one starts, so no browser is attached while the host has no app. Any request that still
arrives then is held with a 503 and counted, and resume reports the count (`held`), which the
harness fails the invocation on: a test can never meet the hold unnoticed.

The host refuses to exist without ALBUM_HAVEN_E2E_RESET_TOKEN, and every reset request must carry
that token in a header. Production has no reset surface: no app serves these paths, and no
production source builds the host or calls `reopen_runtime`.
"""

from __future__ import annotations

import asyncio
import hmac
import os
import threading
from collections.abc import Callable

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.dependencies import models
from starlette.concurrency import run_in_threadpool
from starlette.responses import PlainTextResponse

from music_app import create_asgi_app
from music_app.services.process_state_registry import cancel_timers, reset_process_state
from music_app.services.route_templates import describe_endpoints
from music_app.services.runtime_shutdown import drain_registered_executors, reopen_runtime

E2E_RESET_TOKEN_ENV = "ALBUM_HAVEN_E2E_RESET_TOKEN"
E2E_RESET_TOKEN_HEADER = "x-album-haven-e2e-reset-token"
E2E_QUIESCE_PATH = "/__e2e/reset/quiesce"
E2E_RESUME_PATH = "/__e2e/reset/resume"
E2E_RESET_PATHS = frozenset({E2E_QUIESCE_PATH, E2E_RESUME_PATH})
_SETTLE_TIMEOUT_SECONDS = 60.0
# Pools the server itself keeps across apps: AnyIO's threadpool and asyncio's default executor.
_SERVER_THREAD_PREFIXES = ("AnyIO worker thread", "asyncio_")

e2e_reset_router = APIRouter()


class E2EResetHost:
    """An ASGI app that serves the reset routes and forwards every other request to the current app."""

    def __init__(self, create_app: Callable[[], object] = create_asgi_app) -> None:
        self._token = str(os.environ.get(E2E_RESET_TOKEN_ENV) or "").strip()
        if not self._token:
            raise RuntimeError(f"The E2E reset host needs {E2E_RESET_TOKEN_ENV}.")
        self._create_app = create_app
        self._app = None
        self._lifespan = None
        self._in_flight = 0
        self._held = 0
        self._settled: asyncio.Condition | None = None
        self._reset_lock: asyncio.Lock | None = None
        self._server_threads = set(threading.enumerate())
        self._server_tasks: set[asyncio.Task] = set()
        self._control = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        self._control.state.e2e_reset_host = self
        self._control.include_router(e2e_reset_router)
        # Otherwise the first reset request reads this file, and what a reset is measured to read depends on whether
        # an earlier one in the process did.
        describe_endpoints(self._control)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            await self._serve_lifespan(receive, send)
        elif scope["type"] == "http" and scope["path"] in E2E_RESET_PATHS:
            await self._control(scope, receive, send)
        elif self._app is None and scope["type"] == "websocket":
            self._held += 1
            await send({"type": "websocket.close", "code": 1013})
        elif self._app is None:
            self._held += 1
            await PlainTextResponse("Resetting for the next E2E invocation.", status_code=503,
                                    headers={"Retry-After": "1"})(scope, receive, send)
        else:
            app = self._app
            self._in_flight += 1
            try:
                await app(scope, receive, send)
            finally:
                self._in_flight -= 1
                async with self._settled:
                    self._settled.notify_all()

    async def _serve_lifespan(self, receive, send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                self._settled, self._reset_lock = asyncio.Condition(), asyncio.Lock()
                self._server_tasks = set(asyncio.all_tasks())
                try:
                    await self._start_app()
                except BaseException as error:
                    await send({"type": "lifespan.startup.failed", "message": str(error)})
                    raise
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                if self._lifespan is not None:
                    await self._stop_app()
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def _start_app(self) -> None:
        app = await run_in_threadpool(self._create_app)
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        self._app, self._lifespan = app, lifespan

    async def _stop_app(self) -> None:
        lifespan, self._app, self._lifespan = self._lifespan, None, None
        await lifespan.__aexit__(None, None, None)

    def authorize(self, request: Request) -> None:
        supplied = str(request.headers.get(E2E_RESET_TOKEN_HEADER) or "")
        if not hmac.compare_digest(supplied.encode(), self._token.encode()):
            raise HTTPException(status_code=403, detail="Forbidden")

    async def quiesce(self) -> dict[str, object]:
        async with self._reset_lock:
            if self._lifespan is None:
                raise HTTPException(status_code=409, detail="The host is already quiesced.")
            app = self._app
            self._app = None
            async with self._settled:
                if not await _wait_for(self._settled, lambda: self._in_flight == 0):
                    self._app = app
                    raise HTTPException(status_code=503, detail=f"{self._in_flight} requests did not finish.")
            await self._stop_app()
            del app
            timers, executors, threads = await run_in_threadpool(self._settle)
            tasks = self._left_tasks()
            if threads or tasks:
                raise HTTPException(status_code=500, detail={
                    "error": "The stopped app left work running.", "threads": threads, "tasks": tasks})
            return {"status": "quiesced", "timers": timers, "executors": executors}

    async def resume(self) -> dict[str, object]:
        async with self._reset_lock:
            if self._lifespan is not None:
                raise HTTPException(status_code=409, detail="The host is not quiesced.")
            reopened, reset = await run_in_threadpool(_reset_runtime)
            await self._start_app()
            held, self._held = self._held, 0
            return {"status": "resumed", "executors": reopened, "reset": list(reset), "held": held}

    def _left_tasks(self) -> list[str]:
        """The asyncio tasks alive now that were not running before the first app started, other
        than the reset request's own."""
        current = asyncio.current_task()
        return sorted(
            f"{_coroutine_name(task)} ({task.get_name()})" for task in asyncio.all_tasks()
            if task is not current and task not in self._server_tasks and not _is_server_task(task)
        )

    def _settle(self) -> tuple[int, int, list[str]]:
        timers = cancel_timers(timeout=_SETTLE_TIMEOUT_SECONDS)
        executors = drain_registered_executors(timeout=_SETTLE_TIMEOUT_SECONDS)
        left = [thread for thread in threading.enumerate()
                if thread not in self._server_threads and not thread.name.startswith(_SERVER_THREAD_PREFIXES)
                and thread is not threading.current_thread()]
        for thread in left:
            thread.join(_SETTLE_TIMEOUT_SECONDS / max(len(left), 1))
        return timers, executors, sorted(thread.name for thread in left if thread.is_alive())


def _coroutine_name(task: asyncio.Task) -> str:
    code = getattr(task.get_coro(), "cr_code", None)
    return getattr(code, "co_qualname", None) or getattr(code, "co_name", "?")


def _is_server_task(_task: asyncio.Task) -> bool:
    """A task the server runs for itself; uvicorn runs no other while no request is in flight."""
    return False


def reopen_without_stopped_apps() -> int:
    """`reopen_runtime`, once nothing holds the stopped app: FastAPI remembers what kind of function each route
    handler is, and through the handler the whole app."""
    for remembered in (models._is_gen_callable_cached, models._is_async_gen_callable_cached,
                       models._is_coroutine_callable_cached):
        remembered.cache_clear()
    return reopen_runtime()


def _reset_runtime() -> tuple[int, tuple[str, ...]]:
    return reopen_without_stopped_apps(), reset_process_state()


async def _wait_for(condition: asyncio.Condition, predicate: Callable[[], bool]) -> bool:
    try:
        await asyncio.wait_for(condition.wait_for(predicate), _SETTLE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return False
    return True


def _host(request: Request) -> E2EResetHost:
    host = request.app.state.e2e_reset_host
    host.authorize(request)
    return host


@e2e_reset_router.post("/__e2e/reset/quiesce")
async def quiesce_for_e2e_reset(request: Request):
    """Stops the current app with its own shutdown and proves nothing it left still runs."""
    return await _host(request).quiesce()


@e2e_reset_router.post("/__e2e/reset/resume")
async def resume_after_e2e_reset(request: Request):
    """Reopens the runtime, empties the registered process state, and starts a new app."""
    return await _host(request).resume()
