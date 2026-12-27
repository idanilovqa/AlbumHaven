"""Authenticated Profile/Account page and self-service password actions."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
import threading
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
import segno
from starlette.concurrency import run_in_threadpool

from music_app.routes.admin_asgi import _bounded_json_object
from music_app.routes.appearance_asgi import load_appearance_context
from music_app.routes.auth_asgi import (
    _form_payload,
    _cookie_secure,
    _policy_config,
    _same_origin,
    passkey_service,
    passkey_site_for,
    password_form_rules,
    set_session_cookies,
    two_step_service,
)
from music_app.routes.page_rendering import render_page
from music_app.services.auth_audit_postgres import PostgresSecurityAuditRepository
from music_app.services.auth_passwords import PasswordPolicyError, PasswordScreeningUnavailable
from music_app.services.auth_profile_password_postgres import (
    PostgresProfilePasswordService,
    ProfilePasswordOutcome,
)
from music_app.services.auth_session_csrf import issue_session_csrf, matches_session_csrf
from music_app.services.admin_member_mutation_postgres import RecentAuthenticationRequired
from music_app.services.authenticator_codes import setup_address
from music_app.services.identity_confirmation import IdentityConfirmationRequired, confirmation_required
from music_app.services.identity_confirmation_postgres import (
    IdentityConfirmationOutcome,
    PostgresIdentityConfirmationService,
)
from music_app.services.passkeys_postgres import NAME_LENGTH, TooManyPasskeys
from music_app.services.policy_asgi import allowed_actions_for_request
from music_app.services.two_step_sign_in_postgres import SecondStepRequired
from music_app.template_environment import create_template_environment


router = APIRouter()
_SESSION_COOKIE = "__Host-album_haven_session"
_FALLBACK_TEMPLATES = Jinja2Templates(env=create_template_environment())


def _service(request: Request):
    existing = getattr(request.app.state, "profile_password_service", None)
    if existing is not None:
        return existing
    config = _policy_config(request)
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(request.app.state, "profile_password_service", None)
        if existing is None:
            checker = getattr(request.app.state, "breached_password_checker", None)
            if checker is None:
                from music_app.services.auth_breached_passwords import HibpRangePasswordChecker

                checker = HibpRangePasswordChecker()
                request.app.state.breached_password_checker = checker
            existing = PostgresProfilePasswordService(
                config,
                breached_checker=checker,
                audit_repository=PostgresSecurityAuditRepository(),
            )
            request.app.state.profile_password_service = existing
    return existing


def _confirmation_service(request: Request):
    existing = getattr(request.app.state, "identity_confirmation_service", None)
    if existing is not None:
        return existing
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(request.app.state, "identity_confirmation_service", None)
        if existing is None:
            existing = PostgresIdentityConfirmationService(
                _policy_config(request),
                audit_repository=PostgresSecurityAuditRepository(),
            )
            request.app.state.identity_confirmation_service = existing
    return existing


async def _page(
    request: Request,
    *,
    status_code: int = 200,
    error: str | None = None,
) -> Response:
    actor = request.state.current_actor
    raw_session = request.cookies.get(_SESSION_COOKIE)
    try:
        config = _policy_config(request)
        profile = await run_in_threadpool(
            _service(request).load_profile,
            account_id=actor.account_id,
            current_session_id=actor.session_id,
        )
        if profile is None:
            raise RuntimeError
        two_step = await run_in_threadpool(two_step_service(request).overview, actor.account_id)
        csrf_token = issue_session_csrf(raw_session, config)
    except Exception:
        return HTMLResponse("Account settings are temporarily unavailable.", status_code=503)
    templates = getattr(request.app.state, "templates", _FALLBACK_TEMPLATES)
    response = await render_page(
        templates,
        request,
        "account.html",
        {
            "request": request,
            "runtime_asset_version": getattr(request.app.state, "runtime_asset_version", ""),
            **await load_appearance_context(request),
            "profile": profile,
            "two_step": two_step,
            "passkey_host": (site := passkey_site_for(request, config)) and site.host,
            "passkey_name_length": NAME_LENGTH,
            "csrf_token": csrf_token,
            "account_allowed_actions": allowed_actions_for_request(
                request,
                ("accounts.read", "system.preview_storage.read"),
            ),
            "changed": request.query_params.get("changed") == "1",
            "error": error,
            **password_form_rules(request, second_step=bool(two_step.added_at or two_step.passkeys)),
        },
        status_code=status_code,
    )
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@router.get("/account", response_class=HTMLResponse)
async def get_account(request: Request) -> Response:
    return await _page(request)


@router.post("/account/password")
async def post_account_password(request: Request) -> Response:
    config = _policy_config(request)
    payload = await _form_payload(
        request,
        allowed=frozenset(
            {"current_password", "new_password", "confirm_password", "csrf_token"}
        ),
        required=frozenset(
            {"current_password", "new_password", "confirm_password", "csrf_token"}
        ),
    )
    raw_session = request.cookies.get(_SESSION_COOKIE)
    if (
        payload is None
        or not _same_origin(request, config)
        or payload["new_password"] != payload["confirm_password"]
        or not matches_session_csrf(raw_session, payload["csrf_token"], config)
    ):
        return await _page(request, status_code=400, error="invalid_request")
    actor = request.state.current_actor
    try:
        outcome = await run_in_threadpool(
            _service(request).change_password,
            account_id=actor.account_id,
            current_session_id=actor.session_id,
            current_password=payload["current_password"],
            new_password=payload["new_password"],
            request_ref=uuid4().hex,
            user_agent=request.headers.get("user-agent"),
        )
    except PasswordScreeningUnavailable:
        # Screening that could not finish judged nothing: the same password may be submitted again.
        return await _page(request, status_code=503, error="screening_unavailable")
    except PasswordPolicyError:
        return await _page(request, status_code=400, error="password_policy")
    except Exception:
        return await _page(request, status_code=503, error="unavailable")
    if outcome is ProfilePasswordOutcome.CURRENT_PASSWORD_INVALID:
        return await _page(request, status_code=400, error="current_password")
    if outcome is not ProfilePasswordOutcome.SUCCESS:
        return await _page(request, status_code=409, error="stale")
    return RedirectResponse("/account?changed=1", status_code=303)


@router.get("/account/confirm-identity")
async def get_confirm_identity(request: Request) -> Response:
    """What the dialog asks for next to the password, and the address of the passkeys that can answer instead."""
    account_id = request.state.current_actor.account_id
    try:
        needed = await run_in_threadpool(_confirmation_service(request).code_needed, account_id)
        site = passkey_site_for(request, _policy_config(request))
        has_passkeys = site is not None and bool(
            (await run_in_threadpool(two_step_service(request).overview, account_id)).passkeys)
    except Exception:
        return JSONResponse({"detail": "This could not be checked. Try again shortly."}, status_code=503)
    return JSONResponse(
        {"code_needed": needed, "passkey_host": site.host if has_passkeys else None}, headers={"Cache-Control": "no-store"})


@router.post("/account/confirm-identity/passkey")
async def post_begin_confirming_with_passkey(request: Request) -> Response:
    return await _passkey_question(request, "begin_confirming")


@router.post("/account/confirm-identity")
async def post_confirm_identity(request: Request) -> Response:
    payload = await _bounded_json_object(request)
    if payload is not None and set(payload) == {"passkey"}:
        accepted = await _passkey_change(
            request, "confirm", credential=payload["passkey"], request_ref=uuid4().hex)
        if isinstance(accepted, Response):
            return accepted
        return JSONResponse({"confirmed": True}) if accepted else JSONResponse(
            {"detail": "The passkey was not accepted. Try again."}, status_code=403)
    if payload is None or not {"password"} <= set(payload) <= {"password", "code"} or not isinstance(payload["password"], str):
        return JSONResponse({"detail": "The request was invalid."}, status_code=400)
    actor = request.state.current_actor
    try:
        outcome = await run_in_threadpool(
            _confirmation_service(request).confirm,
            account_id=actor.account_id,
            session_id=actor.session_id,
            password=payload["password"],
            code=payload.get("code"),
            request_ref=uuid4().hex,
        )
    except Exception:
        return JSONResponse({"detail": "This could not be checked. Try again shortly."}, status_code=503)
    if outcome is IdentityConfirmationOutcome.SUCCESS:
        return JSONResponse({"confirmed": True})
    if outcome is IdentityConfirmationOutcome.INVALID:
        return JSONResponse({"detail": "The password was not accepted."}, status_code=403)
    if outcome is IdentityConfirmationOutcome.CODE_INVALID:
        return JSONResponse({"detail": "The code was not accepted. Type the one your app shows now."}, status_code=403)
    return JSONResponse({"detail": "Your sign-in changed. Sign in again."}, status_code=409)


@router.post("/account/password-suggestion/dismiss")
async def post_dismiss_password_suggestion(request: Request) -> Response:
    config = _policy_config(request)
    payload = await _form_payload(
        request,
        allowed=frozenset({"csrf_token"}),
        required=frozenset({"csrf_token"}),
    )
    raw_session = request.cookies.get(_SESSION_COOKIE)
    if (
        payload is None
        or not _same_origin(request, config)
        or not matches_session_csrf(raw_session, payload["csrf_token"], config)
    ):
        return await _page(request, status_code=400, error="invalid_request")
    actor = request.state.current_actor
    try:
        await run_in_threadpool(
            _service(request).dismiss_suggestion,
            account_id=actor.account_id,
            request_ref=uuid4().hex,
        )
    except Exception:
        return await _page(request, status_code=503, error="unavailable")
    return RedirectResponse("/account", status_code=303)


@router.post("/account/sessions/end")
async def post_end_session(request: Request) -> Response:
    config = _policy_config(request)
    fields = frozenset({"csrf_token", "session_id"})
    payload = await _form_payload(request, allowed=fields, required=fields)
    if (
        payload is None
        or not payload["session_id"].isascii()
        or not payload["session_id"].isdecimal()
        or not _same_origin(request, config)
        or not matches_session_csrf(request.cookies.get(_SESSION_COOKIE), payload["csrf_token"], config)
    ):
        return await _page(request, status_code=400, error="invalid_request")
    actor = request.state.current_actor
    try:
        await run_in_threadpool(
            _service(request).end_session,
            account_id=actor.account_id,
            current_session_id=actor.session_id,
            session_id=int(payload["session_id"]),
            request_ref=uuid4().hex,
        )
    except Exception:
        return await _page(request, status_code=503, error="unavailable")
    return RedirectResponse("/account#active-sessions", status_code=303)


async def _two_step_change(request: Request, change: Callable[..., Any], **fields: object) -> Any:
    """The result of a change to the person's own second step, or the answer that says why there is none."""
    actor = request.state.current_actor
    try:
        return await run_in_threadpool(change, account_id=actor.account_id, session_id=actor.session_id, **fields)
    except IdentityConfirmationRequired:
        return confirmation_required()
    except RecentAuthenticationRequired:
        return JSONResponse({"detail": "Session expired. Sign in again."}, status_code=401)
    except (SecondStepRequired, TooManyPasskeys) as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    except Exception:
        return JSONResponse({"detail": "This could not be changed. Try again shortly."}, status_code=503)


def _event(request: Request) -> dict[str, object]:
    return {"user_agent": request.headers.get("user-agent"), "request_ref": uuid4().hex}


def _changed_factor(request: Request, change) -> Response:
    """The session went on under a new token, so the browser gets it."""
    config = _policy_config(request)
    response = JSONResponse({"recovery_codes": change.recovery_codes}, headers={"Cache-Control": "no-store"})
    set_session_cookies(
        response, change.session_token, change.session_ends_at - datetime.now(timezone.utc), config,
        _cookie_secure(request, config) is not False)
    return response


@router.post("/account/authenticator/begin")
async def post_begin_authenticator(request: Request) -> Response:
    key = await _two_step_change(request, two_step_service(request).begin_setup)
    if isinstance(key, Response):
        return key
    picture = segno.make(setup_address(key, request.state.current_actor.username_display), error="m")
    return JSONResponse(
        {"key": key, "picture": picture.svg_data_uri(scale=4, border=4, dark="#000", light="#fff")},
        headers={"Cache-Control": "no-store"})


@router.post("/account/authenticator/finish")
async def post_finish_authenticator(request: Request) -> Response:
    payload = await _bounded_json_object(request)
    if payload is None or set(payload) != {"code"}:
        return JSONResponse({"detail": "The request was invalid."}, status_code=400)
    change = await _two_step_change(
        request, two_step_service(request).finish_setup, code=payload["code"], **_event(request))
    if change is None:
        return JSONResponse(
            {"detail": "The code was not accepted. Type the one your app shows now, or start again if this took over "
                       "15 minutes."}, status_code=400)
    return change if isinstance(change, Response) else _changed_factor(request, change)


@router.post("/account/authenticator/turn-off")
async def post_turn_off_authenticator(request: Request) -> Response:
    change = await _two_step_change(request, two_step_service(request).turn_off, **_event(request))
    return change if isinstance(change, Response) else _changed_factor(request, change)


@router.post("/account/recovery-codes")
async def post_recovery_codes(request: Request) -> Response:
    codes = await _two_step_change(request, two_step_service(request).new_recovery_codes, **_event(request))
    return codes if isinstance(codes, Response) else JSONResponse(
        {"recovery_codes": codes}, headers={"Cache-Control": "no-store"})


async def _passkey_change(request: Request, change: str, **fields: object) -> Any:
    """The same for a passkey, which works only at the address it belongs to."""
    site = passkey_site_for(request, _policy_config(request))
    if site is None:
        return JSONResponse({"detail": "Passkeys do not work at this address."}, status_code=409)
    return await _two_step_change(request, getattr(passkey_service(request), change), site=site, **fields)


async def _passkey_question(request: Request, begin: str, **fields: object) -> Response:
    """What the browser passes to the device, as the passkey library wrote it."""
    options = await _passkey_change(request, begin, **fields)
    return options if isinstance(options, Response) else Response(
        options, media_type="application/json", headers={"Cache-Control": "no-store"})


@router.post("/account/passkeys/begin")
async def post_begin_passkey(request: Request) -> Response:
    return await _passkey_question(request, "begin_adding", username=request.state.current_actor.username_display)


@router.post("/account/passkeys/finish")
async def post_finish_passkey(request: Request) -> Response:
    payload = await _bounded_json_object(request)
    if payload is None or set(payload) != {"passkey"}:
        return JSONResponse({"detail": "The request was invalid."}, status_code=400)
    change = await _passkey_change(request, "finish_adding", credential=payload["passkey"], **_event(request))
    if change is None:
        return JSONResponse({"detail": "The passkey was not accepted. Try again."}, status_code=400)
    return change if isinstance(change, Response) else _changed_factor(request, change)


@router.post("/account/passkeys/{passkey_id}/rename")
async def post_rename_passkey(request: Request, passkey_id: int) -> Response:
    payload = await _bounded_json_object(request)
    name = " ".join(payload["name"].split()) if payload and isinstance(payload.get("name"), str) else ""
    if payload is None or set(payload) != {"name"} or not 1 <= len(name) <= NAME_LENGTH or not name.isprintable():
        return JSONResponse({"detail": f"Type a name of 1 to {NAME_LENGTH} characters."}, status_code=400)
    refused = await _two_step_change(request, passkey_service(request).rename, passkey_id=passkey_id, name=name)
    return refused if isinstance(refused, Response) else JSONResponse({"renamed": True})


@router.post("/account/passkeys/{passkey_id}/remove")
async def post_remove_passkey(request: Request, passkey_id: int) -> Response:
    change = await _two_step_change(request, passkey_service(request).remove, passkey_id=passkey_id, **_event(request))
    if change is None:
        return JSONResponse({"recovery_codes": []})
    return change if isinstance(change, Response) else _changed_factor(request, change)
