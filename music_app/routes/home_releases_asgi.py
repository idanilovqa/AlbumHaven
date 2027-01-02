"""Home: new and upcoming releases, shop editions, reviews, the sites they come from, and Add to Library for an
album that is not in the library."""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from datetime import date
from functools import partial

from anyio import CapacityLimiter, to_thread
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from music_app.routes.auth_asgi import _policy_config
from music_app.routes.bounded_json import read_bounded_json_object
from music_app.services.cover_lookup_runtime import (
    fetch_remote_cover_bytes, kept_remote_cover_card_preview, remote_cover_card_preview,
)
from music_app.services.policy_asgi import _library_scope, allowed_actions_for_request
from music_app.services.release_catalog import GENRES, PostgresReleaseCatalog
from music_app.services.release_identity import release_identity_key
from music_app.services.release_met_albums import look_up_facts
from music_app.services.release_review_years import ask_for_year, year_can_be_asked, years_of
from music_app.services.release_member_sites import (
    check_member_site, fetch_public_text, site_address, site_host,
)
from music_app.services.release_sources import BUILT_IN_HOSTS, built_in_source_keys, member_source, release_sources

router = APIRouter()
_LOGGER = logging.getLogger(__name__)
_NO_STORE = {"Cache-Control": "no-store, max-age=0"}
_IMAGE_CACHE = {"Cache-Control": "private, max-age=86400"}
_REMOVE_ACTION = "library.releases.remove"
_SITE_BODY_BYTES = 4096
# A page of cards asks for its pictures at once and a site may take seconds for each: they share a few threads of
# their own, so the app's other requests never wait for them.
_IMAGE_THREADS = CapacityLimiter(8)
_ARCHIVE_ORIGINAL = re.compile(r"^(https://coverartarchive\.org/(?:release|release-group)/[0-9a-f-]{36}/(?:\d+|front))(\.jpg|)$")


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


def _listed_releases(
    catalog: PostgresReleaseCatalog, genres: list[str] | None, **listed: object,
) -> tuple[list[str], list[dict[str, object]]]:
    """The genres the list is filtered by, the member's own ones where none were named, and the releases."""
    chosen = catalog.member_genres(listed["account_id"]) if genres is None else genres
    return chosen, catalog.list_releases(genres=chosen, **listed)


@router.get("/home/releases")
async def home_releases(request: Request) -> JSONResponse:
    library_id, account_id, may_remove = _scope(request, "library.releases.read")
    tab = request.query_params.get("tab") or "new"
    asked = request.query_params.get("genres") or ""
    # "mine" is how a tab opens: with the genres the member is interested in.
    genres = None if asked == "mine" else [genre for genre in asked.split(",") if genre in GENRES]
    today = date.today()
    if tab not in {"new", "upcoming"} or library_id is None:
        return JSONResponse({"ok": False, "error": "invalid_releases_request"}, status_code=400, headers=_NO_STORE)
    try:
        chosen, releases = await run_in_threadpool(
            _listed_releases, _catalog(request), genres, tab=tab, library_id=library_id,
            account_id=account_id, may_remove=may_remove, today=today,
        )
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse(
        {"ok": True, "today": today.isoformat(), "genres": list(GENRES), "selected": chosen, "releases": releases},
        headers=_NO_STORE,
    )


def _release_with_facts(
    catalog: PostgresReleaseCatalog, config: Mapping[str, object], release_id: int, **scope: object,
) -> dict[str, object] | None:
    """An album only a shop or a review names is looked up in MusicBrainz or Discogs when it is first opened, unless
    the daily job was there before. When they do not answer, the page shows what the site said."""
    release = catalog.release(release_id, **scope)
    if release is None or release["facts_known"]:
        return release
    met = catalog.met_albums()
    album = met.album(release_id)
    # Its cover follows in the background. It may turn out to be an album the app knows under another name.
    return catalog.release(met.remember_lookup(release_id, look_up_facts(config, album)), **scope) if album else None


@router.get("/home/releases/{release_id:int}")
async def home_release(request: Request, release_id: int) -> JSONResponse:
    library_id, account_id, may_remove = _scope(request, "library.releases.read")
    try:
        release = await run_in_threadpool(
            _release_with_facts, _catalog(request), request.app.state.config, release_id, library_id=library_id,
            account_id=account_id, may_remove=may_remove,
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


@router.get("/home/released-albums")
async def home_released_albums(request: Request) -> JSONResponse:
    library_id, account_id, _may_remove = _scope(request, "library.releases.read")
    if library_id is None:
        return JSONResponse({"ok": False, "error": "library_required"}, status_code=400, headers=_NO_STORE)
    try:
        albums = await run_in_threadpool(_catalog(request).released_albums, library_id, account_id, date.today())
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True, "albums": albums}, headers=_NO_STORE)


@router.delete("/home/released-albums/{release_id:int}")
async def dismiss_home_released_album(request: Request, release_id: int) -> JSONResponse:
    library_id, account_id, _may_remove = _scope(request, "library.releases.add")
    if library_id is None:
        return JSONResponse({"ok": False, "error": "library_required"}, status_code=400, headers=_NO_STORE)
    try:
        await run_in_threadpool(_catalog(request).dismiss_released_album, release_id, library_id, account_id)
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True}, headers=_NO_STORE)


@router.delete("/home/releases/{release_id:int}/library")
async def remove_release_from_library(request: Request, release_id: int) -> JSONResponse:
    # Taking an album off your own want list needs only the add action; one only others want needs the removal action.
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


def _account_choices(catalog: PostgresReleaseCatalog, account_id: int) -> dict[str, list[dict[str, object]]]:
    mine = catalog.member_genres(account_id)
    return {
        "sources": release_sources(
            catalog.source_states(), switched_off=catalog.site_switches(account_id),
            member_sites=catalog.member_sites(account_id),
        ),
        "genres": [{"name": genre, "chosen": genre in mine} for genre in GENRES],
    }


@router.get("/home/release-sources")
async def home_release_sources(request: Request) -> JSONResponse:
    account_id = request.state.current_actor.account_id
    try:
        choices = await run_in_threadpool(_account_choices, _catalog(request), account_id)
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True, **choices}, headers=_NO_STORE)


async def _body(request: Request) -> dict[str, object]:
    return await read_bounded_json_object(request, max_bytes=_SITE_BODY_BYTES) or {}


def _invalid(error: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": error}, status_code=status, headers=_NO_STORE)


def _add_site(catalog: PostgresReleaseCatalog, account_id: int, address: str, user_agent: str) -> dict[str, object] | None:
    """Stores the site for this member and reads it once, so the answer says whether it can be read."""
    site = catalog.add_member_site(account_id, address, site_host(address))
    if site is None:
        return None
    if site["status"] != "ok":
        site = check_member_site(
            catalog, site, lambda url: fetch_public_text(url, user_agent=user_agent), date.today(),
        )
    return member_source(site, ())


@router.post("/home/release-sites")
async def add_release_site(request: Request) -> JSONResponse:
    account_id = request.state.current_actor.account_id
    try:
        address = site_address((await _body(request)).get("address"))
    except ValueError:
        return _invalid("invalid_site_address")
    if site_host(address) in BUILT_IN_HOSTS:
        return _invalid("site_already_listed", 409)
    user_agent = str(request.app.state.config.get("MUSICBRAINZ_USER_AGENT") or "AlbumHaven")
    try:
        site = await run_in_threadpool(_add_site, _catalog(request), account_id, address, user_agent)
    except Exception as error:
        return await _unavailable(error)
    if site is None:
        return _invalid("site_limit_reached", 409)
    return JSONResponse({"ok": True, "site": site}, headers=_NO_STORE)


@router.delete("/home/release-sites/{site_id:int}")
async def remove_release_site(request: Request, site_id: int) -> JSONResponse:
    account_id = request.state.current_actor.account_id
    try:
        removed = await run_in_threadpool(_catalog(request).remove_member_site, account_id, site_id)
    except Exception as error:
        return await _unavailable(error)
    if not removed:
        return _invalid("site_not_found", 404)
    return JSONResponse({"ok": True}, headers=_NO_STORE)


def _switch_site(catalog: PostgresReleaseCatalog, account_id: int, key: str, enabled: bool) -> bool:
    own = {f"site:{int(site['id'])}" for site in catalog.member_sites(account_id)}
    if key not in built_in_source_keys() and key not in own:
        return False
    catalog.set_site_switch(account_id, key, enabled=enabled)
    return True


@router.put("/home/release-sources/switch")
async def switch_release_source(request: Request) -> JSONResponse:
    """Whether this member reads a site. It changes nothing for anyone else."""
    account_id = request.state.current_actor.account_id
    body = await _body(request)
    key, enabled = body.get("key"), body.get("enabled")
    if not isinstance(key, str) or not isinstance(enabled, bool) or not 0 < len(key) <= 300:
        return _invalid("invalid_site_switch")
    try:
        known = await run_in_threadpool(_switch_site, _catalog(request), account_id, key, enabled)
    except Exception as error:
        return await _unavailable(error)
    if not known:
        return _invalid("site_not_found", 404)
    return JSONResponse({"ok": True, "key": key, "enabled": enabled}, headers=_NO_STORE)


@router.put("/home/release-genres")
async def choose_release_genre(request: Request) -> JSONResponse:
    """Whether this member is interested in a genre. It changes nothing for anyone else."""
    account_id = request.state.current_actor.account_id
    body = await _body(request)
    genre, chosen = body.get("genre"), body.get("chosen")
    if genre not in GENRES or not isinstance(chosen, bool):
        return _invalid("invalid_genre_choice")
    try:
        await run_in_threadpool(_catalog(request).set_member_genre, account_id, genre, chosen=chosen)
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True, "genre": genre, "chosen": chosen}, headers=_NO_STORE)


def _reviews_page(catalog: PostgresReleaseCatalog, *, account_id: int, offset: int, **filters: object) -> dict[str, object]:
    page = catalog.list_reviews(account_id=account_id, offset=offset, **filters)
    return page if offset else {**page, **catalog.review_facets(account_id=account_id)}


@router.get("/home/reviews")
async def home_reviews(request: Request) -> JSONResponse:
    """One page of reviews; the first also names the sites and years to filter by."""
    library_id, account_id, may_remove = _scope(request, "library.releases.read")
    asked = request.query_params
    year, offset, sort = asked.get("year") or "", asked.get("offset") or "0", asked.get("sort") or "newest"
    if (
        sort not in {"newest", "oldest", "rating", "lowest"} or not offset.isdecimal() or len(offset) > 6
        or (year and not (year.isdecimal() and 1950 <= int(year) <= 2100))
    ):
        return _invalid("invalid_reviews_request")
    try:
        page = await run_in_threadpool(
            _reviews_page, _catalog(request), account_id=account_id, library_id=library_id, may_remove=may_remove,
            query=(asked.get("q") or "")[:120], site=(asked.get("site") or "")[:300], year=int(year) if year else None,
            sort=sort, offset=int(offset),
        )
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True, **page}, headers=_NO_STORE)


@router.get("/home/review-years")
async def home_review_years(request: Request) -> JSONResponse:
    """The older years this member asked for, with how far the read of each has come."""
    try:
        years = await run_in_threadpool(years_of, _catalog(request), request.state.current_actor.account_id)
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True, **years}, headers=_NO_STORE)


@router.post("/home/review-years")
async def ask_home_review_year(request: Request) -> JSONResponse:
    """Asks for the reviews of an older year: one row and one waiting job, whatever the sites hold."""
    year = (await _body(request)).get("year")
    if not isinstance(year, int) or isinstance(year, bool) or not year_can_be_asked(year, date.today()):
        return _invalid("invalid_review_year")
    try:
        state = await run_in_threadpool(
            ask_for_year, request.app.state.config, _catalog(request), year, request.state.current_actor.account_id)
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True, "year": state}, headers=_NO_STORE)


@router.delete("/home/review-years/{year:int}")
async def forget_home_review_year(request: Request, year: int) -> JSONResponse:
    if not 1990 <= year <= 2100:
        return _invalid("invalid_review_year")
    try:
        await run_in_threadpool(_catalog(request).forget_review_year, year, request.state.current_actor.account_id)
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True}, headers=_NO_STORE)


@router.get("/home/album-reviews")
async def home_album_reviews(request: Request) -> JSONResponse:
    """The reviews of one album, for its details, whether the library holds it or not."""
    account_id = request.state.current_actor.account_id
    artist, title = ((request.query_params.get(name) or "").strip()[:300] for name in ("artist", "title"))
    if not artist or not title:
        return _invalid("invalid_reviews_request")
    try:
        reviews = await run_in_threadpool(
            _catalog(request).album_reviews, release_identity_key(artist, title), account_id=account_id)
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True, "reviews": reviews}, headers=_NO_STORE)


@router.get("/home/shop-editions")
async def home_shop_editions(request: Request) -> JSONResponse:
    library_id, account_id, _may_remove = _scope(request, "library.releases.read")
    try:
        albums = await run_in_threadpool(_catalog(request).shop_editions, account_id=account_id, library_id=library_id)
    except Exception as error:
        return await _unavailable(error)
    return JSONResponse({"ok": True, "albums": albums}, headers=_NO_STORE)


async def _image(request: Request, source: str, *, preview: bool) -> Response:
    """A picture from the address the refresh stored (never one the client names)."""
    if not source:
        return Response(status_code=404, headers=_NO_STORE)
    # The app's own settings: the sign-in ones (_policy_config) do not name the app to the picture's site.
    config = request.app.state.config
    if preview:
        # A picture kept here never waits in line behind those a slow site still has to send.
        kept = await run_in_threadpool(kept_remote_cover_card_preview, source, config=config)
        if kept is not None:
            return Response(kept[0], media_type=kept[1], headers=_IMAGE_CACHE)
    read = (partial(remote_cover_card_preview, source, config=config, fetch=fetch_remote_cover_bytes) if preview
            else partial(fetch_remote_cover_bytes, source, config=config))
    payload, mime_type = await to_thread.run_sync(read, limiter=_IMAGE_THREADS)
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
    if thumbnail:
        return await _image(request, source, preview=True)
    # The Cover Art Archive keeps originals of many megabytes; its 1200-pixel copy fills any screen.
    response = await _image(request, _ARCHIVE_ORIGINAL.sub(r"\1-1200\2", source), preview=False)
    if response.status_code != 502:
        return response
    small = await run_in_threadpool(_catalog(request).cover_source, release_id, thumbnail=True)
    response = await _image(request, small, preview=True)
    response.headers.update(_NO_STORE)
    return response


@router.get("/home/shop-editions/{link_id:int}/image")
async def home_shop_edition_image(request: Request, link_id: int) -> Response:
    try:
        source = await run_in_threadpool(_catalog(request).shop_image_source, link_id)
    except Exception:
        return Response(status_code=503, headers=_NO_STORE)
    return await _image(request, source, preview=True)
