"""A page's template response, rendered off the event loop."""
from __future__ import annotations

from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response


async def render_page(templates: Any, request: Request, name: str, context: dict[str, Any], **kwargs: Any) -> Response:
    """`templates.TemplateResponse` in a worker thread: rendering, and the file checks Jinja's auto_reload makes
    for the template and its includes, are synchronous work that would hold every other request on the loop.
    The app compiles every template at start-up; a test app without that start-up also compiles on first render
    (run 51391604744: 349 ms on /account).
    The caller builds the context first, on the loop, with everything that needs the request, session or database."""
    return await run_in_threadpool(templates.TemplateResponse, request, name, context, **kwargs)
