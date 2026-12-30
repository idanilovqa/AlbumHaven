from __future__ import annotations

import asyncio
import base64
import json
import re
from http.cookies import SimpleCookie
from importlib import import_module, util
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI

from music_app.services.auth_login_postgres import LoginOutcome, LoginResult
from music_app.services.auth_password_reset_request_postgres import (
    PasswordResetDelivery,
    PasswordResetRequestResult,
)
from music_app.services.auth_password_reset_lifecycle_postgres import (
    IssuedResetTransaction,
    ResetCompletionOutcome,
)
from music_app.services.auth_invitation_csrf import issue_invitation_csrf
from music_app.services.auth_invitation_models import (
    InvitationCompletionOutcome,
    IssuedInvitationTransaction,
)
from music_app.services.auth_passwords import PasswordPolicyError, PasswordScreeningUnavailable
from music_app.services.auth_reset_csrf import issue_reset_csrf
from music_app.services.auth_preauth_postgres import IssuedPreAuthToken
from music_app.services.auth_session_csrf import matches_session_csrf
from music_app.services.auth_sessions_postgres import IssuedBrowserSession


MODULE = "music_app.routes.auth_asgi"
CSRF_COOKIE = "__Host-album_haven_login_csrf"
FORGOT_CSRF_COOKIE = "__Host-album_haven_forgot_csrf"
SESSION_COOKIE = "__Host-album_haven_session"
SESSION_CSRF_COOKIE = "__Host-album_haven_csrf"
CSRF = "c" * 43
NEXT_CSRF = "n" * 43
SESSION = "s" * 43
RESET_TRANSACTION = "s" * 43
INVITATION_COOKIE = "__Host-album_haven_invitation"
INVITATION_RAW = base64.urlsafe_b64encode(bytes([0x11]) * 32).decode("ascii").rstrip("=")
NEXT_INVITATION_RAW = base64.urlsafe_b64encode(bytes([0x12]) * 32).decode("ascii").rstrip("=")
INVITATION_TRANSACTION = base64.urlsafe_b64encode(bytes([0x22]) * 32).decode("ascii").rstrip("=")
WRONG_INVITATION_CSRF = base64.urlsafe_b64encode(bytes([0x44]) * 32).decode("ascii").rstrip("=")


def test_auth_asgi_contract_is_present_and_registered_in_factory():
    assert util.find_spec(MODULE) is not None
    source = (__import__("pathlib").Path(__file__).resolve().parents[2] / "music_app" / "__init__.py").read_text(encoding="utf-8")
    assert "auth_asgi" in source and "auth_asgi_router" in source


@pytest.fixture
def auth_asgi():
    if util.find_spec(MODULE) is None:
        pytest.skip("presence test covers the RED contract")
    return import_module(MODULE)


class FakePreAuth:
    def __init__(self):
        self.issued = [CSRF, NEXT_CSRF]
        self.consumed = []
        self.consume_result = True

    def issue_login_token(self):
        raw = self.issued.pop(0)
        return IssuedPreAuthToken(raw_token=raw, token_id=1, expires_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc))

    def consume_login_token(self, raw):
        self.consumed.append(raw)
        return self.consume_result

    def issue_forgot_token(self):
        return self.issue_login_token()

    def consume_forgot_token(self, raw):
        return self.consume_login_token(raw)


class FakeLogin:
    def __init__(self, outcome=LoginOutcome.INVALID, *, absolute_seconds=90 * 24 * 60 * 60):
        self.outcome = outcome
        self.calls = []
        self.absolute_seconds = absolute_seconds
        self.idle_seconds = 30 * 24 * 60 * 60

    def authenticate(self, **kwargs):
        self.calls.append(kwargs)
        if self.outcome is LoginOutcome.SUCCESS:
            from datetime import datetime, timedelta, timezone
            now = datetime.now(timezone.utc)
            expires_at = now + timedelta(seconds=self.absolute_seconds)
            idle_expires_at = now + timedelta(seconds=self.idle_seconds)
            session = IssuedBrowserSession(SESSION, 8, 41, now, idle_expires_at, expires_at)
            return LoginResult(LoginOutcome.SUCCESS, 41, True, session)
        return LoginResult(self.outcome)


class FakeSessions:
    def __init__(self):
        self.revoked = []
        self.result = True

    def revoke_current(self, raw_token, reason=None):
        self.revoked.append((raw_token, reason))
        return self.result


class FakeResetRequests:
    def __init__(self, *, eligible=False):
        self.calls = []
        self.eligible = eligible

    def request_reset(self, **kwargs):
        self.calls.append(kwargs)
        delivery = (
            PasswordResetDelivery(81, 41, "member@example.test", "r" * 43)
            if self.eligible
            else None
        )
        return PasswordResetRequestResult(delivery=delivery)


class FakeResetLifecycle:
    def __init__(self):
        self.exchanges = []
        self.valid = True
        self.completions = []
        self.outcome = ResetCompletionOutcome.SUCCESS

    def exchange_reset_token(self, raw, *, request_ref):
        self.exchanges.append((raw, request_ref))
        if not self.valid:
            return None
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        return IssuedResetTransaction(RESET_TRANSACTION, 61, now + timedelta(minutes=15))

    def validate_transaction(self, raw):
        return self.valid and raw == RESET_TRANSACTION

    def complete_reset(self, raw, *, new_password, request_ref, user_agent):
        self.completions.append((raw, new_password, request_ref))
        if getattr(self, "screening_unavailable", False):
            raise PasswordScreeningUnavailable("private screening detail", reason="screening-timeout")
        return self.outcome


class FakeInvitationLifecycle:
    def __init__(self):
        self.exchanges = []
        self.valid = True
        self.completions = []
        self.outcome = InvitationCompletionOutcome.SUCCESS
        self.password_policy_error = False

    def exchange_invitation_token(self, raw, *, request_ref):
        self.exchanges.append((raw, request_ref))
        if not self.valid:
            return None
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        return IssuedInvitationTransaction(
            INVITATION_TRANSACTION, 71, now + timedelta(minutes=15)
        )

    def validate_transaction(self, raw):
        return self.valid and raw == INVITATION_TRANSACTION

    def complete_invitation(self, raw, *, new_password, request_ref):
        self.completions.append((raw, new_password, request_ref))
        if self.password_policy_error:
            raise PasswordPolicyError("private password policy detail")
        if getattr(self, "screening_unavailable", False):
            raise PasswordScreeningUnavailable("private screening detail", reason="screening-timeout")
        return self.outcome


def _app(auth_asgi, *, outcome=LoginOutcome.INVALID, origins=("https://music.test",), proxies=(), password_min=8):
    app = FastAPI()
    preauth = FakePreAuth()
    login = FakeLogin(outcome)
    sessions = FakeSessions()
    app.state.auth_preauth_service = preauth
    app.state.auth_login_service = login
    app.state.auth_session_service = sessions
    app.state.auth_policy_config = {
        "trusted_origins": origins,
        "trusted_proxies": proxies,
        "hmac": {"secret": "0123456789abcdef0123456789abcdef", "key_version": 7},
        "cookie": {"name": SESSION_COOKIE, "secure": True, "http_only": True, "same_site": "Lax", "path": "/", "domain": None},
        "password": {"min_codepoints": password_min, "max_codepoints": 256, "max_utf8_bytes": 1024},
    }
    app.include_router(auth_asgi.router)
    return app, preauth, login


async def _request_async(
    app,
    method,
    path="/login",
    *,
    form=None,
    headers=None,
    scheme="https",
    client="127.0.0.1",
    host="music.test",
    query="",
    include_content_length=True,
    body_chunks=None,
):
    body = urlencode(form or {}).encode("utf-8") if form is not None else b""
    raw_headers = [(b"host", host.encode("ascii"))]
    for key, value in (headers or {}).items():
        raw_headers.append((key.lower().encode("latin1"), value.encode("latin1")))
    if form is not None:
        raw_headers.append((b"content-type", b"application/x-www-form-urlencoded"))
        if include_content_length:
            raw_headers.append((b"content-length", str(len(body)).encode()))
    messages = []
    pending_chunks = list(body_chunks if body_chunks is not None else (body,))
    async def receive():
        if not pending_chunks:
            return {"type": "http.disconnect"}
        chunk = pending_chunks.pop(0)
        return {
            "type": "http.request",
            "body": chunk,
            "more_body": bool(pending_chunks),
        }
    async def send(message):
        messages.append(message)
    await app({"type":"http","asgi":{"version":"3.0"},"http_version":"1.1","method":method,"scheme":scheme,"path":path,"raw_path":path.encode(),"query_string":query.encode("ascii"),"headers":raw_headers,"client":(client,50000),"server":(host,443 if scheme=="https" else 80)}, receive, send)
    start = next(message for message in messages if message["type"] == "http.response.start")
    response_body = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    response_headers = [(key.decode("latin1").lower(), value.decode("latin1")) for key, value in start.get("headers", [])]
    return int(start["status"]), response_headers, response_body


def _request(*args, **kwargs):
    return asyncio.run(_request_async(*args, **kwargs))


def _set_cookies(headers):
    return [value for key, value in headers if key == "set-cookie"]


def _valid_form(**overrides):
    payload = {"username": "Rendref", "password": "private-password", "csrf_token": CSRF, "return_to": "/albums?view=grid"}
    payload.update(overrides)
    return payload


def _valid_headers(**overrides):
    payload = {"origin": "https://music.test", "cookie": f"{CSRF_COOKIE}={CSRF}", "user-agent": "Browser"}
    payload.update(overrides)
    return payload


def test_login_accepts_bounded_chunked_form_without_content_length(auth_asgi):
    app, preauth, login = _app(auth_asgi, outcome=LoginOutcome.SUCCESS)
    form = _valid_form()
    encoded = urlencode(form).encode("utf-8")

    status, _headers, _body = _request(
        app,
        "POST",
        form=form,
        headers={**_valid_headers(), "transfer-encoding": "chunked"},
        include_content_length=False,
        body_chunks=(encoded[:17], encoded[17:]),
    )

    assert status == 303
    assert preauth.consumed == [CSRF]
    assert login.calls[0]["entered_username"] == "Rendref"


def test_login_rejects_chunked_form_that_exceeds_the_body_limit(auth_asgi):
    app, preauth, login = _app(auth_asgi)
    oversized = b"username=Rendref&password=" + (b"x" * 8_192)

    status, _headers, _body = _request(
        app,
        "POST",
        form=_valid_form(),
        headers={**_valid_headers(), "transfer-encoding": "chunked"},
        include_content_length=False,
        body_chunks=(oversized[:4096], oversized[4096:]),
    )

    assert status == 400
    assert preauth.consumed == []
    assert login.calls == []


def test_get_login_mints_hidden_one_time_token_and_hardened_cookie(auth_asgi):
    app, preauth, login = _app(auth_asgi)
    status, headers, body = _request(app, "GET")
    assert status == 200 and login.calls == [] and preauth.consumed == []
    rendered = body.decode()
    assert 'name="csrf_token"' in rendered and f'value="{CSRF}"' in rendered
    assert "no-store" in dict(headers)["cache-control"]
    cookie = next(value for value in _set_cookies(headers) if value.startswith(CSRF_COOKIE + "="))
    assert all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"))
    assert "Domain=" not in cookie


def test_first_sign_in_page_builds_the_login_service_off_the_event_loop(auth_asgi, monkeypatch):
    # The real login service hashes a dummy password with argon2 as it is built: slow on purpose.
    built_on_event_loop = []

    class RecordingLoginService(FakeLogin):
        def __init__(self, _config, **_kwargs):
            super().__init__(LoginOutcome.INVALID)
            try:
                asyncio.get_running_loop()
                built_on_event_loop.append(True)
            except RuntimeError:
                built_on_event_loop.append(False)

    monkeypatch.setattr(auth_asgi, "PostgresPreAuthCsrfService", lambda _config: FakePreAuth())
    monkeypatch.setattr(auth_asgi, "PostgresAuthSessionService", lambda _config: FakeSessions())
    monkeypatch.setattr(auth_asgi, "PostgresSecurityAuditRepository", lambda: object())
    monkeypatch.setattr(auth_asgi, "PostgresLoginAuthService", RecordingLoginService)
    app, _preauth, _login = _app(auth_asgi)
    for name in ("auth_preauth_service", "auth_login_service", "auth_session_service"):
        delattr(app.state, name)

    first_status, _headers, _body = _request(app, "GET")
    second_status, _headers, _body = _request(app, "GET")

    assert (first_status, second_status) == (200, 200)
    assert built_on_event_loop == [False], "built once, in the thread pool"


class FakeActorResolver:
    """A session cookie naming 'live' is signed in; any other is a session that ended."""

    def resolve(self, raw_session_token):
        from music_app.services.current_actor import ActorState, CurrentActor
        if raw_session_token == "live":
            return CurrentActor(state=ActorState.ACTIVE, account_id=41, session_id=8)
        return CurrentActor(state=ActorState.ANONYMOUS)


def test_get_login_sends_someone_signed_in_to_the_app_and_shows_the_form_otherwise(auth_asgi):
    app, preauth, _login = _app(auth_asgi)
    app.state.current_actor_resolver = FakeActorResolver()

    status, headers, _body = _request(app, "GET", headers={"cookie": f"{SESSION_COOKIE}=live"})
    assert status == 303 and dict(headers)["location"] == "/"
    assert "no-store" in dict(headers)["cache-control"]
    assert preauth.issued == [CSRF, NEXT_CSRF], "no sign-in token is issued for someone signed in"
    status, headers, _body = _request(app, "GET", headers={"cookie": f"{SESSION_COOKIE}=live"},
                                      query="return_to=%2Falbums%3Fview%3Dgrid")
    assert status == 303 and dict(headers)["location"] == "/albums?view=grid"
    status, headers, _body = _request(app, "GET", headers={"cookie": f"{SESSION_COOKIE}=live"},
                                      query="return_to=%2F%2Fevil.example")
    assert status == 303 and dict(headers)["location"] == "/"

    # A session that ended, no session, and the form's own token refresh all get the form.
    preauth.issued = [CSRF] * 3
    for headers in ({"cookie": f"{SESSION_COOKIE}=ended"}, {},
                    {"cookie": f"{SESSION_COOKIE}=live", "accept": "application/json"}):
        status, _headers, _body = _request(app, "GET", headers=headers)
        assert status == 200


def _administrator_signs_in(auth_asgi, *, days_left, accept="text/html"):
    """The sign-in's answer, and the app, for an administrator without a second step."""
    from datetime import datetime, timedelta, timezone
    from music_app.services.current_actor import ActorState, CurrentActor

    app, _preauth, _login = _app(auth_asgi, outcome=LoginOutcome.SUCCESS)
    app.state.auth_policy_config["ALBUM_HAVEN_SECRETS_KEY"] = "k" * 40
    app.state.auth_policy_config["public_base_url"] = "https://music.test"
    due = None if days_left is None else datetime.now(timezone.utc) + timedelta(days=days_left)
    app.state.current_actor_resolver = SimpleNamespace(resolve=lambda token: CurrentActor(
        state=ActorState.ACTIVE if token == SESSION else ActorState.ANONYMOUS, account_id=41, session_id=8,
        second_step_due_at=due))
    answer = _request(app, "POST", form=_valid_form(), headers=_valid_headers(accept=accept))
    page = _request(app, "GET", headers={"cookie": f"{SESSION_COOKIE}={SESSION}"},
                    query="step=add&return_to=%2Falbums%3Fview%3Dgrid")
    return answer, page, due


@pytest.mark.parametrize(("days_left", "opens"), [
    (None, "/albums?view=grid"),
    (3, "/login?step=add&return_to=%2Falbums%3Fview%3Dgrid"),
    (-1, "/login?step=add&return_to=%2Falbums%3Fview%3Dgrid"),
])
def test_a_password_alone_leads_an_administrator_to_the_second_step(auth_asgi, days_left, opens):
    (status, headers, _body), _page, _due = _administrator_signs_in(auth_asgi, days_left=days_left)
    assert status == 303 and dict(headers)["location"] == opens
    assert any(cookie.startswith(f"{SESSION_COOKIE}={SESSION}") for cookie in _set_cookies(headers))
    (status, _headers, body), _page, _due = _administrator_signs_in(
        auth_asgi, days_left=days_left, accept="application/json")
    assert status == 200 and json.loads(body) == {"redirect": opens}


def test_the_second_step_page_is_a_reminder_until_the_date_and_the_only_page_after_it(auth_asgi):
    _answer, (status, headers, body), due = _administrator_signs_in(auth_asgi, days_left=3)
    page = body.decode()
    assert status == 200 and "no-store" in dict(headers)["cache-control"]
    assert f"Administrator accounts need two-step sign-in from {due:%B} {due.day}, {due.year}." in page
    assert '<a href="/albums?view=grid">Later</a>' in page and "Log out" not in page
    assert 'data-two-step-action="set-up"' in page and 'data-passkey-host="music.test" hidden' in page
    assert SESSION not in page

    _answer, (status, headers, body), _due = _administrator_signs_in(auth_asgi, days_left=-1)
    page = body.decode()
    assert "Add a second step to continue" in page and ">Later<" not in page
    csrf = re.search(r'action="/logout">\s*<input type="hidden" name="csrf_token" value="([^"]+)"', page).group(1)
    assert any(cookie.startswith(f"{SESSION_CSRF_COOKIE}={csrf}") for cookie in _set_cookies(headers))

    _answer, (status, headers, _body), _due = _administrator_signs_in(auth_asgi, days_left=None)
    assert status == 303 and dict(headers)["location"] == "/albums?view=grid", "once it is added, the library opens"


def test_get_login_names_the_copy_worker_only_while_the_copy_is_on(auth_asgi, monkeypatch):
    """IAR-W12: the sign-in page installs the copy's worker, so the library page after it is kept."""
    worker_meta = '<meta name="album-haven-app-copy-worker" content="/app-copy-worker.js?mode=web">'
    app, _, _ = _app(auth_asgi)
    monkeypatch.delenv("ALBUM_HAVEN_APP_COPY", raising=False)
    assert worker_meta in _request(app, "GET")[2].decode()

    monkeypatch.setenv("ALBUM_HAVEN_APP_COPY", "off")
    assert worker_meta not in _request(app, "GET")[2].decode()


def test_get_login_renders_approved_v007_semantic_controls_and_assets(auth_asgi):
    app, _, _ = _app(auth_asgi)

    status, _, body = _request(app, "GET")
    rendered = body.decode()

    assert status == 200
    assert '<meta name="viewport" content="width=device-width, initial-scale=1, interactive-widget=resizes-content">' in rendered
    assert 'class="login-glow"' in rendered
    assert 'src="/static/images/album-haven-cloud-vinyl.png?v=' in rendered
    assert 'href="/static/css/login.css?v=' in rendered
    assert 'src="/static/js/login.js?v=' in rendered
    assert '<label for="login-username">Username</label>' in rendered
    assert 'id="login-username"' in rendered and 'autocomplete="username"' in rendered
    assert '<label for="login-password">Password</label>' in rendered
    assert 'id="login-password"' in rendered and 'autocomplete="current-password"' in rendered
    assert 'type="button"' in rendered and 'aria-controls="login-password"' in rendered
    assert 'aria-pressed="false"' in rendered and '>Show<' in rendered
    assert '<button class="login-submit" type="submit">' in rendered
    assert 'required' in rendered
    assert 'href="/forgot-password"' in rendered


def test_get_forgot_password_mints_purpose_bound_csrf_and_renders_approved_recovery(auth_asgi):
    app, preauth, _ = _app(auth_asgi)

    status, headers, body = _request(app, "GET", path="/forgot-password")

    rendered = body.decode()
    assert status == 200
    assert 'action="/forgot-password"' in rendered
    assert 'name="candidate"' in rendered
    assert f'value="{CSRF}"' in rendered
    assert 'href="/static/css/password-recovery.css"' in rendered
    assert 'src="/static/js/password-recovery.js"' in rendered
    assert "Reset your password" in rendered
    assert dict(headers)["referrer-policy"] == "same-origin"
    assert '<meta name="referrer" content="same-origin">' in rendered
    cookie = next(
        value for value in _set_cookies(headers)
        if value.startswith(FORGOT_CSRF_COOKIE + "=")
    )
    assert all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"))
    assert preauth.consumed == []


@pytest.mark.parametrize("eligible", [False, True])
def test_forgot_password_submission_has_one_generic_response_and_background_delivery(auth_asgi, eligible):
    app, preauth, _ = _app(auth_asgi)
    reset_requests = FakeResetRequests(eligible=eligible)
    delivered = []
    app.state.password_reset_request_service = reset_requests
    app.state.password_reset_delivery = lambda delivery: delivered.append(delivery)

    status, headers, body = _request(
        app,
        "POST",
        path="/forgot-password",
        form={"candidate": "member@example.test", "csrf_token": CSRF},
        headers={
            "origin": "https://music.test",
            "cookie": f"{FORGOT_CSRF_COOKIE}={CSRF}",
        },
    )

    assert status == 200
    assert b"Check your email" in body
    assert b"member@example.test" not in body
    assert preauth.consumed == [CSRF]
    assert len(reset_requests.calls) == 1
    assert bool(delivered) is eligible
    assert any(
        value.startswith(FORGOT_CSRF_COOKIE + "=") and "Max-Age=0" in value
        for value in _set_cookies(headers)
    )


@pytest.mark.parametrize("returns_awaitable", [False, True])
def test_public_reset_delivery_callback_allows_event_loop_progress(auth_asgi, returns_awaitable):
    from threading import Event

    app, _, _ = _app(auth_asgi)
    delivery = PasswordResetDelivery(81, 41, "member@example.test", "r" * 43)
    calls = []

    async def exercise():
        loop = asyncio.get_running_loop()
        entered, release, completed = Event(), Event(), Event()
        heartbeat = asyncio.Event()
        progress = []

        async def finish_delivery():
            assert asyncio.get_running_loop() is loop
            calls.append("awaited")

        def record_progress():
            progress.append(entered.is_set() and not completed.is_set())
            release.set()
            heartbeat.set()

        def callback(received):
            calls.append(received)
            entered.set()
            loop.call_soon_threadsafe(record_progress)
            try:
                # Deadlock bound only: correctness depends on event order.
                release.wait(timeout=1.0)
            finally:
                completed.set()
            return finish_delivery() if returns_awaitable else None

        app.state.password_reset_delivery = callback
        task = asyncio.create_task(auth_asgi._deliver_password_reset(app, delivery))
        try:
            await asyncio.wait_for(heartbeat.wait(), timeout=5.0)
            await asyncio.wait_for(task, timeout=5.0)
            assert progress == [True]
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=5.0)

    asyncio.run(exercise())
    assert calls == ([delivery, "awaited"] if returns_awaitable else [delivery])


@pytest.mark.parametrize("failure", [False, True])
def test_public_reset_delivery_awaits_async_callbacks_and_contains_failure(auth_asgi, failure):
    app, _, _ = _app(auth_asgi)
    calls = []
    delivery = PasswordResetDelivery(81, 41, "member@example.test", "r" * 43)

    async def exercise():
        loop = asyncio.get_running_loop()

        async def callback(received):
            assert asyncio.get_running_loop() is loop
            await asyncio.sleep(0)
            calls.append(received)
            if failure:
                raise RuntimeError("private SMTP failure")

        app.state.password_reset_delivery = callback
        await auth_asgi._deliver_password_reset(app, delivery)

    asyncio.run(exercise())
    assert calls == [delivery]


def test_public_recovery_padding_uses_one_minimum_duration_for_fast_paths(
    auth_asgi, monkeypatch
):
    observed_sleeps = []
    ticks = iter((100.125,))

    monkeypatch.setattr(auth_asgi, "_monotonic", lambda: next(ticks), raising=False)

    async def record_sleep(seconds):
        observed_sleeps.append(seconds)

    monkeypatch.setattr(auth_asgi, "_sleep", record_sleep, raising=False)

    asyncio.run(auth_asgi._pad_public_recovery_response(100.0))

    assert observed_sleeps == pytest.approx([0.375])


@pytest.mark.parametrize("eligible", [False, True])
def test_forgot_password_submission_always_applies_public_response_padding(
    auth_asgi, monkeypatch, eligible
):
    app, _, _ = _app(auth_asgi)
    app.state.password_reset_request_service = FakeResetRequests(eligible=eligible)
    padded = []

    async def record_padding(started_at):
        padded.append(started_at)

    monkeypatch.setattr(auth_asgi, "_monotonic", lambda: 42.0, raising=False)
    monkeypatch.setattr(
        auth_asgi,
        "_pad_public_recovery_response",
        record_padding,
        raising=False,
    )

    status, _, _ = _request(
        app,
        "POST",
        path="/forgot-password",
        form={"candidate": "member@example.test", "csrf_token": CSRF},
        headers={
            "origin": "https://music.test",
            "cookie": f"{FORGOT_CSRF_COOKIE}={CSRF}",
        },
    )

    assert status == 200
    assert padded == [42.0]


def test_reset_link_exchanges_to_httponly_clean_url_transaction(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeResetLifecycle()
    app.state.password_reset_lifecycle_service = lifecycle

    status, headers, body = _request(
        app,
        "GET",
        path="/reset-password",
        query="purpose=password-reset&token=" + CSRF,
    )

    assert status == 303 and body == b""
    assert dict(headers)["location"] == "/reset-password"
    assert CSRF.encode() not in body and CSRF not in dict(headers)["location"]
    cookie = next(
        value for value in _set_cookies(headers)
        if value.startswith("__Host-album_haven_reset=")
    )
    assert RESET_TRANSACTION in cookie
    assert all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"))
    assert lifecycle.exchanges[0][0] == CSRF


@pytest.mark.parametrize("with_private_boundary", [False, True])
@pytest.mark.parametrize("valid_transaction", [False, True], ids=["stale", "valid"])
@pytest.mark.parametrize("query", [
    "purpose=password-reset&token=" + CSRF + "&token=" + NEXT_CSRF,
    "purpose=account-invitation&token=" + CSRF,
    "token=" + CSRF,
    "purpose=password-reset&token=",
    "purpose=password-reset&token=" + CSRF + "&unexpected=1",
    "invalid=1&unexpected=" + CSRF,
], ids=["duplicate", "wrong-purpose", "missing-purpose", "empty-token", "extra-field", "invalid-with-extra"])
def test_reset_link_scrubs_invalid_query_without_losing_valid_transaction(
    auth_asgi, with_private_boundary, valid_transaction, query,
):
    validated = []

    class RecordingLifecycle(FakeResetLifecycle):
        def validate_transaction(self, raw):
            validated.append(raw)
            return super().validate_transaction(raw)

    app, _, _ = _app(auth_asgi)
    lifecycle = RecordingLifecycle()
    lifecycle.valid = valid_transaction
    app.state.password_reset_lifecycle_service = lifecycle
    if with_private_boundary:
        from music_app.services.private_route_boundary import install_private_route_boundary

        install_private_route_boundary(app)
    browser_cookie = f"__Host-album_haven_reset={RESET_TRANSACTION}"

    status, headers, body = _request(
        app,
        "GET",
        path="/reset-password",
        query=query,
        headers={"cookie": browser_cookie},
    )

    assert status == 303 and body == b""
    assert dict(headers)["location"] == "/reset-password?invalid=1"
    assert dict(headers)["referrer-policy"] == "no-referrer"
    assert "no-store" in dict(headers)["cache-control"]
    assert CSRF.encode() not in body and NEXT_CSRF.encode() not in body
    assert lifecycle.exchanges == []
    assert validated == [RESET_TRANSACTION]
    if valid_transaction:
        assert not _set_cookies(headers)
    else:
        assert any(
            value.startswith("__Host-album_haven_reset=") and "Max-Age=0" in value
            for value in _set_cookies(headers)
        )

    invalid_status, invalid_headers, invalid_body = _request(
        app, "GET", path="/reset-password", query="invalid=1",
        headers={"cookie": browser_cookie} if valid_transaction else {},
    )
    assert invalid_status == 400
    assert invalid_body == b"This password reset link is invalid or expired."
    assert "location" not in dict(invalid_headers)
    assert not _set_cookies(invalid_headers)
    assert validated == [RESET_TRANSACTION]
    if valid_transaction:
        clean_status, _, clean_body = _request(
            app, "GET", path="/reset-password", headers={"cookie": browser_cookie},
        )
        assert clean_status == 200
        csrf = issue_reset_csrf(RESET_TRANSACTION, app.state.auth_policy_config)
        assert f'value="{csrf}"'.encode() in clean_body


def test_expired_reset_link_redirects_to_a_clean_invalid_url(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeResetLifecycle()
    lifecycle.valid = False
    app.state.password_reset_lifecycle_service = lifecycle

    status, headers, body = _request(
        app,
        "GET",
        path="/reset-password",
        query="purpose=password-reset&token=" + CSRF,
        headers={"cookie": f"__Host-album_haven_reset={RESET_TRANSACTION}"},
    )

    assert status == 303 and body == b""
    assert dict(headers)["location"] == "/reset-password?invalid=1"
    assert CSRF not in dict(headers)["location"]
    assert dict(headers)["referrer-policy"] == "no-referrer"
    assert any(
        value.startswith("__Host-album_haven_reset=") and "Max-Age=0" in value
        for value in _set_cookies(headers)
    )


@pytest.mark.parametrize("with_private_boundary", [False, True])
@pytest.mark.parametrize("failed_token", [CSRF, NEXT_CSRF], ids=["replayed", "unrelated"])
def test_unrelated_failed_reset_link_preserves_a_valid_transaction(
    auth_asgi, with_private_boundary, failed_token
):
    class OneUseResetLifecycle(FakeResetLifecycle):
        def exchange_reset_token(self, raw, *, request_ref):
            if not self.exchanges and raw == CSRF:
                return super().exchange_reset_token(raw, request_ref=request_ref)
            self.exchanges.append((raw, request_ref))
            return None

    app, _, _ = _app(auth_asgi)
    lifecycle = OneUseResetLifecycle()
    app.state.password_reset_lifecycle_service = lifecycle
    if with_private_boundary:
        from music_app.services.private_route_boundary import install_private_route_boundary

        install_private_route_boundary(app)

    status, headers, _ = _request(
        app, "GET", path="/reset-password", query="purpose=password-reset&token=" + CSRF
    )
    assert status == 303
    cookie = SimpleCookie()
    for value in _set_cookies(headers):
        cookie.load(value)
    assert cookie["__Host-album_haven_reset"].value == RESET_TRANSACTION
    browser_cookie = f"__Host-album_haven_reset={RESET_TRANSACTION}"
    csrf = issue_reset_csrf(RESET_TRANSACTION, app.state.auth_policy_config)

    status, headers, body = _request(
        app, "GET", path="/reset-password",
        query="purpose=password-reset&token=" + failed_token,
        headers={"cookie": browser_cookie},
    )
    assert status == 303 and body == b""
    assert dict(headers)["location"] == "/reset-password?invalid=1"
    assert dict(headers)["referrer-policy"] == "no-referrer"
    assert not any(value.startswith("__Host-album_haven_reset=") for value in _set_cookies(headers))
    invalid_status, _, invalid_body = _request(
        app, "GET", path="/reset-password", query="invalid=1",
        headers={"cookie": browser_cookie},
    )
    assert invalid_status == 400
    assert invalid_body == b"This password reset link is invalid or expired."
    assert csrf.encode() not in invalid_body
    assert lifecycle.completions == []

    status, headers, body = _request(
        app, "POST", path="/reset-password",
        form={"new_password": "a private replacement password",
              "confirm_password": "a private replacement password", "csrf_token": csrf},
        headers={"cookie": browser_cookie, "origin": "https://music.test"},
    )
    assert status == 200
    assert b"Password changed" in body
    assert lifecycle.completions[0][:2] == (RESET_TRANSACTION, "a private replacement password")
    assert any(
        value.startswith("__Host-album_haven_reset=") and "Max-Age=0" in value
        for value in _set_cookies(headers)
    )


@pytest.mark.parametrize("with_private_boundary", [False, True])
def test_invalid_reset_marker_never_renders_an_existing_valid_transaction(
    auth_asgi, with_private_boundary
):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeResetLifecycle()
    app.state.password_reset_lifecycle_service = lifecycle
    if with_private_boundary:
        from music_app.services.private_route_boundary import install_private_route_boundary

        install_private_route_boundary(app)
    status, headers, body = _request(
        app, "GET", path="/reset-password", query="invalid=1",
        headers={"cookie": f"__Host-album_haven_reset={RESET_TRANSACTION}"},
    )
    assert status == 400
    assert body == b"This password reset link is invalid or expired."
    assert dict(headers)["referrer-policy"] == "no-referrer"
    assert not _set_cookies(headers)
    assert lifecycle.exchanges == [] and lifecycle.completions == []


def test_clean_reset_page_uses_transaction_bound_csrf(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeResetLifecycle()
    app.state.password_reset_lifecycle_service = lifecycle

    status, headers, body = _request(
        app,
        "GET",
        path="/reset-password",
        headers={"cookie": f"__Host-album_haven_reset={RESET_TRANSACTION}"},
    )

    csrf = issue_reset_csrf(RESET_TRANSACTION, app.state.auth_policy_config)
    rendered = body.decode()
    assert status == 200
    assert 'action="/reset-password"' in rendered
    assert f'value="{csrf}"' in rendered
    assert RESET_TRANSACTION not in rendered
    assert dict(headers)["referrer-policy"] == "same-origin"
    assert '<meta name="referrer" content="same-origin">' in rendered
    assert rendered.count('minlength="15"') == 2 and "At least 15 characters. Choose" in rendered


def test_reset_form_minimum_length_comes_from_password_policy(auth_asgi):
    app, _, _ = _app(auth_asgi, password_min=13)
    app.state.auth_policy_config["ALBUM_HAVEN_SECRETS_KEY"] = "k" * 40
    app.state.password_reset_lifecycle_service = FakeResetLifecycle()

    status, _headers, body = _request(
        app,
        "GET",
        path="/reset-password",
        headers={"cookie": f"__Host-album_haven_reset={RESET_TRANSACTION}"},
    )

    rendered = body.decode()
    assert status == 200
    assert rendered.count('minlength="13"') == 2
    assert "At least 15 characters, or 13 with two-step sign-in on." in rendered


def test_reset_completion_requires_origin_csrf_and_matching_passwords_then_clears_state(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeResetLifecycle()
    app.state.password_reset_lifecycle_service = lifecycle
    csrf = issue_reset_csrf(RESET_TRANSACTION, app.state.auth_policy_config)

    status, headers, body = _request(
        app,
        "POST",
        path="/reset-password",
        form={
            "new_password": "a private replacement password",
            "confirm_password": "a private replacement password",
            "csrf_token": csrf,
        },
        headers={
            "origin": "https://music.test",
            "cookie": f"__Host-album_haven_reset={RESET_TRANSACTION}",
        },
    )

    assert status == 200
    assert b"Password changed" in body
    assert len(lifecycle.completions) == 1
    assert any(
        value.startswith("__Host-album_haven_reset=") and "Max-Age=0" in value
        for value in _set_cookies(headers)
    )

    invalid_status, _, _ = _request(
        app,
        "POST",
        path="/reset-password",
        form={
            "new_password": "one private replacement",
            "confirm_password": "different replacement",
            "csrf_token": csrf,
        },
        headers={
            "origin": "https://music.test",
            "cookie": f"__Host-album_haven_reset={RESET_TRANSACTION}",
        },
    )
    assert invalid_status == 400
    assert len(lifecycle.completions) == 1


def test_reset_completion_accepts_matching_unicode_password_without_compare_error(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeResetLifecycle()
    app.state.password_reset_lifecycle_service = lifecycle
    csrf = issue_reset_csrf(RESET_TRANSACTION, app.state.auth_policy_config)
    password = "très-long-private-password"

    status, _, _ = _request(
        app,
        "POST",
        path="/reset-password",
        form={
            "new_password": password,
            "confirm_password": password,
            "csrf_token": csrf,
        },
        headers={
            "origin": "https://music.test",
            "cookie": f"__Host-album_haven_reset={RESET_TRANSACTION}",
        },
    )

    assert status == 200
    assert lifecycle.completions[0][1] == password


def test_invitation_link_exchanges_to_strict_httponly_clean_url_transaction(
    auth_asgi, caplog
):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeInvitationLifecycle()
    app.state.invitation_lifecycle_service = lifecycle
    raw_invite = INVITATION_RAW

    status, headers, body = _request(
        app,
        "GET",
        path="/accept-invitation",
        query="purpose=account-invitation&token=" + raw_invite,
        headers={"cookie": f"{INVITATION_COOKIE}={NEXT_INVITATION_RAW}"},
    )

    response_headers = dict(headers)
    assert status == 303 and body == b""
    assert response_headers["location"] == "/accept-invitation/continue"
    assert response_headers["cache-control"] == "no-store, max-age=0"
    assert response_headers["referrer-policy"] == "no-referrer"
    invitation_cookies = [
        value for value in _set_cookies(headers)
        if value.startswith(INVITATION_COOKIE + "=")
    ]
    deletion = next(
        value for value in invitation_cookies if "Max-Age=0" in value
    )
    cookie = next(
        value for value in invitation_cookies if "Max-Age=0" not in value
    )
    assert invitation_cookies.index(deletion) < invitation_cookies.index(cookie)
    assert all(
        flag in deletion
        for flag in ("HttpOnly", "Secure", "SameSite=strict", "Path=/")
    )
    assert INVITATION_TRANSACTION in cookie
    assert raw_invite not in cookie
    assert NEXT_INVITATION_RAW not in cookie
    assert all(
        flag in cookie
        for flag in ("HttpOnly", "Secure", "SameSite=strict", "Path=/")
    )
    assert raw_invite.encode() not in body
    assert raw_invite not in caplog.text
    assert lifecycle.exchanges[0][0] == raw_invite


def test_invitation_link_rejects_non_loopback_plaintext_before_token_exchange(
    auth_asgi,
):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeInvitationLifecycle()
    app.state.invitation_lifecycle_service = lifecycle

    status, headers, body = _request(
        app,
        "GET",
        path="/accept-invitation",
        query="purpose=account-invitation&token=" + INVITATION_RAW,
        scheme="http",
        client="192.0.2.44",
    )

    assert status == 400
    assert body == b"Invitation link is invalid or expired."
    assert lifecycle.exchanges == []
    assert _set_cookies(headers) == []


@pytest.mark.parametrize(
    "query",
    (
        "purpose=wrong-purpose&token=" + INVITATION_RAW,
        (
            "purpose=account-invitation&token="
            + INVITATION_RAW
            + "&token="
            + NEXT_INVITATION_RAW
        ),
    ),
    ids=("invalid", "duplicate"),
)
def test_invalid_or_duplicate_invitation_query_redirects_clean_and_clears_stale_cookie(
    auth_asgi, query
):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeInvitationLifecycle()
    lifecycle.valid = False
    app.state.invitation_lifecycle_service = lifecycle

    status, headers, body = _request(
        app,
        "GET",
        path="/accept-invitation",
        query=query,
        headers={"cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}"},
    )

    assert status == 303 and body == b""
    assert dict(headers)["location"] == "/accept-invitation"
    assert any(
        value.startswith(INVITATION_COOKIE + "=") and "Max-Age=0" in value
        for value in _set_cookies(headers)
    )
    assert INVITATION_RAW.encode() not in body
    assert NEXT_INVITATION_RAW.encode() not in body
    assert lifecycle.exchanges == []


def test_expired_invitation_query_redirects_clean_and_clears_stale_cookie(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeInvitationLifecycle()
    lifecycle.valid = False
    app.state.invitation_lifecycle_service = lifecycle

    status, headers, body = _request(
        app,
        "GET",
        path="/accept-invitation",
        query="purpose=account-invitation&token=" + INVITATION_RAW,
        headers={"cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}"},
    )

    assert status == 303 and body == b""
    assert dict(headers)["location"] == "/accept-invitation"
    assert any(
        value.startswith(INVITATION_COOKIE + "=") and "Max-Age=0" in value
        for value in _set_cookies(headers)
    )
    assert lifecycle.exchanges[0][0] == INVITATION_RAW


def test_invitation_exchange_failure_redirects_clean_and_clears_stale_cookie(
    auth_asgi,
):
    class FailingInvitationLifecycle(FakeInvitationLifecycle):
        def exchange_invitation_token(self, raw, *, request_ref):
            self.exchanges.append((raw, request_ref))
            raise RuntimeError(f"provider leaked {raw}")

    app, _, _ = _app(auth_asgi)
    lifecycle = FailingInvitationLifecycle()
    lifecycle.valid = False
    app.state.invitation_lifecycle_service = lifecycle

    status, headers, body = _request(
        app,
        "GET",
        path="/accept-invitation",
        query="purpose=account-invitation&token=" + INVITATION_RAW,
        headers={"cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}"},
    )

    assert status == 303 and body == b""
    assert dict(headers)["location"] == "/accept-invitation"
    assert any(
        value.startswith(INVITATION_COOKIE + "=") and "Max-Age=0" in value
        for value in _set_cookies(headers)
    )
    assert INVITATION_RAW.encode() not in body
    assert all(
        INVITATION_RAW not in key and INVITATION_RAW not in value
        for key, value in headers
    )


@pytest.mark.parametrize("with_private_boundary", [False, True])
@pytest.mark.parametrize("failure", ["replay", "unrelated", "invalid", "duplicate", "exchange_error"])
def test_failed_invitation_link_preserves_valid_transaction_and_clean_completion(
    auth_asgi, with_private_boundary, failure
):
    class OneUseInvitationLifecycle(FakeInvitationLifecycle):
        def __init__(self):
            super().__init__()
            self.validations = []

        def exchange_invitation_token(self, raw, *, request_ref):
            if not self.exchanges:
                return super().exchange_invitation_token(raw, request_ref=request_ref)
            self.exchanges.append((raw, request_ref))
            if failure == "exchange_error":
                raise RuntimeError(f"private exchange detail {raw}")
            return None

        def validate_transaction(self, raw):
            self.validations.append(raw)
            return super().validate_transaction(raw)

    app, _, _ = _app(auth_asgi)
    lifecycle = OneUseInvitationLifecycle()
    app.state.invitation_lifecycle_service = lifecycle
    if with_private_boundary:
        from music_app.services.private_route_boundary import install_private_route_boundary

        install_private_route_boundary(app)
    initial_query = "purpose=account-invitation&token=" + INVITATION_RAW
    status, headers, _ = _request(app, "GET", path="/accept-invitation", query=initial_query)
    assert status == 303
    cookies = SimpleCookie()
    for value in _set_cookies(headers):
        cookies.load(value)
    assert cookies[INVITATION_COOKIE].value == INVITATION_TRANSACTION
    browser_cookie = f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}"
    failed_query = {
        "replay": initial_query,
        "unrelated": "purpose=account-invitation&token=" + NEXT_INVITATION_RAW,
        "invalid": "purpose=wrong-purpose&token=" + NEXT_INVITATION_RAW,
        "duplicate": initial_query + "&token=" + NEXT_INVITATION_RAW,
        "exchange_error": initial_query,
    }[failure]

    status, headers, body = _request(
        app, "GET", path="/accept-invitation", query=failed_query,
        headers={"cookie": browser_cookie},
    )
    assert status == 303 and body == b""
    assert dict(headers)["location"] == "/accept-invitation"
    assert dict(headers)["referrer-policy"] == "no-referrer"
    assert dict(headers)["cache-control"] == "no-store, max-age=0"
    assert not any(value.startswith(INVITATION_COOKIE + "=") for value in _set_cookies(headers))
    assert lifecycle.validations == [INVITATION_TRANSACTION]
    assert len(lifecycle.exchanges) == (1 if failure in {"invalid", "duplicate"} else 2)
    assert lifecycle.completions == []

    status, _, body = _request(
        app, "GET", path="/accept-invitation", headers={"cookie": browser_cookie},
    )
    csrf = issue_invitation_csrf(INVITATION_TRANSACTION, app.state.auth_policy_config)
    assert status == 200 and f'value="{csrf}"'.encode() in body
    assert INVITATION_TRANSACTION.encode() not in body
    status, headers, _ = _request(
        app, "POST", path="/accept-invitation",
        headers={"cookie": browser_cookie, "origin": "https://music.test"},
        form={"new_password": "Phase Seven Recipient Passphrase 2026!",
              "confirm_password": "Phase Seven Recipient Passphrase 2026!", "csrf_token": csrf},
    )
    assert status == 200
    assert len(lifecycle.completions) == 1
    assert lifecycle.completions[0][0] == INVITATION_TRANSACTION
    assert any(
        value.startswith(INVITATION_COOKIE + "=") and "Max-Age=0" in value
        for value in _set_cookies(headers)
    )


@pytest.mark.parametrize("with_private_boundary", [False, True])
@pytest.mark.parametrize("invalid_query", [False, True])
def test_failed_invitation_link_validation_unavailable_does_not_mutate_transaction(
    auth_asgi, with_private_boundary, invalid_query
):
    class UnavailableValidation(FakeInvitationLifecycle):
        def exchange_invitation_token(self, raw, *, request_ref):
            self.exchanges.append((raw, request_ref))
            return None

        def validate_transaction(self, raw):
            raise RuntimeError(f"private validation detail {raw}")

    app, _, _ = _app(auth_asgi)
    lifecycle = UnavailableValidation()
    app.state.invitation_lifecycle_service = lifecycle
    if with_private_boundary:
        from music_app.services.private_route_boundary import install_private_route_boundary

        install_private_route_boundary(app)
    query = "purpose=wrong-purpose&token=" if invalid_query else "purpose=account-invitation&token="
    status, headers, body = _request(
        app, "GET", path="/accept-invitation", query=query + INVITATION_RAW,
        headers={"cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}"},
    )
    assert status == 503
    assert body == b"Invitation is temporarily unavailable."
    assert not _set_cookies(headers)
    assert dict(headers)["referrer-policy"] == "no-referrer"
    assert dict(headers)["cache-control"] == "no-store, max-age=0"
    assert INVITATION_RAW.encode() not in body and INVITATION_TRANSACTION.encode() not in body
    assert lifecycle.completions == []


def test_clean_invitation_page_uses_transaction_bound_csrf_and_same_origin_referrer(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeInvitationLifecycle()
    app.state.invitation_lifecycle_service = lifecycle

    status, headers, body = _request(
        app,
        "GET",
        path="/accept-invitation",
        headers={"cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}"},
    )

    csrf = issue_invitation_csrf(
        INVITATION_TRANSACTION, app.state.auth_policy_config
    )
    rendered = body.decode()
    assert status == 200
    assert 'action="/accept-invitation"' in rendered
    assert f'value="{csrf}"' in rendered
    assert INVITATION_TRANSACTION not in rendered
    assert dict(headers)["referrer-policy"] == "same-origin"
    assert '<meta name="referrer" content="same-origin">' in rendered
    assert rendered.count('minlength="15"') == 2 and "At least 15 characters. Choose" in rendered
    assert 'class="recovery-form"' in rendered and 'class="recovery-submit"' in rendered


def test_invitation_form_minimum_length_comes_from_password_policy(auth_asgi):
    app, _, _ = _app(auth_asgi, password_min=18)
    app.state.invitation_lifecycle_service = FakeInvitationLifecycle()

    status, _headers, body = _request(
        app,
        "GET",
        path="/accept-invitation",
        headers={"cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}"},
    )

    rendered = body.decode()
    assert status == 200
    assert rendered.count('minlength="18"') == 2


def test_invitation_completion_requires_origin_csrf_and_matching_passwords_then_clears_state(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeInvitationLifecycle()
    app.state.invitation_lifecycle_service = lifecycle
    csrf = issue_invitation_csrf(
        INVITATION_TRANSACTION, app.state.auth_policy_config
    )
    form = {
        "new_password": "Phase Seven Recipient Passphrase 2026!",
        "confirm_password": "Phase Seven Recipient Passphrase 2026!",
        "csrf_token": csrf,
    }

    status, headers, body = _request(
        app,
        "POST",
        path="/accept-invitation",
        headers={
            "origin": "https://music.test",
            "cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}",
        },
        form=form,
    )

    assert status == 200
    assert b"password has been created" in body
    assert len(lifecycle.completions) == 1
    assert any(
        value.startswith(INVITATION_COOKIE + "=") and "Max-Age=0" in value
        for value in _set_cookies(headers)
    )

    for origin, confirmation, supplied_csrf in (
        ("https://evil.test", form["confirm_password"], csrf),
        (
            "https://music.test",
            "Different Recipient Passphrase 2026!",
            csrf,
        ),
        (
            "https://music.test",
            form["confirm_password"],
            WRONG_INVITATION_CSRF,
        ),
    ):
        invalid_status, _, _ = _request(
            app,
            "POST",
            path="/accept-invitation",
            headers={
                "origin": origin,
                "cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}",
            },
            form=dict(
                form,
                confirm_password=confirmation,
                csrf_token=supplied_csrf,
            ),
        )
        assert invalid_status == 400
    assert len(lifecycle.completions) == 1


def test_invalid_invitation_completion_clears_transaction_cookie(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeInvitationLifecycle()
    lifecycle.outcome = InvitationCompletionOutcome.INVALID
    app.state.invitation_lifecycle_service = lifecycle
    csrf = issue_invitation_csrf(
        INVITATION_TRANSACTION, app.state.auth_policy_config
    )

    status, headers, _ = _request(
        app,
        "POST",
        path="/accept-invitation",
        headers={
            "origin": "https://music.test",
            "cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}",
        },
        form={
            "new_password": "Phase Seven Recipient Passphrase 2026!",
            "confirm_password": "Phase Seven Recipient Passphrase 2026!",
            "csrf_token": csrf,
        },
    )

    assert status == 400
    assert any(
        value.startswith(INVITATION_COOKIE + "=") and "Max-Age=0" in value
        for value in _set_cookies(headers)
    )


def test_invitation_password_policy_error_preserves_transaction_and_generic_detail(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeInvitationLifecycle()
    lifecycle.password_policy_error = True
    app.state.invitation_lifecycle_service = lifecycle
    csrf = issue_invitation_csrf(
        INVITATION_TRANSACTION, app.state.auth_policy_config
    )

    status, headers, body = _request(
        app,
        "POST",
        path="/accept-invitation",
        headers={
            "origin": "https://music.test",
            "cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}",
        },
        form={
            "new_password": "Phase Seven Recipient Passphrase 2026!",
            "confirm_password": "Phase Seven Recipient Passphrase 2026!",
            "csrf_token": csrf,
        },
    )

    assert status == 400
    assert b"private password policy detail" not in body
    assert not any("Max-Age=0" in value for value in _set_cookies(headers))
    assert dict(headers)["cache-control"] == "no-store, max-age=0"


def test_invitation_completion_accepts_direct_loopback_http_same_origin(auth_asgi):
    app, _, _ = _app(auth_asgi, origins=("https://music.test",))
    lifecycle = FakeInvitationLifecycle()
    app.state.invitation_lifecycle_service = lifecycle
    csrf = issue_invitation_csrf(
        INVITATION_TRANSACTION, app.state.auth_policy_config
    )

    status, headers, _ = _request(
        app,
        "POST",
        path="/accept-invitation",
        scheme="http",
        client="127.0.0.1",
        host="localhost",
        headers={
            "origin": "http://localhost",
            "cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}",
        },
        form={
            "new_password": "Phase Seven Recipient Passphrase 2026!",
            "confirm_password": "Phase Seven Recipient Passphrase 2026!",
            "csrf_token": csrf,
        },
    )

    assert status == 200
    assert len(lifecycle.completions) == 1
    assert any(
        value.startswith(INVITATION_COOKIE + "=")
        and "Max-Age=0" in value
        and "Secure" in value
        for value in _set_cookies(headers)
    )


def test_invitation_completion_accepts_direct_loopback_http_same_origin_referer(auth_asgi):
    app, _, _ = _app(auth_asgi, origins=("https://music.test",))
    lifecycle = FakeInvitationLifecycle()
    app.state.invitation_lifecycle_service = lifecycle
    csrf = issue_invitation_csrf(
        INVITATION_TRANSACTION, app.state.auth_policy_config
    )

    status, _, _ = _request(
        app,
        "POST",
        path="/accept-invitation",
        scheme="http",
        client="127.0.0.1",
        host="localhost",
        headers={
            "referer": "http://localhost/accept-invitation",
            "cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}",
        },
        form={
            "new_password": "Phase Seven Recipient Passphrase 2026!",
            "confirm_password": "Phase Seven Recipient Passphrase 2026!",
            "csrf_token": csrf,
        },
    )

    assert status == 200
    assert len(lifecycle.completions) == 1


def test_login_preserves_only_safe_return_target_on_get_and_failed_retry(auth_asgi):
    app, _, _ = _app(auth_asgi, outcome=LoginOutcome.INVALID)
    status, _, body = _request(
        app,
        "GET",
        query="return_to=%2Falbums%3Fview%3Dgrid",
    )
    assert status == 200
    assert 'name="return_to" value="/albums?view=grid"' in body.decode()

    status, _, body = _request(
        app,
        "POST",
        form=_valid_form(return_to="/albums?view=grid"),
        headers=_valid_headers(),
    )
    assert status == 401
    assert 'name="return_to" value="/albums?view=grid"' in body.decode()


@pytest.mark.parametrize("outcome", [LoginOutcome.INVALID, LoginOutcome.THROTTLED])
def test_invalid_and_throttled_are_one_generic_contract_with_fresh_csrf(auth_asgi, outcome):
    app, preauth, login = _app(auth_asgi, outcome=outcome)
    preauth.issued = [NEXT_CSRF]
    status, headers, body = _request(app, "POST", form=_valid_form(), headers=_valid_headers())
    assert status == 401
    assert b"Sign-in failed" in body and b"private-password" not in body
    assert preauth.consumed == [CSRF] and len(login.calls) == 1
    assert NEXT_CSRF.encode() in body
    assert any(value.startswith(CSRF_COOKIE + "=" + NEXT_CSRF) for value in _set_cookies(headers))


@pytest.mark.parametrize(
    "headers",
    [
        {"cookie": f"{CSRF_COOKIE}={CSRF}"},
        _valid_headers(origin="https://evil.test"),
        _valid_headers(origin="https://evil.test", accept="application/json"),
    ],
)
def test_cross_origin_login_stays_a_bare_rejection_without_a_token(auth_asgi, headers):
    app, preauth, login = _app(auth_asgi)
    status, response_headers, body = _request(app, "POST", form=_valid_form(), headers=headers)
    assert (status, body) == (400, b"Sign-in request was invalid.")
    assert _set_cookies(response_headers) == []
    assert preauth.consumed == [] and login.calls == [] and preauth.issued == [CSRF, NEXT_CSRF]


# (request headers, form, token still in the store, token consumed by the attempt)
STALE_LOGIN_TOKENS = [
    pytest.param(_valid_headers(cookie="other=1"), _valid_form(), True, False, id="missing-cookie"),
    pytest.param(_valid_headers(cookie=f"{CSRF_COOKIE}=wrong"), _valid_form(), True, False, id="other-tab"),
    pytest.param(_valid_headers(), _valid_form(csrf_token="wrong"), True, False, id="mismatched-form"),
    pytest.param(_valid_headers(), _valid_form(csrf_token="snowman-\u2603"), True, False, id="non-ascii"),
    pytest.param(_valid_headers(), _valid_form(), False, True, id="expired-or-used"),
]


def _stale_login_post(auth_asgi, headers, form, stored, extra_headers=None):
    app, preauth, login = _app(auth_asgi)
    preauth.issued = [NEXT_CSRF]
    preauth.consume_result = stored
    return preauth, login, _request(
        app, "POST", form=form, headers={**headers, **(extra_headers or {})}
    )


def _assert_fresh_login_token(preauth, login, headers, *, consumed):
    assert preauth.consumed == ([CSRF] if consumed else []) and login.calls == []
    cookies = _set_cookies(headers)
    fresh = next(value for value in cookies if value.startswith(CSRF_COOKIE + "="))
    assert fresh.startswith(f"{CSRF_COOKIE}={NEXT_CSRF};") and "Max-Age=600" in fresh
    assert all(flag in fresh for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"))
    assert not any(value.startswith(SESSION_COOKIE + "=") for value in cookies)
    assert dict(headers)["cache-control"] == "no-store, max-age=0"


@pytest.mark.parametrize("headers,form,stored,consumed", STALE_LOGIN_TOKENS)
def test_stale_login_token_rerenders_the_form_with_a_fresh_token(
    auth_asgi, headers, form, stored, consumed
):
    preauth, login, (status, response_headers, body) = _stale_login_post(
        auth_asgi, headers, form, stored
    )

    assert status == 400 and dict(response_headers)["content-type"].startswith("text/html")
    page = body.decode()
    assert f'name="csrf_token" value="{NEXT_CSRF}"' in page
    assert 'name="return_to" value="/albums?view=grid"' in page
    assert "This sign-in page expired. Please sign in again." in page
    assert re.search(r'<section class="[^"]*login-alert"[^>]* hidden', page)
    assert not re.search(r'<section class="[^"]*login-expired"[^>]* hidden', page)
    assert "Sign-in request was invalid." not in page and "private-password" not in page
    _assert_fresh_login_token(preauth, login, response_headers, consumed=consumed)


@pytest.mark.parametrize("headers,form,stored,consumed", STALE_LOGIN_TOKENS)
def test_script_stale_login_token_returns_a_fresh_token_to_retry_with(
    auth_asgi, headers, form, stored, consumed
):
    preauth, login, (status, response_headers, body) = _stale_login_post(
        auth_asgi, headers, form, stored, {"accept": "application/json"}
    )

    assert status == 400 and dict(response_headers)["content-type"] == "application/json"
    assert json.loads(body) == {"csrf_token": NEXT_CSRF, "expired": True}
    _assert_fresh_login_token(preauth, login, response_headers, consumed=consumed)


def test_fresh_token_from_a_stale_post_signs_in(auth_asgi):
    fresh_token = "A" * 43  # canonical, unlike NEXT_CSRF, so it can be posted back
    app, preauth, login = _app(auth_asgi, outcome=LoginOutcome.SUCCESS)
    preauth.issued = [fresh_token]
    stale = _valid_headers(cookie=f"{CSRF_COOKIE}=other-tab", accept="application/json")
    status, _, body = _request(app, "POST", form=_valid_form(), headers=stale)
    assert status == 400 and json.loads(body)["csrf_token"] == fresh_token

    status, _, body = _request(
        app,
        "POST",
        form=_valid_form(csrf_token=fresh_token),
        headers=_valid_headers(cookie=f"{CSRF_COOKIE}={fresh_token}", accept="application/json"),
    )
    assert status == 200 and json.loads(body) == {"redirect": "/albums?view=grid"}
    assert preauth.consumed == [fresh_token] and len(login.calls) == 1


def test_lazy_service_initialization_failure_is_generic_unavailable(auth_asgi, monkeypatch):
    app, _, _ = _app(auth_asgi)
    monkeypatch.setattr(
        auth_asgi,
        "_services",
        lambda _request: (_ for _ in ()).throw(RuntimeError("provider detail")),
    )

    get_status, _, get_body = _request(app, "GET")
    post_status, _, post_body = _request(
        app,
        "POST",
        form=_valid_form(),
        headers=_valid_headers(),
    )

    assert (get_status, get_body) == (503, b"Sign-in is temporarily unavailable.")
    assert (post_status, post_body) == (503, b"Sign-in is temporarily unavailable.")


def test_success_consumes_then_authenticates_sets_unrelated_session_and_clears_preauth(auth_asgi):
    app, preauth, login = _app(auth_asgi, outcome=LoginOutcome.SUCCESS)
    status, headers, body = _request(app, "POST", form=_valid_form(), headers=_valid_headers())
    assert status == 303 and body == b""
    assert dict(headers)["location"] == "/albums?view=grid"
    assert preauth.consumed == [CSRF] and len(login.calls) == 1
    call = login.calls[0]
    assert call["entered_username"] == "Rendref" and call["password"] == "private-password"
    assert call["source_class"] == "loopback" and re.fullmatch(r"[a-f0-9]{32}", call["request_ref"])
    cookies = _set_cookies(headers)
    session_cookie = next(value for value in cookies if value.startswith(SESSION_COOKIE + "=" + SESSION))
    assert all(flag in session_cookie for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"))
    assert "Domain=" not in session_cookie and CSRF not in session_cookie
    assert any(value.startswith(CSRF_COOKIE + "=") and "Max-Age=0" in value for value in cookies)
    csrf_cookie = next(
        value
        for value in cookies
        if value.startswith("__Host-album_haven_csrf=")
    )
    assert "HttpOnly" not in csrf_cookie
    assert all(flag in csrf_cookie for flag in ("Secure", "SameSite=lax", "Path=/"))
    parsed = SimpleCookie()
    parsed.load(csrf_cookie)
    assert matches_session_csrf(
        SESSION,
        parsed["__Host-album_haven_csrf"].value,
        app.state.auth_policy_config,
    )


@pytest.mark.parametrize(
    ("idle_seconds", "absolute_seconds"),
    [(30 * 24 * 60 * 60, 90 * 24 * 60 * 60), (30 * 60, 60 * 60)],
)
def test_success_persists_session_and_csrf_for_issued_absolute_lifetime(
    auth_asgi, idle_seconds, absolute_seconds
):
    app, _, login = _app(auth_asgi, outcome=LoginOutcome.SUCCESS)
    login.absolute_seconds = absolute_seconds
    login.idle_seconds = idle_seconds
    # The issued session remains authoritative even if configured limits are longer.
    app.state.auth_policy_config["session"] = {
        "idle_seconds": 30 * 24 * 60 * 60,
        "absolute_seconds": 90 * 24 * 60 * 60,
        "activity_write_seconds": 300,
    }

    status, headers, _ = _request(
        app, "POST", form=_valid_form(), headers=_valid_headers()
    )

    assert status == 303
    cookies = SimpleCookie()
    for header in _set_cookies(headers):
        cookies.load(header)
    for name in (SESSION_COOKIE, "__Host-album_haven_csrf"):
        cookie = cookies[name]
        assert cookie["max-age"] == str(absolute_seconds)
        assert cookie["secure"]
        assert cookie["samesite"].lower() == "lax"
        assert cookie["path"] == "/"
        assert cookie["domain"] == ""
    assert cookies[SESSION_COOKIE]["httponly"]
    assert not cookies["__Host-album_haven_csrf"]["httponly"]
    assert matches_session_csrf(
        cookies[SESSION_COOKIE].value,
        cookies["__Host-album_haven_csrf"].value,
        app.state.auth_policy_config,
    )


JSON_ACCEPT = {"accept": "application/json"}


@pytest.mark.parametrize("outcome", [LoginOutcome.INVALID, LoginOutcome.THROTTLED])
def test_script_sign_in_failure_is_generic_json_with_fresh_csrf(auth_asgi, outcome):
    app, preauth, login = _app(auth_asgi, outcome=outcome)
    preauth.issued = [NEXT_CSRF]
    status, headers, body = _request(
        app, "POST", form=_valid_form(), headers=_valid_headers(**JSON_ACCEPT)
    )
    assert status == 401
    assert dict(headers)["content-type"] == "application/json"
    assert dict(headers)["cache-control"] == "no-store, max-age=0"
    assert json.loads(body) == {"csrf_token": NEXT_CSRF}
    assert preauth.consumed == [CSRF] and len(login.calls) == 1
    assert any(value.startswith(CSRF_COOKIE + "=" + NEXT_CSRF) for value in _set_cookies(headers))
    assert not any(value.startswith(SESSION_COOKIE + "=") for value in _set_cookies(headers))


def test_script_sign_in_service_failure_matches_the_generic_json_failure(auth_asgi):
    app, preauth, login = _app(auth_asgi)
    preauth.issued = [NEXT_CSRF]
    login.authenticate = lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("provider detail"))
    status, _, body = _request(
        app, "POST", form=_valid_form(), headers=_valid_headers(**JSON_ACCEPT)
    )
    assert status == 503
    assert json.loads(body) == {"csrf_token": NEXT_CSRF}


@pytest.mark.parametrize(
    "return_to,expected",
    [("/albums?view=grid", "/albums?view=grid"), ("//evil.test/x", "/")],
)
def test_script_sign_in_success_returns_safe_target_with_the_same_cookies(
    auth_asgi, return_to, expected
):
    app, preauth, login = _app(auth_asgi, outcome=LoginOutcome.SUCCESS)
    status, headers, body = _request(
        app,
        "POST",
        form=_valid_form(return_to=return_to),
        headers=_valid_headers(**JSON_ACCEPT),
    )
    assert status == 200 and "location" not in dict(headers)
    assert json.loads(body) == {"redirect": expected}
    assert dict(headers)["cache-control"] == "no-store, max-age=0"
    assert preauth.consumed == [CSRF] and len(login.calls) == 1
    cookies = _set_cookies(headers)
    session_cookie = next(value for value in cookies if value.startswith(SESSION_COOKIE + "=" + SESSION))
    assert all(flag in session_cookie for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"))
    assert any(value.startswith("__Host-album_haven_csrf=") for value in cookies)
    assert any(value.startswith(CSRF_COOKIE + "=") and "Max-Age=0" in value for value in cookies)
    assert SESSION.encode() not in body


def test_browser_form_post_keeps_html_failure_even_when_json_is_acceptable(auth_asgi):
    app, preauth, _ = _app(auth_asgi)
    preauth.issued = [NEXT_CSRF]
    status, headers, body = _request(
        app,
        "POST",
        form=_valid_form(),
        headers=_valid_headers(accept="text/html,application/json;q=0.9"),
    )
    assert status == 401 and dict(headers)["content-type"].startswith("text/html")
    assert b"Sign-in failed" in body


def test_login_failure_alert_is_rendered_hidden_until_a_failure(auth_asgi):
    app, _, _ = _app(auth_asgi)
    alert = re.compile(rb'<section class="on-page-alert on-page-alert--error login-alert"[^>]*>')
    _, _, fresh = _request(app, "GET")
    assert b" hidden" in alert.search(fresh).group(0)

    _, _, failed = _request(app, "POST", form=_valid_form(), headers=_valid_headers())
    assert b" hidden" not in alert.search(failed).group(0)
    assert b"Sign-in failed. Check your credentials and try again." in failed


def test_logout_requires_session_bound_csrf_revokes_and_clears_cookies(auth_asgi):
    from music_app.services.auth_session_csrf import issue_session_csrf

    app, _, _ = _app(auth_asgi)
    token = issue_session_csrf(SESSION, app.state.auth_policy_config)
    headers = {
        "origin": "https://music.test",
        "cookie": (
            f"{SESSION_COOKIE}={SESSION}; "
            f"__Host-album_haven_csrf={token}"
        ),
    }

    status, response_headers, body = _request(
        app,
        "POST",
        path="/logout",
        form={"csrf_token": token},
        headers=headers,
    )

    assert status == 303 and body == b""
    assert dict(response_headers)["location"] == "/login"
    assert dict(response_headers)["clear-site-data"] == '"cache"', "privately cached covers leave with the session"
    revoked = app.state.auth_session_service.revoked
    assert revoked[0][0] == SESSION
    assert str(getattr(revoked[0][1], "value", revoked[0][1])) == "logout"
    cookies = _set_cookies(response_headers)
    assert any(value.startswith(SESSION_COOKIE + "=") and "Max-Age=0" in value for value in cookies)
    assert any(value.startswith("__Host-album_haven_csrf=") and "Max-Age=0" in value for value in cookies)


@pytest.mark.parametrize(
    ("headers", "form"),
    [
        (
            {"cookie": f"{SESSION_COOKIE}={SESSION}"},
            {"csrf_token": "x" * 43},
        ),
        (
            {"origin": "https://evil.test", "cookie": f"{SESSION_COOKIE}={SESSION}"},
            {"csrf_token": "x" * 43},
        ),
        (
            {"origin": "https://music.test", "cookie": f"{SESSION_COOKIE}={SESSION}"},
            {"csrf_token": "x" * 43},
        ),
    ],
)
def test_logout_rejects_missing_origin_or_session_bound_csrf_before_revocation(
    auth_asgi, headers, form
):
    app, _, _ = _app(auth_asgi)

    status, _, _ = _request(
        app,
        "POST",
        path="/logout",
        form=form,
        headers=headers,
    )

    assert status == 400
    assert app.state.auth_session_service.revoked == []


def test_logout_rejects_cookie_mismatch_and_non_ascii_csrf_without_error(auth_asgi):
    from music_app.services.auth_session_csrf import issue_session_csrf

    app, _, _ = _app(auth_asgi)
    token = issue_session_csrf(SESSION, app.state.auth_policy_config)

    for supplied in ("x" * 43, "snowman-☃"):
        status, _, _ = _request(
            app,
            "POST",
            path="/logout",
            form={"csrf_token": supplied},
            headers={
                "origin": "https://music.test",
                "cookie": (
                    f"{SESSION_COOKIE}={SESSION}; "
                    f"__Host-album_haven_csrf={token}"
                ),
            },
        )
        assert status == 400

    assert app.state.auth_session_service.revoked == []


@pytest.mark.parametrize("return_to", ["https://evil.test/x", "//evil.test/x", "/%2f%2fevil.test", "/\\evil.test", "/%5cevil.test", "/safe\nSet-Cookie:x"])
def test_unsafe_return_targets_fall_back_to_root(auth_asgi, return_to):
    app, _, _ = _app(auth_asgi, outcome=LoginOutcome.SUCCESS)
    status, headers, _ = _request(app, "POST", form=_valid_form(return_to=return_to), headers=_valid_headers())
    assert status == 303 and dict(headers)["location"] == "/"


def test_loopback_http_cookie_exception_and_nonloopback_http_rejection(auth_asgi):
    app, _, _ = _app(auth_asgi, origins=("https://music.test",))
    get_status, get_headers, _ = _request(app, "GET", scheme="http", client="127.0.0.1", host="localhost")
    assert get_status == 200 and "Secure" in _set_cookies(get_headers)[0]

    app, _, _ = _app(auth_asgi, outcome=LoginOutcome.SUCCESS, origins=("https://music.test",))
    post_status, post_headers, _ = _request(
        app,
        "POST",
        form=_valid_form(),
        headers=_valid_headers(origin="http://localhost"),
        scheme="http",
        client="127.0.0.1",
        host="localhost",
    )
    assert post_status == 303
    assert "Secure" in next(value for value in _set_cookies(post_headers) if value.startswith(SESSION_COOKIE))

    app, _, login = _app(auth_asgi, origins=("https://music.test",))
    status, _, _ = _request(app, "POST", form=_valid_form(), headers=_valid_headers(origin="http://music.test"), scheme="http", client="203.0.113.8")
    assert status == 400 and login.calls == []


@pytest.mark.parametrize(
    ("client", "host"),
    [("127.0.0.1", "localhost:5003"), ("127.0.0.1", "127.0.0.1:5003"), ("::1", "[::1]:5003")],
)
def test_direct_loopback_login_with_trusted_proxy_configuration(auth_asgi, client, host):
    app, preauth, login = _app(
        auth_asgi, outcome=LoginOutcome.SUCCESS, proxies=("127.0.0.0/8", "::1/128")
    )
    status, headers, _ = _request(app, "GET", scheme="http", client=client, host=host)
    assert status == 200
    assert all("Secure" in cookie for cookie in _set_cookies(headers))

    status, headers, _ = _request(
        app, "POST", form=_valid_form(),
        headers=_valid_headers(origin=f"http://{host}"),
        scheme="http", client=client, host=host,
    )
    assert status == 303
    assert preauth.consumed == [CSRF]
    assert login.calls[0]["source_class"] == "loopback"
    assert login.calls[0]["source_key"] == client
    cookies = _set_cookies(headers)
    assert any(cookie.startswith(SESSION_COOKIE + "=" + SESSION) for cookie in cookies)
    assert all("Secure" in cookie for cookie in cookies)


@pytest.mark.parametrize("forwarding", [
    {"forwarded": "for=203.0.113.9;proto=http"},
    {"forwarded": ""},
    {"x-forwarded-for": "203.0.113.9"},
    {"x-forwarded-for": ""},
    {"x-forwarded-host": "localhost:5003"},
    {"x-forwarded-proto": "http"},
    {"x-forwarded-proto": ""},
    {"x-forwarded-port": "5003"},
])
def test_forwarded_http_cannot_claim_direct_loopback_login(auth_asgi, forwarding):
    app, preauth, login = _app(auth_asgi, proxies=("127.0.0.0/8",))
    for method in ("GET", "POST"):
        status, _, _ = _request(
            app, method, form=_valid_form() if method == "POST" else None,
            headers={**_valid_headers(origin="http://localhost:5003"), **forwarding},
            scheme="http", host="localhost:5003",
        )
        assert status == 400
    assert preauth.consumed == []
    assert login.calls == []


@pytest.mark.parametrize("origin", ["http://localhost:5004", "http://127.0.0.1:5003", "https://evil.test"])
def test_direct_loopback_login_rejects_cross_origin_with_trusted_proxy_configuration(auth_asgi, origin):
    app, preauth, login = _app(auth_asgi, proxies=("127.0.0.0/8",))
    status, _, _ = _request(
        app, "POST", form=_valid_form(), headers=_valid_headers(origin=origin),
        scheme="http", host="localhost:5003",
    )
    assert status == 400
    assert preauth.consumed == []
    assert login.calls == []


@pytest.mark.parametrize("forwarding", [{}, {"x-forwarded-proto": "http"}])
def test_public_http_login_remains_rejected_with_trusted_loopback_proxy(auth_asgi, forwarding):
    app, preauth, login = _app(auth_asgi, proxies=("127.0.0.0/8",))
    status, _, _ = _request(
        app, "POST", form=_valid_form(),
        headers={**_valid_headers(origin="http://music.test"), **forwarding},
        scheme="http", host="music.test",
    )
    assert status == 400
    assert preauth.consumed == []
    assert login.calls == []


def test_forwarded_https_cannot_claim_direct_loopback_origin(auth_asgi):
    app, preauth, login = _app(auth_asgi, proxies=("127.0.0.0/8",))
    status, _, _ = _request(
        app, "POST", form=_valid_form(),
        headers={**_valid_headers(origin="http://localhost:5003"), "x-forwarded-proto": "https"},
        scheme="http", host="localhost:5003",
    )
    assert status == 400
    assert preauth.consumed == []
    assert login.calls == []


def test_remote_peer_cannot_claim_direct_loopback_login(auth_asgi):
    app, preauth, login = _app(auth_asgi, proxies=("127.0.0.0/8",))
    status, _, _ = _request(
        app, "POST", form=_valid_form(),
        headers=_valid_headers(origin="http://localhost:5003"),
        scheme="http", host="localhost:5003", client="203.0.113.9",
    )
    assert status == 400
    assert preauth.consumed == []
    assert login.calls == []


def test_trusted_proxy_https_controls_secure_cookie_and_forwarded_source(auth_asgi):
    app, _, login = _app(
        auth_asgi,
        outcome=LoginOutcome.SUCCESS,
        proxies=("127.0.0.0/8",),
    )
    headers = _valid_headers(
        **{"x-forwarded-proto": "https", "x-forwarded-for": "203.0.113.9"}
    )
    status, response_headers, _ = _request(
        app,
        "POST",
        form=_valid_form(),
        headers=headers,
        scheme="http",
        client="127.0.0.1",
    )
    assert status == 303
    session_cookie = next(
        value
        for value in _set_cookies(response_headers)
        if value.startswith(SESSION_COOKIE + "=" + SESSION)
    )
    assert "Secure" in session_cookie
    assert login.calls[0]["source_key"] == "203.0.113.9"
    assert login.calls[0]["source_class"] == "trusted_proxy"


def test_trusted_proxy_selects_nearest_untrusted_forwarded_hop(auth_asgi):
    app, _, login = _app(
        auth_asgi,
        outcome=LoginOutcome.SUCCESS,
        proxies=("127.0.0.0/8", "10.0.0.0/8"),
    )
    headers = _valid_headers(
        **{
            "x-forwarded-proto": "https",
            "x-forwarded-for": "192.0.2.44, 198.51.100.7, 10.1.2.3",
        }
    )

    status, _, _ = _request(
        app,
        "POST",
        form=_valid_form(),
        headers=headers,
        scheme="http",
        client="127.0.0.1",
    )

    assert status == 303
    assert login.calls[0]["source_key"] == "198.51.100.7"
    assert login.calls[0]["source_class"] == "trusted_proxy"


def test_invitation_handoff_is_static_token_free_and_does_not_resolve_authority(auth_asgi):
    app, _, _ = _app(auth_asgi)

    class UnusedLifecycle:
        def __getattr__(self, _name):
            raise AssertionError("The handoff must not call a lifecycle service")

    app.state.invitation_lifecycle_service = UnusedLifecycle()
    status, headers, body = _request(app, "GET", path="/accept-invitation/continue",
        query="token=" + INVITATION_RAW,
        headers={"cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}"})
    assert status == 200
    assert dict(headers)["cache-control"] == "no-store, max-age=0"
    assert dict(headers)["referrer-policy"] == "no-referrer"
    assert _set_cookies(headers) == []
    assert b'http-equiv="refresh" content="0;url=/accept-invitation"' in body
    assert b'<a href="/accept-invitation">' in body
    assert b"<script" not in body
    assert INVITATION_RAW.encode() not in body and INVITATION_TRANSACTION.encode() not in body


def test_invitation_handoff_without_cookie_terminates_at_normal_invalid_form(auth_asgi):
    app, _, _ = _app(auth_asgi)
    app.state.invitation_lifecycle_service = FakeInvitationLifecycle()
    status, _, _ = _request(app, "GET", path="/accept-invitation/continue")
    assert status == 200
    status, headers, body = _request(app, "GET", path="/accept-invitation")
    assert status == 400 and "location" not in dict(headers)
    assert b'http-equiv="refresh"' not in body
    assert b'name="new_password"' not in body


# Sign-out clears the player: the account's last-played song and place go, never a live claim (the claims
# service keeps those), and the sign-out itself never fails for it.
def test_sign_out_forgets_the_last_played_record_and_never_fails_for_it(auth_asgi, monkeypatch):
    import asyncio

    forgotten = []

    class Claims:
        def __init__(self, config):
            self.config = config

        def forget_last_played(self, actor):
            if actor == "unreachable":
                raise RuntimeError("database unavailable")
            forgotten.append((actor, self.config["ALBUM_HAVEN_APP_DATABASE_URL"]))

    monkeypatch.setattr(auth_asgi, "PostgresPlaybackClaims", Claims)

    def request(actor):
        return SimpleNamespace(state=SimpleNamespace(current_actor=actor),
                               app=SimpleNamespace(state=SimpleNamespace(config={"ALBUM_HAVEN_APP_DATABASE_URL": "db"})))

    asyncio.run(auth_asgi._forget_last_played(request("owner"), {}))
    asyncio.run(auth_asgi._forget_last_played(request("unreachable"), {}))
    asyncio.run(auth_asgi._forget_last_played(SimpleNamespace(state=SimpleNamespace(), app=None), {}))

    assert forgotten == [("owner", "db")]


def test_every_sign_in_asset_carries_the_live_token_and_is_cached_until_the_next_deploy(auth_asgi, asgi_app):
    from pathlib import Path
    from urllib.parse import parse_qsl, urlsplit

    from music_app.services.runtime_asset_versions import runtime_asset_version_cache
    from tests.py.asgi_testing import run_asgi_request

    app, _, _ = _app(auth_asgi)
    status, _, body = _request(app, "GET")
    live = runtime_asset_version_cache.get(Path(auth_asgi.__file__).resolve().parents[1] / "static")
    assets = [urlsplit(url) for url in re.findall(r'(?:href|src)="(/static/[^"]*)"', body.decode())]

    assert status == 200
    assert live != "missing" and not live.startswith("rebuild-")
    assert app.state.runtime_asset_version == live
    assert sorted(asset.path for asset in assets) == [
        "/static/css/button-component.css",
        "/static/css/login.css",
        "/static/css/runtime/alert-components.css",
        "/static/css/scrollbar.css",
        "/static/css/startup-progress.css",
        "/static/images/album-haven-cloud-vinyl.png",
        "/static/js/login.js",
        "/static/js/startup-progress.js",
    ]
    assert asgi_app.state.runtime_asset_version == live
    for asset in assets:
        assert parse_qsl(asset.query, keep_blank_values=True) == [("v", live)], asset.path
        asset_status, headers, _ = run_asgi_request(asgi_app, "GET", asset.path, query={"v": live})
        assert asset_status == 200, asset.path
        assert headers["cache-control"] == "public, max-age=31536000, immutable", asset.path


SCREENING_UNAVAILABLE = "Password screening is temporarily unavailable, so the password was not saved. Try the same password again in a moment."


def test_invitation_screening_unavailable_says_so_and_keeps_the_form(auth_asgi):
    """FTC-PATH-VIS-002: a screening timeout told the user to choose a different password; the password was fine."""
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeInvitationLifecycle()
    lifecycle.screening_unavailable = True
    app.state.invitation_lifecycle_service = lifecycle
    csrf = issue_invitation_csrf(INVITATION_TRANSACTION, app.state.auth_policy_config)

    status, headers, body = _request(
        app, "POST", path="/accept-invitation",
        headers={"origin": "https://music.test", "cookie": f"{INVITATION_COOKIE}={INVITATION_TRANSACTION}"},
        form={"new_password": "Phase Seven Recipient Passphrase 2026!",
              "confirm_password": "Phase Seven Recipient Passphrase 2026!", "csrf_token": csrf},
    )

    rendered = body.decode()
    assert status == 503
    assert SCREENING_UNAVAILABLE in rendered and "Choose a different password" not in rendered
    assert 'data-on-page-alert="warning"' in rendered
    assert 'action="/accept-invitation"' in rendered
    assert "private screening detail" not in rendered
    assert not any("Max-Age=0" in value for value in _set_cookies(headers))
    assert dict(headers)["cache-control"] == "no-store, max-age=0"


def test_reset_screening_unavailable_says_so_and_keeps_the_form(auth_asgi):
    app, _, _ = _app(auth_asgi)
    lifecycle = FakeResetLifecycle()
    lifecycle.screening_unavailable = True
    app.state.password_reset_lifecycle_service = lifecycle
    csrf = issue_reset_csrf(RESET_TRANSACTION, app.state.auth_policy_config)

    status, _headers, body = _request(
        app, "POST", path="/reset-password",
        form={"new_password": "a private replacement password",
              "confirm_password": "a private replacement password", "csrf_token": csrf},
        headers={"origin": "https://music.test", "cookie": f"__Host-album_haven_reset={RESET_TRANSACTION}"},
    )

    rendered = body.decode()
    assert status == 503
    assert SCREENING_UNAVAILABLE in rendered and "Choose a different password" not in rendered
    assert 'data-on-page-alert="warning"' in rendered
    assert 'action="/reset-password"' in rendered


def test_a_sign_in_shows_the_browsers_device_mark_and_leaves_a_new_one(auth_asgi):
    from music_app.services.sign_in_devices import KNOWN_DEVICE_COOKIE, known_device_mark

    app, _, login = _app(auth_asgi, outcome=LoginOutcome.SUCCESS)

    _status, headers, _body = _request(app, "POST", form=_valid_form(), headers=_valid_headers(
        cookie=f"{CSRF_COOKIE}={CSRF}; {KNOWN_DEVICE_COOKIE}=earlier"))

    assert login.calls[0]["known_device"] == "earlier"
    cookie = next(value for value in _set_cookies(headers) if value.startswith(KNOWN_DEVICE_COOKIE + "="))
    assert known_device_mark("rendref", app.state.auth_policy_config) in cookie
    assert all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=31536000"))


class FakeTwoStep:
    def __init__(self, result=None, waiting_for="app"):
        self.result = result
        self._waiting_for = waiting_for
        self.calls = []

    def waiting_for(self, pending_token):
        return self._waiting_for if pending_token == "waiting" else None

    def finish_sign_in(self, pending_token, code, **kwargs):
        self.calls.append((pending_token, code, kwargs))
        return self.result


PENDING_COOKIE = "__Host-album_haven_sign_in"
TRUSTED_COOKIE = "__Host-album_haven_trusted_device"


def _post_code(app, *, cookie=f"{CSRF_COOKIE}={CSRF}; {PENDING_COOKIE}=waiting", origin="https://music.test", **fields):
    return _request(app, "POST", path="/login/code",
                    form={"code": "481 920", "csrf_token": CSRF, "return_to": "/albums?view=all", **fields},
                    headers={"origin": origin, "cookie": cookie})


@pytest.mark.parametrize("json_reply", [True, False])
def test_a_correct_password_with_two_step_sign_in_opens_the_code_page_and_no_session(auth_asgi, json_reply):
    app, _, login = _app(auth_asgi)
    login.authenticate = lambda **kwargs: login.calls.append(kwargs) or LoginResult(
        LoginOutcome.CODE_NEEDED, pending_token="waiting-token")
    headers = _valid_headers(cookie=f"{CSRF_COOKIE}={CSRF}; {TRUSTED_COOKIE}=trusted")
    if json_reply:
        headers["accept"] = "application/json"

    status, reply, body = _request(app, "POST", form={**_valid_form(), "return_to": "/albums?view=all"}, headers=headers)

    address = json.loads(body)["redirect"] if json_reply else dict(reply)["location"]
    assert status == (200 if json_reply else 303)
    assert address == "/login?step=code&return_to=%2Falbums%3Fview%3Dall"
    assert login.calls[0]["trusted_device"] == "trusted"
    (cookie,) = _set_cookies(reply)
    assert cookie.startswith(f"{PENDING_COOKIE}=waiting-token;")
    assert all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=300"))


def test_the_code_page_is_shown_only_to_a_browser_that_gave_a_correct_password(auth_asgi):
    app, _, _ = _app(auth_asgi)
    app.state.two_step_service = FakeTwoStep()
    shown = {}
    for name, cookie, query in (("waiting", f"{PENDING_COOKIE}=waiting", "step=code&wrong=1"),
                                ("recovery", f"{PENDING_COOKIE}=waiting", "step=code&recovery=1"),
                                ("ended", f"{PENDING_COOKIE}=long-over", "step=code"),
                                ("stranger", "", "step=code")):
        app.state.auth_preauth_service = FakePreAuth()
        _status, _headers, body = _request(app, "GET", query=query, headers={"cookie": cookie})
        shown[name] = body.decode()

    assert "Enter your code" in shown["waiting"] and 'action="/login/code"' in shown["waiting"]
    assert "Enter a recovery code" in shown["recovery"] and 'name="recovery" value="1"' in shown["recovery"]
    assert all('action="/login"' in shown[name] and "Enter your code" not in shown[name] for name in ("ended", "stranger"))
    assert not any("passkey" in page for page in shown.values()), "this server has no key to keep a second step with"


def test_an_accepted_code_starts_the_session_and_can_remember_the_browser(auth_asgi):
    from datetime import datetime, timedelta, timezone
    from music_app.services.two_step_sign_in_postgres import SecondStepOutcome, SecondStepResult

    app, _, _ = _app(auth_asgi)
    now = datetime.now(timezone.utc)
    two_step = app.state.two_step_service = FakeTwoStep(SecondStepResult(
        SecondStepOutcome.SUCCESS, "rendref",
        IssuedBrowserSession(SESSION, 8, 41, now, now + timedelta(days=1), now + timedelta(days=7)), "remembered"))

    status, headers, _body = _post_code(app, remember="1")

    assert status == 303 and dict(headers)["location"] == "/albums?view=all"
    pending, code, options = two_step.calls[0]
    assert (pending, code, options["remember"]) == ("waiting", "481 920", True)
    cookies = {value.split("=", 1)[0]: value for value in _set_cookies(headers)}
    assert f"{SESSION_COOKIE}={SESSION};" in cookies[SESSION_COOKIE] and "Max-Age=604800" in cookies[SESSION_COOKIE]
    assert "=remembered;" in cookies[TRUSTED_COOKIE] and "Max-Age=2592000" in cookies[TRUSTED_COOKIE]
    assert "HttpOnly" in cookies[TRUSTED_COOKIE] and "Secure" in cookies[TRUSTED_COOKIE]
    assert "Max-Age=0" in cookies[PENDING_COOKIE]


@pytest.mark.parametrize(("outcome", "address"), [
    ("WRONG_CODE", "/login?step=code&return_to=%2Falbums%3Fview%3Dall&wrong=1"),
    ("ENDED", "/login?expired=1&return_to=%2Falbums%3Fview%3Dall"),
])
def test_a_refused_code_starts_no_session(auth_asgi, outcome, address):
    from music_app.services.two_step_sign_in_postgres import SecondStepOutcome, SecondStepResult

    app, _, _ = _app(auth_asgi)
    app.state.two_step_service = FakeTwoStep(SecondStepResult(SecondStepOutcome[outcome]))

    status, headers, _body = _post_code(app)

    assert status == 303 and dict(headers)["location"] == address
    assert not any(value.startswith((SESSION_COOKIE, TRUSTED_COOKIE)) for value in _set_cookies(headers))


def test_a_code_from_another_site_or_with_a_used_page_token_is_never_checked(auth_asgi):
    app, preauth, _ = _app(auth_asgi)
    two_step = app.state.two_step_service = FakeTwoStep()

    assert _post_code(app, origin="https://elsewhere.test")[0] == 400
    preauth.consume_result = False
    status, headers, _body = _post_code(app)

    assert status == 303 and "expired=1" in dict(headers)["location"]
    assert two_step.calls == []
