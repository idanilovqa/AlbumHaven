import asyncio
from datetime import datetime, timezone
import json
import re
from types import SimpleNamespace
from urllib.parse import urlencode

from fastapi import FastAPI
import pytest

from music_app.services.auth_profile_password_postgres import (
    ProfileAccountView,
    ProfilePasswordOutcome,
    ProfileSessionView,
)
from music_app.services.auth_session_csrf import issue_session_csrf
from music_app.services.auth_tokens import issue_opaque_token
from music_app.services.current_actor import ActorState, CurrentActor
from tests.py.asgi_testing import run_asgi_request


NOW = datetime(2026, 8, 31, 21, 0, tzinfo=timezone.utc)


class Service:
    def __init__(self):
        self.profile_calls = []
        self.password_calls = []
        self.dismiss_calls = []
        self.ended = []

    def end_session(self, **kwargs):
        self.ended.append(kwargs)

    def load_profile(self, **kwargs):
        self.profile_calls.append(kwargs)
        return ProfileAccountView(
            username="member.one",
            administrator_set_suggestion=True,
            sessions=(
                ProfileSessionView(11, "Windows browser", NOW, True),
                ProfileSessionView(12, "Android", NOW, False),
            ),
        )

    def change_password(self, **kwargs):
        self.password_calls.append(kwargs)
        if getattr(self, "screening_unavailable", False):
            from music_app.services.auth_passwords import PasswordScreeningUnavailable
            raise PasswordScreeningUnavailable("private screening detail", reason="screening-error")
        return ProfilePasswordOutcome.SUCCESS

    def dismiss_suggestion(self, **kwargs):
        self.dismiss_calls.append(kwargs)
        return True


def _app(*, is_bootstrap_owner=False, password_min=8):
    from music_app.routes.account_asgi import router

    app = FastAPI()
    service = Service()
    app.state.profile_password_service = service
    app.state.two_step_service = TwoStep()
    app.state.runtime_asset_version = "account-runtime-digest"
    app.state.auth_policy_config = {
        "hmac": {"secret": "s" * 48, "key_version": 1},
        "trusted_origins": ["https://music.test"],
        "password": {"min_codepoints": password_min, "max_codepoints": 256, "max_utf8_bytes": 1024},
    }

    @app.middleware("http")
    async def actor(request, call_next):
        request.state.current_actor = CurrentActor(
            state=ActorState.ACTIVE,
            account_id=41,
            session_id=11,
            username_display="member.one",
            is_bootstrap_owner=is_bootstrap_owner,
        )
        return await call_next(request)

    app.include_router(router)
    return app, service


def _session():
    return issue_opaque_token(random_bytes=lambda count: bytes(range(count))).raw


async def _request_async(app, method, path, *, session, data=None, origin="https://music.test"):
    body = urlencode(data or {}).encode("utf-8")
    headers = [(b"host", b"music.test"), (b"cookie", f"__Host-album_haven_session={session}".encode("ascii"))]
    if method == "POST":
        headers.extend((
            (b"content-type", b"application/x-www-form-urlencoded"),
            (b"content-length", str(len(body)).encode("ascii")),
            (b"origin", origin.encode("ascii")),
        ))
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("music.test", 443),
        },
        receive,
        send,
    )
    start = next(item for item in messages if item["type"] == "http.response.start")
    response_headers = {
        key.decode("latin-1"): value.decode("latin-1")
        for key, value in start["headers"]
    }
    response_body = b"".join(
        item.get("body", b"") for item in messages if item["type"] == "http.response.body"
    )
    return start["status"], response_headers, response_body.decode("utf-8")


def _request(app, method, path, *, session, data=None, origin="https://music.test"):
    return asyncio.run(_request_async(app, method, path, session=session, data=data, origin=origin))


def test_account_page_renders_approved_security_profile_without_cacheable_secrets():
    app, _service = _app()
    session = _session()

    status, headers, body = _request(app, "GET", "/account", session=session)

    assert status == 200
    assert headers["cache-control"] == "no-store, max-age=0"
    assert "Password &amp; security" in body
    assert "member.one" in body
    assert "Make this password your own" in body
    assert "Windows browser" in body
    assert 'action="/logout"' in body
    assert "Sign Out" in body
    assert 'href="/admin/server"' not in body
    assert session not in body
    assert body.count('minlength="15"') == 2 and "At least 15 characters.</small>" in body


def test_bootstrap_owner_sees_server_settings_navigation():
    app, _service = _app(is_bootstrap_owner=True)

    status, _headers, body = _request(
        app, "GET", "/account", session=_session()
    )

    assert status == 200
    assert 'href="/admin/server"' in body
    assert "Server" in body
    assert '/static/js/account.js?v=account-runtime-digest' in body
    assert '/static/js/settings-navigation.js?v=account-runtime-digest' in body


def test_account_password_form_minimum_length_comes_from_password_policy():
    from music_app.services.two_step_sign_in_postgres import TwoStepOverview

    app, _service = _app(password_min=13)
    app.state.auth_policy_config |= {"ALBUM_HAVEN_SECRETS_KEY": "k" * 40, "public_base_url": "https://music.test"}
    for overview, minimum in ((TwoStepOverview(True), 15), (TwoStepOverview(True, NOW, 8), 13)):
        app.state.two_step_service = TwoStep(overview)
        status, _headers, body = _request(app, "GET", "/account", session=_session())
        assert status == 200
        assert body.count(f'minlength="{minimum}"') == 2
        assert "At least 15 characters, or 13 with two-step sign-in on." in body


def test_my_account_navigation_keeps_personal_password_and_connected_devices():
    app, service = _app()

    status, _headers, body = _request(app, "GET", "/account", session=_session())

    assert status == 200
    assert re.search(r'href="/account"[^>]*aria-current="page"[^>]*>.*My account</span></a>', body)
    assert len(re.findall(r'\bdata-settings-nav(?=\s|>)', body)) == 1
    assert body.count('data-settings-host') == 1
    assert body.count('src="/static/js/settings-navigation.js?v=account-runtime-digest"') == 1
    assert "member.one" in body
    assert 'action="/account/password"' in body
    assert "Active sessions" in body
    assert "Windows browser" in body
    assert "Android" in body
    assert service.profile_calls == [{"account_id": 41, "current_session_id": 11}]
    assert 'href="/admin/members"' not in body


def test_my_account_navigation_offers_users_to_authorized_owner():
    app, service = _app(is_bootstrap_owner=True)

    status, _headers, body = _request(app, "GET", "/account", session=_session())

    assert status == 200
    assert re.search(r'href="/admin/members"[^>]*>.*Users</span></a>', body)
    assert service.profile_calls == [{"account_id": 41, "current_session_id": 11}]


def test_account_password_form_requires_session_csrf_and_never_echoes_passwords():
    app, service = _app()
    session = _session()
    csrf = issue_session_csrf(session, app.state.auth_policy_config)
    payload = {
        "current_password": "current secret",
        "new_password": "new private passphrase",
        "confirm_password": "new private passphrase",
        "csrf_token": csrf,
    }

    status, headers, body = _request(
        app, "POST", "/account/password", session=session, data=payload
    )

    assert status == 303
    assert headers["location"] == "/account?changed=1"
    assert service.password_calls[0]["current_password"] == payload["current_password"]
    assert payload["current_password"] not in body
    assert payload["new_password"] not in body


def test_account_suggestion_dismissal_is_a_separate_csrf_protected_action():
    app, service = _app()
    session = _session()
    csrf = issue_session_csrf(session, app.state.auth_policy_config)

    status, headers, _body = _request(
        app,
        "POST",
        "/account/password-suggestion/dismiss",
        session=session,
        data={"csrf_token": csrf},
    )

    assert status == 303
    assert headers["location"] == "/account"
    assert service.dismiss_calls[0]["account_id"] == 41


@pytest.mark.parametrize("path", ["/account/password", "/account/password-suggestion/dismiss", "/account/sessions/end"])
@pytest.mark.parametrize("failure", ["missing", "invalid", "other-session", "foreign-origin"])
def test_account_forms_reject_invalid_csrf_or_origin_without_mutation(path, failure):
    app, service = _app()
    session = _session()
    token = issue_session_csrf(session, app.state.auth_policy_config)
    if failure == "invalid":
        token = "invalid"
    elif failure == "other-session":
        other_session = issue_opaque_token(random_bytes=lambda count: bytes([7]) * count).raw
        token = issue_session_csrf(other_session, app.state.auth_policy_config)
    payload = {"csrf_token": token}
    if path == "/account/password":
        payload.update(current_password="current secret", new_password="new private passphrase",
                       confirm_password="new private passphrase")
    if path == "/account/sessions/end":
        payload["session_id"] = "12"
    if failure == "missing":
        payload.pop("csrf_token")
    status, _headers, _body = _request(
        app, "POST", path, session=session, data=payload,
        origin="https://external.test" if failure == "foreign-origin" else "https://music.test",
    )
    assert status == 400
    assert service.password_calls == []
    assert service.dismiss_calls == []
    assert service.ended == []


def test_each_other_device_has_its_own_sign_out_button():
    app, service = _app()
    session = _session()

    _status, _headers, body = _request(app, "GET", "/account", session=session)
    status, headers, _body = _request(app, "POST", "/account/sessions/end", session=session, data={
        "csrf_token": issue_session_csrf(session, app.state.auth_policy_config), "session_id": "12"})

    assert body.count('action="/account/sessions/end"') == 1, "never for the device in use"
    assert 'name="session_id" value="12"' in body and 'aria-label="Sign out Android"' in body
    assert (status, headers["location"]) == (303, "/account#active-sessions")
    assert [(call["account_id"], call["current_session_id"], call["session_id"]) for call in service.ended] == [(41, 11, 12)]


def test_account_password_confirmation_mismatch_never_reaches_mutation():
    app, service = _app()
    session = _session()
    status, _headers, _body = _request(app, "POST", "/account/password", session=session, data={
        "csrf_token": issue_session_csrf(session, app.state.auth_policy_config),
        "current_password": "current secret", "new_password": "new private passphrase",
        "confirm_password": "different private passphrase",
    })
    assert status == 400
    assert service.password_calls == []


def test_server_settings_offers_the_library_watcher_recovery_switch_to_the_owner():
    from music_app.routes.admin_asgi import router as admin_router

    app, _service = _app(is_bootstrap_owner=True)
    app.include_router(admin_router)
    app.state.config = {"ALBUM_HAVEN_DEPLOYMENT_MODE": "self_hosted"}

    status, _headers, body = _request(app, "GET", "/admin/server", session=_session())

    assert status == 200
    assert "Library watcher" in body
    assert 'data-watch-recovery-switch' in body
    assert "Restart the library watcher if it stops, and restart the server if the watcher can&#39;t be restarted." in body
    # Both Server sections open with the shared Settings section heading and its divider line.
    for title_id, title in (("album-previews-title", "Album previews"), ("library-watcher-title", "Library watcher")):
        assert (
            f'<h2 class="utility-section-heading" id="{title_id}"><span class="utility-detail-section-title">{title}'
            '</span><span class="gallery-divider__line" aria-hidden="true"></span></h2>'
        ) in body


def test_account_password_screening_unavailable_says_so_instead_of_rejecting_the_password():
    app, service = _app()
    service.screening_unavailable = True
    session = _session()
    csrf = issue_session_csrf(session, app.state.auth_policy_config)

    status, _headers, body = _request(app, "POST", "/account/password", session=session, data={
        "current_password": "current secret", "new_password": "new private passphrase",
        "confirm_password": "new private passphrase", "csrf_token": csrf,
    })

    assert status == 503
    assert ("Password screening is temporarily unavailable, so the password was not saved. "
            "Try the same password again in a moment.") in body
    assert "Choose a long, unique password" not in body
    assert 'data-on-page-alert="warning"' in body
    assert "private screening detail" not in body and "new private passphrase" not in body


@pytest.mark.parametrize(("outcome", "status", "answer"), [
    ("SUCCESS", 200, {"confirmed": True}),
    ("INVALID", 403, {"detail": "The password was not accepted."}),
    ("STALE", 409, {"detail": "Your sign-in changed. Sign in again."}),
])
def test_a_signed_in_person_confirms_it_is_them_with_their_own_password(outcome, status, answer):
    from music_app.services.identity_confirmation_postgres import IdentityConfirmationOutcome

    app, _service = _app()
    calls = []

    def confirm(**kwargs):
        calls.append(kwargs)
        return IdentityConfirmationOutcome[outcome]

    app.state.identity_confirmation_service = SimpleNamespace(confirm=confirm)
    response = run_asgi_request(app, "POST", "/account/confirm-identity", json_body={"password": "fixture password"})

    assert (response[0], json.loads(response[2])) == (status, answer)
    assert (calls[0]["account_id"], calls[0]["session_id"], calls[0]["password"]) == (41, 11, "fixture password")
    assert run_asgi_request(app, "POST", "/account/confirm-identity", json_body={"password": 1})[0] == 400
    assert len(calls) == 1


class TwoStep:
    def __init__(self, overview=None, change=None):
        from music_app.services.two_step_sign_in_postgres import TwoStepOverview
        self.shown = overview or TwoStepOverview(False)
        self.change = change
        self.calls = []

    def overview(self, account_id):
        return self.shown

    def begin_setup(self, **fields):
        self.calls.append(fields)
        return "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"

    def finish_setup(self, **fields):
        self.calls.append(fields)
        if isinstance(self.change, Exception):
            raise self.change
        return self.change


@pytest.mark.parametrize(("overview", "shown", "absent"), [
    ((False,), [], ["Two-step sign-in"]),
    ((True,), ["Two-step sign-in", "Set up", "data-two-step-error"], ["Turn off", "Recovery codes"]),
    ((True, NOW, 8), ["Added Aug 31, 2026", "Replace", "Turn off", "8 of 10 left"], ["Set up"]),
    ((False, NOW, 8), ["Turn off"], []),
])
def test_the_account_page_offers_two_step_sign_in_when_the_server_can_keep_its_key(overview, shown, absent):
    from music_app.services.two_step_sign_in_postgres import TwoStepOverview

    app, _service = _app()
    app.state.two_step_service = TwoStep(TwoStepOverview(*overview))

    status, _headers, body = _request(app, "GET", "/account", session=_session())

    assert status == 200
    assert all(text in body for text in shown) and not any(text in body for text in absent)


def test_setting_up_shows_a_picture_and_its_key_that_nothing_keeps():
    app, _service = _app()
    app.state.two_step_service = TwoStep()

    status, headers, body = _request(app, "POST", "/account/authenticator/begin", session=_session())

    answer = json.loads(body)
    assert status == 200 and headers["cache-control"] == "no-store"
    assert answer["key"].startswith("JBSW") and answer["picture"].startswith("data:image/svg+xml")


def _finish(app, body):
    return run_asgi_request(app, "POST", "/account/authenticator/finish", body=json.dumps(body).encode(),
                            headers={"content-type": "application/json", "origin": "https://music.test",
                                     "cookie": f"__Host-album_haven_session={_session()}"})


def test_turning_it_on_gives_the_browser_its_new_session_and_the_codes_once():
    from datetime import timedelta
    from music_app.services.two_step_sign_in_postgres import FactorChange

    app, _service = _app()
    renewed = issue_opaque_token().raw
    two_step = app.state.two_step_service = TwoStep(change=FactorChange(
        renewed, datetime.now(timezone.utc) + timedelta(hours=1), ["ABCD-EFGH"]))

    status, headers, body = _finish(app, {"code": "481920"})

    assert status == 200 and json.loads(body) == {"recovery_codes": ["ABCD-EFGH"]}
    assert two_step.calls[0]["code"] == "481920" and two_step.calls[0]["session_id"] == 11
    # The token readable by the page belongs to the renewed session; that session's own cookie is beside it.
    from music_app.services.auth_session_csrf import matches_session_csrf
    token = re.search(r"__Host-album_haven_csrf=([^;]+)", headers["set-cookie"]).group(1)
    assert matches_session_csrf(renewed, token, app.state.auth_policy_config)


def test_a_wrong_code_or_a_missing_confirmation_changes_nothing():
    from music_app.services.identity_confirmation import IdentityConfirmationRequired

    app, _service = _app()
    app.state.two_step_service = TwoStep(change=None)
    assert _finish(app, {"code": "000000"})[0] == 400
    assert _finish(app, {"code": "000000", "more": 1})[0] == 400
    app.state.two_step_service = TwoStep(change=IdentityConfirmationRequired("again"))
    status, _headers, body = _finish(app, {"code": "481920"})
    assert status == 403 and json.loads(body)["confirm_identity"] is True


def test_an_administrator_is_told_why_the_last_second_step_stays():
    from music_app.services.two_step_sign_in_postgres import SecondStepRequired

    app, _service = _app()
    app.state.two_step_service = TwoStep(change=SecondStepRequired())
    status, _headers, body = _finish(app, {"code": "123456"})
    assert status == 409 and "Administrator accounts need two-step sign-in" in json.loads(body)["detail"]
