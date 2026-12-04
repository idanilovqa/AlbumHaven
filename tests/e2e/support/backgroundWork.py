"""Drains the app's module-level background executors in this process.

Work they queued keeps running after the call that queued it: a counted contract
would measure it against the next interaction, and a test cleanup that truncates
tables would deadlock with it.
"""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor


# Module-level executors that keep running after the request that queued their
# work: cover preview renders, the admission step that queues them, a finished
# lookup's card-preview preparation, and cache writes such as a queued gallery
# projection refresh.
_BACKGROUND_EXECUTORS = (
    ("music_app.services.cover_lookup_runtime", ("_REMOTE_PREVIEW_PREPARATION_EXECUTOR",)),
    ("music_app.services.covers", (
        "_COVER_VARIANT_ADMISSION_EXECUTOR",
        "_COVER_VARIANT_PREWARM_EXECUTOR",
        "_COVER_VARIANT_INTERACTIVE_EXECUTOR",
        "_COVER_VARIANT_FOREGROUND_EXECUTOR",
    )),
    ("music_app.services.cache", ("_CACHE_WRITE_EXECUTOR",)),
)


def _quiesce(executor, timeout: float) -> None:
    """Returns once every task queued on `executor` before the call has finished:
    one barrier task per worker can only all start after the earlier tasks end."""
    workers = int(getattr(executor, "_max_workers", 1) or 1)
    barrier = threading.Barrier(workers + 1)
    futures = [executor.submit(barrier.wait, timeout) for _ in range(workers)]
    barrier.wait(timeout)
    for future in futures:
        future.result(timeout)


def _join_static_gzip_warmup(timeout: float) -> None:
    """Waits for the static gzip warm-up an earlier app creation started: it
    walks the app's static folder once per process, never for a request."""
    module = sys.modules.get("music_app.services.compressed_static_files")
    if module is None:
        return
    for thread in threading.enumerate():
        if thread.name == module.WARMUP_THREAD_NAME:
            thread.join(timeout)
            if thread.is_alive():
                raise TimeoutError(f"{thread.name} did not finish within {timeout}s")


def quiesce_background_executors(timeout: float = 30.0) -> None:
    """Drains the app's module-level background executors that are loaded, and
    the static gzip warm-up. An admission step may queue renders, so the
    executors are drained in order, twice."""
    _join_static_gzip_warmup(timeout)
    for _round in range(2):
        for module_name, names in _BACKGROUND_EXECUTORS:
            module = sys.modules.get(module_name)
            for name in names if module is not None else ():
                executor = getattr(module, name)
                # A test may stand in its own recorder for an executor; only a
                # real pool has work of its own to drain.
                if isinstance(executor, ThreadPoolExecutor):
                    _quiesce(executor, timeout)
