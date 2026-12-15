"""Discogs, asked about a matched band's album that MusicBrainz lacks (Delivery 2): an album counts
as not found only when neither provider has it. An album MusicBrainz decided only to a release
group is asked the same way, for the release its tracks fit. It also cross-checks a release MusicBrainz credits to
another artist, or decided for an artist it is unsure of; the answer, with Discogs' credits, is
stored beside the decision and never changes it.

The artist fallback asks only for artists MusicBrainz did not find, so this asks album by
album: the local artist name, then MusicBrainz's name, by the fallback's own rule for a
certain release. Only an answer is stored; an outage leaves the album waiting. A job covers
one artist and is queued for that artist alone, once its albums are decided: there is no sweep
over the library. It runs only while MusicBrainz's own queues are idle, through the fallback's
throttled client; each job logs how many albums it asked and found.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from music_app.services.musicbrainz_discogs_fallback import (
    job_retry_delay,
    refresh_certain_release,
    search_certain_release,
)

# A search and two releases for each of the two names and for the title alone: nine requests (a
# release found before 0405 kept it whole costs one more, fetched again by its id).
MAX_ALBUMS_PER_JOB = 20


def lookup_album(album: dict[str, object], *, discogs) -> dict[str, object]:
    """``found`` with the release, ``not_found``, or why Discogs did not answer. The local and
    MusicBrainz names are searched first; then the title alone, for a release Discogs credits
    in another script, which counts only when its credit names the local artist. A release
    found before it was kept whole (``known_release_id``) is fetched again by its id, and
    searched for only when the album no longer certainly is it."""
    if album.get("known_release_id"):
        result = refresh_certain_release(album, release_id=int(album["known_release_id"]), discogs=discogs)
        if result["classification"] != "not_found":
            return result
    names = {}
    for value in (album.get("local_name"), album.get("canonical_name")):
        name = str(value or "").strip()
        if name:
            names.setdefault(name.casefold(), name)
    result = {"classification": "invalid_request"}
    for name in names.values():
        result = search_certain_release(album, artist_name=name, barcode=None, discogs=discogs)
        if result["classification"] != "not_found":
            return result
    local_name = str(album.get("local_name") or "").strip()
    if local_name:
        result = search_certain_release(album, artist_name=local_name, barcode=None, discogs=discogs,
                                        title_alone=True)
    return result


class AlbumDiscogsLookupProcessor:
    """Runs one queued artist's lookups, or one album's when it has no local artist."""

    def __init__(self, *, repository, discogs, now=None, max_attempts: int = 6) -> None:
        self._repository = repository
        self._discogs = discogs
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._lease = timedelta(minutes=10)
        self._max_attempts = max_attempts

    def queue_artist(self, local_artist_id: int) -> int:
        """Once an artist's albums are decided: its job, when one of its albums is due."""
        return self._repository.enqueue(local_artist_id=local_artist_id, reason="album_releases_decided",
                                        observed_at=self._now())

    def queue_album(self, local_album_id: int) -> int:
        """Once an album without an artist is decided: its own job, when it is due."""
        return self._repository.enqueue(local_album_id=local_album_id, reason="album_releases_decided",
                                        observed_at=self._now())

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        observed_at = self._now()
        job = self._repository.claim_due_job(worker_id=worker_id, now=observed_at, lease_duration=self._lease)
        if not job:
            return {"processed": False, "state": "idle"}
        job_id, attempts = int(job["id"]), int(job.get("attempt_count") or 0)
        albums = self._repository.load_albums(job_id=job_id, worker_id=worker_id, limit=MAX_ALBUMS_PER_JOB,
                                              observed_at=observed_at)
        found = 0
        for album in albums:
            result = lookup_album(album, discogs=self._discogs)
            classification = str(result["classification"])
            if classification not in {"found", "not_found"}:
                delay = job_retry_delay(classification, attempts=attempts, max_attempts=self._max_attempts)
                state = "exhausted" if delay is None else "retry_wait"
                self._repository.finish(job_id=job_id, worker_id=worker_id, state=state,
                                        classification=classification, observed_at=observed_at,
                                        retry_at=None if delay is None else observed_at + delay)
                return {"processed": True, "state": state, "classification": classification, "job_id": job_id}
            self._repository.record(job_id=job_id, worker_id=worker_id, album=album, found=result.get("album"),
                                    observed_at=observed_at)
            found += classification == "found"
        self._repository.finish(job_id=job_id, worker_id=worker_id, state="succeeded", classification="complete",
                                observed_at=observed_at)
        if len(albums) == MAX_ALBUMS_PER_JOB and job.get("local_artist_id"):
            self._repository.enqueue(local_artist_id=int(job["local_artist_id"]), observed_at=observed_at,
                                     reason="album_discogs_lookup_continues")
        again = sum(bool(album.get("known_release_id")) for album in albums)
        logging.getLogger(__name__).info("Discogs album lookups: %d asked (%d found releases fetched again), "
                                         "%d found (job %d).", len(albums), again, found, job_id)
        return {"processed": True, "state": "succeeded", "job_id": job_id, "asked": len(albums), "found": found}
