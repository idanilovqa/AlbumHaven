"""Passes over the stored MusicBrainz album decisions, as an idle step of the worker.

First the original-year repair (0289): original years stored before the compilation and 2-in-1
rule are recomputed from stored rows. Then the track-order backfill (0396): decisions stored
before the matcher proposed track orders get their proposals. Then the release-group editions
pass (0408): each group decided before it is browsed once (one MusicBrainz request), only with a
client. Then the release-group tags pass (0411): each decided group stored without tags is
looked up once, only with a client. Each runs one keyed batch per idle pass until its completion marker is set.

After them, and only with a client, the albums that show an edition and wait to learn where its own songs
stand (0765) are read as they come, by their mark; without one the step does nothing. So are the original releases of
the groups a series lists in several local editions (0957).

Last, the release groups last looked up more than 30 days ago are looked up again (0938), so albums' genres follow
MusicBrainz: one batch of 20 a minute at most, the first ten minutes after the worker's first idle pass, never at
start-up. Every batch is an idle step of its own, so queued work goes before the next one.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from music_app.services.musicbrainz_release_identity import (
    GROUP_EDITIONS_BATCH,
    backfill_release_group_editions,
    backfill_release_group_tags,
    read_due_editions,
    read_due_originals,
    refresh_release_groups,
)

_LOG = logging.getLogger(__name__)
BATCH_SIZE = 500
REFRESH_AFTER_START = timedelta(minutes=10)
REFRESH_EVERY = timedelta(minutes=1)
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
    ("backfill_genre_missing_flags", "genre_missing_backfill",
     "Albums of release groups without a genre: {checked} of {total} groups checked"),
)


class OneTimeDecisionPasses:
    def __init__(self, repository, *, now: Callable[[], datetime] | None = None, batch_size: int = BATCH_SIZE,
                 client=None):
        self._repository = repository
        self._client = client
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._batch_size = batch_size
        self._pending = list(_PASSES)
        self._refresh_at: datetime | None = None

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        # Several lanes can be at the same pass: each takes away the one it ran, never whichever is first by then.
        while pending := self._pending:
            method, key, line = ran = pending[0]
            run = getattr(self, f"_{method}", None) or getattr(self._repository, method)
            progress = run(limit=self._batch_size, observed_at=self._now())
            if progress is None or progress["completed"]:
                self._pending = [one for one in self._pending if one is not ran]
            if progress is None:
                continue
            _LOG.info(line.format(**progress))
            return {"processed": True, "state": "succeeded", key: progress}
        read = read_due_editions(self._repository, self._client) if self._client is not None else None
        if read is None:
            return self._read_originals() or self._refresh_groups()
        _LOG.info("Edition placement: {groups} groups read, {left} albums left".format(**read))
        return {"processed": True, "state": "succeeded", "edition_placement": read}

    def _read_originals(self) -> dict[str, object] | None:
        read = read_due_originals(self._repository, self._client, observed_at=self._now()) if self._client else None
        if read is None:
            return None
        _LOG.info("Original releases of albums listed in several editions: {groups} groups read".format(**read))
        return {"processed": True, "state": "succeeded", "group_originals": read}

    def _refresh_groups(self) -> dict[str, object]:
        now = self._now()
        if self._refresh_at is None:
            self._refresh_at = now + REFRESH_AFTER_START
        if self._client is None or now < self._refresh_at:
            return {"processed": False}
        self._refresh_at = now + REFRESH_EVERY
        refreshed = refresh_release_groups(self._repository, self._client, observed_at=now)
        if refreshed is None:
            return {"processed": False}
        _LOG.info("Release-group refresh: {checked} groups checked, {stored} stored".format(**refreshed))
        return {"processed": True, "state": "succeeded", "release_group_refresh": refreshed}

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
