"""An artist's Discogs identity beyond the artist fallback: the matched MusicBrainz
artist's Discogs URL relationship, or else the one Discogs artist every Discogs release matched to the
artist's albums credits. An identity is never replaced by the other path's answer: a different one is
kept as a conflict flag. One job per artist, at most one Discogs request (the artist's own record)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from music_app.services.discogs_metadata import DiscogsMetadataClient, VARIOUS_ARTISTS_ID as VARIOUS_ARTISTS
from music_app.services.musicbrainz_discogs_fallback import job_retry_delay
from music_app.services.musicbrainz_evidence import name_keys

_DERIVED_EVIDENCE = ["derived_from_album_matches"]


def named_like_artist(credited: list[dict[str, object]], local_name: object) -> int | None:
    """Of the Discogs artists several of an artist's releases credit (a guest, a duo's other half), the one
    named like the local artist: exactly one such, credited on most of those releases. ``credited``:
    [{"id", "name", "albums"}] and ``albums`` counts the releases that credit it."""
    keys = name_keys(local_name)
    named = [item for item in credited if int(item["id"]) != VARIOUS_ARTISTS and name_keys(item["name"]) & keys]
    if len(named) != 1 or int(named[0]["albums"]) < max(int(item["albums"]) for item in credited):
        return None
    return int(named[0]["id"])


def decide_identity(*, musicbrainz_link: int | None, credited: list[int],
                    current: dict[str, object] | None) -> dict[str, object] | None:
    """The identity row to write, or None to leave it. ``credited`` is every Discogs artist the
    matched releases credit; ``current`` the stored row (its discogs_artist_id, source and
    conflicting_discogs_artist_id)."""
    derived = credited[0] if len(set(credited)) == 1 and credited[0] != VARIOUS_ARTISTS else None
    if musicbrainz_link:
        wanted = {"discogs_artist_id": musicbrainz_link, "source": "musicbrainz_relationship",
                  "certainty_tier": None, "uncertain_evidence": None}
        other = derived if derived and derived != musicbrainz_link else None
    elif derived:
        wanted = {"discogs_artist_id": derived, "source": "album_matches", "certainty_tier": "cautious",
                  "uncertain_evidence": _DERIVED_EVIDENCE}
        other = None
    else:
        return None
    if current and current.get("discogs_artist_id") and current["discogs_artist_id"] != wanted["discogs_artist_id"] \
            and not (current.get("source") == "album_matches" and wanted["source"] == "musicbrainz_relationship"):
        # Another path's identity stays; this answer becomes its conflict flag.
        if current.get("conflicting_discogs_artist_id") == wanted["discogs_artist_id"]:
            return None
        return {**{key: current.get(key) for key in ("discogs_artist_id", "source", "certainty_tier",
                                                     "uncertain_evidence")},
                "conflicting_discogs_artist_id": wanted["discogs_artist_id"]}
    row = {**wanted, "conflicting_discogs_artist_id": other}
    if current and all(current.get(key) == value for key, value in row.items()):
        return None
    return row


class DiscogsArtistIdentityProcessor:
    """Runs one identity job: the leased artist's Discogs identity, by its MusicBrainz link or its albums."""

    def __init__(self, *, repository, discogs: DiscogsMetadataClient, now=None, max_attempts: int = 6) -> None:
        self._repository = repository
        self._discogs = discogs
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._lease = timedelta(minutes=10)
        self._max_attempts = max_attempts

    def queue_artist(self, local_artist_id: int) -> int:
        return self._repository.enqueue(local_artist_id=local_artist_id, reason="discogs_identity_evidence",
                                        observed_at=self._now())

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        observed_at = self._now()
        job = self._repository.claim_due_job(worker_id=worker_id, now=observed_at, lease_duration=self._lease)
        if not job:
            return {"processed": False, "state": "idle"}
        job_id, attempts = int(job["id"]), int(job.get("attempt_count") or 0)
        context = self._repository.load_context(job_id=job_id, worker_id=worker_id) or {}
        credited = list(context.get("credited") or [])
        if len(set(credited)) > 1 and (named := named_like_artist(context.get("credited_names") or [],
                                                                  context.get("local_name"))):
            credited = [named]
        row = decide_identity(musicbrainz_link=context.get("musicbrainz_link"), credited=credited,
                              current=context.get("current"))
        artist = None
        # The identity's Discogs artist record, kept first as the identity refers to it; an unchanged identity's
        # record is read again once when its profile, or its members and bands, were never read.
        target = (row or context.get("current") or {}).get("discogs_artist_id")
        if target and target not in set(context.get("known_ids") or ()):
            found = self._discogs.artist(int(target))
            classification = str(found.get("classification") or "provider_unavailable")
            if classification != "complete":
                return self._retry(job_id, attempts, worker_id, classification, observed_at)
            artist = found["artist"]
        # Every run stores: the identity when it changed, and the artist's Discogs genres for the header.
        self._repository.store(job_id=job_id, worker_id=worker_id, row=row, artist=artist, observed_at=observed_at)
        self._repository.finish(job_id=job_id, worker_id=worker_id, state="succeeded",
                                classification="stored" if row else "unchanged", observed_at=observed_at)
        return {"processed": True, "state": "succeeded", "job_id": job_id, "stored": bool(row)}

    def _retry(self, job_id, attempts, worker_id, classification, observed_at) -> dict[str, object]:
        delay = job_retry_delay(classification, attempts=attempts, max_attempts=self._max_attempts)
        exhausted = delay is None
        self._repository.finish(job_id=job_id, worker_id=worker_id, state="exhausted" if exhausted else "retry_wait",
                                classification=classification, observed_at=observed_at,
                                retry_at=None if exhausted else observed_at + delay)
        return {"processed": True, "state": "exhausted" if exhausted else "retry_wait",
                "classification": classification, "job_id": job_id}
