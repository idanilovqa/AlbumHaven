"""Every background job kind and hosted service.

A family moves out of the web process by registering here (slices 2-5 of the design) and by its web-side
starter checking `music_app.worker.web_runs_background(config)`. Registrations live in `register` (not at
import), so the bounded-interaction discovery sees each `JobKind(...)` inside a function.
"""

from __future__ import annotations

from music_app.worker.runner import Registry


def register(registry: Registry) -> None:
    """Adds every job kind and hosted service to `registry`."""
