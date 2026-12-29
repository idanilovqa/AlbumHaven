"""The cacheable-response contract behind the Android app's instant return (IAR-009).

Only the app page fetched by the app-copy service worker, which asks with the
X-Album-Haven-App-Copy request header, is marked as a copy for one account. Every
other response, and the same page fetched normally, keeps its no-store contract.
"""

from __future__ import annotations

import json

import pytest

from tests.py.asgi_testing import decode_json, run_asgi_request

COPY_REQUEST = {"x-album-haven-app-copy": "1"}


@pytest.fixture(autouse=True)
def postgres_root_startup_view(asgi_app, monkeypatch):
    from music_app.routes import web_asgi

    def fake_build_postgres_root_startup_view(*, config, query_args, library_state):
        album = {"key": "album-1", "name": "Tender Buttons", "tracks": []}
        group = {"artist": "Broadcast", "artist_display": "Broadcast", "albums": [album], "sections": []}
        sidebar = [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}]
        return (
            {
                "surface": {"active": "albums"},
                "artist_groups": [group],
                "primary_artist_groups": [group],
                "family_artist_groups": [],
                "artists_sidebar": sidebar,
                "artist_count": 1,
                "album_count": 1,
                "music_dir": str(config["MUSIC_DIR"]),
                "initial_view_partial": True,
            },
            {"artists_sidebar": sidebar, "artist_count": 1, "album_count": 1, "payload_tier": "sidebar"},
            0.0,
        )

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(web_asgi, "_build_postgres_root_startup_view", fake_build_postgres_root_startup_view)


def _bootstrap(body: bytes) -> dict:
    marker = "window.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__ = "
    text = body.decode("utf-8")
    start = text.index(marker) + len(marker)
    return json.loads(text[start:text.index(";\n", start)])


def test_app_page_fetched_normally_keeps_no_store_and_no_copy_marker(asgi_app):
    status, headers, body = run_asgi_request(asgi_app, "GET", "/")

    assert status == 200
    assert headers["cache-control"] == "no-store, max-age=0"
    assert "x-album-haven-app-copy" not in headers
    assert b'name="album-haven-app-copy"' not in body


def test_app_page_fetched_as_a_copy_is_marked_for_its_account_only(asgi_app):
    status, headers, body = run_asgi_request(asgi_app, "GET", "/", headers=COPY_REQUEST)
    _account_status, _account_headers, account_body = run_asgi_request(asgi_app, "GET", "/app-copy/account")

    assert status == 200
    assert headers["cache-control"] == "private, no-store"
    assert "pragma" not in headers
    assert headers["x-album-haven-app-copy"] == decode_json(account_body)["account"]
    assert f'<meta name="album-haven-app-copy" content="network" data-account="{headers["x-album-haven-app-copy"]}">'.encode() in body
    assert headers["x-album-haven-asset-version"] == asgi_app.state.runtime_asset_version
    # The page is rendered as for any request; the worker removes file paths before storing it.
    assert _bootstrap(body)["initial_view"]["music_dir"] == str(asgi_app.state.config["MUSIC_DIR"])


# The worker keeps a marked page as it arrives, so only a page that fits a copy is marked. All made up.
@pytest.mark.parametrize("view", [
    {"playback_context": {"tracks": [{"path": "Q:\\Made Up\\01.flac"}]}},
    {"groups": [{"albums": [{"open_directory_paths": ["/opt/made-up/Album"]}]}]},
    {"non_album_tracks": [{"display_path": "Artist\\loose.flac"}]},
    {"duplicate_sources": [{"folder": "made-up/Album"}]},
    {"tracks": [{"track_path": "made-up/01.flac"}]},
    {"unlisted": "Q:\\Made Up\\x"},
    {"unlisted": "Q:/Made Up/x"},
    {"unlisted": "\\\\made-up\\share\\x"},
    {"unlisted": "cannot read Q:\\Made Up\\x"},
    {"by_path": {"Q:\\Made Up\\x": 1}},
    {"stream": "/track?path=Q%3A%5CMade%20Up%5C01.flac"},
    {"unlisted": "/music/made-up/01.flac"},
    {"unlisted": "/data/made-up/01.flac"},
])
def test_only_a_page_that_fits_a_copy_is_marked(asgi_app, monkeypatch, view):
    from music_app.routes import web_asgi

    build = web_asgi._build_bootstrap_payload

    def with_view(**kwargs):
        payload, *rest = build(**kwargs)
        payload["initial_view"] = {**payload["initial_view"], **view}
        return (payload, *rest)

    monkeypatch.setattr(web_asgi, "_build_bootstrap_payload", with_view)
    status, headers, body = run_asgi_request(asgi_app, "GET", "/", headers=COPY_REQUEST)

    assert status == 200
    assert "x-album-haven-app-copy" not in headers
    assert "no-store" in headers["cache-control"]
    assert b'name="album-haven-app-copy"' not in body


def test_an_address_naming_a_path_is_never_a_copy(asgi_app):
    _status, headers, _body = run_asgi_request(
        asgi_app, "GET", "/albums", headers=COPY_REQUEST, query={"note": "Q:\\Made Up\\x"},
    )

    assert "x-album-haven-app-copy" not in headers


@pytest.mark.parametrize("view", [
    {"cover_path": "Q:\\Made Up\\cover.jpg"},
    {"music_dir": "Q:\\Made Up"},
    {"cover_preview_url": "/cover?path=Q%3A%5CMade%20Up%5Ccover.jpg&size=480"},
    {"remote_cover_url": "https://covers.example/a/b.jpg"},
    {"name": "Side A: B / C", "key": "artist::album", "open_directory_paths": [], "path": ""},
])
def test_what_a_copy_already_handles_still_fits(view):
    from music_app.services.app_copy import fits_app_copy

    assert fits_app_copy({"initial_view": view}, [])


def test_copy_account_key_is_opaque_and_stable(asgi_app):
    status, headers, body = run_asgi_request(asgi_app, "GET", "/app-copy/account")
    _status, _headers, again = run_asgi_request(asgi_app, "GET", "/app-copy/account")

    assert status == 200
    assert headers["cache-control"] == "no-store, max-age=0"
    key = decode_json(body)["account"]
    assert key == decode_json(again)["account"]
    assert len(key) == 32 and set(key) <= set("0123456789abcdef")
    assert key != "1"


def test_copy_account_is_private(asgi_app):
    from music_app.services.current_actor import ActorState, CurrentActor

    class SignedOut:
        def resolve(self, _raw_token):
            return CurrentActor(state=ActorState.ANONYMOUS)

    asgi_app.state.current_actor_resolver = SignedOut()

    status, headers, _body = run_asgi_request(asgi_app, "GET", "/app-copy/account")

    assert status in {401, 403}
    assert "x-album-haven-app-copy" not in headers


@pytest.mark.parametrize("path", ["/bootstrap-data", "/status", "/account", "/admin/members"])
def test_other_responses_are_never_marked_as_copies(asgi_app, path):
    _status, headers, _body = run_asgi_request(asgi_app, "GET", path, headers=COPY_REQUEST)

    assert "x-album-haven-app-copy" not in headers
    if path in {"/account", "/admin/members"}:
        assert headers["cache-control"] == "no-store, max-age=0"


def test_copy_worker_is_served_from_the_origin_root_and_always_revalidated(asgi_app):
    status, headers, body = run_asgi_request(asgi_app, "GET", "/app-copy-worker.js", stays_connected=True)

    assert status == 200
    assert headers["content-type"].startswith("text/javascript")
    assert headers["cache-control"] == "no-cache"
    assert b"album-haven-app-copy" in body


def test_capability_script_uses_the_exact_runtime_asset_version(asgi_app):
    version = asgi_app.state.runtime_asset_version
    _status, _headers, body = run_asgi_request(asgi_app, "GET", "/")

    assert f'/static/js/capability-ui.js?v={version}"'.encode("ascii") in body
    status, headers, _body = run_asgi_request(
        asgi_app, "GET", "/static/js/capability-ui.js", query={"v": version},
    )
    assert status == 200
    assert headers["cache-control"] == "public, max-age=31536000, immutable"


def test_index_template_loads_the_app_copy_client_before_the_app(asgi_app):
    version = asgi_app.state.runtime_asset_version
    _status, _headers, body = run_asgi_request(asgi_app, "GET", "/")
    text = body.decode("utf-8")

    client = text.index(f'<script src="/static/js/app-copy.js?v={version}" defer></script>')
    assert client < text.index("/static/app.js?v=")
    assert 'id="app-copy-offline-notice"' in text


def test_index_template_writes_the_offline_line_way_back_into_the_page(asgi_app):
    # A copy shown after no answer arrives with its Offline line shown; the script that takes it
    # away again is in the page itself, so it never waits for a download held by the stopped server.
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[2] / "music_app" / "static" / "js" / "inline" / "app-copy-offline-line.js"
    ).read_text(encoding="utf-8").removesuffix("\n")  # Jinja drops a template's last newline.
    _status, _headers, body = run_asgi_request(asgi_app, "GET", "/")
    text = body.decode("utf-8")

    assert text.index('id="app-copy-offline-notice"') < text.index(f"<script>{source}</script>")
    assert 'src="/static/js/inline/' not in text


def test_every_stylesheet_and_script_of_the_app_page_can_be_kept_by_the_copy(asgi_app):
    """Offline, Settings and Account were unstyled. The copy keeps only what
    the server marks immutable, which takes the current version; an unversioned asset is no-store."""
    import re

    version = asgi_app.state.runtime_asset_version
    _status, _headers, body = run_asgi_request(asgi_app, "GET", "/", headers=COPY_REQUEST)
    text = body.decode("utf-8")
    assets = set(re.findall(r'<link rel="stylesheet" href="(/static/[^"]+)"', text))
    assets |= set(re.findall(r'<script src="(/static/[^"]+)"', text))
    assert {"/static/css/account.css", "/static/css/admin-members.css", "/static/css/settings-navigation.css",
            "/static/js/selection-accent.js"} <= {asset.split("?")[0] for asset in assets}

    for asset in sorted(assets):
        path, _, query = asset.partition("?")
        assert query == f"v={version}", asset
        status, headers, _body = run_asgi_request(asgi_app, "GET", path, query={"v": version})
        assert status == 200, asset
        assert headers["cache-control"] == "public, max-age=31536000, immutable", asset


def _signed_in_since(asgi_app, authenticated_at):
    from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship

    class Resolver:
        def resolve(self, _raw_token):
            return CurrentActor(
                state=ActorState.ACTIVE,
                account_id=1,
                session_id=1,
                username_display="Test Listener",
                authenticated_at=authenticated_at,
                is_bootstrap_owner=True,
                current_library_id=1,
                library_relationships=(LibraryRelationship(1, "owner", True),),
            )

    asgi_app.state.current_actor_resolver = Resolver()


def _expires(headers):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(int(headers["x-album-haven-app-copy-expires"]) / 1000, timezone.utc)


def test_copy_expires_after_seven_days_while_the_session_lasts_longer(asgi_app):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    _signed_in_since(asgi_app, now - timedelta(days=1))

    _status, headers, _body = run_asgi_request(asgi_app, "GET", "/", headers=COPY_REQUEST)

    assert abs(_expires(headers) - (now + timedelta(days=7))) < timedelta(minutes=1)


def test_copy_never_outlives_the_session(asgi_app):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    # The default session ends 90 days after signing in, two days from now.
    _signed_in_since(asgi_app, now - timedelta(days=88))

    _status, headers, _body = run_asgi_request(asgi_app, "GET", "/", headers=COPY_REQUEST)

    assert abs(_expires(headers) - (now + timedelta(days=2))) < timedelta(minutes=1)


def test_copy_never_outlives_a_short_idle_window(asgi_app):
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    _signed_in_since(asgi_app, now)
    asgi_app.state.auth_policy_config = {
        **asgi_app.state.auth_policy_config,
        "session": {"idle_seconds": 3 * 3600, "absolute_seconds": 30 * 86400},
    }

    _status, headers, _body = run_asgi_request(asgi_app, "GET", "/", headers=COPY_REQUEST)

    assert abs(_expires(headers) - (now + timedelta(hours=3))) < timedelta(minutes=1)


def test_app_copy_switched_off_retires_the_worker_and_leaves_the_page_without_it(asgi_app, monkeypatch):
    monkeypatch.setenv("ALBUM_HAVEN_APP_COPY", "off")

    status, headers, body = run_asgi_request(asgi_app, "GET", "/app-copy-worker.js", stays_connected=True)
    _page_status, _page_headers, page = run_asgi_request(asgi_app, "GET", "/")

    assert status == 200
    assert headers["cache-control"] == "no-cache"
    assert b"unregister()" in body and b"album-haven-app-copy-" in body
    assert b"addEventListener('fetch'" not in body
    assert b"/static/js/app-copy.js" not in page
    assert "x-album-haven-app-copy" not in headers


@pytest.mark.parametrize("request_headers", [{}, COPY_REQUEST])
def test_every_app_page_names_its_account_for_the_place_back_returns_to(asgi_app, request_headers):
    _status, _headers, body = run_asgi_request(asgi_app, "GET", "/", headers=request_headers)
    _account_status, _account_headers, account_body = run_asgi_request(asgi_app, "GET", "/app-copy/account")
    account = decode_json(account_body)["account"]

    assert f'<meta name="album-haven-account" content="{account}">'.encode() in body
    place_script = body.index(b"/static/js/return-place.js?v=")
    tag = body[body.rindex(b"<script", 0, place_script):body.index(b">", place_script)]
    assert b"defer" not in tag, "it runs before the first paint"
    assert place_script < body.index(b"<body"), "it runs before the first paint"


def _offline_line_tags(body: bytes) -> list[tuple[str, dict]]:
    """Every element inside the app bar's reconnect line, as the real page renders it."""
    from html.parser import HTMLParser

    class Line(HTMLParser):
        def __init__(self):
            super().__init__()
            self.depth = 0
            self.tags = []

        def handle_starttag(self, tag, attrs):
            attributes = dict(attrs)
            if self.depth:
                self.tags.append((tag, attributes))
                if tag not in ("path", "circle", "rect", "line"):
                    self.depth += 1
            elif attributes.get("id") == "app-copy-offline-notice":
                self.depth = 1

        def handle_startendtag(self, tag, attrs):
            if self.depth:
                self.tags.append((tag, dict(attrs)))

        def handle_endtag(self, tag):
            if self.depth and tag not in ("path", "circle", "rect", "line"):
                self.depth -= 1

    parser = Line()
    parser.feed(body.decode("utf-8"))
    return parser.tags


# The browser and the Android app get the same page (the shell is told apart on the page, by
# app-copy.js); a copy is fetched with COPY_REQUEST, and app copies can be switched off.
@pytest.mark.parametrize("app_copy", ["on", "off"])
@pytest.mark.parametrize("request_headers", [{}, COPY_REQUEST], ids=["page", "copy"])
def test_the_reconnect_line_renders_no_button_or_other_control(asgi_app, monkeypatch, app_copy, request_headers):
    if app_copy == "off":
        monkeypatch.setenv("ALBUM_HAVEN_APP_COPY", "off")
    _status, _headers, body = run_asgi_request(asgi_app, "GET", "/", headers=request_headers)
    tags = _offline_line_tags(body)

    # Its two wordings, each the cloud and a text, and nothing else.
    assert [tag for tag, _ in tags if tag in ("div", "p")] == ["div", "p", "div", "p"]
    controls = [(tag, attributes) for tag, attributes in tags
                if tag in ("button", "a", "input", "select", "textarea", "form", "details", "summary")
                or attributes.get("role") in ("button", "link")
                or "onclick" in attributes or "tabindex" in attributes or "data-action" in attributes]
    assert controls == []
    text = body.decode("utf-8")
    start = text.index('id="app-copy-offline-notice"')
    line = text[start:text.index('class="toolbar-right"', start)]
    assert "Retry" not in line and "Reload" not in line


# ---- Library data the worker keeps for views already seen (IAR-W20..IAR-W22) ----


def _data_app(account_id: int | None = 7):
    """A small app with the data marking installed, answering as the real data routes do."""
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    from music_app.services.app_copy import mark_app_copy_data

    app = FastAPI()
    app.state.runtime_asset_version = "v9"
    app.state.auth_policy_config = {
        "hmac": {"secret": "test-only-policy-origin-key-32-bytes-minimum", "key_version": 1},
        "session": {"idle_seconds": 3600},
    }

    @app.get("/album-details")
    async def album_details():
        return JSONResponse({"ok": True, "album": {"key": "Broadcast::Tender"}})

    @app.get("/view-data")
    async def view_data():
        return JSONResponse({"ok": False, "code": "gallery_projection_pending"}, status_code=503)

    @app.get("/status")
    async def status():
        return JSONResponse({"ok": True})

    @app.middleware("http")
    async def mark(request, call_next):
        response = await call_next(request)
        mark_app_copy_data(request, response)
        return response

    @app.middleware("http")
    async def signed_in(request, call_next):
        request.state.current_actor = SimpleNamespace(account_id=account_id, authenticated_at=None)
        return await call_next(request)

    return app


def test_data_fetched_by_the_copy_is_marked_for_its_account_with_the_fields_it_must_not_keep():
    from types import SimpleNamespace

    from music_app.services.app_copy import APP_COPY_REDACTED_KEYS, app_copy_account

    status, headers, body = run_asgi_request(_data_app(), "GET", "/album-details", query={"album_key": "x"}, headers=COPY_REQUEST)

    assert status == 200
    assert decode_json(body)["album"]["key"] == "Broadcast::Tender"
    assert headers["cache-control"] == "private, no-store"
    assert headers["x-album-haven-app-copy"] == app_copy_account(SimpleNamespace(account_id=7))
    assert headers["x-album-haven-asset-version"] == "v9"
    assert int(headers["x-album-haven-app-copy-expires"]) > 0
    assert headers["x-album-haven-app-copy-redact"].split(",") == list(APP_COPY_REDACTED_KEYS)
    assert {"path", "src", "track_paths"} <= set(APP_COPY_REDACTED_KEYS)


@pytest.mark.parametrize(("path", "copy_request", "account_id"), [
    ("/album-details", False, 7),  # the page's own request, not the worker's
    ("/view-data", True, 7),  # the app's own 503: not an answer to keep
    ("/status", True, 7),  # not library data
    ("/album-details", True, None),  # nobody signed in
])
def test_other_data_answers_are_never_marked(path, copy_request, account_id):
    _status, headers, _body = run_asgi_request(
        _data_app(account_id), "GET", path, headers=COPY_REQUEST if copy_request else {},
    )

    assert "x-album-haven-app-copy" not in headers
    assert "x-album-haven-app-copy-redact" not in headers


def test_data_is_not_marked_while_the_copy_is_switched_off(monkeypatch):
    monkeypatch.setenv("ALBUM_HAVEN_APP_COPY", "off")

    _status, headers, _body = run_asgi_request(_data_app(), "GET", "/album-details", headers=COPY_REQUEST)

    assert "x-album-haven-app-copy" not in headers
