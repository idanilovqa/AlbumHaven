"""Runs the owner's MusicBrainz artist sync in the background (migration 0369).

POST /api/musicbrainz/artists/sync writes one keyed row of ``library.musicbrainz_artist_syncs`` and wakes this
worker. Each batch enqueues the eligible artists among the next ``batch_size`` artists of that library, by id,
and records the progress the client reads at GET /api/musicbrainz/artists/sync; ``completed_at`` marks the sync
done. A sync left unfinished by a restart resumes at the next start.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timezone

_IDLE_WAIT_SECONDS = 60.0
# Worker mode: web's "a sync was requested" wake-up for the worker's hosted sync (one keyed upsert).
WAKE_JOB_KIND = "musicbrainz.artist_sync.wake"
_HOSTED: "MusicBrainzArtistSync | None" = None


class MusicBrainzArtistSync:
    def __init__(
        self,
        repository,
        *,
        batch_size: int = 500,
        now: Callable[[], datetime] | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._repository = repository
        self._batch_size = batch_size
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._logger = logger or logging.getLogger("music_app")
        self._stop_requested = threading.Event()
        self._wake = threading.Event()
        self._worker: threading.Thread | None = None

    def start(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop_requested.clear()
        self._worker = threading.Thread(target=self.run, name="albumhaven-musicbrainz-artist-sync", daemon=True)
        self._worker.start()

    def wake(self) -> None:
        """A sync was requested: run it now rather than at the next idle check."""
        self._wake.set()

    def stop(self) -> None:
        """No batch starts after this; a running one finishes its own short transaction."""
        self._stop_requested.set()
        self._wake.set()

    def run(self) -> None:
        """Runs batches while a sync waits, then idles until woken or the idle check."""
        while not self._stop_requested.is_set():
            self._wake.clear()
            try:
                progress = self.run_batch()
            except Exception:  # noqa: BLE001 - optional enrichment; the next wake or idle check retries
                self._logger.warning("MusicBrainz artist sync batch failed; it retries at the next check.")
                progress = None
            if progress is None:
                self._wake.wait(_IDLE_WAIT_SECONDS)

    def run_batch(self) -> dict[str, object] | None:
        """One batch of the oldest waiting sync; its progress, or None when no sync waits."""
        progress = self._repository.run_artist_sync_batch(batch_size=self._batch_size, observed_at=self._now())
        if progress is not None and progress.get("completed"):
            self._logger.info("MusicBrainz artist sync queued %s artists.", progress.get("enqueued_count"))
        return progress


class ArtistSyncWake:
    """Web's handle on the sync the worker hosts (worker mode): `wake()` queues the wake-up, which a waiting
    one absorbs. A wake-up that is lost only delays the sync to the worker's next idle check."""

    def __init__(self, config) -> None:
        self._config = config

    def wake(self) -> None:
        from music_app.worker import enqueue

        enqueue(self._config, WAKE_JOB_KIND, dedupe_key="all", max_attempts=1)

    def stop(self) -> None:
        return None


def hosted_artist_sync(runner) -> MusicBrainzArtistSync:
    """The worker's hosted sync (integrations lane)."""
    global _HOSTED
    from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository

    _HOSTED = MusicBrainzArtistSync(MusicBrainzEnrichmentPostgresRepository(runner.config), logger=runner.logger)
    return _HOSTED


def run_wake_job(_context) -> None:
    """Worker mode: web recorded a sync request; this process's sync runs it now."""
    if _HOSTED is not None:
        _HOSTED.wake()
