"""One-time passes over the stored MusicBrainz album decisions, as an idle step of the worker.

First the original-year repair (0289): original years stored before the compilation and 2-in-1
rule are recomputed from stored rows. Then the track-order backfill (0396): decisions stored
before the matcher proposed track orders get their proposals. Then the release-group editions
pass (0408): each group decided before it is browsed once (one MusicBrainz request), only with a
client. Then the release-group tags pass (0411): each decided group stored without tags is
looked up once, only with a client. Then the edition placement pass (0765): each album matched before
it learns where its edition's own songs stand, only with a client. Each runs one keyed batch per idle pass until its
completion marker is set; then the step does nothing.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timezone

from music_app.services.musicbrainz_release_identity import (
    GROUP_EDITIONS_BATCH,
    backfill_edition_placement,
    backfill_release_group_editions,
    backfill_release_group_tags,
)

_LOG = logging.getLogger(__name__)
BATCH_SIZE = 500
# (repository method, result key, log line) for each pass, in the order they run.
_PASSES = (
    ("repair_original_years", "original_year_repair",
     "Original-year repair: {checked} of {total} album decisions checked, {repaired} repaired"),
    ("backfill_track_order_proposals", "track_order_backfill",
     "Track-order backfill: {checked} of {total} album decisions checked, {proposed} proposed"),
    ("backfill_release_group_editions", "release_group_editions_backfill",
     "Release-group editions: {checked} of {total} groups checked, {requeued} artists requeued"),
    ("backfill_release_group_tags", "release_group_tags_backfill",
     "Release-group tags: {checked} of {total} groups checked"),
    ("backfill_edition_placement", "edition_placement_backfill",
     "Edition placement: {checked} of {total} groups checked"),
)


class OneTimeDecisionPasses:
    def __init__(self, repository, *, now: Callable[[], datetime] | None = None, batch_size: int = BATCH_SIZE,
                 client=None):
        self._repository = repository
        self._client = client
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._batch_size = batch_size
        self._pending = list(_PASSES)

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        while self._pending:
            method, key, line = self._pending[0]
            run = getattr(self, f"_{method}", None) or getattr(self._repository, method)
            progress = run(limit=self._batch_size, observed_at=self._now())
            if progress is None or progress["completed"]:
                self._pending.pop(0)
            if progress is None:
                continue
            _LOG.info(line.format(**progress))
            return {"processed": True, "state": "succeeded", key: progress}
        return {"processed": False}

    def _backfill_release_group_editions(self, *, limit: int, observed_at: datetime) -> dict[str, object] | None:
        if self._client is None:
            return None
        return backfill_release_group_editions(self._repository, self._client, observed_at=observed_at,
                                               limit=min(limit, GROUP_EDITIONS_BATCH))

    def _backfill_release_group_tags(self, *, limit: int, observed_at: datetime) -> dict[str, object] | None:
        if self._client is None:
            return None
        return backfill_release_group_tags(self._repository, self._client, observed_at=observed_at,
                                           limit=min(limit, GROUP_EDITIONS_BATCH))

    def _backfill_edition_placement(self, *, limit: int, observed_at: datetime) -> dict[str, object] | None:
        if self._client is None:
            return None
        return backfill_edition_placement(self._repository, self._client, observed_at=observed_at,
                                          limit=min(limit, GROUP_EDITIONS_BATCH))
