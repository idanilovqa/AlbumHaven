"""Authenticated Profile/Account page and self-service password actions."""

from __future__ import annotations

import threading
from uuid import uuid4

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from music_app.routes.admin_asgi import _bounded_json_object
from music_app.routes.appearance_asgi import load_appearance_context
from music_app.routes.auth_asgi import (
    _form_payload,
    _password_form_constraints,
    _policy_config,
    _same_origin,
)
from music_app.routes.page_rendering import render_page
from music_app.services.auth_audit_postgres import PostgresSecurityAuditRepository
from music_app.services.auth_passwords import PasswordPolicyError, PasswordScreeningUnavailable
from music_app.services.auth_profile_password_postgres import (
    PostgresProfilePasswordService,
    ProfilePasswordOutcome,
)
from music_app.services.auth_session_csrf import issue_session_csrf, matches_session_csrf
from music_app.services.identity_confirmation_postgres import (
    IdentityConfirmationOutcome,
    PostgresIdentityConfirmationService,
)
from music_app.services.policy_asgi import allowed_actions_for_request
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
        csrf_token = issue_session_csrf(raw_session, config)
    except Exception:
        return HTMLResponse("Account settings are temporarily unavailable.", status_code=503)
    templates = getattr(request.app.state, "templates", _FALLBACK_TEMPLATES)
    password_minlength, password_maxlength = _password_form_constraints(request)
    response = await render_page(
        templates,
        request,
        "account.html",
        {
            "request": request,
            "runtime_asset_version": getattr(request.app.state, "runtime_asset_version", ""),
            **await load_appearance_context(request),
            "profile": profile,
            "csrf_token": csrf_token,
            "account_allowed_actions": allowed_actions_for_request(
                request,
                ("accounts.read", "system.preview_storage.read"),
            ),
            "changed": request.query_params.get("changed") == "1",
            "error": error,
            "password_minlength": password_minlength,
            "password_maxlength": password_maxlength,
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


@router.post("/account/confirm-identity")
async def post_confirm_identity(request: Request) -> Response:
    payload = await _bounded_json_object(request)
    if payload is None or set(payload) != {"password"} or not isinstance(payload["password"], str):
        return JSONResponse({"detail": "The request was invalid."}, status_code=400)
    actor = request.state.current_actor
    try:
        outcome = await run_in_threadpool(
            _confirmation_service(request).confirm,
            account_id=actor.account_id,
            session_id=actor.session_id,
            password=payload["password"],
            request_ref=uuid4().hex,
        )
    except Exception:
        return JSONResponse({"detail": "This could not be checked. Try again shortly."}, status_code=503)
    if outcome is IdentityConfirmationOutcome.SUCCESS:
        return JSONResponse({"confirmed": True})
    if outcome is IdentityConfirmationOutcome.INVALID:
        return JSONResponse({"detail": "The password was not accepted."}, status_code=403)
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
