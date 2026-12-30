"""Song pages (Delivery 5): every version of a local track's song, and the owner's correction of its recording.

Plain ``def`` routes: keyed reads and writes in the threadpool, after the private-route boundary. Only the
owner's correction asks MusicBrainz, for the one recording it names; everything a page lacks is queued for the
enrichment worker."""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from functools import partial

from fastapi import APIRouter, Depends, HTTPException, Request

from music_app.services.policy_asgi import allowed_actions_for_request



def _switched_on(request: Request) -> None:
    from music_app.services.track_identity_worker import track_identity_enabled

    if not track_identity_enabled(request.app.state.config):
        raise HTTPException(404, "Song info is turned off on this server.")


router = APIRouter(prefix="/api/songs", dependencies=[Depends(_switched_on)])

_REFERENCE = re.compile(r"^(?:(?:https?://)?(?:[a-z0-9-]+\.)?musicbrainz\.org/recording/)?"
                        r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:[/?#].*)?$", re.IGNORECASE)
_DEADLINE_SECONDS = 10.0
_REQUEST = "catalogue.enrichment.request"
_REVIEW = "library.metadata_matches.review"
_MAX_ID = 2 ** 63 - 1


@router.get("/{track_id}")
def read_song(request: Request, track_id: int, song: int | None = None):
    """``song``: the number of a song inside the track's file, where that holds several."""
    page = _guarded(request, lambda: _pages(request).read(_track_id(track_id), _song(song)))
    if page is None:
        raise HTTPException(404, "Track was not found.")
    allowed = allowed_actions_for_request(request, (_REQUEST, _REVIEW))
    return {**page, "can_request": allowed.allows(_REQUEST), "can_review": allowed.allows(_REVIEW)}


@router.post("/{track_id}/lookup")
def request_song_details(request: Request, track_id: int, song: int | None = None):
    """Asks for what the page lacks, once; the enrichment worker reads it before its other work."""
    return {"requested": _guarded(request, lambda: _pages(request).request_details(
        track_id=_track_id(track_id), song=_song(song), now=datetime.now(timezone.utc)))}


@router.put("/{track_id}/recording")
def set_song_recording(request: Request, track_id: int, body: dict):
    """Body ``{"recording": "<MusicBrainz recording URL or MBID>"}``, kept until ``{"clear": true}``."""
    _track_id(track_id)
    now = datetime.now(timezone.utc)
    if body == {"clear": True}:
        changed = _guarded(request, lambda: _identities(request).clear_assignment(track_id=track_id, observed_at=now))
    else:
        reference = body.get("recording") if set(body) == {"recording"} else None
        named = _REFERENCE.match(reference.strip()) if isinstance(reference, str) and len(reference) <= 512 else None
        if named is None:
            raise HTTPException(400, "Enter a MusicBrainz recording URL or MBID.")
        # MusicBrainz is asked only about a track there is.
        if not _guarded(request, lambda: _identities(request).has_track(track_id)):
            raise HTTPException(404, "Track was not found.")
        answer = _lookup(request, named.group(1).lower())
        changed = _guarded(request, lambda: _identities(request).assign_recording(
            track_id=track_id, answer=answer, observed_at=now))
    if not changed:
        raise HTTPException(404, "Track was not found.")
    return {"status": "saved"}


@router.post("/{track_id}/tag-proposals")
def propose_song_tags(request: Request, track_id: int):
    """Asks for tag changes of the track's album; the Edits Queue lists them, and only its approval writes them."""
    asked = _guarded(request, lambda: _identities(request).request_tag_proposals(
        track_id=_track_id(track_id), actor_account_id=request.state.current_actor.account_id,
        observed_at=datetime.now(timezone.utc)))
    if not asked:
        raise HTTPException(404, "Track was not found.")
    return {"status": "requested"}


def _track_id(value: int) -> int:
    if not 0 < value <= _MAX_ID:
        raise HTTPException(404, "Track was not found.")
    return value


def _song(value: int | None) -> int | None:
    if value is not None and not 0 < value <= 500:
        raise HTTPException(404, "Track was not found.")
    return value


def _lookup(request: Request, mbid: str) -> dict[str, object]:
    from music_app.services.musicbrainz_recordings_client import lookup_recording

    try:
        answer = lookup_recording(_client(request), mbid)
    except Exception:
        answer = {"classification": "provider_unavailable"}
    if answer["classification"] == "not_found":
        raise HTTPException(422, "MusicBrainz has no recording with that ID.")
    if answer["classification"] != "complete":
        raise HTTPException(503, "MusicBrainz did not answer, so nothing was saved. Try again shortly.")
    return answer


def _guarded(request: Request, call):
    try:
        return call()
    except HTTPException:
        raise
    except Exception as error:
        # The type only: a database message can quote tags.
        getattr(request.app.state, "logger", logging.getLogger(__name__)).warning(
            "Song info is unavailable (%s).", type(error).__name__)
        raise HTTPException(503, "Song info is unavailable. Try again shortly.") from None


def _pages(request: Request):
    from music_app.services.track_songs_postgres import SongPagesPostgresRepository

    return getattr(request.app.state, "song_pages_repository", None) \
        or SongPagesPostgresRepository(request.app.state.config)


def _identities(request: Request):
    from music_app.services.track_identity_postgres import TrackIdentityPostgresRepository

    return getattr(request.app.state, "track_identity_repository", None) \
        or TrackIdentityPostgresRepository(request.app.state.config)


def _client(request: Request):
    client = getattr(request.app.state, "song_pages_client", None)
    if client is not None:
        return client
    from music_app.services.musicbrainz_client import MusicBrainzClient
    from music_app.services.musicbrainz_http import get_json

    config = request.app.state.config
    deadline = time.monotonic() + _DEADLINE_SECONDS
    return MusicBrainzClient(
        base_url=str(config.get("MUSICBRAINZ_BASE_URL") or ""),
        user_agent=str(config.get("MUSICBRAINZ_USER_AGENT") or "Album Haven"),
        get_json=partial(get_json, cache_failures=False, timeout=_DEADLINE_SECONDS,
                         should_cancel=lambda: time.monotonic() >= deadline))
