"""MusicBrainz Info: one album's MusicBrainz release, read, verified and saved from the album menu.

Plain ``def`` routes: the keyed reads, the bounded provider lookups and the one save transaction run in
the threadpool, after the private-route boundary has authorized ``library.album_identity.edit``."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from functools import partial
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request

from music_app.services.musicbrainz_album_info import artist_line, verify_reference

router = APIRouter(prefix="/api/musicbrainz/albums/identity")

_MAX_KEY = 1024
_MAX_REVISION = 64
# Verifying asks at most five lookups (group, release, its group, editions, the chosen edition).
_DEADLINE_SECONDS = 10.0


@router.get("")
def read_album_identity(request: Request, album_key: str = ""):
    """What the modal opens with; asks no provider."""
    actor_id = _actor_id(request, album_key)
    info = _guarded(request, "read", lambda: _repository(request).read(album_key=album_key, actor_account_id=actor_id))
    if info is None:
        raise HTTPException(404, "Album was not found.")
    return info


@router.post("/verify")
def verify_album_identity(request: Request, body: dict):
    """Body ``{"album_key", "reference"}``: what saving it would make of the album. Writes nothing."""
    if set(body) != {"album_key", "reference"} or not isinstance(body["reference"], str):
        raise HTTPException(400, "Invalid MusicBrainz reference request.")
    actor_id = _actor_id(request, body["album_key"])
    context = _context(request, body["album_key"], actor_id)
    verified = _verify(request, body["reference"], context)
    return _answer(verified, context)


@router.put("")
def save_album_identity(request: Request, body: dict):
    """Body ``{"album_key", "revision", "reference"}`` or ``{"album_key", "revision", "clear": true}``.
    The server verifies again and trusts no name or credit from the client."""
    keys = set(body)
    clear = keys == {"album_key", "revision", "clear"} and body["clear"] is True
    if not clear and (keys != {"album_key", "revision", "reference"} or not isinstance(body["reference"], str)):
        raise HTTPException(400, "Invalid MusicBrainz Info save.")
    revision = body["revision"]
    if not isinstance(revision, str) or not 0 < len(revision) <= _MAX_REVISION:
        raise HTTPException(400, "Invalid MusicBrainz Info save.")
    album_key = body["album_key"]
    actor_id = _actor_id(request, album_key)
    repository = _repository(request)
    verified = artist = None
    if not clear:
        context = _context(request, album_key, actor_id, with_band=False)  # The save answers no band.
        verified = _verify(request, body["reference"], context)
        if verified.get("status") == "unavailable":
            raise HTTPException(503, "MusicBrainz did not answer, so nothing was saved. Try again shortly.")
        if verified.get("status") != "ok":
            raise HTTPException(422, "That is not a MusicBrainz release or release group.")
        first = next((credit["artist_mbid"] for credit in verified["credits"] if credit.get("artist_mbid")), None)
        if first is None:
            raise HTTPException(422, "MusicBrainz credits no artist for this release.")
        if not _guarded(request, "save", lambda: repository.known_artist(first)):
            artist = _lookup_artist(request, first)
    outcome = _guarded(request, "save", lambda: repository.save(
        album_key=album_key, actor_account_id=actor_id, revision=revision, verified=verified, artist=artist,
        observed_at=datetime.now(timezone.utc), request_ref=uuid4().hex))
    if outcome == "not_found":
        raise HTTPException(404, "Album was not found.")
    if outcome == "changed":
        raise HTTPException(409, "This album changed, so nothing was saved. Open MusicBrainz Info again.")
    if outcome == "saved":
        # The album moves to its labelled gallery entry: its journaled marks (0424) are published by key,
        # off the response path; the gallery is never rebuilt.
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.library_browse_postgres import schedule_musicbrainz_correction_refresh

        queue_journaled_relation_drain(request.app.state.config)
        # The Edits Queue compares the album with its new release, in the background too.
        schedule_musicbrainz_correction_refresh(request.app.state.config.get("ALBUM_HAVEN_APP_DATABASE_URL"))
    return {"status": outcome}


def _actor_id(request: Request, album_key: object) -> int:
    if not isinstance(album_key, str) or not album_key.strip() or len(album_key) > _MAX_KEY:
        raise HTTPException(400, "Invalid album.")
    actor = getattr(request.state, "current_actor", None)
    account_id = getattr(actor, "account_id", None)
    if not isinstance(account_id, int) or account_id <= 0:
        raise HTTPException(403, "Action not permitted.")
    return account_id


def _context(request: Request, album_key: str, actor_id: int, *, with_band: bool = True) -> dict[str, object]:
    context = _guarded(request, "read", lambda: _repository(request).verify_context(
        album_key=album_key, actor_account_id=actor_id, with_band=with_band))
    if context is None:
        raise HTTPException(404, "Album was not found.")
    return context


def _verify(request: Request, reference: str, context: dict[str, object]) -> dict[str, object]:
    try:
        return verify_reference(reference, client=_client(request), album=context["album"])
    except Exception:
        _log(request).warning("A MusicBrainz reference could not be verified.")
        return {"status": "unavailable"}


def _answer(verified: dict[str, object], context: dict[str, object]) -> dict[str, object]:
    if verified.get("status") != "ok":
        return {"status": verified["status"], **({"entity": verified["entity"]} if "entity" in verified else {})}
    return {key: verified[key] for key in ("status", "entity", "title", "year", "credits", "tracklist")} | {
        "release_group_mbid": verified["decision"]["release_group_mbid"],
        "release_mbid": verified["decision"]["release_mbid"],
        "artist_line": artist_line(verified["credits"], current=context["current"],
                                   matches=verified["check"]["outcome"] == "match")}


def _lookup_artist(request: Request, mbid: str) -> dict[str, object]:
    try:
        found = _client(request).lookup_artist(mbid)
    except Exception:
        found = {}
    if found.get("classification") != "matched" or not found.get("artist"):
        raise HTTPException(503, "MusicBrainz did not answer, so nothing was saved. Try again shortly.")
    return found["artist"]


def _guarded(request: Request, step: str, call):
    try:
        return call()
    except HTTPException:
        raise
    except Exception:
        # The type only: a database message can quote tags.
        _log(request).warning("MusicBrainz Info could not %s the album.", step)
        raise HTTPException(503, "MusicBrainz Info is unavailable. Try again shortly.") from None


def _log(request: Request):
    return getattr(request.app.state, "logger", logging.getLogger(__name__))


def _client(request: Request):
    client = getattr(request.app.state, "musicbrainz_album_info_client", None)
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


def _repository(request: Request):
    repository = getattr(request.app.state, "musicbrainz_album_info_repository", None)
    if repository is not None:
        return repository
    from music_app.services.musicbrainz_album_info_postgres import MusicBrainzAlbumInfoPostgresRepository

    return MusicBrainzAlbumInfoPostgresRepository(request.app.state.config)
