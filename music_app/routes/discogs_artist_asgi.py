"""The Artist info panel's Discogs facts: members, bands, aliases and other spellings (Delivery 4)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from music_app.services.discogs_artist_relationships import read_artist_panel

router = APIRouter(prefix="/api/discogs/artists")
_MAX_NAME = 1024


@router.get("/relationships")
def read_artist_relationships(request: Request, artist: str = ""):
    """One gallery artist's stored facts, asked when its panel opens; no provider. ``{"discogs": null}``
    without a Discogs identity. A plain ``def``: the keyed reads run in the threadpool."""
    if not artist.strip() or len(artist) > _MAX_NAME:
        raise HTTPException(400, "Invalid artist.")
    try:
        return {"discogs": read_artist_panel(request.app.state.config, artist)}
    except Exception as error:
        # The type only: a database message can quote tags.
        getattr(request.app.state, "logger", logging.getLogger(__name__)).warning(
            "An artist's Discogs relationships could not be read (%s).", type(error).__name__)
        raise HTTPException(503, "Discogs information is unavailable. Try again shortly.") from None
