"""Which registered route answers a request, by its path template."""

from __future__ import annotations

import re

from fastapi.routing import iter_route_contexts
from starlette.routing import Mount, compile_path


def matched_route_path(app, method: str, path: str) -> str | None:
    """The template of the first HTTP route or mount of `app` that answers `method` on `path`."""
    for pattern, methods, template in _routes(app):
        if (methods is None or method in methods) and pattern.match(path):
            return template
    return None


def _routes(app) -> list[tuple[re.Pattern[str], set[str] | None, str]]:
    """Every route in matching order. `app.routes` holds an included router as one entry without a path."""
    count, routes = getattr(app, "_route_templates", (None, []))
    if count != len(app.routes):
        routes = []
        for route in iter_route_contexts(app.routes):
            if isinstance(route.original_route, Mount):
                routes.append((compile_path(route.path + "/{path:path}")[0], None, route.path))
            elif route.methods:
                routes.append((compile_path(route.path)[0], route.methods, route.path))
        app._route_templates = (len(app.routes), routes)
    return routes
