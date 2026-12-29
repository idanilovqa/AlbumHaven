from __future__ import annotations

import asyncio

import pytest

from music_app.services.response_protection import ResponseProtection
from tests.py.asgi_testing import run_asgi_request


def headers_for(content_type, path="/", hsts=0, extra=()):
    sent = []

    async def app(_scope, _receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", content_type.encode()), *extra]})

    async def send(message):
        sent.append(message)

    asyncio.run(ResponseProtection(app, hsts_seconds=lambda: hsts)({"type": "http", "path": path}, None, send))
    return {key.decode().lower(): value.decode() for key, value in sent[0]["headers"]}


def test_a_page_cannot_be_framed_by_another_site():
    policy = headers_for("text/html; charset=utf-8")["content-security-policy"]
    assert {"frame-ancestors 'self'", "base-uri 'self'", "form-action 'self'", "object-src 'none'"} == set(policy.split("; "))


def test_an_answer_keeps_a_stricter_policy_of_its_own():
    own = [(b"content-security-policy", b"default-src 'none'"), (b"referrer-policy", b"no-referrer")]
    headers = headers_for("text/html", extra=own)
    assert (headers["content-security-policy"], headers["referrer-policy"]) == ("default-src 'none'", "no-referrer")


def test_an_svg_outside_the_app_assets_runs_no_script():
    assert "sandbox" in headers_for("image/svg+xml", "/cover/x")["content-security-policy"]
    assert "content-security-policy" not in headers_for("image/svg+xml", "/static/icon.svg")


def test_the_browser_guesses_no_type_outside_the_app_assets():
    assert headers_for("application/json", "/status")["x-content-type-options"] == "nosniff"
    # On Windows a script's type comes from the registry, where another program may have changed it.
    assert "x-content-type-options" not in headers_for("text/plain", "/static/app.js")


@pytest.mark.parametrize(("seconds", "expected"), [(0, None), (86400, "max-age=86400")])
def test_https_is_pinned_only_when_the_operator_asks(seconds, expected):
    assert headers_for("text/html", hsts=seconds).get("strict-transport-security") == expected


def test_the_app_protects_its_answers_and_leaves_https_unpinned(asgi_app):
    status, headers, _body = run_asgi_request(asgi_app, "GET", "/favicon.ico")
    assert (status, headers["x-content-type-options"]) == (204, "nosniff")
    assert "strict-transport-security" not in headers


def test_opening_an_address_starts_no_scan(asgi_app, monkeypatch):
    from music_app.services import state

    started = []
    monkeypatch.setattr(state, "start_background_refresh_for_state", lambda *_args, **_kwargs: started.append(1))
    status, _headers, _body = run_asgi_request(asgi_app, "GET", "/refresh")
    assert (status, started) == (404, [])
