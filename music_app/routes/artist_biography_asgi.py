"""The Artist info panel's biography, with its source (Delivery 7)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from music_app.services.artist_biography_postgres import read_artist_biography

router = APIRouter(prefix="/api/artists")
_MAX_NAME = 1024


@router.get("/biography")
def read_biography(request: Request, artist: str = ""):
    """One gallery artist's stored biography, asked when its panel opens; no provider. ``{"biography": null}``
    without one. A plain ``def``: the keyed reads run in the threadpool."""
    if not artist.strip() or len(artist) > _MAX_NAME:
        raise HTTPException(400, "Invalid artist.")
    try:
        return {"biography": read_artist_biography(request.app.state.config, artist)}
    except Exception as error:
        # The type only: a database message can quote tags.
        getattr(request.app.state, "logger", logging.getLogger(__name__)).warning(
            "An artist's biography could not be read (%s).", type(error).__name__)
        raise HTTPException(503, "The biography is unavailable. Try again shortly.") from None
