"""Row 11: "Saving makes a new album", asked before an Edit Tags save that renames a matched album to a
title found in neither the band's MusicBrainz nor its Discogs releases."""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request

from music_app.services.musicbrainz_new_album_check import load_new_album_facts, mirror_browse, new_album_check

router = APIRouter(prefix="/api/musicbrainz/albums")

_MAX_TITLE = 1024


@router.get("/new-album-check")
def check_new_album(request: Request, album_key: str = "", title: str = ""):
    """A plain ``def``: the one keyed read and the bounded mirror browse run in the threadpool."""
    if not album_key.strip() or len(title) > _MAX_TITLE:
        raise HTTPException(400, "Invalid new-album check.")
    config = request.app.state.config
    try:
        facts = load_new_album_facts(config, album_key)
    except Exception:
        getattr(request.app.state, "logger", logging.getLogger(__name__)).warning(
            "The new-album check could not read the album.")
        raise HTTPException(503, "The album could not be checked. Try again shortly.") from None
    if facts is None:
        raise HTTPException(404, "Album was not found.")
    return new_album_check(facts, title, mirror_browse(config))
