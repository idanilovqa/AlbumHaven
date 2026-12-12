"""Quiesce and resume routes for an in-place E2E reset (P9-CI-031).

The harness keeps one app running across functional invocations. Between two invocations it
quiesces the app, puts the database and media back to their fixture state, and resumes it: the
resume empties every registered process state (`process_state_registry`) and restarts the
library watcher, so the app answers as a freshly started one would.

These routes exist only in an app created with `create_asgi_app(allow_e2e_reset=True)` while
ALBUM_HAVEN_E2E_RESET_TOKEN is set, and each request must carry that token in a header. Every
production launcher creates the app without that argument, so it refuses to start while the
variable is set (`refuse_e2e_reset_token`).
"""

from __future__ import annotations

import hmac
import os
from collections.abc import Mapping

from fastapi import APIRouter, HTTPException, Request

from music_app.services.process_state_registry import reset_process_state
from music_app.services.runtime_shutdown import drain_registered_executors


E2E_RESET_TOKEN_ENV = "ALBUM_HAVEN_E2E_RESET_TOKEN"
E2E_RESET_TOKEN_HEADER = "x-album-haven-e2e-reset-token"
E2E_QUIESCE_PATH = "/__e2e/reset/quiesce"
E2E_RESUME_PATH = "/__e2e/reset/resume"
E2E_RESET_PATHS = frozenset({E2E_QUIESCE_PATH, E2E_RESUME_PATH})
_DRAIN_TIMEOUT_SECONDS = 60.0

e2e_reset_router = APIRouter()


def e2e_reset_token(environ: Mapping[str, str] = os.environ) -> str:
    return str(environ.get(E2E_RESET_TOKEN_ENV) or "").strip()


def refuse_e2e_reset_token(*, allow_e2e_reset: bool, environ: Mapping[str, str] = os.environ) -> str:
    """The reset token an app may serve with, or a refusal to start.

    Only the E2E harness creates an app that allows the reset; any other start with the variable
    set is a production start that must not expose these routes.
    """
    token = e2e_reset_token(environ)
    if token and not allow_e2e_reset:
        raise RuntimeError(
            f"{E2E_RESET_TOKEN_ENV} is set: Album Haven refuses to start, because the E2E reset "
            "routes are for the test harness only. Unset the variable."
        )
    return token if allow_e2e_reset else ""


def _authorize(request: Request) -> None:
    expected = str(getattr(request.app.state, "e2e_reset_token", "") or "")
    supplied = str(request.headers.get(E2E_RESET_TOKEN_HEADER) or "")
    if not expected or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Forbidden")


@e2e_reset_router.post("/__e2e/reset/quiesce")
def quiesce_for_e2e_reset(request: Request):
    """Stops the library watcher and waits until the background work already queued has ended."""
    _authorize(request)
    supervisor = getattr(request.app.state, "library_watch_supervisor", None)
    watch_service = getattr(request.app.state, "library_watch_service", None)
    if supervisor is not None:
        supervisor.stop()
    if watch_service is not None:
        watch_service.stop()
    executors = drain_registered_executors(timeout=_DRAIN_TIMEOUT_SECONDS)
    request.app.state.e2e_reset_quiesced = True
    return {"status": "quiesced", "executors": executors}


@e2e_reset_router.post("/__e2e/reset/resume")
def resume_after_e2e_reset(request: Request):
    """Empties every registered process state and restarts the library watcher."""
    _authorize(request)
    if not getattr(request.app.state, "e2e_reset_quiesced", False):
        raise HTTPException(status_code=409, detail="The app is not quiesced.")
    reset = reset_process_state()
    supervisor = getattr(request.app.state, "library_watch_supervisor", None)
    watch_service = getattr(request.app.state, "library_watch_service", None)
    if watch_service is not None:
        watch_service.start()
    if supervisor is not None:
        supervisor.start()
    request.app.state.e2e_reset_quiesced = False
    return {"status": "resumed", "reset": list(reset)}
