"""One-time passes over the stored MusicBrainz album decisions, as an idle step of the worker.

First the original-year repair (0289): original years stored before the compilation and 2-in-1
rule are recomputed from stored rows. Then the track-order backfill (0396): decisions stored
before the matcher proposed track orders get their proposals. Each runs one keyed batch per idle
pass until its completion marker is set; then the step does nothing.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone

_LOG = logging.getLogger(__name__)
BATCH_SIZE = 500
# (repository method, result key, log line) for each pass, in the order they run.
_PASSES = (
    ("repair_original_years", "original_year_repair",
     "Original-year repair: {checked} of {total} album decisions checked, {repaired} repaired"),
    ("backfill_track_order_proposals", "track_order_backfill",
     "Track-order backfill: {checked} of {total} album decisions checked, {proposed} proposed"),
)


class OneTimeDecisionPasses:
    def __init__(self, repository, *, now: Callable[[], datetime] | None = None, batch_size: int = BATCH_SIZE):
        self._repository = repository
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._batch_size = batch_size
        self._pending = list(_PASSES)

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        while self._pending:
            method, key, line = self._pending[0]
            progress = getattr(self._repository, method)(limit=self._batch_size, observed_at=self._now())
            if progress is None or progress["completed"]:
                self._pending.pop(0)
            if progress is None:
                continue
            _LOG.info(line.format(**progress))
            return {"processed": True, "state": "succeeded", key: progress}
        return {"processed": False}
