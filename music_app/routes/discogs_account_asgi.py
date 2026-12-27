"""A user's own Discogs connection: status, sign-in on discogs.com, disconnect, and a refresh of the lists.
The account always comes from the session; no route here takes one from the request."""
from __future__ import annotations

from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from music_app.routes.auth_asgi import _policy_config
from music_app.services import discogs_collection_sync
from music_app.services.discogs_account import AUTHORIZE_URL, DiscogsRefused, shared_discogs_user_api
from music_app.services.discogs_account_postgres import PostgresDiscogsAccounts
from music_app.services.physical_collection_discogs import DiscogsUnavailable

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store, max-age=0"}
_CALLBACK_PATH = "/api/discogs-account/callback"


def _accounts(request: Request):
    return getattr(request.app.state, "discogs_accounts_repository", None) or PostgresDiscogsAccounts(_policy_config(request))


def _api(request: Request):
    return getattr(request.app.state, "discogs_user_api", None) or shared_discogs_user_api()


def _configured(request: Request) -> bool:
    from config import Config

    return bool(getattr(request.app.state, "discogs_user_api", None) or Config.DISCOGS_AUTH_ENABLED)


def _answer(payload: dict[str, object], status: int = 200, background: BackgroundTask | None = None) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers=_NO_STORE, background=background)


def send_waiting_later(request: Request) -> BackgroundTask:
    """After the answer is sent, sends this user's waiting changes to Discogs. Does nothing when not connected."""
    return BackgroundTask(discogs_collection_sync.send_waiting, _accounts(request), _api(request), account_id=request.state.current_actor.account_id)


async def discogs_status(request: Request) -> dict[str, object]:
    status = await run_in_threadpool(_accounts(request).status, account_id=request.state.current_actor.account_id)
    return {**status, "configured": _configured(request)}


@router.get("/api/discogs-account")
async def discogs_account(request: Request) -> JSONResponse:
    return _answer(await discogs_status(request))


@router.post("/api/discogs-account/connect")
async def discogs_account_connect(request: Request) -> JSONResponse:
    """Starts the sign-in and answers with the discogs.com page where the user approves."""
    if not _configured(request):
        return _answer({"error": "not_configured"}, 503)
    # The address the browser used, so Discogs sends the user back to the same place.
    origin = urlsplit(request.headers.get("origin") or str(request.base_url))
    if origin.scheme not in {"http", "https"} or not origin.netloc:
        return _answer({"error": "invalid_request"}, 400)
    return_origin = f"{origin.scheme}://{origin.netloc}"
    try:
        token = await run_in_threadpool(_api(request).request_token, f"{return_origin}{_CALLBACK_PATH}")
    except (DiscogsUnavailable, DiscogsRefused):
        return _answer({"error": "discogs_unavailable"}, 503)
    await run_in_threadpool(_accounts(request).start_request, account_id=request.state.current_actor.account_id, request=token, return_origin=return_origin)
    return _answer({"authorize_url": f"{AUTHORIZE_URL}?{urlencode({'oauth_token': token.token})}"})


@router.get(_CALLBACK_PATH)
async def discogs_account_callback(request: Request) -> RedirectResponse:
    """Where discogs.com sends the user back. Declined, stale or failed: back in the app, still not connected."""
    account_id = request.state.current_actor.account_id
    accounts, api = _accounts(request), _api(request)
    declined = request.query_params.get("denied")
    started = await run_in_threadpool(
        accounts.take_request, account_id=account_id, request_token=str(declined or request.query_params.get("oauth_token") or ""))
    result, background = "failed", None
    if started is not None and not declined:
        try:
            access = await run_in_threadpool(api.access_token, started[0], str(request.query_params.get("oauth_verifier") or ""))
            username = await run_in_threadpool(api.username, access)
            state = await run_in_threadpool(accounts.save_connection, account_id=account_id, username=username, access=access)
            result = "confirm" if state == "confirm_account" else "connected"
            if state == "connected":
                background = BackgroundTask(discogs_collection_sync.refresh, accounts, api, account_id=account_id)
        except (DiscogsUnavailable, DiscogsRefused):
            result = "failed"
    elif declined:
        result = "declined"
    return RedirectResponse(f"/?discogs={result}#physical-collection", status_code=303, headers=_NO_STORE, background=background)


@router.post("/api/discogs-account/confirm")
async def discogs_account_confirm(request: Request) -> JSONResponse:
    """The user's word that the records here may be copied to a different Discogs account than before."""
    account_id = request.state.current_actor.account_id
    if not await run_in_threadpool(_accounts(request).confirm_account, account_id=account_id):
        return _answer({"error": "not_found"}, 404)
    return _answer(await discogs_status(request), background=BackgroundTask(
        discogs_collection_sync.refresh, _accounts(request), _api(request), account_id=account_id))


@router.post("/api/discogs-account/disconnect")
async def discogs_account_disconnect(request: Request) -> JSONResponse:
    await run_in_threadpool(_accounts(request).disconnect, account_id=request.state.current_actor.account_id)
    return _answer(await discogs_status(request))


@router.post("/api/discogs-account/sync")
async def discogs_account_sync(request: Request) -> JSONResponse:
    """Sends what waits and brings the lists up to date. `changed` tells the page to load its list again."""
    result = await run_in_threadpool(
        discogs_collection_sync.refresh, _accounts(request), _api(request), account_id=request.state.current_actor.account_id)
    return _answer({**result, **await discogs_status(request)})
