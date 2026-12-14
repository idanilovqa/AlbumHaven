"""The one-time original-year repair (0289) as an idle step of the MusicBrainz worker.

Original years stored before the compilation and 2-in-1 rule are recomputed from stored rows,
one keyed batch per idle pass, until the completion marker is set; then the step does nothing.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone

_LOG = logging.getLogger(__name__)
BATCH_SIZE = 500


class OriginalYearRepair:
    def __init__(self, repository, *, now: Callable[[], datetime] | None = None, batch_size: int = BATCH_SIZE):
        self._repository = repository
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._batch_size = batch_size
        self._done = False

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        if self._done:
            return {"processed": False}
        progress = self._repository.repair_original_years(limit=self._batch_size, observed_at=self._now())
        if progress is None or progress["completed"]:
            self._done = True
        if progress is None:
            return {"processed": False}
        _LOG.info("Original-year repair: %d of %d album decisions checked, %d repaired",
                  progress["checked"], progress["total"], progress["repaired"])
        return {"processed": True, "state": "succeeded", "original_year_repair": progress}
