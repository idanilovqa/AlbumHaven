"""Home: new and upcoming releases, shop editions, and Add to Library for an album that is not in the library."""
from __future__ import annotations

import logging
from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from music_app.routes.auth_asgi import _policy_config
from music_app.services.cover_lookup_runtime import fetch_remote_cover_bytes, remote_cover_card_preview
from music_app.services.policy_asgi import _library_scope, allowed_actions_for_request
from music_app.services.release_catalog import GENRES, PostgresReleaseCatalog
from music_app.services.release_sources import release_sources

router = APIRouter()
_LOGGER = logging.getLogger(__name__)
_NO_STORE = {"Cache-Control": "no-store, max-age=0"}
_IMAGE_CACHE = {"Cache-Control": "private, max-age=86400"}
_REMOVE_ACTION = "library.releases.remove"


def _catalog(request: Request) -> PostgresReleaseCatalog:
    return getattr(request.app.state, "release_catalog", None) or PostgresReleaseCatalog(_policy_config(request))


def _scope(request: Request, action: str) -> tuple[int | None, int, bool]:
    actor = request.state.current_actor
    may_remove = bool(allowed_actions_for_request(request, (_REMOVE_ACTION,)).as_payload().get(_REMOVE_ACTION))
    return _library_scope(actor, action, None), actor.account_id, may_remove


async def _unavailable(error: Exception) -> JSONResponse:
    """Answers a failed read or write; the log keeps the cause, written off the event loop."""
    await run_in_threadpool(_LOGGER.error, "A releases request failed", exc_info=error)
    return JSONResponse({"ok": False, "error": "releases_unavailable"}, status_code=503, headers=_NO_STORE)


@router.get("/home/releases")
async def home_releases(request: Request) -> JSONResponse:
    library_id, account_id, may_remove = _scope(request, "library.releases.read")
    tab = request.query_params.get("tab") or "new"
    genres = [genre for genre in (request.query_params.get("genres") or "").split(",") if genre]
    today = date.today()
    if tab not in {"new", "upcoming"} or library_id is None:
        return JSONResponse({"ok": False, "error": "invalid_releases_request"}, status_code=400, headers=_NO_STORE)
    try:
        releases = await run_in_threadpool(
            _catalog(request).list_releases, tab=tab, genres=genres, library_id=library_id,
            account_id=account_id, may_remove=may_remove, today=today,
        )
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse(
        {"ok": True, "today": today.isoformat(), "genres": list(GENRES), "releases": releases}, headers=_NO_STORE,
    )


@router.get("/home/releases/{release_id:int}")
async def home_release(request: Request, release_id: int) -> JSONResponse:
    library_id, account_id, may_remove = _scope(request, "library.releases.read")
    try:
        release = await run_in_threadpool(
            _catalog(request).release, release_id, library_id=library_id, account_id=account_id, may_remove=may_remove,
        )
    except Exception as error:
        return await _unavailable(error)
    if release is None:
        return JSONResponse({"ok": False, "error": "release_not_found"}, status_code=404, headers=_NO_STORE)
    return JSONResponse({"ok": True, "release": release}, headers=_NO_STORE)


@router.post("/home/releases/{release_id:int}/library")
async def add_release_to_library(request: Request, release_id: int) -> JSONResponse:
    library_id, account_id, may_remove = _scope(request, "library.releases.add")
    if library_id is None:
        return JSONResponse({"ok": False, "error": "library_required"}, status_code=400, headers=_NO_STORE)
    try:
        added = await run_in_threadpool(
            _catalog(request).add_to_library, release_id, library_id=library_id, account_id=account_id,
        )
    except Exception as error:
        return await _unavailable(error)
    if not added:
        return JSONResponse({"ok": False, "error": "release_not_found"}, status_code=404, headers=_NO_STORE)
    return JSONResponse({"ok": True, "added": True, "can_remove": True}, headers=_NO_STORE)


@router.delete("/home/releases/{release_id:int}/library")
async def remove_release_from_library(request: Request, release_id: int) -> JSONResponse:
    # Taking back an album you added needs only the add action; someone else's needs the removal action.
    library_id, account_id, may_remove = _scope(request, "library.releases.add")
    if library_id is None:
        return JSONResponse({"ok": False, "error": "library_required"}, status_code=400, headers=_NO_STORE)
    try:
        outcome = await run_in_threadpool(
            _catalog(request).remove_from_library, release_id, library_id=library_id, account_id=account_id,
            may_remove=may_remove,
        )
    except Exception as error:
        return await _unavailable(error)
    if outcome == "forbidden":
        return JSONResponse({"ok": False, "error": "release_removal_not_allowed"}, status_code=403, headers=_NO_STORE)
    return JSONResponse({"ok": True, "added": False}, headers=_NO_STORE)


@router.get("/home/release-sources")
async def home_release_sources(request: Request) -> JSONResponse:
    try:
        states = await run_in_threadpool(_catalog(request).source_states)
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True, "sources": release_sources(states)}, headers=_NO_STORE)


@router.get("/home/shop-editions")
async def home_shop_editions(request: Request) -> JSONResponse:
    try:
        albums = await run_in_threadpool(_catalog(request).shop_editions)
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True, "albums": albums}, headers=_NO_STORE)


async def _image(request: Request, source: str, *, preview: bool) -> Response:
    """A picture from the address the refresh stored (never one the client names)."""
    if not source:
        return Response(status_code=404, headers=_NO_STORE)
    config = _policy_config(request)
    if preview:
        payload, mime_type = await run_in_threadpool(
            remote_cover_card_preview, source, config=config, fetch=fetch_remote_cover_bytes,
        )
    else:
        payload, mime_type = await run_in_threadpool(
            fetch_remote_cover_bytes, source, config=config, user_agent=str(config["MUSICBRAINZ_USER_AGENT"]),
        )
    if payload is None:
        return Response(status_code=502, headers=_NO_STORE)
    return Response(payload, media_type=mime_type, headers=_IMAGE_CACHE)


@router.get("/home/releases/{release_id:int}/cover")
async def home_release_cover(request: Request, release_id: int) -> Response:
    thumbnail = request.query_params.get("size") == "thumb"
    try:
        source = await run_in_threadpool(_catalog(request).cover_source, release_id, thumbnail=thumbnail)
    except Exception:
        return Response(status_code=503, headers=_NO_STORE)
    return await _image(request, source, preview=thumbnail)


@router.get("/home/shop-editions/{link_id:int}/image")
async def home_shop_edition_image(request: Request, link_id: int) -> Response:
    try:
        source = await run_in_threadpool(_catalog(request).shop_image_source, link_id)
    except Exception:
        return Response(status_code=503, headers=_NO_STORE)
    return await _image(request, source, preview=True)
