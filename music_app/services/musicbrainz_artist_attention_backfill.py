"""One-time count of the artists that predate the per-artist MusicBrainz attention rows (migration 0369).

The rows are kept current by triggers on every change; only artists that existed when the migration ran
need this pass. It counts them in batches, logs progress, and stops for good once
``library.musicbrainz_artist_attention_backfills.completed_at`` (the completion marker) is set. Until then
the review and status lists answer nothing and the status reports the progress.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping

from music_app.services.postgres_connections import pooled_connection

_BATCH_SQL = (
    "select backfill_library_id, counted_artists, total_artists, completed "
    "from library.backfill_musicbrainz_artist_attention(%(batch)s)"
)


class MusicBrainzArtistAttentionBackfill:
    def __init__(
        self,
        config: Mapping[str, object],
        *,
        connect: Callable[..., object] = pooled_connection,
        batch_size: int = 500,
        logger: logging.Logger | None = None,
    ) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect
        self._batch_size = batch_size
        self._logger = logger or logging.getLogger("music_app")
        self._stop_requested = threading.Event()
        self._worker: threading.Thread | None = None

    def start(self) -> None:
        if not self._database_url or (self._worker is not None and self._worker.is_alive()):
            return
        self._stop_requested.clear()
        self._worker = threading.Thread(
            target=self.run, name="albumhaven-musicbrainz-attention-backfill", daemon=True,
        )
        self._worker.start()

    def stop(self) -> None:
        """No batch starts after this; a running one finishes its own short transaction."""
        self._stop_requested.set()

    def run(self) -> None:
        """Counts batches until every library is counted, a stop is requested, or a batch fails."""
        while not self._stop_requested.is_set():
            try:
                progress = self.run_batch()
            except Exception:  # noqa: BLE001 - optional enrichment state; the next start retries
                self._logger.warning("MusicBrainz artist attention backfill failed; it resumes at the next start.")
                return
            if progress is None:
                return

    def run_batch(self) -> dict[str, object] | None:
        """One batch; its library's progress, or None once nothing is left to count."""
        with self._connect(self._database_url, workload="background") as connection:
            with connection.transaction():
                row = connection.execute(_BATCH_SQL, {"batch": self._batch_size}).fetchone()
        if row is None:
            return None
        progress = {
            "library_id": row["backfill_library_id"],
            "counted": row["counted_artists"],
            "total": row["total_artists"],
            "completed": bool(row["completed"]),
        }
        self._logger.info(
            "MusicBrainz artist attention backfill %s of %s artists%s",
            progress["counted"], progress["total"], " (complete)" if progress["completed"] else "",
        )
        return progress
