"""Public ASGI login boundary for local Album Haven authentication."""

from __future__ import annotations

from asyncio import sleep as _sleep
import hmac
import logging
import ipaddress
import json
import re
import threading
from collections.abc import Mapping
from datetime import timedelta
from inspect import isawaitable
from time import monotonic as _monotonic
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from music_app.routes.page_rendering import render_page
from music_app.services.app_copy import app_copy_enabled
from music_app.services.current_actor import CurrentActor
from music_app.services.current_actor_asgi import actor_of_new_session, current_actor_from_request
from music_app.services.auth_audit_postgres import PostgresSecurityAuditRepository
from music_app.services.auth_login_postgres import LoginOutcome, PostgresLoginAuthService
from music_app.services.sign_in_devices import (
    KNOWN_DEVICE_COOKIE, KNOWN_DEVICE_SECONDS, is_known_device, known_device_mark,
)
from music_app.services.auth_password_reset_request_postgres import (
    PostgresPasswordResetRequestService,
)
from music_app.services.auth_password_reset_lifecycle_postgres import (
    PostgresPasswordResetLifecycleService,
    ResetCompletionOutcome,
)
from music_app.services.auth_invitation_csrf import (
    issue_invitation_csrf,
    matches_invitation_csrf,
)
from music_app.services.auth_invitation_lifecycle_postgres import (
    PostgresInvitationLifecycleService,
)
from music_app.services.auth_invitation_models import (
    INVITATION_TRANSACTION_SECONDS,
    INVITATION_URL_PURPOSE,
    InvitationCompletionOutcome,
)
from music_app.services.auth_passwords import PasswordPolicyError, PasswordScreeningUnavailable, password_policy_for
from music_app.services.auth_preauth_postgres import PostgresPreAuthCsrfService
from music_app.services.auth_sessions_postgres import PostgresAuthSessionService
from music_app.services.auth_sessions_postgres import SessionRevocationReason
from music_app.services.auth_session_csrf import (
    issue_session_csrf,
    matches_session_csrf,
)
from music_app.services.auth_reset_csrf import issue_reset_csrf, matches_reset_csrf
from music_app.services.android_artifact_access import PACKAGES, app_origins, signing_certificates
from music_app.services.auth_tokens import hash_opaque_token, normalize_login_identifier
from music_app.services.passkeys_postgres import PasskeySite, PostgresPasskeyService, passkey_site
from music_app.services.playback_claims_postgres import PostgresPlaybackClaims
from music_app.services.private_route_boundary import refresh_session_csrf_cookie
from music_app.services.two_step_sign_in_postgres import (
    PENDING_SIGN_IN, TRUSTED_DEVICE, PostgresTwoStepSignInService, SecondStepOutcome,
)
from music_app.template_environment import create_template_environment


router = APIRouter()

_PREAUTH_COOKIE = "__Host-album_haven_login_csrf"
_FORGOT_PREAUTH_COOKIE = "__Host-album_haven_forgot_csrf"
_RESET_TRANSACTION_COOKIE = "__Host-album_haven_reset"
INVITATION_COOKIE = "__Host-album_haven_invitation"
INVITATION_HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Referrer-Policy": "no-referrer",
}
_SESSION_COOKIE = "__Host-album_haven_session"
_SESSION_CSRF_COOKIE = "__Host-album_haven_csrf"
_PENDING_SIGN_IN_COOKIE = "__Host-album_haven_sign_in"
_TRUSTED_DEVICE_COOKIE = "__Host-album_haven_trusted_device"
_FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"
_MAXIMUM_BODY_BYTES = 8_192
_PUBLIC_RECOVERY_MINIMUM_SECONDS = 0.5
_FALLBACK_TEMPLATES = Jinja2Templates(env=create_template_environment())


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


def _wants_json(request: Request) -> bool:
    """The sign-in script asks for JSON; native form posts keep the HTML flow."""
    accept = request.headers.get("accept", "").split(",", 1)[0]
    return accept.split(";", 1)[0].strip().casefold() == "application/json"


async def _render_login(
    request: Request,
    token: str,
    *,
    failed: bool,
    expired: bool,
    return_to: str,
    template: str,
    passkey_host: str | None,
    waiting_for: str | None,
) -> Response:
    from music_app.routes.web_asgi import _runtime_asset_version

    templates = getattr(request.app.state, "templates", _FALLBACK_TEMPLATES)
    runtime_asset_version = _runtime_asset_version()
    request.app.state.runtime_asset_version = runtime_asset_version
    return await render_page(
        templates,
        request,
        template,
        {
            "request": request,
            "runtime_asset_version": runtime_asset_version,
            "csrf_token": token,
            "failed": failed,
            "expired": expired,
            "return_to": return_to,
            "passkey_host": passkey_host,
            "waiting_for": waiting_for,
            "app_copy_enabled": app_copy_enabled(),
        },
    )


async def _render_recovery(
    request: Request,
    *,
    token: str | None,
    sent: bool,
) -> Response:
    templates = getattr(request.app.state, "templates", _FALLBACK_TEMPLATES)
    response = await render_page(
        templates,
        request,
        "password-recovery.html",
        {
            "request": request,
            "csrf_token": token,
            "sent": sent,
        },
    )
    response.headers["Referrer-Policy"] = "same-origin"
    return response


async def _render_reset(
    request: Request,
    *,
    csrf_token: str | None,
    completed: bool = False,
    password_invalid: bool = False,
    screening_unavailable: bool = False,
) -> Response:
    templates = getattr(request.app.state, "templates", _FALLBACK_TEMPLATES)
    response = await render_page(
        templates,
        request,
        "password-reset.html",
        {
            "request": request,
            "csrf_token": csrf_token,
            "completed": completed,
            "password_invalid": password_invalid,
            "screening_unavailable": screening_unavailable,
            # The page does not say whether this account has a second step; the change itself knows.
            **password_form_rules(request, second_step=True),
        },
    )
    response.headers["Referrer-Policy"] = "same-origin"
    return response


async def _render_invitation(
    request: Request,
    *,
    valid: bool = False,
    csrf_token: str | None = None,
    completed: bool = False,
    password_invalid: bool = False,
    screening_unavailable: bool = False,
    status_code: int = 200,
) -> Response:
    templates = getattr(request.app.state, "templates", _FALLBACK_TEMPLATES)
    response = await render_page(
        templates,
        request,
        "account-invitation.html",
        {
            "request": request,
            "valid": valid,
            "csrf_token": csrf_token,
            "completed": completed,
            "password_invalid": password_invalid,
            "screening_unavailable": screening_unavailable,
            **password_form_rules(request, second_step=False),
        },
        status_code=status_code,
    )
    response.headers["Referrer-Policy"] = "same-origin"
    return _no_store(response)


def _cookie_secure(request: Request, config: Mapping[str, object]) -> bool | None:
    if _is_direct_loopback_http(request):
        return True
    peer = _ip_address(request.client.host if request.client else None)
    if _peer_is_trusted_proxy(peer, config):
        forwarded_scheme = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().casefold()
        return True if forwarded_scheme == "https" else None
    if request.url.scheme == "https":
        return True
    return None


def _policy_config(request: Request) -> Mapping[str, object]:
    injected = getattr(request.app.state, "auth_policy_config", None)
    if isinstance(injected, Mapping):
        return injected
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        cached = getattr(request.app.state, "auth_policy_config", None)
        if isinstance(cached, Mapping):
            return cached
        from config import build_auth_config

        payload = dict(build_auth_config())
        runtime = getattr(request.app.state, "config", {})
        payload["ALBUM_HAVEN_APP_DATABASE_URL"] = str(
            runtime.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""
        ).strip()
        request.app.state.auth_policy_config = payload
        return payload


def _password_form_constraints(request: Request) -> tuple[int, int]:
    config = _policy_config(request)
    raw_policy = config.get("password")
    policy = raw_policy if isinstance(raw_policy, Mapping) else {}
    try:
        minimum = int(policy.get("min_codepoints", 8))
        maximum = int(policy.get("max_codepoints", 256))
    except (TypeError, ValueError):
        return 8, 256
    if minimum < 1 or maximum < minimum:
        return 8, 256
    return minimum, maximum


def password_form_rules(request: Request, *, second_step: bool) -> dict[str, object]:
    """The length a password form asks for, and the line that says so."""
    shortest, longest = _password_form_constraints(request)
    alone = password_policy_for({"min_codepoints": shortest, "max_codepoints": longest}, second_step=False)["min_codepoints"]
    offers_second_step = bool(_policy_config(request).get("ALBUM_HAVEN_SECRETS_KEY"))
    shorter = f", or {shortest} with two-step sign-in on" if offers_second_step and shortest < alone else ""
    return {
        "password_minlength": shortest if second_step and offers_second_step else alone,
        "password_maxlength": longest,
        "password_rule": f"At least {alone} characters{shorter}.",
    }


def _services(request: Request):
    preauth = getattr(request.app.state, "auth_preauth_service", None)
    login = getattr(request.app.state, "auth_login_service", None)
    if preauth is not None and login is not None:
        return preauth, login
    config = _policy_config(request)
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        preauth = getattr(request.app.state, "auth_preauth_service", None)
        login = getattr(request.app.state, "auth_login_service", None)
        if preauth is None:
            preauth = PostgresPreAuthCsrfService(config)
            request.app.state.auth_preauth_service = preauth
        if login is None:
            sessions = PostgresAuthSessionService(config)
            request.app.state.auth_session_service = sessions
            audit = PostgresSecurityAuditRepository()
            login = PostgresLoginAuthService(
                config, session_service=sessions, audit_repository=audit
            )
            request.app.state.auth_login_service = login
    return preauth, login


async def _services_off_loop(request: Request):
    """The sign-in services, from the thread pool.

    Building the login service hashes a dummy password with argon2, which is slow on purpose: on the
    event loop it held every request of a fresh server behind the first sign-in page (BI-08). Every
    async caller comes here, so none builds them or waits on their build lock from the loop.
    """
    return await run_in_threadpool(_services, request)


def two_step_service(request: Request) -> PostgresTwoStepSignInService:
    existing = getattr(request.app.state, "two_step_service", None)
    if existing is None:
        config = _policy_config(request)
        existing = PostgresTwoStepSignInService(
            config, session_service=PostgresAuthSessionService(config), audit_repository=PostgresSecurityAuditRepository())
        request.app.state.two_step_service = existing
    return existing


def passkey_service(request: Request) -> PostgresPasskeyService:
    existing = getattr(request.app.state, "passkey_service", None)
    if existing is None:
        config = _policy_config(request)
        existing = PostgresPasskeyService(
            config, session_service=PostgresAuthSessionService(config), audit_repository=PostgresSecurityAuditRepository())
        request.app.state.passkey_service = existing
    return existing


def passkey_site_for(request: Request, config: Mapping[str, object]) -> PasskeySite | None:
    """Where this server's passkeys work: its public address, or localhost for someone at the server itself. None when
    it can offer none."""
    if not config.get("ALBUM_HAVEN_SECRETS_KEY"):
        return None
    if _is_direct_loopback_http(request) and request.url.hostname == "localhost":
        return passkey_site(f"http://{request.url.netloc}")
    return passkey_site(str(config["public_base_url"]), app_origins())


def _reset_request_service(request: Request):
    existing = getattr(request.app.state, "password_reset_request_service", None)
    if existing is not None:
        return existing
    config = _policy_config(request)
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(request.app.state, "password_reset_request_service", None)
        if existing is None:
            existing = PostgresPasswordResetRequestService(
                config,
                audit_repository=PostgresSecurityAuditRepository(),
            )
            request.app.state.password_reset_request_service = existing
    return existing


def _reset_lifecycle_service(request: Request):
    existing = getattr(request.app.state, "password_reset_lifecycle_service", None)
    if existing is not None:
        return existing
    config = _policy_config(request)
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(request.app.state, "password_reset_lifecycle_service", None)
        if existing is None:
            checker = getattr(request.app.state, "breached_password_checker", None)
            if checker is None:
                from music_app.services.auth_breached_passwords import (
                    HibpRangePasswordChecker,
                )

                checker = HibpRangePasswordChecker()
                request.app.state.breached_password_checker = checker
            existing = PostgresPasswordResetLifecycleService(
                config,
                breached_checker=checker,
                audit_repository=PostgresSecurityAuditRepository(),
            )
            request.app.state.password_reset_lifecycle_service = existing
    return existing


def _invitation_lifecycle(request: Request):
    existing = getattr(request.app.state, "invitation_lifecycle_service", None)
    if existing is not None:
        return existing
    config = _policy_config(request)
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(request.app.state, "invitation_lifecycle_service", None)
        if existing is None:
            checker = getattr(request.app.state, "breached_password_checker", None)
            if checker is None:
                from music_app.services.auth_breached_passwords import (
                    HibpRangePasswordChecker,
                )

                checker = HibpRangePasswordChecker()
                request.app.state.breached_password_checker = checker
            if not callable(checker):
                raise RuntimeError("Password screening is unavailable.")
            existing = PostgresInvitationLifecycleService(
                config,
                breached_checker=checker,
                audit_repository=PostgresSecurityAuditRepository(),
            )
            request.app.state.invitation_lifecycle_service = existing
    return existing


async def _login_page(
    request: Request,
    *,
    status_code: int,
    failed: bool,
    expired: bool = False,
    return_to: object | None = None,
    template: str = "login.html",
    waiting_for: str | None = None,
) -> Response:
    try:
        config = _policy_config(request)
        site = passkey_site_for(request, config)
        secure = _cookie_secure(request, config)
        if secure is None:
            return _generic_bad_request()
        preauth, _ = await _services_off_loop(request)
        issued = await run_in_threadpool(preauth.issue_login_token)
        resolved_return_to = _safe_return_path(
            request.query_params.get("return_to") if return_to is None else return_to
        )
        response = (
            JSONResponse({"csrf_token": issued.raw_token, **({"expired": True} if expired else {})})
            if _wants_json(request)
            else await _render_login(
                request,
                issued.raw_token,
                failed=failed,
                expired=expired,
                return_to=resolved_return_to,
                template=template,
                passkey_host=site and site.host,
                waiting_for=waiting_for,
            )
        )
    except Exception:
        return _generic_unavailable()
    response.status_code = status_code
    response.set_cookie(
        _PREAUTH_COOKIE,
        issued.raw_token,
        max_age=600,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    return _no_store(response)


def _generic_bad_request() -> HTMLResponse:
    return _no_store(HTMLResponse("Sign-in request was invalid.", status_code=400))


def _generic_unavailable() -> HTMLResponse:
    return _no_store(HTMLResponse("Sign-in is temporarily unavailable.", status_code=503))


@router.get("/login", response_class=HTMLResponse)
async def get_login(request: Request) -> HTMLResponse:
    # Someone already signed in opens the app (or the page they were sent from) instead of the form.
    # The form's own token refresh asks for JSON and always gets a token.
    if not _wants_json(request) and (actor := await _signed_in(request)) is not None:
        return_to = _safe_return_path(request.query_params.get("return_to"))
        if actor.must_add_second_step or (
            actor.second_step_due_at is not None and request.query_params.get("step") == "add"
        ):
            return await _add_second_step_page(request, actor, return_to)
        return _no_store(RedirectResponse(return_to, status_code=303))
    expired = request.query_params.get("expired") == "1"
    pending = request.cookies.get(_PENDING_SIGN_IN_COOKIE)
    if request.query_params.get("step") == "code" and pending:
        try:
            service = await run_in_threadpool(two_step_service, request)
            waiting_for = await run_in_threadpool(service.waiting_for, pending)
        except Exception:
            return _generic_unavailable()
        if waiting_for is not None:
            return await _login_page(
                request, status_code=200, failed=request.query_params.get("wrong") == "1", expired=expired,
                template="login-code.html", waiting_for=waiting_for)
        expired = True
    return await _login_page(request, status_code=200, failed=False, expired=expired)


async def _signed_in(request: Request) -> CurrentActor | None:
    """Who the request's live session belongs to; any failure to tell shows the form."""
    if not request.cookies.get(_SESSION_COOKIE):
        return None
    try:
        actor = await current_actor_from_request(request)
    except Exception:
        return None
    return actor if actor.is_authenticated else None


async def _add_second_step_page(request: Request, actor: CurrentActor, return_to: str) -> Response:
    """An administrator without a second step: a reminder until the date, and the only page that opens after it."""
    from music_app.routes.web_asgi import _runtime_asset_version

    due = actor.second_step_due_at
    try:
        config = _policy_config(request)
        site = passkey_site_for(request, config)
        response = await render_page(
            getattr(request.app.state, "templates", _FALLBACK_TEMPLATES),
            request,
            "login-add-step.html",
            {
                "request": request,
                "runtime_asset_version": _runtime_asset_version(),
                "csrf_token": issue_session_csrf(request.cookies.get(_SESSION_COOKIE), config),
                "due": None if actor.must_add_second_step else f"{due:%B} {due.day}, {due.year}",
                "passkey_host": site and site.host,
                "return_to": return_to,
            },
        )
    except Exception:
        return _generic_unavailable()
    refresh_session_csrf_cookie(request, response)
    return _no_store(response)


async def _address_after_password(request: Request, raw_session_token: str, return_to: str) -> str:
    """Where a password alone leads: administrators are first asked to add a second step."""
    try:
        reminded = (await actor_of_new_session(request, raw_session_token)).second_step_due_at is not None
    except Exception:
        # Signing in does not depend on the reminder, and after the date every other page leads to it anyway.
        reminded = False
    return "/login?" + urlencode({"step": "add", "return_to": return_to}) if reminded else return_to


async def _expired_login_page(request: Request, payload: Mapping[str, str]) -> Response:
    """A same-origin post whose one-time token expired, was replaced by another
    tab, or was already used gets a fresh token instead of a dead end. Nothing
    is authenticated; the client must post again with the new token."""
    return await _login_page(
        request,
        status_code=400,
        failed=False,
        expired=True,
        return_to=payload.get("return_to"),
    )


@router.post("/login")
async def post_login(request: Request) -> Response:
    try:
        config = _policy_config(request)
    except Exception:
        return _generic_unavailable()
    secure = _cookie_secure(request, config)
    if secure is None or not _same_origin(request, config):
        return _generic_bad_request()
    payload = await _form_payload(request)
    if payload is None:
        return _generic_bad_request()
    cookie_token = request.cookies.get(_PREAUTH_COOKIE)
    form_token = payload["csrf_token"]
    if not _tokens_match(cookie_token, form_token):
        return await _expired_login_page(request, payload)

    try:
        preauth, login = await _services_off_loop(request)
        consumed = await run_in_threadpool(preauth.consume_login_token, form_token)
    except Exception:
        return _generic_unavailable()
    if consumed is not True:
        return await _expired_login_page(request, payload)

    source_key, source_class = _request_source(request, config)
    try:
        result = await run_in_threadpool(
            login.authenticate,
            entered_username=payload["username"],
            password=payload["password"],
            source_key=source_key,
            user_agent=request.headers.get("user-agent"),
            known_device=request.cookies.get(KNOWN_DEVICE_COOKIE),
            trusted_device=request.cookies.get(_TRUSTED_DEVICE_COOKIE),
            request_ref=uuid4().hex,
            source_class=source_class,
        )
    except Exception:
        return await _login_page(
            request,
            status_code=503,
            failed=True,
            return_to=payload.get("return_to"),
        )

    if result.outcome is LoginOutcome.CODE_NEEDED:
        address = _code_page(payload.get("return_to"))
        response = (
            JSONResponse({"redirect": address})
            if _wants_json(request)
            else RedirectResponse(address, status_code=303)
        )
        _set_cookie(response, _PENDING_SIGN_IN_COOKIE, result.pending_token, PENDING_SIGN_IN, secure)
        return _no_store(response)

    if result.outcome is not LoginOutcome.SUCCESS or result.session is None:
        return await _login_page(
            request,
            status_code=401,
            failed=True,
            return_to=payload.get("return_to"),
        )

    address = await _address_after_password(
        request, result.session.raw_token, _safe_return_path(payload.get("return_to")))
    response = (
        JSONResponse({"redirect": address})
        if _wants_json(request)
        else RedirectResponse(address, status_code=303)
    )
    return _start_session(
        response, result.session, normalize_login_identifier(payload["username"]), config, secure)


def _set_cookie(response: Response, name: str, value: str, lasts: timedelta, secure: bool, *, httponly=True) -> None:
    response.set_cookie(
        name, value, max_age=int(lasts.total_seconds()), httponly=httponly, secure=secure, samesite="lax", path="/")


def set_session_cookies(response: Response, raw_token: str, lasts: timedelta, config, secure: bool) -> None:
    _set_cookie(response, _SESSION_COOKIE, raw_token, lasts, secure)
    _set_cookie(response, _SESSION_CSRF_COOKIE, issue_session_csrf(raw_token, config), lasts, secure, httponly=False)


def _start_session(response: Response, session, username: str, config, secure: bool) -> Response:
    set_session_cookies(
        response, session.raw_token, session.absolute_expires_at - session.authenticated_at, config, secure)
    _set_cookie(
        response, KNOWN_DEVICE_COOKIE, known_device_mark(username, config), timedelta(seconds=KNOWN_DEVICE_SECONDS), secure)
    for finished in (_PREAUTH_COOKIE, _PENDING_SIGN_IN_COOKIE):
        response.delete_cookie(finished, path="/", secure=secure, httponly=True, samesite="lax")
    return _no_store(response)


def _code_page(return_to: object, **notice: str) -> str:
    """The code step keeps the sign-in address, so what treats /login as "signed out" (the Android app, the kept copy of
    the page) treats it the same way."""
    return "/login?" + urlencode({"step": "code", "return_to": _safe_return_path(return_to), **notice})


@router.post("/login/code")
async def post_login_code(request: Request) -> Response:
    """The second step after a correct password: a code from the authenticator app, or a recovery code."""
    try:
        config = _policy_config(request)
    except Exception:
        return _generic_unavailable()
    secure = _cookie_secure(request, config)
    if secure is None or not _same_origin(request, config):
        return _generic_bad_request()
    payload = await _form_payload(
        request,
        allowed=frozenset({"code", "remember", "recovery", "csrf_token", "return_to"}),
        required=frozenset({"code", "csrf_token"}),
    )
    if payload is None:
        return _generic_bad_request()
    return_to = payload.get("return_to")
    again = {"recovery": "1"} if payload.get("recovery") == "1" else {}
    try:
        preauth, _ = await _services_off_loop(request)
        if not _tokens_match(request.cookies.get(_PREAUTH_COOKIE), payload["csrf_token"]) or (
            await run_in_threadpool(preauth.consume_login_token, payload["csrf_token"]) is not True
        ):
            return _no_store(RedirectResponse(_code_page(return_to, expired="1", **again), status_code=303))
        known_device = request.cookies.get(KNOWN_DEVICE_COOKIE)
        _, source_class = _request_source(request, config)
        result = await run_in_threadpool(
            (await run_in_threadpool(two_step_service, request)).finish_sign_in,
            request.cookies.get(_PENDING_SIGN_IN_COOKIE),
            payload["code"],
            remember=payload.get("remember") == "1",
            known_device=lambda username: is_known_device(known_device, username, config),
            user_agent=request.headers.get("user-agent"),
            request_ref=uuid4().hex,
            source_class=source_class,
        )
    except Exception:
        return _generic_unavailable()
    if result.outcome is SecondStepOutcome.WRONG_CODE:
        return _no_store(RedirectResponse(_code_page(return_to, wrong="1", **again), status_code=303))
    if result.outcome is not SecondStepOutcome.SUCCESS:
        address = "/login?" + urlencode({"expired": "1", "return_to": _safe_return_path(return_to)})
        response = RedirectResponse(address, status_code=303)
        response.delete_cookie(_PENDING_SIGN_IN_COOKIE, path="/", secure=secure, httponly=True, samesite="lax")
        return _no_store(response)
    response = RedirectResponse(_safe_return_path(return_to), status_code=303)
    if result.trusted_device is not None:
        _set_cookie(response, _TRUSTED_DEVICE_COOKIE, result.trusted_device, TRUSTED_DEVICE, secure)
    return _start_session(response, result.session, result.username, config, secure)


@router.get("/.well-known/assetlinks.json")
async def get_android_app_links(request: Request) -> Response:
    """Names the Android apps that may use this site's passkeys, by the certificates that sign them. Android itself reads
    this, without a session."""
    config = _policy_config(request)
    apps = [
        {
            "relation": ["delegate_permission/common.handle_all_urls", "delegate_permission/common.get_login_creds"],
            "target": {
                "namespace": "android_app", "package_name": package,
                "sha256_cert_fingerprints": [_fingerprint(digest) for digest in digests],
            },
        }
        for channel, package in PACKAGES.items() if (digests := sorted(signing_certificates(channel)))
    ]
    if not apps or passkey_site_for(request, config) is None:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return JSONResponse(apps, headers={"Cache-Control": "public, max-age=3600"})


def _fingerprint(digest: str) -> str:
    return ":".join(re.findall("..", digest.upper()))


@router.post("/login/passkey")
async def post_login_passkey(request: Request) -> Response:
    """Signs in with a passkey alone. The page's one-time token is the question the passkey answers."""
    try:
        config = _policy_config(request)
    except Exception:
        return _generic_unavailable()
    secure, site = _cookie_secure(request, config), passkey_site_for(request, config)
    if secure is None or site is None or not _wants_json(request) or not _same_origin(request, config):
        return _generic_bad_request()
    fields = frozenset({"credential", "csrf_token"})
    payload = await _form_payload(request, allowed=fields | {"return_to"}, required=fields)
    if payload is None:
        return _generic_bad_request()
    return_to, token = payload.get("return_to"), payload["csrf_token"]
    try:
        credential = json.loads(payload["credential"])
    except (ValueError, RecursionError):
        return _generic_bad_request()
    try:
        preauth, _ = await _services_off_loop(request)
        if not _tokens_match(request.cookies.get(_PREAUTH_COOKIE), token) or (
            await run_in_threadpool(preauth.consume_login_token, token) is not True
        ):
            return await _expired_login_page(request, payload)
        known_device = request.cookies.get(KNOWN_DEVICE_COOKIE)
        _, source_class = _request_source(request, config)
        result = await run_in_threadpool(
            (await run_in_threadpool(passkey_service, request)).sign_in,
            credential,
            challenge=token.encode("utf-8"),
            site=site,
            known_device=lambda username: is_known_device(known_device, username, config),
            trusted_device=request.cookies.get(_TRUSTED_DEVICE_COOKIE),
            user_agent=request.headers.get("user-agent"),
            request_ref=uuid4().hex,
            source_class=source_class,
        )
    except Exception:
        return _generic_unavailable()
    if result is None:
        return await _login_page(request, status_code=401, failed=True, return_to=return_to)
    return _start_session(
        JSONResponse({"redirect": _safe_return_path(return_to)}), result.session, result.username, config, secure)


@router.get("/forgot-password", response_class=HTMLResponse)
async def get_forgot_password(request: Request) -> Response:
    try:
        config = _policy_config(request)
        secure = _cookie_secure(request, config)
        if secure is None:
            return _generic_bad_request()
        preauth, _ = await _services_off_loop(request)
        issued = await run_in_threadpool(preauth.issue_forgot_token)
        response = await _render_recovery(
            request,
            token=issued.raw_token,
            sent=False,
        )
    except Exception:
        return _generic_recovery_unavailable()
    response.set_cookie(
        _FORGOT_PREAUTH_COOKIE,
        issued.raw_token,
        max_age=600,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    return _no_store(response)


@router.post("/forgot-password", response_class=HTMLResponse)
async def post_forgot_password(
    request: Request,
    background_tasks: BackgroundTasks,
) -> Response:
    started_at = _monotonic()
    try:
        config = _policy_config(request)
    except Exception:
        return _generic_recovery_unavailable()
    secure = _cookie_secure(request, config)
    if secure is None or not _same_origin(request, config):
        return _generic_recovery_bad_request()
    payload = await _form_payload(
        request,
        allowed=frozenset({"candidate", "csrf_token"}),
        required=frozenset({"candidate", "csrf_token"}),
    )
    if payload is None or not _tokens_match(
        request.cookies.get(_FORGOT_PREAUTH_COOKIE), payload.get("csrf_token")
    ):
        return _generic_recovery_bad_request()
    try:
        preauth, _ = await _services_off_loop(request)
        consumed = await run_in_threadpool(
            preauth.consume_forgot_token,
            payload["csrf_token"],
        )
    except Exception:
        return _generic_recovery_unavailable()
    if consumed is not True:
        return _generic_recovery_bad_request()

    source_key, source_class = _request_source(request, config)
    try:
        service = _reset_request_service(request)
        result = await run_in_threadpool(
            service.request_reset,
            candidate=payload["candidate"],
            source_key=source_key,
            request_ref=uuid4().hex,
            source_class=source_class,
        )
    except Exception:
        result = None

    await _pad_public_recovery_response(started_at)
    delivery = getattr(result, "delivery", None)
    if delivery is not None:
        background_tasks.add_task(_deliver_password_reset, request.app, delivery)
    response = await _render_recovery(request, token=None, sent=True)
    response.background = background_tasks
    response.delete_cookie(
        _FORGOT_PREAUTH_COOKIE,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    return _no_store(response)


async def _pad_public_recovery_response(started_at: float) -> None:
    remaining = _PUBLIC_RECOVERY_MINIMUM_SECONDS - (_monotonic() - started_at)
    if remaining > 0:
        await _sleep(remaining)


def _generic_recovery_bad_request() -> HTMLResponse:
    response = HTMLResponse("Password recovery request was invalid.", status_code=400)
    response.headers["Referrer-Policy"] = "no-referrer"
    return _no_store(response)


def _generic_recovery_unavailable() -> HTMLResponse:
    response = HTMLResponse("Password recovery is temporarily unavailable.", status_code=503)
    response.headers["Referrer-Policy"] = "no-referrer"
    return _no_store(response)


async def _deliver_password_reset(app, delivery) -> None:
    try:
        callback = getattr(app.state, "password_reset_delivery", None)
        if callable(callback):
            result = await run_in_threadpool(callback, delivery)
            if isawaitable(result):
                await result
            return
        from config import build_mail_config
        from music_app.services.auth_mail_outbox_postgres import deliver_password_reset

        mail_config = build_mail_config()
        if mail_config.get("password_reset_enabled") is not True:
            return
        await deliver_password_reset(
            delivery,
            config=mail_config,
            database_url=app.state.auth_policy_config[
                "ALBUM_HAVEN_APP_DATABASE_URL"
            ],
        )
    except Exception:
        # Public response and token issuance remain independent of SMTP outcome.
        return


@router.get("/reset-password", response_class=HTMLResponse)
async def get_reset_password(request: Request) -> Response:
    try:
        config = _policy_config(request)
        secure = _cookie_secure(request, config)
        if secure is None:
            return _generic_reset_invalid()
        service = _reset_lifecycle_service(request)
    except Exception:
        return _generic_reset_unavailable()

    stored_token = getattr(request.state, "password_reset_link_token", None)
    stored_purpose = getattr(request.state, "password_reset_link_purpose", None)
    stored_valid = getattr(request.state, "password_reset_link_query_valid", None)
    query_pairs = list(request.query_params.multi_items())
    if stored_valid is not None:
        query_present = True
        supplied_token = stored_token
        supplied_purpose = stored_purpose
        query_valid = stored_valid is True
        invalid_marker = getattr(request.state, "password_reset_link_invalid_marker", False) is True
    else:
        query_present = bool(query_pairs)
        supplied_token = request.query_params.get("token")
        supplied_purpose = request.query_params.get("purpose")
        invalid_marker = query_pairs == [("invalid", "1")]
        query_valid = (
            not query_pairs
            or (
                len(query_pairs) == 2
                and sum(key == "purpose" for key, _value in query_pairs) == 1
                and sum(key == "token" for key, _value in query_pairs) == 1
            )
        )
    if invalid_marker:
        return _generic_reset_invalid()
    if query_present:
        issued = None
        try:
            if query_valid and supplied_purpose == "password-reset" and supplied_token:
                issued = await run_in_threadpool(
                    service.exchange_reset_token,
                    supplied_token,
                    request_ref=uuid4().hex,
                )
            preserve_transaction = False
            if issued is None:
                existing_transaction = request.cookies.get(_RESET_TRANSACTION_COOKIE)
                if existing_transaction:
                    preserve_transaction = await run_in_threadpool(
                        service.validate_transaction, existing_transaction
                    )
        except Exception:
            return _generic_reset_unavailable()
        if issued is None:
            response = RedirectResponse("/reset-password?invalid=1", status_code=303)
            response.headers["Referrer-Policy"] = "no-referrer"
            if not preserve_transaction:
                response.delete_cookie(
                    _RESET_TRANSACTION_COOKIE,
                    path="/",
                    secure=secure,
                    httponly=True,
                    samesite="lax",
                )
            return _no_store(response)
        response = RedirectResponse("/reset-password", status_code=303)
        response.set_cookie(
            _RESET_TRANSACTION_COOKIE,
            issued.raw_token,
            max_age=15 * 60,
            httponly=True,
            secure=secure,
            samesite="lax",
            path="/",
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        return _no_store(response)

    raw_transaction = request.cookies.get(_RESET_TRANSACTION_COOKIE)
    try:
        valid = await run_in_threadpool(
            service.validate_transaction,
            raw_transaction,
        )
        if not valid:
            return _generic_reset_invalid()
        csrf_token = issue_reset_csrf(raw_transaction, config)
    except Exception:
        return _generic_reset_unavailable()
    return _no_store(await _render_reset(request, csrf_token=csrf_token))


@router.post("/reset-password", response_class=HTMLResponse)
async def post_reset_password(request: Request) -> Response:
    try:
        config = _policy_config(request)
        secure = _cookie_secure(request, config)
    except Exception:
        return _generic_reset_unavailable()
    if secure is None or not _same_origin(request, config):
        return _generic_reset_invalid()
    payload = await _form_payload(
        request,
        allowed=frozenset(
            {"new_password", "confirm_password", "csrf_token"}
        ),
        required=frozenset(
            {"new_password", "confirm_password", "csrf_token"}
        ),
    )
    raw_transaction = request.cookies.get(_RESET_TRANSACTION_COOKIE)
    if (
        payload is None
        or payload["new_password"] != payload["confirm_password"]
        or not matches_reset_csrf(
            raw_transaction,
            payload["csrf_token"],
            config,
        )
    ):
        return _generic_reset_invalid()
    try:
        service = _reset_lifecycle_service(request)
        outcome = await run_in_threadpool(
            service.complete_reset,
            raw_transaction,
            new_password=payload["new_password"],
            request_ref=uuid4().hex,
            user_agent=request.headers.get("user-agent"),
        )
    except PasswordPolicyError as exc:
        # Screening that could not finish judged nothing: the same password may be submitted again.
        unavailable = isinstance(exc, PasswordScreeningUnavailable)
        response = await _render_reset(
            request,
            csrf_token=payload["csrf_token"],
            password_invalid=not unavailable,
            screening_unavailable=unavailable,
        )
        response.status_code = 503 if unavailable else 400
        return _no_store(response)
    except Exception:
        return _generic_reset_unavailable()
    if outcome is not ResetCompletionOutcome.SUCCESS:
        response = _generic_reset_invalid()
    else:
        response = await _render_reset(request, csrf_token=None, completed=True)
    response.delete_cookie(
        _RESET_TRANSACTION_COOKIE,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    return _no_store(response)


def _generic_reset_invalid() -> HTMLResponse:
    response = HTMLResponse(
        "This password reset link is invalid or expired.", status_code=400
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    return _no_store(response)


def _generic_reset_unavailable() -> HTMLResponse:
    response = HTMLResponse("Password reset is temporarily unavailable.", status_code=503)
    response.headers["Referrer-Policy"] = "no-referrer"
    return _no_store(response)


@router.get("/accept-invitation/continue", response_class=HTMLResponse)
async def accept_invitation_continue() -> Response:
    # A committed same-site document lets the next navigation send the Strict
    # lifecycle cookie after an invitation was opened on an external site.
    return _invitation_headers(HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta http-equiv="refresh" content="0;url=/accept-invitation">'
        '<title>Continue invitation</title></head><body>'
        '<a href="/accept-invitation">Continue invitation</a></body></html>'
    ))


@router.get("/accept-invitation", response_class=HTMLResponse)
async def accept_invitation_get(request: Request) -> Response:
    try:
        config = _policy_config(request)
        secure = _cookie_secure(request, config)
    except Exception:
        return _generic_invitation_unavailable()
    if secure is None:
        return _generic_invitation_invalid()

    stored_query = hasattr(
        request.state, "account_invitation_link_query_valid"
    )
    if stored_query:
        query_present = True
        query_valid = (
            request.state.account_invitation_link_query_valid is True
        )
        purpose = getattr(
            request.state, "account_invitation_link_purpose", None
        )
        raw_token = getattr(request.state, "account_invitation_link_token", None)
    else:
        pairs = list(request.query_params.multi_items())
        query_present = bool(pairs)
        query_valid = (
            len(pairs) == 2
            and sum(key == "purpose" for key, _value in pairs) == 1
            and sum(key == "token" for key, _value in pairs) == 1
        )
        purpose = request.query_params.get("purpose")
        raw_token = request.query_params.get("token")

    if query_present:
        issued = None
        if (
            query_valid
            and purpose == INVITATION_URL_PURPOSE
            and isinstance(raw_token, str)
            and raw_token
        ):
            try:
                issued = await run_in_threadpool(
                    _invitation_lifecycle(request).exchange_invitation_token,
                    raw_token,
                    request_ref=uuid4().hex,
                )
            except Exception:
                issued = None
        preserve_transaction = False
        existing_transaction = request.cookies.get(INVITATION_COOKIE)
        # A cross-site navigation can withhold an existing Strict cookie. Let
        # the token-free same-site continuation validate it before changing it.
        defer_validation = issued is None and existing_transaction is None
        if issued is None:
            if existing_transaction is not None:
                try:
                    preserve_transaction = await run_in_threadpool(
                        _invitation_lifecycle(request).validate_transaction,
                        existing_transaction,
                    )
                except Exception:
                    return _generic_invitation_unavailable()
        response = RedirectResponse(
            "/accept-invitation/continue" if issued is not None or defer_validation else "/accept-invitation",
            status_code=303,
            headers=INVITATION_HEADERS,
        )
        if not preserve_transaction and not defer_validation:
            response.delete_cookie(
                INVITATION_COOKIE,
                path="/",
                secure=secure,
                httponly=True,
                samesite="strict",
            )
        if issued is not None:
            response.set_cookie(
                INVITATION_COOKIE,
                issued.raw_token,
                max_age=INVITATION_TRANSACTION_SECONDS,
                secure=secure,
                httponly=True,
                samesite="strict",
                path="/",
            )
        return response

    transaction = request.cookies.get(INVITATION_COOKIE)
    try:
        valid = await run_in_threadpool(
            _invitation_lifecycle(request).validate_transaction,
            transaction,
        )
        csrf_token = (
            issue_invitation_csrf(transaction, config) if valid else None
        )
    except Exception:
        return _generic_invitation_unavailable()
    return await _render_invitation(
        request,
        valid=valid,
        csrf_token=csrf_token,
        status_code=200 if valid else 400,
    )


@router.post("/accept-invitation", response_class=HTMLResponse)
async def accept_invitation_post(request: Request) -> Response:
    try:
        config = _policy_config(request)
        secure = _cookie_secure(request, config)
    except Exception:
        return _generic_invitation_unavailable()
    if secure is None or not _same_origin(request, config):
        return _generic_invitation_invalid()
    payload = await _form_payload(
        request,
        allowed=frozenset({"new_password", "confirm_password", "csrf_token"}),
        required=frozenset({"new_password", "confirm_password", "csrf_token"}),
    )
    transaction = request.cookies.get(INVITATION_COOKIE)
    if (
        payload is None
        or payload["new_password"] != payload["confirm_password"]
        or not matches_invitation_csrf(
            transaction,
            payload["csrf_token"],
            config,
        )
    ):
        return _generic_invitation_invalid()
    try:
        outcome = await run_in_threadpool(
            _invitation_lifecycle(request).complete_invitation,
            transaction,
            new_password=payload["new_password"],
            request_ref=uuid4().hex,
        )
    except PasswordPolicyError as exc:
        # Screening that could not finish judged nothing: the same password may be submitted again.
        unavailable = isinstance(exc, PasswordScreeningUnavailable)
        return await _render_invitation(
            request,
            valid=True,
            csrf_token=payload["csrf_token"],
            password_invalid=not unavailable,
            screening_unavailable=unavailable,
            status_code=503 if unavailable else 400,
        )
    except Exception:
        return _generic_invitation_unavailable()
    response = (
        await _render_invitation(request, completed=True)
        if outcome is InvitationCompletionOutcome.SUCCESS
        else _generic_invitation_invalid()
    )
    response.delete_cookie(
        INVITATION_COOKIE,
        path="/",
        secure=secure,
        httponly=True,
        samesite="strict",
    )
    return response


def _invitation_headers(response: Response) -> Response:
    response.headers["Referrer-Policy"] = "no-referrer"
    return _no_store(response)


def _generic_invitation_invalid() -> HTMLResponse:
    return _invitation_headers(
        HTMLResponse("Invitation link is invalid or expired.", status_code=400)
    )


def _generic_invitation_unavailable() -> HTMLResponse:
    return _invitation_headers(
        HTMLResponse("Invitation is temporarily unavailable.", status_code=503)
    )


def _session_service(request: Request):
    sessions = getattr(request.app.state, "auth_session_service", None)
    if sessions is not None:
        return sessions
    config = _policy_config(request)
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        sessions = getattr(request.app.state, "auth_session_service", None)
        if sessions is None:
            sessions = PostgresAuthSessionService(config)
            request.app.state.auth_session_service = sessions
    return sessions


@router.post("/logout")
async def post_logout(request: Request) -> Response:
    try:
        config = _policy_config(request)
    except Exception:
        return _no_store(HTMLResponse("Logout is temporarily unavailable.", status_code=503))
    secure = _cookie_secure(request, config)
    if secure is None or not _same_origin(request, config):
        return _no_store(HTMLResponse("Logout request was invalid.", status_code=400))
    payload = await _form_payload(
        request,
        allowed=frozenset({"csrf_token"}),
        required=frozenset({"csrf_token"}),
    )
    raw_session = request.cookies.get(_SESSION_COOKIE)
    csrf_cookie = request.cookies.get(_SESSION_CSRF_COOKIE)
    if (
        payload is None
        or not _safe_text_match(payload["csrf_token"], csrf_cookie)
        or not matches_session_csrf(raw_session, payload["csrf_token"], config)
    ):
        return _no_store(HTMLResponse("Logout request was invalid.", status_code=400))
    try:
        sessions = _session_service(request)
        await run_in_threadpool(
            sessions.revoke_current,
            raw_session,
            SessionRevocationReason.LOGOUT,
        )
    except Exception:
        return _no_store(HTMLResponse("Logout is temporarily unavailable.", status_code=503))
    await _forget_last_played(request, config)

    response = RedirectResponse("/login", status_code=303)
    for cookie_name, httponly in (
        (_SESSION_COOKIE, True),
        (_SESSION_CSRF_COOKIE, False),
    ):
        response.delete_cookie(
            cookie_name,
            path="/",
            secure=secure,
            httponly=httponly,
            samesite="lax",
        )
    # Covers are kept privately by the browser; signing out removes them from a shared computer (owner 2026-11-17).
    response.headers["Clear-Site-Data"] = '"cache"'
    return _no_store(response)


async def _forget_last_played(request: Request, config: Mapping[str, object]) -> None:
    """Sign-out clears the player: the account's last-played song and place go. A live claim stays, as its
    holder may still sound. The sign-out itself never fails for it."""
    actor = getattr(request.state, "current_actor", None)
    if actor is None:
        return
    claims = PostgresPlaybackClaims({**(getattr(request.app.state, "config", None) or {}), **config})
    try:
        await run_in_threadpool(claims.forget_last_played, actor)
    except Exception:  # noqa: BLE001 - a record left behind is replaced by the next play.
        logging.getLogger(__name__).warning("The last-played record was not cleared at sign-out.")


def _safe_text_match(left: object, right: object) -> bool:
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    try:
        return hmac.compare_digest(left, right)
    except TypeError:
        return False


def _tokens_match(cookie_token: object, form_token: object) -> bool:
    try:
        cookie_digest = hash_opaque_token(cookie_token)  # type: ignore[arg-type]
        form_digest = hash_opaque_token(form_token)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(cookie_digest, form_digest)


async def _form_payload(
    request: Request,
    *,
    allowed: frozenset[str] = frozenset(
        {"username", "password", "csrf_token", "return_to"}
    ),
    required: frozenset[str] = frozenset(
        {"username", "password", "csrf_token"}
    ),
) -> dict[str, str] | None:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().casefold()
    if content_type != _FORM_CONTENT_TYPE:
        return None
    raw_content_length = request.headers.get("content-length")
    content_length: int | None = None
    if raw_content_length is not None:
        try:
            content_length = int(raw_content_length)
        except ValueError:
            return None
        if content_length < 1 or content_length > _MAXIMUM_BODY_BYTES:
            return None
    chunks: list[bytes] = []
    body_length = 0
    async for chunk in request.stream():
        body_length += len(chunk)
        if body_length > _MAXIMUM_BODY_BYTES:
            return None
        chunks.append(chunk)
    body = b"".join(chunks)
    if not body or (content_length is not None and body_length != content_length):
        return None
    try:
        pairs = parse_qsl(
            body.decode("utf-8"),
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=8,
        )
    except (UnicodeDecodeError, ValueError):
        return None
    values: dict[str, str] = {}
    for key, value in pairs:
        if key not in allowed or key in values:
            return None
        values[key] = value
    if not required.issubset(values):
        return None
    return values


def _same_origin(request: Request, config: Mapping[str, object]) -> bool:
    trusted = config.get("trusted_origins")
    origins = {str(item) for item in trusted} if isinstance(trusted, (tuple, list)) else set()
    origin = request.headers.get("origin")
    if origin is not None:
        if origin in origins:
            return True
        return _direct_loopback_same_origin(request, origin)
    referer = request.headers.get("referer")
    if not referer:
        return False
    try:
        parsed = urlsplit(referer)
        referer_origin = f"{parsed.scheme}://{parsed.netloc}"
        return referer_origin in origins or _direct_loopback_same_origin(
            request, referer_origin
        )
    except Exception:
        return False


def _is_direct_loopback_http(request: Request) -> bool:
    peer = _ip_address(request.client.host if request.client else None)
    return bool(
        request.url.scheme == "http"
        and peer is not None
        and peer.is_loopback
        and _host_is_loopback(request.url.hostname)
        and not any(
            name.casefold() == "forwarded" or name.casefold().startswith("x-forwarded-")
            for name in request.headers
        )
    )


def _direct_loopback_same_origin(
    request: Request,
    candidate_origin: str,
) -> bool:
    return bool(
        _is_direct_loopback_http(request)
        and candidate_origin == f"http://{request.url.netloc}"
    )


def _request_source(request: Request, config: Mapping[str, object]) -> tuple[str, str]:
    peer_text = request.client.host if request.client else "unknown"
    if _is_direct_loopback_http(request):
        return peer_text, "loopback"
    peer = _ip_address(peer_text)
    if _peer_is_trusted_proxy(peer, config):
        forwarded_ip = _forwarded_client_address(
            request.headers.get("x-forwarded-for", ""), config
        )
        return (
            _attempt_source(forwarded_ip if forwarded_ip is not None else peer),
            "trusted_proxy",
        )
    if peer is not None and peer.is_loopback:
        return peer_text, "loopback"
    if peer is not None and peer.is_private:
        return peer_text, "private"
    return _attempt_source(peer) if peer is not None else peer_text, "public"


def _attempt_source(address) -> str:
    """Whose attempts are counted together. One IPv6 connection holds a whole /64, so its addresses are one source."""
    if address.version == 4 or address.is_loopback:
        return str(address)
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(ipaddress.ip_network((address, 64), strict=False))


def _ip_address(value: object):
    try:
        return ipaddress.ip_address(str(value))
    except ValueError:
        return None


def _peer_is_trusted_proxy(peer, config: Mapping[str, object]) -> bool:
    if peer is None:
        return False
    configured = config.get("trusted_proxies")
    if not isinstance(configured, (tuple, list)):
        return False
    for value in configured:
        try:
            if peer in ipaddress.ip_network(str(value), strict=False):
                return True
        except ValueError:
            continue
    return False


def _forwarded_client_address(value: str, config: Mapping[str, object]):
    hops = [item.strip() for item in value.split(",") if item.strip()]
    parsed_hops = [_ip_address(item) for item in hops]
    if not parsed_hops or any(item is None for item in parsed_hops):
        return None
    for hop in reversed(parsed_hops):
        if not _peer_is_trusted_proxy(hop, config):
            return hop
    return parsed_hops[0]


def _host_is_loopback(value: object) -> bool:
    if str(value or "").casefold() == "localhost":
        return True
    address = _ip_address(value)
    return bool(address is not None and address.is_loopback)


def _safe_return_path(value: object) -> str:
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//"):
        return "/"
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        return "/"
    try:
        decoded = value
        for _ in range(3):
            next_value = unquote(decoded)
            if next_value == decoded:
                break
            decoded = next_value
        parsed = urlsplit(decoded)
    except Exception:
        return "/"
    if (
        parsed.scheme
        or parsed.netloc
        or "\\" in decoded
        or not decoded.startswith("/")
        or decoded.startswith("//")
    ):
        return "/"
    return value
