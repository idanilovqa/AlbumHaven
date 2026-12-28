"""The worker of the Edits Queue's Approve all and Undo all: it decides the recorded run a batch at a time.

The run is a row in Postgres (0930), so the worker keeps nothing of its own but the albums of the batch it is on,
for the page to show: it is woken when one is recorded, and at start it goes on with one a stop left open. Requests
go first between batches.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timezone

from starlette.concurrency import run_in_threadpool

from music_app.services import foreground_requests

_LOGGER = logging.getLogger(__name__)
# A batch that could not be stored is tried again this many times before the run ends where it stands.
_TRIES = 3
_RETRY_SECONDS = 5.0


class EditsQueueDecisionRunner:
    def __init__(self, runs, *, now=lambda: datetime.now(timezone.utc), retry_seconds: float = _RETRY_SECONDS,
                 after_undo: Callable[[int], None] = lambda _account_id: None,
                 after_run: Callable[[], None] = lambda: None) -> None:
        self._runs = runs
        self._after_undo, self._after_run = after_undo, after_run
        self._now = now
        self._retry_seconds = retry_seconds
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        # The albums of the batch being decided now; none between batches.
        self.saving_albums: tuple[str, ...] = ()

    def start(self) -> None:
        self._wake.set()
        self._task = asyncio.create_task(self._run(), name="albumhaven-edits-queue-decisions")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def wake(self) -> None:
        self._wake.set()

    async def _run(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            await self.decide_open_run()

    async def decide_open_run(self) -> None:
        """Decide the open run to its end; after _TRIES failures in a row it ends where it stands. The written loose
        tracks a batch undid are owed their old tags: ``after_undo`` is told, batch by batch, so a stop loses none."""
        failures = 0
        while True:
            try:
                more, _decided, undone_by = await run_in_threadpool(self._decide_batch)
                if undone_by is not None:
                    self._after_undo(undone_by)
                if not more:
                    self._after_run()
                    return
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as error:
                failures += 1
                # No traceback is formatted on the event loop (BI-08).
                _LOGGER.warning("A batch of the Edits Queue's changes was not decided: %s.", type(error).__name__)
                if failures == _TRIES:
                    await self._end()
                    return
                await asyncio.sleep(self._retry_seconds)

    def _decide_batch(self) -> tuple[bool, int, int | None]:
        foreground_requests.step_aside()
        try:
            return self._runs.decide_next(observed_at=self._now(), on_batch=self._saving)
        finally:
            self.saving_albums = ()

    def _saving(self, album_keys: list[str]) -> None:
        self.saving_albums = tuple(album_keys)

    async def _end(self) -> None:
        try:
            await run_in_threadpool(self._runs.fail, observed_at=self._now())
        except Exception as error:
            # The run stays open: the next start goes on with it.
            _LOGGER.warning("The Edits Queue's run could not be ended: %s.", type(error).__name__)


def decision_runner(app) -> EditsQueueDecisionRunner | None:
    return getattr(app.state, "edits_queue_decision_runner", None)
