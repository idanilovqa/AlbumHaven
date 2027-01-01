"""Reads the Discogs pages of the members of the library's bands (Delivery 7, 0634), which name their other bands.

The step that keeps an artist's family links asks for the pages (``want_pages``); the enrichment worker reads one per
call, when nothing else waits for Discogs. What a page says is stored like any other Discogs artist's (0530).
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from music_app.services.discogs_metadata import discogs_rests
from music_app.services.musicbrainz_artist_family_postgres import CLAIM_FOR, failure_rest
from music_app.services.musicbrainz_discogs_fallback_postgres import upsert_discogs_artist
from music_app.services.musicbrainz_enrichment_postgres import _aware_utc, _connect, _row_mapping, _transaction

_LOGGER = logging.getLogger(__name__)
JOB_KIND = "artist_family_discogs_page"
# The one-time fill's progress is a count: read now and then, not after every page.
PROGRESS_EVERY_SECONDS = 15.0


class FamilyDiscogsPagesRepository:
    def __init__(self, config, *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or _connect

    def _run(self, *steps: Callable[[Any], Any]) -> Any:
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                return [step(connection) for step in steps][-1]

    def claim_due(self, *, now: datetime) -> int | None:
        params = {"now": _aware_utc(now), "until": _aware_utc(now) + CLAIM_FOR}
        row = self._run(lambda connection: connection.execute(_CLAIM, params).fetchone())
        return int(_row_mapping(row)["discogs_artist_id"]) if row is not None else None

    def store(self, *, artist_id: int, artist: Mapping[str, object] | None, observed_at: datetime) -> None:
        """The page's facts; None: Discogs has no such artist (any more), and what is stored stays."""
        observed = _aware_utc(observed_at)
        steps = [lambda connection: connection.execute(_READ, {"id": artist_id, "observed_at": observed})]
        if artist is not None:
            steps.insert(0, lambda connection: upsert_discogs_artist(connection, dict(artist), observed))
        self._run(*steps)

    def store_failure(self, *, artist_id: int, observed_at: datetime) -> None:
        def fail(connection) -> None:
            row = connection.execute("select failure_count from integration.discogs_family_people"
                                     " where discogs_artist_id = %(id)s for update", {"id": artist_id}).fetchone()
            failures = int(_row_mapping(row)["failure_count"]) + 1
            connection.execute(
                "update integration.discogs_family_people set failure_count = %(failures)s, due_at = %(due_at)s"
                " where discogs_artist_id = %(id)s",
                {"id": artist_id, "failures": failures, "due_at": _aware_utc(observed_at) + failure_rest(failures)})
        self._run(fail)

    def store_rest(self, *, artist_id: int, observed_at: datetime) -> None:
        """Discogs asked for a rest: no failure of this artist, which stays the first in line."""
        self._run(lambda connection: connection.execute(
            "update integration.discogs_family_people set due_at = %(due_at)s where discogs_artist_id = %(id)s",
            {"id": artist_id, "due_at": _aware_utc(observed_at)}))

    def fill_progress(self) -> dict[str, object] | None:
        """How far the one-time fill of 0634 is; None once it is over, which this call may be the first to see."""
        row = self._run(lambda connection: connection.execute(_FILL_PROGRESS).fetchone())
        found = _row_mapping(row) if row is not None else {}
        return found if found and (found["looking"] or found["waiting"]) else None


class FamilyDiscogsPagesProcessor:
    """Reads one due member's Discogs page per call."""

    def __init__(self, *, repository, discogs, now: Callable[[], datetime] | None = None,
                 rests: Callable[[], bool] = discogs_rests,
                 progress: Callable[[Mapping[str, object]], None] | None = None) -> None:
        self._repository = repository
        self._discogs = discogs
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._rests = rests
        self._progress = progress
        # Until a look says otherwise: the one-time fill may still be running.
        self._fill_open = True
        self._progress_due = 0.0

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        result = self._read_next()
        if self._fill_open and time.monotonic() >= self._progress_due:
            self._progress_due = time.monotonic() + PROGRESS_EVERY_SECONDS
            self._report()
        return result

    def _report(self) -> None:
        try:
            found = self._repository.fill_progress()
        except Exception as error:  # noqa: BLE001 - a status line must not stop the worker
            _LOGGER.warning("The progress of the family members' Discogs pages was not read: %s", type(error).__name__)
            return
        self._fill_open = found is not None
        if self._progress is not None:
            total, waiting = (int(found["total"]), int(found["waiting"])) if found else (0, 0)
            self._progress({"family_discogs_fill_in_progress": self._fill_open,
                            "family_discogs_fill_checked": total - waiting, "family_discogs_fill_total": total})

    def _read_next(self) -> dict[str, object]:
        observed_at = self._now()
        artist_id = self._repository.claim_due(now=observed_at)
        if artist_id is None:
            return {"processed": False, "state": "idle"}
        found = self._discogs.artist(artist_id)
        classification = str(found.get("classification") or "provider_unavailable")
        if classification in ("complete", "not_found"):
            try:
                self._repository.store(artist_id=artist_id, artist=found.get("artist"), observed_at=observed_at)
            except Exception:
                # A page that cannot be stored rests like one that could not be read.
                self._repository.store_failure(artist_id=artist_id, observed_at=observed_at)
                raise
            return {"processed": True, "state": "succeeded", "job_kind": JOB_KIND}
        if self._rests():
            self._repository.store_rest(artist_id=artist_id, observed_at=observed_at)
        else:
            self._repository.store_failure(artist_id=artist_id, observed_at=observed_at)
        # Not "processed" during an outage: the worker rests instead of failing the next artist too.
        return {"processed": classification == "rate_limited", "state": "retry_wait", "job_kind": JOB_KIND,
                "classification": classification}


_CLAIM = """
    with next as (
      select discogs_artist_id from integration.discogs_family_people
      where due_at <= %(now)s order by due_at, discogs_artist_id limit 1 for update skip locked
    )
    update integration.discogs_family_people claimed set due_at = %(until)s
    from next where claimed.discogs_artist_id = next.discogs_artist_id
    returning claimed.discogs_artist_id
"""

_READ = """
    update integration.discogs_family_people set read_at = %(observed_at)s, due_at = null, failure_count = 0
    where discogs_artist_id = %(id)s
"""

# A page nobody could read yet rests and is tried again: the fill does not wait for it.
_FILL_PROGRESS = """
    with fill as (
      select last_queue_id from integration.discogs_family_people_fill where completed_at is null
    ), counted as (
      select exists (select 1 from library.artist_family_link_queue queued where queued.id <= fill.last_queue_id)
               as looking,
             (select count(*) from integration.discogs_family_people) as total,
             (select count(*) from integration.discogs_family_people where read_at is null and failure_count = 0)
               as waiting
      from fill
    ), closed as (
      update integration.discogs_family_people_fill set completed_at = now()
      from counted where not counted.looking and counted.waiting = 0 and completed_at is null
    )
    select looking, total, waiting from counted
"""
