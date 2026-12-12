"""The E2E reset host: one server process serves fresh apps across functional invocations (P9-CI-031).

The harness serves `E2EResetHost` instead of the app. Between two invocations it quiesces the host,
puts the database and media back to their fixture state, and resumes it:

- quiesce holds new requests (503), waits for those in flight, runs the app's own lifespan shutdown
  (the code a production stop runs), cancels the delayed work still waiting, joins every executor's
  workers, and fails if any thread or task the app started is still alive;
- resume reopens the runtime the shutdown closed, empties every registered process state
  (`process_state_registry`), and builds a new app with `create_asgi_app` and its own lifespan
  startup, the code a production start runs.

The host exists only where the harness builds it, with ALBUM_HAVEN_E2E_RESET_TOKEN set, and every
reset request must carry that token in a header. Every production launcher creates the app
without `allow_e2e_reset`, so it refuses to start while the variable is set
(`refuse_e2e_reset_token`).
"""

from __future__ import annotations

import asyncio
import hmac
import threading
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import PlainTextResponse

from music_app.services.process_state_registry import (
    E2E_RESET_TOKEN_ENV,
    cancel_timers,
    e2e_reset_token,
    reset_process_state,
)
from music_app.services.runtime_shutdown import drain_registered_executors, reopen_runtime_after_e2e_reset

E2E_RESET_TOKEN_HEADER = "x-album-haven-e2e-reset-token"
E2E_QUIESCE_PATH = "/__e2e/reset/quiesce"
E2E_RESUME_PATH = "/__e2e/reset/resume"
E2E_RESET_PATHS = frozenset({E2E_QUIESCE_PATH, E2E_RESUME_PATH})
_SETTLE_TIMEOUT_SECONDS = 60.0
_APP_PACKAGE = str(Path(__file__).resolve().parents[1])
_HOST_SOURCE = str(Path(__file__).resolve())
# Pools the server itself keeps across apps: AnyIO's threadpool and asyncio's default executor.
_SERVER_THREAD_PREFIXES = ("AnyIO worker thread", "asyncio_")

e2e_reset_router = APIRouter()


def refuse_e2e_reset_token(*, allow_e2e_reset: bool) -> None:
    """Refuses a start while the token is set, unless the E2E reset host builds the app. Every
    production launcher calls `create_asgi_app()` without `allow_e2e_reset`, so it refuses."""
    if e2e_reset_token() and not allow_e2e_reset:
        raise RuntimeError(
            f"{E2E_RESET_TOKEN_ENV} is set: Album Haven refuses to start, because the E2E reset "
            "host is for the test harness only. Unset the variable."
        )


def _create_harness_app():
    from music_app import create_asgi_app

    return create_asgi_app(allow_e2e_reset=True)


class E2EResetHost:
    """An ASGI app that serves the reset routes and forwards every other request to the current app."""

    def __init__(self, create_app: Callable[[], object] = _create_harness_app) -> None:
        self._token = e2e_reset_token()
        if not self._token:
            raise RuntimeError(f"The E2E reset host needs {E2E_RESET_TOKEN_ENV}.")
        self._create_app = create_app
        self._app = None
        self._lifespan = None
        self._in_flight = 0
        self._settled: asyncio.Condition | None = None
        self._reset_lock: asyncio.Lock | None = None
        self._server_threads = set(threading.enumerate())
        self._control = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
        self._control.state.e2e_reset_host = self
        self._control.include_router(e2e_reset_router)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            await self._serve_lifespan(receive, send)
        elif scope["type"] == "http" and scope["path"] in E2E_RESET_PATHS:
            await self._control(scope, receive, send)
        elif self._app is None and scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1013})
        elif self._app is None:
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
            tasks = _app_tasks()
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
            return {"status": "resumed", "executors": reopened, "reset": list(reset)}

    def _settle(self) -> tuple[int, int, list[str]]:
        timers = cancel_timers(timeout=_SETTLE_TIMEOUT_SECONDS)
        executors = drain_registered_executors(timeout=_SETTLE_TIMEOUT_SECONDS)
        left = [thread for thread in threading.enumerate()
                if thread not in self._server_threads and not thread.name.startswith(_SERVER_THREAD_PREFIXES)
                and thread is not threading.current_thread()]
        for thread in left:
            thread.join(_SETTLE_TIMEOUT_SECONDS / max(len(left), 1))
        return timers, executors, sorted(thread.name for thread in left if thread.is_alive())


def _reset_runtime() -> tuple[int, tuple[str, ...]]:
    return reopen_runtime_after_e2e_reset(), reset_process_state()


async def _wait_for(condition: asyncio.Condition, predicate: Callable[[], bool]) -> bool:
    try:
        await asyncio.wait_for(condition.wait_for(predicate), _SETTLE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return False
    return True


def _app_tasks() -> list[str]:
    """The asyncio tasks still running code of this package, other than the host's own."""
    current = asyncio.current_task()
    left = []
    for task in asyncio.all_tasks():
        code = getattr(task.get_coro(), "cr_code", None)
        if (
            task is not current and code is not None and code.co_filename.startswith(_APP_PACKAGE)
            and code.co_filename != _HOST_SOURCE
        ):
            left.append(f"{code.co_qualname if hasattr(code, 'co_qualname') else code.co_name} ({task.get_name()})")
    return sorted(left)


def _host(request: Request) -> E2EResetHost:
    host = request.app.state.e2e_reset_host
    host.authorize(request)
    return host


@e2e_reset_router.post("/__e2e/reset/quiesce")
async def quiesce_for_e2e_reset(request: Request):
    """Stops the current app with its own shutdown and proves nothing it started still runs."""
    return await _host(request).quiesce()


@e2e_reset_router.post("/__e2e/reset/resume")
async def resume_after_e2e_reset(request: Request):
    """Reopens the runtime, empties the registered process state, and starts a new app."""
    return await _host(request).resume()
