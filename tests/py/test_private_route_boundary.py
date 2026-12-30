import asyncio
import base64
import json
import re
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi import FastAPI, Request
from fastapi.routing import iter_route_contexts

from music_app.services.auth_config import build_auth_config
from music_app.services.current_actor import CurrentActor
from music_app.services.private_route_boundary import (
    _redact_lifecycle_link_query,
    csrf_mode_for_route,
    install_private_route_boundary,
    private_action_for_route,
)
from music_app.services.route_templates import matched_route_path


def test_production_factory_installs_private_route_boundary():
    source = (Path(__file__).resolve().parents[2] / "music_app" / "__init__.py").read_text(
        encoding="utf-8"
    )

    assert "install_private_route_boundary(app)" in source


def test_private_routes_have_explicit_action_classification():
    from music_app import create_asgi_app

    app = create_asgi_app()
    missing = []
    routes = list(iter_route_contexts(app.routes))
    assert len(routes) > 100
    for route in routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", None)
        if methods is None and type(route.original_route).__name__ == "APIWebSocketRoute":
            methods = {"WEBSOCKET"}
        for method in methods or ():
            if method == "HEAD":
                continue
            if path in {
                "/health",
                "/login",
                "/login/code",
                "/login/passkey",
                "/forgot-password",
                "/reset-password",
                "/accept-invitation",
                "/accept-invitation/continue",
                "/favicon.ico",
                "/.well-known/assetlinks.json",
                "/app-copy-worker.js",
                "/static",
                "/artifacts/android/download/{token}",
                "/downloads/{token}",
            }:
                continue
            action = private_action_for_route(method, path)
            csrf_mode = csrf_mode_for_route(method, path)
            expected_csrf = (
                "none"
                if method in {"GET", "HEAD", "OPTIONS", "WEBSOCKET"}
                else "route_form"
                if (method, path) in {
                    ("POST", "/logout"),
                    ("POST", "/account/password"),
                    ("POST", "/account/password-suggestion/dismiss"),
                    ("POST", "/account/sessions/end"),
                    ("POST", "/playback/state/handoff"),
                }
                else "session_header"
            )
            if action is None or csrf_mode != expected_csrf:
                missing.append((method, path))

    assert missing == []


@pytest.mark.parametrize(
    ("method", "path", "action"),
    [
        ("GET", "/status", "app.status.read"),
        ("GET", "/", "app.shell.read"),
        ("GET", "/albums", "app.shell.read"),
        ("GET", "/loose-tracks", "app.shell.read"),
        ("GET", "/track", "library.media.read"),
        ("POST", "/refresh-api", "library.refresh"),
        ("POST", "/utilities/edit-tags", "library.files.edit_tags"),
        ("POST", "/playback/session/scrobble", "integration.lastfm.scrobble"),
        ("POST", "/playback/state/handoff", "app.access"),
        ("POST", "/artifacts/android/challenge", "account.self.android_updates"),
        ("POST", "/artifacts/android/attest", "account.self.android_updates"),
        ("GET", "/artifacts/android/{channel}/manifest.json", "account.self.android_updates"),
        ("POST", "/artifacts/android/{channel}/{name}", "account.self.android_updates"),
        ("GET", "/artifacts/android/sandbox/index.json", "account.self.android_updates"),
        ("POST", "/artifacts/android/sandbox/rebuild/{sandbox}", "system.android_sandbox_rebuild"),
        ("POST", "/downloads/links", "account.self.downloads"),
        ("GET", "/utilities/integrations/lastfm/scrobbles", "integration.settings.read"),
        (
            "POST",
            "/utilities/integrations/lastfm/scrobbles/submit",
            "integration.lastfm.scrobbles.submit",
        ),
        ("POST", "/loops/delete", "library.loops.delete"),
        ("POST", "/playlists/{playlist_ref}/items", "library.playlists.items.manage"),
        ("POST", "/logout", "auth.session.logout"),
        ("GET", "/account", "account.self.read"),
        ("POST", "/account/password", "account.self.password.change"),
        ("POST", "/account/confirm-identity", "account.self.identity.confirm"),
        ("POST", "/account/authenticator/finish", "account.self.authenticator.replace"),
        ("POST", "/account/recovery-codes", "account.self.recovery_codes.rotate"),
        ("POST", "/account/passkeys/{passkey_id}/remove", "account.self.passkeys.manage"),
        ("POST", "/admin/accounts/{account_id}/two-step/reset", "accounts.authenticator.reset"),
        ("POST", "/account/sessions/end", "account.self.sessions.revoke"),
        ("POST", "/admin/accounts/{account_id}/welcome", "accounts.welcome.send"),
        ("POST", "/admin/accounts/{account_id}/password-reset", "accounts.password_reset.send"),
        (
            "POST",
            "/admin/accounts/{account_id}/invitation/copy",
            "accounts.invitation.copy",
        ),
        (
            "POST",
            "/admin/accounts/{account_id}/invitation/send",
            "accounts.invitation.send",
        ),
        ("GET", "/admin/server", "system.preview_storage.read"),
        ("GET", "/admin/server/preview-storage", "system.preview_storage.read"),
        ("PUT", "/admin/server/preview-storage", "system.preview_storage.manage"),
        ("POST", "/admin/server/preview-storage/cancel", "system.preview_storage.cancel"),
        ("POST", "/admin/server/preview-storage/retry", "system.preview_storage.retry"),
    ],
)
def test_representative_routes_use_specific_action_keys(method, path, action):
    assert private_action_for_route(method, path) == action


def test_write_inventory_classifies_header_and_route_owned_csrf():
    assert csrf_mode_for_route("POST", "/logout") == "route_form"
    assert csrf_mode_for_route("POST", "/refresh-api") == "session_header"
    assert csrf_mode_for_route("POST", "/account/password") == "route_form"
    assert csrf_mode_for_route("POST", "/playback/state/handoff") == "route_form"
    assert csrf_mode_for_route("GET", "/status") == "none"
    assert csrf_mode_for_route("WEBSOCKET", "/playback/pcm") == "none"
    assert private_action_for_route("WEBSOCKET", "/playback/pcm") == "library.media.read"


class Resolver:
    def __init__(self, actor):
        self.actor = actor
        self.calls = []

    def resolve(self, token):
        self.calls.append(token)
        return self.actor


def _app(actor):
    app = FastAPI()
    resolver = Resolver(actor)
    app.state.current_actor_resolver = resolver
    app.state.config = {"ALBUM_HAVEN_DEPLOYMENT_MODE": "self_hosted"}
    app.state.auth_policy_config = {
        "hmac": {"secret": "0123456789abcdef0123456789abcdef", "key_version": 7}
    }

    @app.get("/login")
    async def login():
        return {"page": "login"}

    @app.post("/reset-password")
    async def reset_password():
        return {"reset": True}

    @app.get("/accept-invitation")
    async def accept_invitation():
        return {"invitation": True}

    @app.post("/accept-invitation")
    async def complete_invitation():
        return {"invitation": True}

    @app.get("/favicon.ico")
    async def favicon():
        return {"icon": True}

    @app.get("/status")
    async def status():
        return {"private": True}

    @app.get("/track")
    async def track():
        return {"media": True}

    @app.post("/mutation")
    async def mutation():
        return {"changed": True}

    @app.post("/admin/accounts/{account_id}/invitation/copy")
    async def copy_invitation(account_id: int):
        return {"account_id": account_id}

    install_private_route_boundary(app)
    return app, resolver


async def _request_async(app, path, *, method="GET", cookie=None, query="", headers=None, include_headers=False, host="music.test"):
    request_headers = [(b"host", host.encode("ascii"))]
    if cookie:
        request_headers.append((b"cookie", cookie.encode("ascii")))
    for key, value in (headers or {}).items():
        request_headers.append((key.lower().encode("ascii"), value.encode("ascii")))
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": b"", "more_body": False}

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
            "raw_path": quote(path).encode("ascii"),
            "query_string": query.encode("ascii"),
            "headers": request_headers,
            "client": ("127.0.0.1", 50000),
            "server": ("music.test", 443),
        },
        receive,
        send,
    )
    start = next(item for item in messages if item["type"] == "http.response.start")
    body = b"".join(item.get("body", b"") for item in messages if item["type"] == "http.response.body")
    result = (start["status"], body)
    return (*result, start["headers"]) if include_headers else result


def _request(*args, **kwargs):
    return asyncio.run(_request_async(*args, **kwargs))


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/login"),
        ("POST", "/login"),
        ("GET", "/forgot-password"),
        ("POST", "/forgot-password"),
        ("GET", "/reset-password"),
        ("POST", "/reset-password"),
        ("GET", "/accept-invitation"),
        ("POST", "/accept-invitation"),
        ("GET", "/favicon.ico"),
        ("GET", "/static/app.js"),
        ("GET", "/health"),
    ],
)
def test_exact_public_boundary_does_not_resolve_authentication(method, path):
    app, resolver = _app(CurrentActor.anonymous())

    status, _ = _request(app, path, method=method)

    assert status != 401
    assert resolver.calls == []


def test_health_is_public_and_sanitized():
    app, _ = _app(CurrentActor.anonymous())

    status, body = _request(app, "/health")

    assert status == 200
    assert body == b'{"status":"ok"}'


def test_health_asks_for_a_server_restart_only_when_the_watcher_cannot_recover():
    from types import SimpleNamespace

    app, _ = _app(CurrentActor.anonymous())
    app.state.library_watch_supervisor = SimpleNamespace(requires_server_restart=False)
    assert _request(app, "/health") == (200, b'{"status":"ok"}')

    app.state.library_watch_supervisor = SimpleNamespace(requires_server_restart=True)
    status, body = _request(app, "/health")

    assert status == 503
    assert json.loads(body) == {
        "status": "unhealthy", "reason": "library_watcher",
        "problems": [{"reason": "library_watcher", "process": "web"}],
    }


def _health_with_worker_problem(monkeypatch, problem, *, web_watcher_stuck):
    from types import SimpleNamespace

    import music_app.worker.status as worker_status

    app, _ = _app(CurrentActor.anonymous())
    app.state.library_watch_supervisor = SimpleNamespace(requires_server_restart=web_watcher_stuck)
    monkeypatch.setattr(worker_status, "worker_problem", lambda _config: problem)
    status, body = _request(app, "/health")
    return status, json.loads(body)


def test_health_names_a_background_problem_with_the_worker_process_so_a_service_restart_is_not_asked_for(
    monkeypatch,
):
    """Owner decision (2026-12-22): the service watchdog restarts the server only for the web process's own
    problems; a worker that is missing or whose watcher is stuck is the worker supervisor's to recover."""
    for reason in ("background_worker", "library_watcher"):
        assert _health_with_worker_problem(monkeypatch, reason, web_watcher_stuck=False) == (503, {
            "status": "unhealthy", "reason": reason, "problems": [{"reason": reason, "process": "worker"}],
        })


def test_health_lists_a_web_problem_first_and_never_hides_it_behind_a_worker_problem(monkeypatch):
    assert _health_with_worker_problem(monkeypatch, "background_worker", web_watcher_stuck=True) == (503, {
        "status": "unhealthy", "reason": "library_watcher",
        "problems": [
            {"reason": "library_watcher", "process": "web"},
            {"reason": "background_worker", "process": "worker"},
        ],
    })


def test_reset_link_query_is_removed_from_downstream_scope_before_dispatch():
    app = FastAPI()

    @app.get("/reset-password")
    async def reset_password(request: Request):
        return {
            "query": request.scope.get("query_string", b"").decode("ascii"),
            "captured": bool(
                getattr(request.state, "password_reset_link_token", None)
            ),
        }

    install_private_route_boundary(app)
    raw = "s" * 43
    status, body = _request(
        app,
        "/reset-password",
        query=f"purpose=password-reset&token={raw}",
    )

    assert status == 200
    assert raw.encode() not in body
    assert body == b'{"query":"","captured":true}'


def test_invitation_link_query_is_removed_from_downstream_scope_before_dispatch():
    app = FastAPI()
    observed = {}

    @app.get("/accept-invitation")
    async def accept_invitation(request: Request):
        observed.update(
            scope_query=request.scope.get("query_string", b""),
            url_query=request.url.query,
            query_params=tuple(request.query_params.multi_items()),
            query_valid=getattr(
                request.state, "account_invitation_link_query_valid", None
            ),
            purpose=getattr(
                request.state, "account_invitation_link_purpose", None
            ),
            token=getattr(request.state, "account_invitation_link_token", None),
        )
        return {"query": request.scope.get("query_string", b"").decode("ascii")}

    install_private_route_boundary(app)
    raw = base64.urlsafe_b64encode(bytes([0x11]) * 32).decode("ascii").rstrip("=")
    status, body = _request(
        app,
        "/accept-invitation",
        query=f"purpose=account-invitation&token={raw}",
    )

    assert status == 200
    assert raw.encode() not in body
    assert body == b'{"query":""}'
    assert observed == {
        "scope_query": b"",
        "url_query": "",
        "query_params": (),
        "query_valid": True,
        "purpose": "account-invitation",
        "token": raw,
    }


def test_invitation_redaction_clears_cached_query_views_on_the_same_request():
    raw = base64.urlsafe_b64encode(bytes([0x74]) * 32).decode("ascii").rstrip("=")
    query = f"purpose=account-invitation&token={raw}"
    request = Request({
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": "/accept-invitation",
        "raw_path": b"/accept-invitation",
        "query_string": query.encode("ascii"),
        "headers": [(b"host", b"music.test")],
        "client": ("127.0.0.1", 50000),
        "server": ("music.test", 443),
    })

    assert request.url.query == query
    assert tuple(request.query_params.multi_items()) == (
        ("purpose", "account-invitation"),
        ("token", raw),
    )

    _redact_lifecycle_link_query(request)

    assert request.scope["query_string"] == b""
    assert request.url.query == ""
    assert tuple(request.query_params.multi_items()) == ()
    assert request.state.account_invitation_link_query_valid is True
    assert request.state.account_invitation_link_purpose == "account-invitation"
    assert request.state.account_invitation_link_token == raw


@pytest.mark.parametrize("path", ["/reset-password", "/accept-invitation"])
@pytest.mark.parametrize("method", ["HEAD", "POST", "OPTIONS", "DELETE"])
def test_non_get_lifecycle_queries_are_redacted_without_exchange_state(path, method):
    request = Request({"type": "http", "http_version": "1.1", "method": method,
        "scheme": "https", "path": path, "raw_path": path.encode("ascii"),
        "query_string": b"purpose=password-reset&token=private-link-token",
        "headers": [(b"host", b"music.test")]})
    assert request.url.query and request.query_params.get("token") == "private-link-token"

    _redact_lifecycle_link_query(request)

    assert request.scope["query_string"] == b""
    assert request.url.query == ""
    assert tuple(request.query_params.multi_items()) == ()
    assert request.scope.get("state", {}) == {}


@pytest.mark.parametrize("path", ["/reset-password", "/accept-invitation"])
def test_head_lifecycle_query_is_redacted_before_downstream_405(path):
    app = FastAPI()
    observed = {}

    @app.get(path)
    async def lifecycle_get():
        pytest.fail("HEAD must not exchange a lifecycle token")

    @app.middleware("http")
    async def observe_downstream(request, call_next):
        observed.update(query=request.scope["query_string"], url_query=request.url.query,
            params=tuple(request.query_params.multi_items()), state=dict(request.scope.get("state", {})))
        return await call_next(request)

    install_private_route_boundary(app)
    status, body = _request(app, path, method="HEAD", query="purpose=password-reset&token=private-link-token")

    assert status == 405
    assert b"private-link-token" not in body
    assert observed == {"query": b"", "url_query": "", "params": (), "state": {}}


@pytest.mark.parametrize("query, invalid_marker", [
    ("invalid=1", True),
    ("invalid=1&token=private-token", False),
    ("invalid=1&invalid=1", False),
    ("invalid=0", False),
    ("purpose=password-reset&token=private-token", False),
])
def test_reset_redaction_retains_only_an_exact_invalid_marker(query, invalid_marker):
    request = Request({
        "type": "http", "http_version": "1.1", "method": "GET",
        "scheme": "https", "path": "/reset-password", "raw_path": b"/reset-password",
        "query_string": query.encode("ascii"),
        "headers": [(b"host", b"music.test")],
        "client": ("127.0.0.1", 50000), "server": ("music.test", 443),
    })
    assert request.url.query == query
    assert request.query_params

    _redact_lifecycle_link_query(request)

    assert request.state.password_reset_link_invalid_marker is invalid_marker
    assert request.scope["query_string"] == b""
    assert request.url.query == ""
    assert tuple(request.query_params.multi_items()) == ()


def test_status_and_every_nonpublic_path_require_authentication():
    app, resolver = _app(CurrentActor.anonymous())

    status, body = _request(app, "/status")
    unknown_status, _ = _request(app, "/not-a-public-route")

    assert status == 401
    assert body == b'{"detail":"Authentication required."}'
    assert unknown_status == 401
    assert resolver.calls == [None, None]


@pytest.mark.parametrize("path", ["/", "/albums", "/loose-tracks"])
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_anonymous_app_shell_redirects_to_login(method, path):
    app, resolver = _app(CurrentActor.anonymous())

    status, body, headers = _request(app, path, method=method, include_headers=True)

    assert status == 303
    assert body == b""
    assert dict(headers)[b"location"] == b"/login"
    assert resolver.calls == [None]


@pytest.mark.parametrize(
    ("method", "route"),
    [
        ("GET", "/utilities/cover-lookup/tasks"),
        ("POST", "/utilities/cover-lookup/tasks/clear-completed"),
        ("POST", "/utilities/cover-lookup/task/private-task/clear"),
        ("POST", "/utilities/cover-lookup/task/private-task/mark-action-taken"),
        ("POST", "/utilities/cover-lookup/task/private-task/cancel"),
    ],
)
def test_authenticated_listener_without_cover_task_capabilities_cannot_read_or_mutate_tasks(
    monkeypatch, method, route,
):
    from music_app.routes import api_wave_d_asgi_routes as cover_routes
    from music_app.services.auth_session_csrf import issue_session_csrf
    from music_app.services.current_actor import ActorState, LibraryRelationship

    actor = CurrentActor(
        state=ActorState.ACTIVE,
        account_id=7,
        session_id=11,
        current_library_id=41,
        library_relationships=(LibraryRelationship(41, "listener", False),),
    )
    app, resolver = _app(actor)
    app.include_router(cover_routes.router)

    def forbidden_task_access(*_args, **_kwargs):
        pytest.fail("Capability denial must precede task lookup and mutation")

    for operation in (
        "list_cover_lookup_task_summaries",
        "clear_completed_cover_lookup_tasks",
        "mark_cover_lookup_task_notification_action_taken",
        "cancel_cover_lookup_task_payload",
        "cover_lookup_result",
    ):
        monkeypatch.setattr(cover_routes, operation, forbidden_task_access)
    session = "s" * 43
    csrf = issue_session_csrf(session, app.state.auth_policy_config)
    status, body = _request(
        app,
        route,
        method=method,
        cookie=f"__Host-album_haven_session={session}; __Host-album_haven_csrf={csrf}",
        headers={"origin": "https://music.test", "x-album-haven-csrf": csrf},
    )
    assert status == 403
    assert resolver.calls == [session]
    assert body == b'{"detail":"Action not permitted."}'


def test_authenticated_bootstrap_owner_reaches_private_route():
    actor = CurrentActor(
        state=__import__("music_app.services.current_actor", fromlist=["ActorState"]).ActorState.ACTIVE,
        account_id=7,
        session_id=11,
        username_display="Rendref",
        is_bootstrap_owner=True,
    )
    app, resolver = _app(actor)

    status, body = _request(
        app,
        "/status",
        cookie="__Host-album_haven_session=opaque-session",
    )

    assert status == 200
    assert body == b'{"private":true}'
    assert resolver.calls == ["opaque-session"]


@pytest.mark.parametrize("secret", ["0123456789abcdef0123456789abcdef", "é" * 16])
def test_media_resource_is_privacy_minimized_before_policy_and_resolved_after_auth(secret):
    actor = CurrentActor(
        state=__import__("music_app.services.current_actor", fromlist=["ActorState"]).ActorState.ACTIVE,
        account_id=7,
        session_id=11,
        username_display="Rendref",
        is_bootstrap_owner=True,
    )
    app, _ = _app(actor)
    app.state.auth_policy_config = build_auth_config({
        "ALBUM_HAVEN_AUTH_HMAC_SECRET": secret,
        "ALBUM_HAVEN_AUTH_HMAC_KEY_VERSION": "7",
        "ALBUM_HAVEN_BOOTSTRAP_USERNAME": "Rendref",
        "ALBUM_HAVEN_BOOTSTRAP_EMAIL": "rendref@example.test",
        "ALBUM_HAVEN_PUBLIC_BASE_URL": "https://music.test",
    })
    contexts = []
    app.state.policy_constraint_resolver = lambda context: (
        contexts.append(context)
        or __import__(
            "music_app.services.policy_evaluator",
            fromlist=["PolicyEvaluationConstraints"],
        ).PolicyEvaluationConstraints()
    )

    status, _ = _request(
        app,
        "/track",
        query="path=C%3A%5CMusic%5Cprivate.mp3",
    )

    assert status == 200
    assert contexts[0].resource.resource_kind == "media"
    assert contexts[0].resource.resource_ref.startswith("hmac:v7:")
    assert "Music" not in repr(contexts[0])


def test_private_write_requires_same_origin_session_bound_double_submit_csrf():
    from music_app.services.auth_session_csrf import issue_session_csrf

    actor = CurrentActor(
        state=__import__("music_app.services.current_actor", fromlist=["ActorState"]).ActorState.ACTIVE,
        account_id=7,
        session_id=11,
        username_display="Rendref",
        is_bootstrap_owner=True,
    )
    app, _ = _app(actor)
    session = "s" * 43
    csrf = issue_session_csrf(session, app.state.auth_policy_config)

    missing_status, _ = _request(app, "/mutation", method="POST")
    valid_status, valid_body = _request(
        app,
        "/mutation",
        method="POST",
        cookie=(
            f"__Host-album_haven_session={session}; "
            f"__Host-album_haven_csrf={csrf}"
        ),
        headers={"origin": "https://music.test", "x-album-haven-csrf": csrf},
    )

    assert missing_status == 403
    assert valid_status == 200
    assert valid_body == b'{"changed":true}'


def test_invitation_admin_action_uses_session_header_csrf_and_same_origin():
    from music_app.services.auth_session_csrf import issue_session_csrf
    from music_app.services.current_actor import ActorState

    actor = CurrentActor(
        state=ActorState.ACTIVE,
        account_id=7,
        session_id=11,
        username_display="Rendref",
        is_bootstrap_owner=True,
    )
    app, _ = _app(actor)
    session = "s" * 43
    csrf = issue_session_csrf(session, app.state.auth_policy_config)
    path = "/admin/accounts/41/invitation/copy"

    missing_status, _ = _request(app, path, method="POST")
    cross_origin_status, _ = _request(
        app,
        path,
        method="POST",
        cookie=(
            f"__Host-album_haven_session={session}; "
            f"__Host-album_haven_csrf={csrf}"
        ),
        headers={"origin": "https://attacker.test", "x-album-haven-csrf": csrf},
    )
    valid_status, valid_body = _request(
        app,
        path,
        method="POST",
        cookie=(
            f"__Host-album_haven_session={session}; "
            f"__Host-album_haven_csrf={csrf}"
        ),
        headers={"origin": "https://music.test", "x-album-haven-csrf": csrf},
    )

    assert missing_status == 403
    assert cross_origin_status == 403
    assert valid_status == 200
    assert valid_body == b'{"account_id":41}'


def test_write_refused_for_a_stale_token_carries_the_current_token_for_one_retry():
    """Owner (11-09): writes failed now and then; the refusal hands the page the session's current token."""
    from music_app.services.auth_session_csrf import issue_session_csrf

    actor = CurrentActor(
        state=__import__("music_app.services.current_actor", fromlist=["ActorState"]).ActorState.ACTIVE,
        account_id=7,
        session_id=11,
        username_display="Rendref",
        is_bootstrap_owner=True,
    )
    app, _ = _app(actor)
    session = "s" * 43
    stale = issue_session_csrf(
        session,
        {"hmac": {"secret": "old-secret-0123456789abcdef0123456789", "key_version": 6}},
    )
    expected = issue_session_csrf(session, app.state.auth_policy_config)

    status, body, headers = _request(
        app,
        "/mutation",
        method="POST",
        cookie=f"__Host-album_haven_session={session}; __Host-album_haven_csrf={stale}",
        headers={"origin": "https://music.test", "x-album-haven-csrf": stale},
        include_headers=True,
    )
    cookies = [value.decode("latin-1") for key, value in headers if key.lower() == b"set-cookie"]
    assert status == 403
    assert b"CSRF validation failed." in body
    assert any(cookie.startswith(f"__Host-album_haven_csrf={expected}") for cookie in cookies)

    cross_status, _, cross_headers = _request(
        app,
        "/mutation",
        method="POST",
        cookie=f"__Host-album_haven_session={session}; __Host-album_haven_csrf={stale}",
        headers={"origin": "https://evil.test", "x-album-haven-csrf": stale},
        include_headers=True,
    )
    assert cross_status == 403
    assert not any(key.lower() == b"set-cookie" for key, _ in cross_headers), "a cross-site refusal sets nothing"


def test_authenticated_get_refreshes_stale_session_csrf_cookie_after_key_rotation():
    from music_app.services.auth_session_csrf import issue_session_csrf

    actor = CurrentActor(
        state=__import__("music_app.services.current_actor", fromlist=["ActorState"]).ActorState.ACTIVE,
        account_id=7,
        session_id=11,
        username_display="Rendref",
        is_bootstrap_owner=True,
    )
    app, _ = _app(actor)
    session = "s" * 43
    stale = issue_session_csrf(
        session,
        {"hmac": {"secret": "old-secret-0123456789abcdef0123456789", "key_version": 6}},
    )
    expected = issue_session_csrf(session, app.state.auth_policy_config)

    status, _, headers = _request(
        app,
        "/status",
        cookie=(
            f"__Host-album_haven_session={session}; "
            f"__Host-album_haven_csrf={stale}"
        ),
        include_headers=True,
    )

    cookies = [
        value.decode("latin-1")
        for key, value in headers
        if key.lower() == b"set-cookie"
    ]
    assert status == 200
    assert any(cookie.startswith(f"__Host-album_haven_csrf={expected}") for cookie in cookies)
    assert all(stale not in cookie for cookie in cookies)

@pytest.mark.parametrize("authenticated", [False, True])
@pytest.mark.parametrize("path, query", [
    ("/track", "path=C%3A%5CMusic%5Cprivate.mp3"),
    ("/utilities/cover-lookup/remote-image", "url=https%3A%2F%2Fprivate.test%2Fcover.jpg"),
])
def test_cold_private_resource_initializes_auth_before_hashing(monkeypatch, authenticated, path, query):
    from music_app.services import current_actor_asgi
    from music_app.services.current_actor import ActorState
    from music_app.services.policy_evaluator import PolicyEvaluationConstraints

    actor = CurrentActor(
        state=ActorState.ACTIVE, account_id=7, session_id=11,
        username_display="Rendref", is_bootstrap_owner=True,
    ) if authenticated else CurrentActor.anonymous()
    app, resolver = _app(actor)
    del app.state.auth_policy_config
    del app.state.current_actor_resolver
    app.add_api_route("/utilities/cover-lookup/remote-image", lambda: {"cover": True})
    for key, value in {
        "ALBUM_HAVEN_AUTH_HMAC_SECRET": "a" * 32,
        "ALBUM_HAVEN_BOOTSTRAP_USERNAME": "Rendref",
        "ALBUM_HAVEN_BOOTSTRAP_EMAIL": "owner@example.test",
        "ALBUM_HAVEN_PUBLIC_BASE_URL": "https://music.test",
    }.items():
        monkeypatch.setenv(key, value)
    created = []
    monkeypatch.setattr(current_actor_asgi, "PostgresAuthSessionService", lambda config: object())

    def create_resolver(config, *, session_service):
        created.append(config)
        return resolver

    monkeypatch.setattr(current_actor_asgi, "PostgresCurrentActorResolver", create_resolver)
    contexts = []
    app.state.policy_constraint_resolver = lambda context: (
        contexts.append(context) or PolicyEvaluationConstraints()
    )

    status, _ = _request(app, path, query=query)

    assert status == (200 if authenticated else 401)
    assert len(created) == 1
    assert resolver.calls == [None]
    assert contexts[0].resource.resource_ref.startswith("hmac:v")
    assert "private" not in contexts[0].resource.resource_ref


@pytest.mark.parametrize("reference", ["é", "_", "valid-loop:1"])
@pytest.mark.parametrize("route", ["query", "path"])
def test_loop_resource_reference_uses_policy_grammar(reference, route):
    from urllib.parse import quote
    from music_app.services.current_actor import ActorState
    from music_app.services.policy_evaluator import PolicyEvaluationConstraints

    app, _ = _app(CurrentActor(
        state=ActorState.ACTIVE, account_id=7, session_id=11,
        username_display="Rendref", is_bootstrap_owner=True,
    ))
    app.add_api_route("/loops/media/{loop_id}", lambda loop_id: {"loop": True})
    contexts = []
    app.state.policy_constraint_resolver = lambda context: (
        contexts.append(context) or PolicyEvaluationConstraints()
    )
    path = "/track" if route == "query" else f"/loops/media/{reference}"
    query = f"loop_id={quote(reference)}" if route == "query" else ""

    status, _ = _request(app, path, query=query)

    assert status == 200
    scope = contexts[0].resource
    assert scope.resource_kind == "loop"
    if reference == "valid-loop:1":
        assert scope.resource_ref == reference
    else:
        assert scope.resource_ref.startswith("hmac:v7:")
        assert reference not in scope.resource_ref


@pytest.mark.parametrize("method, path, allowed", [
    ("GET", "/accept-invitation/continue", True),
    ("HEAD", "/accept-invitation/continue", True),
    ("POST", "/accept-invitation/continue", False),
    ("GET", "/accept-invitation/continue/extra", False),
])
def test_only_exact_readonly_invitation_handoff_is_public(method, path, allowed):
    from music_app.services.private_route_boundary import _is_public
    assert _is_public(method, path) is allowed


@pytest.mark.parametrize("key,query,expected", [
    ("capability.practice", "loop_id=owned-loop", 200),
    ("capability.practice", "path=track.mp3", 403),
    ("capability.practice", "loop_id=%20&path=track.mp3", 403),
    ("capability.view", "loop_id=owned-loop", 403),
])
def test_saved_loop_waveform_uses_practice_authority_without_granting_track_waveforms(key, query, expected):
    from music_app.services.current_actor import ActorState, CapabilityGrant, LibraryRelationship
    app, _ = _app(CurrentActor(state=ActorState.ACTIVE, account_id=7, session_id=11,
        current_library_id=41, library_relationships=(LibraryRelationship(41, "member", False),),
        capability_grants=(CapabilityGrant(key, "library", 41),)))
    app.add_api_route("/playback/waveform", lambda: {"waveform": True})
    status, _ = _request(app, "/playback/waveform", query=query)
    assert status == expected


@pytest.mark.parametrize('path', ['/admin/members', '/admin/accounts/new', '/admin/accounts/41'])
@pytest.mark.parametrize('destination', ['document', 'empty', None])
def test_admin_denial_is_readable_for_navigation_but_json_for_api_clients(path, destination):
    from music_app.services.current_actor import ActorState, LibraryRelationship

    actor = CurrentActor(
        state=ActorState.ACTIVE, account_id=7, session_id=11,
        current_library_id=41,
        library_relationships=(LibraryRelationship(41, 'listener', False),),
    )
    app, resolver = _app(actor)

    async def forbidden_handler():
        pytest.fail('Unauthorized navigation must not enter an admin route')

    app.add_api_route('/admin/members', forbidden_handler, methods=['GET'])
    app.add_api_route('/admin/accounts/new', forbidden_handler, methods=['GET'])
    app.add_api_route('/admin/accounts/{account_id}', forbidden_handler, methods=['GET'])
    headers = {'sec-fetch-dest': destination} if destination else {}
    status, body, response_headers = _request(
        app, path, cookie='__Host-album_haven_session=opaque-session',
        headers=headers, include_headers=True,
    )
    assert status == 403
    assert resolver.calls == ['opaque-session']
    if destination == 'document':
        assert body == b'Action not permitted.'
        assert dict(response_headers)[b'content-type'].startswith(b'text/plain')
        assert dict(response_headers)[b'cache-control'] == b'no-store, max-age=0'
    else:
        assert body == b'{"detail":"Action not permitted."}'
        assert dict(response_headers)[b'content-type'] == b'application/json'
    assert b'location' not in dict(response_headers)
    assert b'set-cookie' not in dict(response_headers)


@pytest.mark.parametrize("method, path, allowed", [
    ("GET", "/app-copy-worker.js", True),
    ("HEAD", "/app-copy-worker.js", True),
    ("POST", "/app-copy-worker.js", False),
    ("GET", "/app-copy-worker.js/extra", False),
])
def test_copy_worker_script_is_readable_before_signing_in(method, path, allowed):
    """IAR-W12: the sign-in page installs the copy's worker, so the library page after it is kept."""
    from music_app.services.private_route_boundary import _is_public
    assert _is_public(method, path) is allowed


@pytest.mark.parametrize(("method", "path", "host"), [
    ("GET", "/status", "x/static/a?"),
    ("GET", "/track", "x/downloads/a?"),
    ("POST", "/mutation", "x/login?"),
    ("HEAD", "/status", "x/health?"),
])
def test_the_host_header_never_makes_a_private_route_public(method, path, host):
    app, _resolver = _app(CurrentActor.anonymous())
    status, _body = _request(app, path, method=method, host=host)
    assert status == 401


def test_the_app_refuses_malformed_hosts_before_every_other_middleware():
    from music_app import create_asgi_app
    from music_app.services.request_shape_guard import RequestShapeGuard

    assert create_asgi_app().user_middleware[0].cls is RequestShapeGuard


def test_the_gate_finds_the_action_of_every_production_route():
    """A route the gate cannot name falls back to the action every member holds."""
    from music_app import create_asgi_app

    app = create_asgi_app()
    unnamed, checked = [], 0
    for route in iter_route_contexts(app.routes):
        for method in route.methods or ():
            action = private_action_for_route(method, route.path)
            if action is None:
                continue
            path = re.sub(r"\{[^}]+\}", "5", route.path)
            named = matched_route_path(app, method, path)
            checked += 1
            if private_action_for_route(method, named) != action:
                unnamed.append((method, route.path, named))
    assert (unnamed, checked > 100) == ([], True)


def test_after_the_date_an_administrator_without_a_second_step_is_led_to_add_one():
    from datetime import datetime, timezone
    from music_app.services.current_actor import ActorState

    app, _ = _app(CurrentActor(
        state=ActorState.ACTIVE, account_id=7, session_id=11, is_bootstrap_owner=True,
        second_step_due_at=datetime(2026, 8, 31, tzinfo=timezone.utc)))
    for path, headers in (("/", {}), ("/albums", {}), ("/status", {"sec-fetch-dest": "document"})):
        status, _body, sent = _request(app, path, headers=headers, include_headers=True)
        assert (status, dict(sent)[b"location"]) == (303, b"/login?step=add")
    assert _request(app, "/status") == (403, b'{"detail":"Add a second step to your sign-in to continue."}')
    assert _request(app, "/track")[0] == 403
