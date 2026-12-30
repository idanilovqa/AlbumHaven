"""A page's template renders in a worker thread, never on the event loop.

A template's first render compiles it and its includes: synchronous work that stalled every other request
(run 51391604744: /account, 349 ms in jinja2's compile). The stand-in templates record whether each render ran
on a thread with a running event loop; they render nothing, since the pages' own tests check their content.
"""
from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest
from starlette.requests import Request
from starlette.responses import HTMLResponse

from tests.py.asgi_testing import run_asgi_request
from tests.py.test_account_appearance_asgi import SESSION, _actor, _app


class _RecordingTemplates:
    def __init__(self):
        self.renders: list[tuple[str, bool]] = []

    def TemplateResponse(self, request, name, context, status_code=200, **_kwargs):  # noqa: N802 - Starlette's name
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        self.renders.append((name, on_loop))
        return HTMLResponse("rendered", status_code=status_code)


def _recording_app():
    app, _repository, _resolver = _app()
    app.state.templates = _RecordingTemplates()
    return app


def test_the_account_page_renders_off_the_event_loop():
    from music_app.routes.account_asgi import router as account_router
    from music_app.services.auth_profile_password_postgres import ProfileAccountView

    app = _recording_app()
    app.include_router(account_router)
    app.state.profile_password_service = SimpleNamespace(load_profile=lambda **_kwargs: ProfileAccountView(
        username="appearance.member", administrator_set_suggestion=False, sessions=(),
    ))

    status, headers, _body = run_asgi_request(
        app, "GET", "/account", headers={"cookie": f"__Host-album_haven_session={SESSION}"},
    )

    assert status == 200
    assert headers["cache-control"] == "no-store, max-age=0"
    assert app.state.templates.renders == [("account.html", False)]


def _request(app) -> Request:
    request = Request({
        "type": "http", "method": "GET", "path": "/", "query_string": b"", "app": app,
        "headers": [(b"cookie", f"__Host-album_haven_session={SESSION}".encode())],
    })
    request.state.current_actor = _actor()
    return request


def _admin(request):
    from music_app.routes.admin_asgi import _render_admin

    return _render_admin(request, "admin-members.html")


def _login(request):
    from music_app.routes.auth_asgi import _render_login

    return _render_login(
        request, "token", failed=False, expired=False, return_to="/", template="login.html", passkey_host=None,
        waiting_for=None)


def _recovery(request):
    from music_app.routes.auth_asgi import _render_recovery

    return _render_recovery(request, token="token", sent=False)


def _reset(request):
    from music_app.routes.auth_asgi import _render_reset

    return _render_reset(request, csrf_token="token")


def _invitation(request):
    from music_app.routes.auth_asgi import _render_invitation

    return _render_invitation(request, valid=True, csrf_token="token", status_code=200)


@pytest.mark.parametrize(("render", "template"), [
    (_admin, "admin-members.html"),
    (_login, "login.html"),
    (_recovery, "password-recovery.html"),
    (_reset, "password-reset.html"),
    (_invitation, "account-invitation.html"),
])
def test_a_page_called_from_an_async_route_renders_off_the_event_loop(render, template):
    app = _recording_app()

    async def route():
        response = render(_request(app))
        return await response if inspect.isawaitable(response) else response

    response = asyncio.run(route())

    assert response.status_code == 200
    assert app.state.templates.renders == [(template, False)]
