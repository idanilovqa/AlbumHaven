"""Passkeys over the web routes: where they are offered, and what a browser may send."""

from datetime import datetime, timedelta, timezone
import json
import re

import pytest

from music_app.services.auth_session_csrf import matches_session_csrf
from music_app.services.auth_sessions_postgres import IssuedBrowserSession
from music_app.services.auth_tokens import issue_opaque_token
from music_app.services.android_artifact_access import app_origins
from music_app.services.passkeys_postgres import (
    PasskeySignIn, PasskeySite, PostgresPasskeyService, TooManyPasskeys, passkey_site,
)
from music_app.services.two_step_sign_in_postgres import FactorChange, Passkey, TwoStepOverview
from tests.py import test_account_asgi as account, test_auth_asgi as sign_in
from tests.py.test_auth_asgi import auth_asgi  # noqa: F401

NOW = datetime(2026, 8, 31, 12, tzinfo=timezone.utc)
PASSKEY = Passkey(7, "Windows Hello", NOW, None)


class Passkeys:
    def __init__(self, answer=None):
        self.answer, self.calls = answer, []

    def __getattr__(self, name):
        def call(*args, **fields):
            self.calls.append((name, args, fields))
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        return call


def _offer(app, *, address="https://music.test"):
    app.state.auth_policy_config = {
        **app.state.auth_policy_config, "ALBUM_HAVEN_SECRETS_KEY": "k" * 40, "public_base_url": address}


@pytest.mark.parametrize(("address", "site"), [
    ("https://music.test", PasskeySite("music.test", "https://music.test")),
    ("https://music.test:8443", PasskeySite("music.test", "https://music.test:8443")),
    ("https://192.0.2.7:5000", None), ("https://[2001:db8::7]", None), ("", None),
])
def test_a_passkey_belongs_to_a_host_name(address, site):
    assert passkey_site(address) == site


@pytest.mark.parametrize(("address", "offered"), [("https://music.test", True), ("https://192.0.2.7", False)])
def test_the_sign_in_page_offers_a_passkey_where_one_can_work(auth_asgi, address, offered):  # noqa: F811
    app, _, _ = sign_in._app(auth_asgi)
    _offer(app, address=address)
    page = sign_in._request(app, "GET")[2].decode()
    assert ('data-passkey-host="music.test" hidden' in page) is offered
    assert ("login-passkey.js" in page) is offered


@pytest.mark.parametrize(("waiting_for", "query", "shown", "absent"), [
    ("app", "step=code", ["Enter your code", 'data-passkey-host="music.test"', "for 30 days"], ["Use your passkey"]),
    ("passkey", "step=code", ["Use your passkey", "Use a recovery code", "data-without-passkeys"],
     ["Enter your code</h1>", 'name="remember"', ">Continue<"]),
    ("passkey", "step=code&recovery=1", ["Enter a recovery code", ">Continue<", "Use a passkey</a>"], ["Use a code from the app"]),
])
def test_the_code_page_asks_for_what_the_account_has(auth_asgi, waiting_for, query, shown, absent):  # noqa: F811
    app, _, _ = sign_in._app(auth_asgi)
    _offer(app)
    app.state.two_step_service = sign_in.FakeTwoStep(waiting_for=waiting_for)
    page = sign_in._request(app, "GET", query=query, headers={"cookie": f"{sign_in.PENDING_COOKIE}=waiting"})[2].decode()
    assert [text for text in shown if text not in page] == [] and [text for text in absent if text in page] == []


def _post_passkey(app, *, origin="https://music.test", accept="application/json", **fields):
    form = {"credential": '{"rawId":"AA"}', "csrf_token": sign_in.CSRF, "return_to": "/albums?view=all", **fields}
    return sign_in._request(app, "POST", path="/login/passkey", form=form, headers={
        "origin": origin, "accept": accept, "cookie": f"{sign_in.CSRF_COOKIE}={sign_in.CSRF}"})


def test_an_accepted_passkey_starts_the_session(auth_asgi):  # noqa: F811
    app, _, _ = sign_in._app(auth_asgi)
    _offer(app)
    now = datetime.now(timezone.utc)
    passkeys = app.state.passkey_service = Passkeys(PasskeySignIn("rendref", IssuedBrowserSession(
        sign_in.SESSION, 8, 41, now, now + timedelta(days=1), now + timedelta(days=7))))

    status, headers, body = _post_passkey(app)

    assert status == 200 and json.loads(body) == {"redirect": "/albums?view=all"}
    assert any(cookie.startswith(f"{sign_in.SESSION_COOKIE}={sign_in.SESSION}") for cookie in sign_in._set_cookies(headers))
    ((_name, (credential,), fields),) = passkeys.calls
    assert credential == {"rawId": "AA"} and fields["challenge"] == sign_in.CSRF.encode()
    assert fields["site"] == PasskeySite("music.test", "https://music.test")


def test_a_refused_passkey_gets_a_new_question_and_no_session(auth_asgi):  # noqa: F811
    app, _, _ = sign_in._app(auth_asgi)
    _offer(app)
    app.state.passkey_service = Passkeys()
    status, headers, body = _post_passkey(app)
    assert status == 401 and set(json.loads(body)) == {"csrf_token"}
    assert not any(sign_in.SESSION_COOKIE in cookie for cookie in sign_in._set_cookies(headers))


@pytest.mark.parametrize(("change", "status"), [
    ({"origin": "https://elsewhere.test"}, 400), ({"accept": "text/html"}, 400), ({"credential": "{"}, 400),
    ({"credential": "[" * 4000}, 400), ({"credential": "x" * 9000}, 400), ({"more": "1"}, 400),
    ({"csrf_token": "another-page"}, 400),
])
def test_what_no_sign_in_page_sends_never_reaches_the_passkeys(auth_asgi, change, status):  # noqa: F811
    app, _, _ = sign_in._app(auth_asgi)
    _offer(app)
    passkeys = app.state.passkey_service = Passkeys()
    assert _post_passkey(app, **change)[0] == status
    assert passkeys.calls == []


def test_without_the_servers_key_there_are_no_passkeys(auth_asgi):  # noqa: F811
    app, _, _ = sign_in._app(auth_asgi)
    assert _post_passkey(app)[0] == 400


@pytest.mark.parametrize(("overview", "shown", "absent"), [
    (TwoStepOverview(True), ["Add passkey", "Sign in with a fingerprint"], ["Recovery codes", "Rename"]),
    (TwoStepOverview(True, None, 10, (PASSKEY,)),
     ["1 passkey<", "Windows Hello", "Added Aug 31, 2026", "Rename", "Remove", "10 of 10 left", "Set up", "devices without passkeys"],
     ["Last used", "Turn off"]),
    (TwoStepOverview(True, NOW, 10, (PASSKEY, Passkey(8, "Phone", NOW, NOW))),
     ["2 passkeys", "Last used Aug 31, 2026", "a code, or a passkey", "Turn off"], []),
])
def test_the_account_page_lists_passkeys(overview, shown, absent):
    app, _ = account._app()
    _offer(app)
    app.state.two_step_service = account.TwoStep(overview)
    page = account._request(app, "GET", "/account", session=account._session())[2]
    assert [text for text in shown if text not in page] == [] and [text for text in absent if text in page] == []


def _change(app, path, body=None):
    return account.run_asgi_request(
        app, "POST", path, body=json.dumps(body or {}).encode(),
        headers={"content-type": "application/json", "origin": "https://music.test",
                 "cookie": f"__Host-album_haven_session={account._session()}"})


def test_adding_the_first_passkey_renews_the_session_and_shows_the_codes_once():
    app, _ = account._app()
    _offer(app)
    app.state.passkey_service = Passkeys('{"challenge":"AA"}')
    status, headers, body = _change(app, "/account/passkeys/begin")
    assert (status, json.loads(body), headers["cache-control"]) == (200, {"challenge": "AA"}, "no-store")

    renewed = issue_opaque_token().raw
    passkeys = app.state.passkey_service = Passkeys(FactorChange(
        renewed, datetime.now(timezone.utc) + timedelta(hours=1), ["ABCD-EFGH"]))
    status, headers, body = _change(app, "/account/passkeys/finish", {"passkey": {"rawId": "AA"}})
    assert status == 200 and json.loads(body) == {"recovery_codes": ["ABCD-EFGH"]}
    # The token readable by the page belongs to the renewed session; that session's own cookie is beside it.
    token = re.search(r"__Host-album_haven_csrf=([^;]+)", headers["set-cookie"]).group(1)
    assert matches_session_csrf(renewed, token, app.state.auth_policy_config)
    name, _args, fields = passkeys.calls[0]
    assert name == "finish_adding" and (fields["account_id"], fields["session_id"]) == (41, 11)


@pytest.mark.parametrize(("path", "body", "answer", "status"), [
    ("begin", {}, TooManyPasskeys("An account can have 20 passkeys. Remove one first."), 409),
    ("finish", {"passkey": {}}, None, 400), ("finish", {"passkey": {}, "more": 1}, None, 400),
    ("7/rename", {"name": "  Kitchen   tablet "}, None, 200), ("7/rename", {"name": " "}, None, 400),
    ("7/rename", {"name": "x" * 61}, None, 400), ("7/rename", {"name": "a\u0000b"}, None, 400), ("7/rename", {"name": 7}, None, 400),
    ("7/remove", {}, None, 200),
])
def test_changes_to_passkeys(path, body, answer, status):
    app, _ = account._app()
    _offer(app)
    passkeys = app.state.passkey_service = Passkeys(answer)
    assert _change(app, f"/account/passkeys/{path}", body)[0] == status
    if path == "7/rename" and status == 200:
        assert passkeys.calls[0][2]["name"] == "Kitchen tablet" and passkeys.calls[0][2]["passkey_id"] == 7


@pytest.mark.parametrize(("accepted", "status"), [(True, 200), (False, 403)])
def test_a_passkey_can_confirm_it_is_them(accepted, status):
    app, _ = account._app()
    _offer(app)
    passkeys = app.state.passkey_service = Passkeys(accepted)
    assert _change(app, "/account/confirm-identity", {"passkey": {"rawId": "AA"}})[0] == status
    assert passkeys.calls[0][0] == "confirm" and passkeys.calls[0][2]["credential"] == {"rawId": "AA"}


@pytest.mark.parametrize(("passkeys", "host"), [((PASSKEY,), "music.test"), ((), None)])
def test_the_dialog_learns_what_it_can_ask_for(passkeys, host):
    from types import SimpleNamespace

    app, _ = account._app()
    _offer(app)
    app.state.identity_confirmation_service = SimpleNamespace(code_needed=lambda _account_id: "app")
    app.state.two_step_service = account.TwoStep(TwoStepOverview(True, NOW, 10, passkeys))
    body = account._request(app, "GET", "/account/confirm-identity", session=account._session())[2]
    assert json.loads(body) == {"code_needed": "app", "passkey_host": host}


def test_the_browser_is_told_which_passkeys_the_account_has_and_how_they_connect():
    from types import SimpleNamespace
    import webauthn

    rows = [{"credential_id": memoryview(b"1"), "transports": ["hybrid", "internal"]}, {"credential_id": b"2", "transports": []}]
    connection = SimpleNamespace(execute=lambda *_args: SimpleNamespace(fetchall=lambda: rows))
    held = PostgresPasskeyService.__new__(PostgresPasskeyService)._descriptors(connection, 41)
    options = json.loads(webauthn.options_to_json(webauthn.generate_authentication_options(rp_id="music.test", allow_credentials=held)))
    assert [(item["id"], item.get("transports")) for item in options["allowCredentials"]] == [("MQ", ["hybrid", "internal"]), ("Mg", None)]


def test_the_site_names_the_apps_that_may_use_its_passkeys(auth_asgi, monkeypatch):  # noqa: F811
    path = "/.well-known/assetlinks.json"
    app, _, _ = sign_in._app(auth_asgi)
    _offer(app)
    monkeypatch.delenv("ALBUM_HAVEN_ANDROID_SANDBOX_SIGNING_CERT_SHA256", raising=False)
    monkeypatch.delenv("ALBUM_HAVEN_ANDROID_STABLE_SIGNING_CERT_SHA256", raising=False)
    assert sign_in._request(app, "GET", path=path)[0] == 404

    monkeypatch.setenv("ALBUM_HAVEN_ANDROID_STABLE_SIGNING_CERT_SHA256", "ab" * 32)
    status, _headers, body = sign_in._request(app, "GET", path=path)
    (named,) = json.loads(body)
    assert status == 200 and "delegate_permission/common.get_login_creds" in named["relation"]
    assert named["target"] == {"namespace": "android_app", "package_name": "org.albumhaven.app",
                               "sha256_cert_fingerprints": [":".join(["AB"] * 32)]}

    _offer(app, address="https://192.0.2.7")
    assert sign_in._request(app, "GET", path=path)[0] == 404


def test_an_android_app_is_named_by_its_certificate(monkeypatch):
    monkeypatch.setenv("ALBUM_HAVEN_ANDROID_STABLE_SIGNING_CERT_SHA256", "AB:" * 31 + "AB")
    monkeypatch.setenv("ALBUM_HAVEN_ANDROID_SANDBOX_SIGNING_CERT_SHA256", "not a digest")
    assert app_origins() == ("android:apk-key-hash:q6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6s",)
