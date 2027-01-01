"""Saving an artist's custom subsections, and the types of albums no source gives one (MusicBrainz Delivery 6).

The private-route boundary authorizes ``library.artist_subsections.manage`` before either route runs. Everyone who
browses the library sees the result; it arrives with the gallery's own views (``project_album_types``)."""
from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from music_app.routes.musicbrainz_enrichment_asgi import _request_object
from music_app.services.album_types_postgres import ALBUM_TYPES, choose_album_types
from music_app.services.artist_subsections_postgres import PARENT_SECTIONS, LayoutRejected, save_layout

router = APIRouter(prefix="/api/library")

MAX_SECTIONS = 100
MAX_CHANGED_ALBUMS = 2000
_UNAVAILABLE = "The change could not be saved. Try again shortly."


def _is_id(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value < 2**63


def _is_new_id(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 64


def _parsed_sections(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list) or len(value) > MAX_SECTIONS:
        raise HTTPException(400, f"An artist can have up to {MAX_SECTIONS} subsections.")
    sections, names, ids = [], set(), set()
    for item in value:
        if (not isinstance(item, dict) or set(item) != {"id", "parent", "name"}
                or not isinstance(item["parent"], str) or item["parent"] not in PARENT_SECTIONS
                or not (_is_id(item["id"]) or _is_new_id(item["id"])) or item["id"] in ids
                or not isinstance(item["name"], str)):
            raise HTTPException(400, "Invalid subsections.")
        name = " ".join(item["name"].split())
        if not 1 <= len(name) <= 80 or not name.isprintable():
            raise HTTPException(400, "A subsection's name has 1 to 80 visible characters.")
        if (item["parent"], name.lower()) in names:
            raise HTTPException(400, f"This section already has a subsection named “{name}”.")
        names.add((item["parent"], name.lower()))
        ids.add(item["id"])
        sections.append({"id": item["id"], "parent": item["parent"], "name": name})
    return sections


def _parsed_albums(value: object, section_ids: set[object]) -> dict[str, object]:
    if not isinstance(value, dict) or len(value) > MAX_CHANGED_ALBUMS or not all(
            3 <= len(key) <= 80 and (section is None or (_is_id(section) or _is_new_id(section)) and section in section_ids)
            for key, section in value.items()):
        raise HTTPException(400, "Invalid album changes.")
    return value


@router.put("/artist-sections")
async def put_artist_sections(request: Request):
    """Body ``{"artist_id", "revision", "sections", "albums"}`` (``save_layout``). 409 with the stored layout when
    someone saved this artist since ``revision``, 422 with the release keys that no longer fit their subsection;
    nothing is written then."""
    body = await _request_object(request)
    if (not body or set(body) != {"artist_id", "revision", "sections", "albums"} or not _is_id(body["artist_id"])
            or type(body["revision"]) is not int or not 0 <= body["revision"] < 2**63):
        raise HTTPException(400, "Invalid sections request.")
    sections = _parsed_sections(body["sections"])
    albums = _parsed_albums(body["albums"], {section["id"] for section in sections})
    try:
        saved, layout = await run_in_threadpool(
            save_layout, request.app.state.config, artist_id=body["artist_id"], revision=body["revision"],
            sections=sections, albums=albums, account_id=request.state.current_actor.account_id)
    except LayoutRejected as rejected:
        return JSONResponse({"detail": str(rejected), "release_keys": rejected.release_keys}, 422)
    except Exception as error:
        raise _unavailable(request, "An artist's subsections could not be saved", error) from None
    if layout is None:
        raise HTTPException(404, "Artist was not found.")
    if not saved:
        return JSONResponse({"detail": "Someone else changed this artist's sections.", "artist_sections": layout}, 409)
    return {"artist_sections": layout}


@router.put("/album-types")
async def put_album_types(request: Request):
    """Body ``{"albums": {album key: type or null}}``; null takes the user's own choice back. 409 when a source has
    given one of them a type since; nothing is written then."""
    body = await _request_object(request)
    choices = body.get("albums") if body and set(body) == {"albums"} else None
    if (not isinstance(choices, dict) or not 0 < len(choices) <= MAX_CHANGED_ALBUMS
            or not all(key and (kind is None or isinstance(kind, str) and kind in ALBUM_TYPES)
                       for key, kind in choices.items())):
        raise HTTPException(400, "Invalid album types request.")
    try:
        albums = await run_in_threadpool(choose_album_types, request.app.state.config, choices,
                                         account_id=request.state.current_actor.account_id)
    except Exception as error:
        raise _unavailable(request, "Album types could not be saved", error) from None
    if albums is None:
        raise HTTPException(409, "One of these albums has changed since. Reload the page and try again.")
    return {"albums": albums}


def _unavailable(request: Request, message: str, error: Exception) -> HTTPException:
    # The kind of failure only: its text may hold what the database was asked.
    getattr(request.app.state, "logger", logging.getLogger(__name__)).warning("%s: %s.", message, type(error).__name__)
    return HTTPException(503, _UNAVAILABLE)
