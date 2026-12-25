"""Real children on the Selector loop that serves Windows deployments."""

from __future__ import annotations

import asyncio
import subprocess
import threading
import time

import pytest


def child_threads_left(before: set[threading.Thread], seconds: float) -> list[threading.Thread]:
    """The pipe and wait threads started since `before` that are still alive after up to `seconds`.

    enumerate() is read again every round: it also lists a thread whose start() has not finished, which is
    not alive yet and cannot be joined. Threads an earlier test left behind are that test's leak."""
    deadline = time.monotonic() + seconds
    while True:
        alive = [
            thread for thread in threading.enumerate()
            if thread.name in ("child-process-wait", "child-process-pipe") and thread not in before
        ]
        if not alive or time.monotonic() >= deadline:
            return alive
        time.sleep(0.02)


def on_selector_loop(scenario):
    loop = asyncio.SelectorEventLoop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(asyncio.wait_for(scenario, 60))
    finally:
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()
        asyncio.set_event_loop(None)


@pytest.fixture
def children(monkeypatch):
    started: list[subprocess.Popen] = []

    class RecordedPopen(subprocess.Popen):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self.requested_flags = kwargs.get("creationflags", 0)
            started.append(self)

    monkeypatch.setattr(subprocess, "Popen", RecordedPopen)
    yield started
    # A failed scenario must not leave its children, and their threads, to the tests after it.
    for child in started:
        if child.poll() is None:
            child.kill()
