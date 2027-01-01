"""The owner's answer to what Discogs lacks, an album or its edition, in Problematic Files (Delivery 4)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from music_app.routes.musicbrainz_enrichment_asgi import _request_object, _require_current_library_owner
from music_app.services.discogs_lacks import MISSING, keep_off_discogs

router = APIRouter(prefix="/api/discogs/albums")
_MAX_KEY = 1024


@router.post("/not-on-discogs")
async def keep_album_off_discogs(request: Request):
    """{"album_key", "missing": "album" | "edition"}: Discogs lacks it, so the label stays away. Owner-only, like
    the label."""
    actor = await _require_current_library_owner(request)
    body = await _request_object(request) or {}
    album_key, missing = body.get("album_key"), body.get("missing")
    if not isinstance(album_key, str) or not album_key.strip() or len(album_key) > _MAX_KEY \
            or missing not in MISSING:
        raise HTTPException(400, "Invalid album.")
    try:
        kept = await run_in_threadpool(keep_off_discogs, request.app.state.config, album_key, missing=missing,
                                       actor_account_id=actor.account_id)
    except Exception as error:
        # The type only: a database message can quote tags.
        getattr(request.app.state, "logger", logging.getLogger(__name__)).warning(
            "An album could not be kept off Discogs (%s).", type(error).__name__)
        raise HTTPException(503, "Discogs information is unavailable. Try again shortly.") from None
    if not kept:
        raise HTTPException(404, "Discogs' last check of this album does not say so.")
    return {"dismissed": True}
