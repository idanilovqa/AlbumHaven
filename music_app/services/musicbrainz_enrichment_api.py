from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timezone

from music_app.services.musicbrainz_client import MusicBrainzClient, artist_url
from music_app.services.musicbrainz_enrichment import MusicBrainzEnrichmentScheduler
from music_app.services.musicbrainz_enrichment_postgres import (
    MusicBrainzEnrichmentPostgresRepository,
)
from music_app.services.musicbrainz_lookup_queue_postgres import MusicBrainzLookupQueuePostgresRepository
from music_app.services.musicbrainz_release_identity_postgres import MusicBrainzReleaseIdentityPostgresRepository


class MusicBrainzProviderUnavailable(RuntimeError):
    """The configured MusicBrainz service could not verify an artist."""


class MusicBrainzEnrichmentApiService:
    """Owner management operations behind ``/api/musicbrainz/artists``.

    The route layer owns authorization; this service owns provider
    verification, which always happens before any write transaction.
    """

    def __init__(
        self,
        repository,
        client,
        *,
        gallery_artist_names: Callable[[list[str]], Mapping[str, str]] | None = None,
        now: Callable[[], datetime] | None = None,
        lookups=None,
        albums=None,
    ) -> None:
        self._repository = repository
        self._client = client
        self._lookups = lookups
        self._albums = albums
        self._gallery_artist_names = gallery_artist_names
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._scheduler = MusicBrainzEnrichmentScheduler(repository, now=self._now)

    def list_present_artist_review(self, **page: object) -> list[dict[str, object]]:
        """Review rows (one keyset page with the repository's ``page`` options), each tagged with
        the canonical Gallery artist it renders under.

        Alias-combined Gallery groups use the canonical name, so state must be
        attached by that identity rather than by the local artist name.
        """
        return self._with_gallery_artist(self._repository.list_present_artist_review(**page))

    def list_artist_attention(self, *, include_gallery_artist: bool = True, **page: object) -> list[dict[str, object]]:
        """Only artists with an active problem or active enrichment job (one keyset page with the
        repository's ``page`` options)."""
        rows = self._repository.list_artist_attention(**page)
        return self._with_gallery_artist(rows) if include_gallery_artist else rows

    def artist_status(
        self, *, since: str = "", cursor: str = "", limit: int, changes: bool = False,
    ) -> dict[str, object]:
        """The Gallery's artist status page, or (``changes``) only the changes since a revision it issued."""
        status = self._repository.read_artist_status(since=since, cursor=cursor, limit=limit, changes=changes)
        self._with_gallery_artist(status.get("artists") or [])
        return status

    def _with_gallery_artist(self, rows: list[dict[str, object]]) -> list[dict[str, object]]:
        names = [str(row.get("local_artist_name") or "") for row in rows]
        canonical: Mapping[str, str] = {}
        if self._gallery_artist_names is not None and names:
            canonical = self._gallery_artist_names(names)
        for row, name in zip(rows, names):
            row["gallery_artist"] = canonical.get(name) or name
        return rows

    def list_album_attention(
        self, *, album_key: str | None = None, library_id: int | None = None,
    ) -> list[dict[str, object]]:
        return self._repository.list_album_attention(album_key=album_key, library_id=library_id)

    def get_artist_problem(self, *, local_artist_id: int) -> dict[str, object] | None:
        return self._repository.get_artist_problem(local_artist_id=local_artist_id)

    def request_artist_sync(self, *, reason: str) -> dict[str, object] | None:
        """Starts the owner's sync (a background batch enqueues the artists); its progress."""
        observed_at = self._now()
        if self._lookups is not None:
            # The library owner's queued lookups go first: they start now, at manual priority.
            self._lookups.start_queued(observed_at=observed_at, due_only=False)
        return self._repository.request_artist_sync(reason=reason, observed_at=observed_at)

    def read_artist_sync(self) -> dict[str, object]:
        return self._repository.read_artist_sync()

    def request_lookup(self, *, target_kind: str, mode: str, actor_account_id: int,
                       local_artist_id: int | None = None, album_key: str | None = None) -> dict[str, object] | None:
        return self._lookups.request(target_kind=target_kind, mode=mode, actor_account_id=actor_account_id,
                                     local_artist_id=local_artist_id, album_key=album_key,
                                     observed_at=self._now())

    def list_lookups(self, **page: object) -> dict[str, object]:
        return self._lookups.list_lookups(**page)

    def get_lookup_batch(self, *, batch_id: int) -> dict[str, object] | None:
        return self._lookups.get_batch(batch_id=batch_id)

    def lookup_target(self, *, album_key: str) -> dict[str, object] | None:
        return self._lookups.target_status(album_key=album_key)

    def dismiss_lookup_batch(self, *, batch_id: int) -> dict[str, bool]:
        return {"dismissed": self._lookups.dismiss_batch(batch_id=batch_id, observed_at=self._now())}

    def remove_queued_lookup(self, *, request_id: int) -> dict[str, bool]:
        return {"removed": self._lookups.remove_queued(request_id=request_id)}

    def enqueue_artist(self, *, local_artist_id: int, reason: str) -> dict[str, bool]:
        return self._scheduler.schedule(reason, local_artist_id=local_artist_id)

    def validate_manual_artist(
        self,
        *,
        local_artist_id: int,
        artist_reference: str,
    ) -> dict[str, object] | None:
        if self._repository.get_artist_problem(local_artist_id=local_artist_id) is None:
            return None
        artist = self._verified_artist(artist_reference)
        if artist is None:
            return None
        return {
            "artist_mbid": artist["mbid"],
            "canonical_name": artist.get("canonical_name"),
            "native_name": artist.get("preferred_native_name"),
            "country": artist.get("country_code"),
            "genres": [],
            "confidence": 1,
            "evidence_summary": "Verified as a MusicBrainz artist.",
            "musicbrainz_url": artist_url(artist["mbid"]),
        }

    def assign_manual_match(
        self,
        *,
        local_artist_id: int,
        actor_account_id: int,
        artist_mbid: str,
        evidence_summary: str,
        request_ref: str,
    ) -> dict[str, bool]:
        artist = self._verified_artist(artist_mbid)
        if artist is None:
            return {"assigned": False}
        assigned = self._repository.assign_manual_match(
            local_artist_id=local_artist_id,
            actor_account_id=actor_account_id,
            artist=artist,
            confidence=1,
            evidence_summary=evidence_summary,
            observed_at=self._now(),
            request_ref=request_ref,
        )
        if assigned:
            self._compare_albums(local_artist_id)
        return {"assigned": bool(assigned)}

    def _compare_albums(self, local_artist_id: int) -> None:
        """The artist's match was just decided: its albums are compared again, as after an automatic match."""
        if self._albums is None:
            return
        try:
            self._albums.enqueue(reason="artist_identity_changed", local_artist_id=local_artist_id,
                                 observed_at=self._now(), force=True)
        except Exception:
            # The assignment is committed and stands without the comparison.
            logging.getLogger(__name__).warning("The assigned artist's album comparison could not be queued.")

    # Artist matches made from album release credits, for a bulk review (one page, many at once).

    def list_album_credit_matches(self, *, limit: int = 100, after_artist_id: int = 0) -> list[dict[str, object]]:
        return self._repository.list_album_credit_matches(limit=limit, after_artist_id=after_artist_id)

    def keep_album_credit_matches(self, *, local_artist_ids: list[int], actor_account_id: int,
                                  request_ref: str) -> dict[str, list[int]]:
        return {"kept": self._repository.keep_album_credit_matches(
            local_artist_ids=local_artist_ids, actor_account_id=actor_account_id, observed_at=self._now(),
            request_ref=request_ref)}

    def undo_album_credit_matches(self, *, local_artist_ids: list[int]) -> dict[str, list[int]]:
        return {"undone": self._repository.undo_album_credit_matches(
            local_artist_ids=local_artist_ids, observed_at=self._now())}

    def _verified_artist(self, artist_reference: str) -> Mapping[str, object] | None:
        mbid = str(artist_reference or "").strip().removeprefix("https://musicbrainz.org/artist/").strip("/")
        lookup = self._client.lookup_artist(mbid)
        classification = lookup.get("classification")
        if classification == "matched":
            return lookup["artist"]
        if classification in {"not_found", "invalid_request", "invalid_response"}:
            return None
        raise MusicBrainzProviderUnavailable(str(classification))


def build_musicbrainz_enrichment_api_service(config: Mapping[str, object]) -> MusicBrainzEnrichmentApiService:
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    return MusicBrainzEnrichmentApiService(
        MusicBrainzEnrichmentPostgresRepository(config),
        MusicBrainzClient(
            base_url=str(config.get("MUSICBRAINZ_BASE_URL") or ""),
            user_agent=str(config.get("MUSICBRAINZ_USER_AGENT") or "Album Haven"),
        ),
        gallery_artist_names=PostgresLibraryBrowseRepository(config).canonical_gallery_artist_names,
        lookups=MusicBrainzLookupQueuePostgresRepository(config),
        albums=MusicBrainzReleaseIdentityPostgresRepository(config),
    )
