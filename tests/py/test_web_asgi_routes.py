from __future__ import annotations

import asyncio
import io
import json
from functools import partial
from pathlib import Path
import re
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from music_app.services import startup_bootstrap
from music_app.services.loops import loop_previews_dir, loops_dir, save_loops
from tests.py.asgi_testing import cover_reference_url, create_test_asgi_app, name_track_file
from tests.py.asgi_testing import decode_json as _decode_json
from tests.py.asgi_testing import collect_route_paths as _collect_route_paths
from tests.py.asgi_testing import run_asgi_request
from tests.py.asgi_testing import runtime_app_from_asgi_app

# A client that waits for the whole answer, as a page does: a file stops being sent once its client has gone.
_run_asgi_request = partial(run_asgi_request, stays_connected=True)


@pytest.fixture
def app(tmp_path, monkeypatch):
    return runtime_app_from_asgi_app(create_test_asgi_app(tmp_path, monkeypatch))


def _make_asgi_app(flask_app=None):
    from music_app import create_asgi_app

    asgi_app = create_asgi_app()
    if flask_app is not None:
        asgi_app.state.config = flask_app.config
        asgi_app.state.library_state = flask_app.library_state
        asgi_app.state.logger = flask_app.logger
    return asgi_app


def _configure_selected_postgres_library_roots(config, monkeypatch) -> None:
    from music_app.services.library_roots import normalize_library_root_settings

    class FakePsycopg:
        @staticmethod
        def connect(*_args, **_kwargs):
            raise AssertionError("ASGI web route tests must not open a database connection")

    class FakePostgresLibraryRootSettingsStore:
        def __init__(self, store_config):
            self._config = store_config

        def load_settings(self):
            return normalize_library_root_settings(
                {},
                fallback_main_root=Path(self._config["MUSIC_DIR"]).expanduser().resolve(strict=False),
            )

    config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    config["PERSISTENCE_BACKENDS"] = {
        **dict(config.get("PERSISTENCE_BACKENDS") or {}),
        "library_roots": "postgres",
    }
    monkeypatch.setattr("music_app.services.library_roots_postgres.psycopg", FakePsycopg())
    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresLibraryRootSettingsStore,
    )


def _assert_flask_like_private_media_not_found(headers: dict[str, str], body: bytes) -> None:
    assert headers.get("content-type", "").startswith("text/html")
    assert b"<!doctype html>" in body
    assert b"<title>404 Not Found</title>" in body
    assert b"<h1>Not Found</h1>" in body


class _FatalFlaskBridge:
    @property
    def config(self):
        raise AssertionError("ASGI media routes must use request.app.state.config")

    @property
    def logger(self):
        raise AssertionError("ASGI media routes must use request.app.state logger")

    def app_context(self):
        raise AssertionError("ASGI media routes must not enter Flask app context")

    def test_request_context(self, *_args, **_kwargs):
        raise AssertionError("ASGI web routes must not enter Flask test_request_context")


class _RecordingLogger:
    def __init__(self):
        self.warnings = []
        self.exceptions = []
        self.exception_kwargs = []
        self.logs = []

    def log(self, level, message, *args, **kwargs):
        self.logs.append((level, message, args, kwargs))

    def warning(self, message, *args):
        self.warnings.append((message, args))

    def exception(self, message, *args, **kwargs):
        self.exceptions.append((message, args))
        self.exception_kwargs.append(kwargs)


def _extract_bootstrap_payload_from_shell(body: bytes) -> dict[str, object]:
    marker = "window.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__ = "
    text = body.decode("utf-8")
    start = text.index(marker) + len(marker)
    end = text.index(";", start)
    payload = json.loads(text[start:end])
    assert isinstance(payload, dict)
    return payload


def _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi) -> None:
    def fake_build_postgres_root_startup_view(
        *,
        config,
        query_args,
        library_state=None,
    ):
        del library_state
        initial_view = web_asgi._build_empty_initial_view(
            config=config,
            query_raw=str(query_args.get("q") or "").strip(),
            selected_artist=str(query_args.get("artist") or "").strip(),
            active_surface="albums",
        )
        initial_view["initial_view_partial"] = True
        return initial_view, None, 0.0

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(
        web_asgi,
        "_build_postgres_root_startup_view",
        fake_build_postgres_root_startup_view,
    )


@pytest.mark.parametrize("path", ["/albums", "/bootstrap-data"])
@pytest.mark.parametrize("all_artists", ["1", "true", "0", ""])
def test_asgi_search_reload_preserves_all_artists_hydration(app, monkeypatch, path, all_artists):
    from music_app.routes import web_asgi

    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    asgi_app = _make_asgi_app(app)
    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        path,
        query={"surface": "albums", "q": "Featured Signal Collection", "all_artists": all_artists},
    )

    assert status == 200
    payload = _decode_json(body) if path == "/bootstrap-data" else _extract_bootstrap_payload_from_shell(body)
    hydration = payload["bootstrap"]["startupHydration"]
    assert hydration["required"] is True
    params = parse_qs(urlsplit(hydration["endpoint"]).query)
    assert params["q"] == ["Featured Signal Collection"]
    assert params.get("artist") is None
    assert params.get("all_artists") == (["1"] if all_artists in {"1", "true"} else None)


@pytest.mark.parametrize("path", ["/albums", "/bootstrap-data"])
def test_asgi_root_partial_preview_hydration_requests_complete_bounded_page(app, monkeypatch, path):
    from music_app.routes import web_asgi

    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    asgi_app = _make_asgi_app(app)
    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        path,
        query={
            "surface": "albums",
            "all_artists": "1",
            "gallery_scope": "all",
            "category": ["main_library", "new_arrivals", "hoard"],
        },
    )

    assert status == 200
    payload = _decode_json(body) if path == "/bootstrap-data" else _extract_bootstrap_payload_from_shell(body)
    hydration = payload["bootstrap"]["startupHydration"]
    assert hydration["required"] is True
    params = parse_qs(urlsplit(hydration["endpoint"]).query)
    assert params["gallery_page_size"] == ["50"]
    assert "omit_sidebar" not in params
    assert hydration["followupEndpoint"] == ""


def test_asgi_web_routes_register_natively(asgi_app):
    route_paths = _collect_route_paths(asgi_app)
    for route_path in (
        "/",
        "/bootstrap-data",
        "/track",
        "/cover",
        "/cover/{reference}",
        "/loops/media/{loop_id}",
        "/loops/pitch-preview/{preview_id}",
    ):
        assert route_path in route_paths


@pytest.mark.parametrize("path", ["/", "/bootstrap-data"])
def test_asgi_bootstrap_keeps_health_responsive_during_database_work(app, monkeypatch, path):
    from music_app.routes import web_asgi
    from tests.py.asgi_testing import run_asgi_request_async

    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    asgi_app = _make_asgi_app(app)
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    original_builder = web_asgi._build_bootstrap_payload

    def blocked_builder(**kwargs):
        entered.set()
        try:
            release.wait(timeout=3)
            return original_builder(**kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(web_asgi, "_build_bootstrap_payload", blocked_builder)

    async def exercise():
        request_task = asyncio.create_task(run_asgi_request_async(asgi_app, "GET", path))
        try:
            assert await asyncio.to_thread(entered.wait, 3), "Bootstrap did not start"
            status, _headers, _body = await asyncio.wait_for(
                run_asgi_request_async(asgi_app, "GET", "/health"), timeout=1,
            )
            assert status == 200
            assert not finished.is_set(), "Health could not respond until bootstrap work finished"
        finally:
            release.set()
            response = await asyncio.wait_for(request_task, timeout=5)
        return response

    status, _headers, body = asyncio.run(exercise())
    assert status == 200
    payload = _decode_json(body) if path == "/bootstrap-data" else _extract_bootstrap_payload_from_shell(body)
    assert payload["bootstrap"]["startupHydration"]["endpoint"]
    assert finished.is_set()


def test_asgi_news_payload_build_keeps_health_responsive(app, monkeypatch):
    from music_app.routes import web_asgi
    from tests.py.asgi_testing import run_asgi_request_async

    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def blocked_build_news_payload(_request):
        entered.set()
        try:
            release.wait(timeout=3)
            return {
                "shell_layout": {"slots": {"main_content": {"content_kind": "discovery_center_page"}}},
                "discovery_center": {"page_kind": "discovery_center"},
            }
        finally:
            finished.set()

    monkeypatch.setattr(web_asgi, "_build_news_page_payload", blocked_build_news_payload)
    asgi_app = _make_asgi_app(app)

    async def exercise():
        request_task = asyncio.create_task(run_asgi_request_async(asgi_app, "GET", "/news"))
        try:
            assert await asyncio.to_thread(entered.wait, 3), "News payload build did not start"
            status, _headers, _body = await asyncio.wait_for(
                run_asgi_request_async(asgi_app, "GET", "/health"), timeout=1,
            )
            assert status == 200
            assert not finished.is_set(), "Health could not respond until the news payload build finished"
        finally:
            release.set()
            response = await asyncio.wait_for(request_task, timeout=5)
        return response

    status, _headers, body = asyncio.run(exercise())
    assert status == 200
    assert b"<!doctype html>" in body


@pytest.mark.parametrize("path", ["/", "/news"])
def test_asgi_html_render_keeps_health_responsive_during_template_preparation(
    app,
    monkeypatch,
    path,
):
    from music_app.routes import web_asgi
    from tests.py.asgi_testing import run_asgi_request_async

    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    monkeypatch.setattr(
        web_asgi,
        "_build_news_page_payload",
        lambda _request: {
            "shell_layout": {"slots": {"main_content": {"content_kind": "discovery_center_page"}}},
            "discovery_center": {"page_kind": "discovery_center"},
        },
    )
    asgi_app = _make_asgi_app(app)
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    original_template_response = web_asgi._template_response

    def blocked_template_response(request, context):
        entered.set()
        try:
            release.wait(timeout=2)
            return original_template_response(request, context)
        finally:
            finished.set()

    monkeypatch.setattr(web_asgi, "_template_response", blocked_template_response)

    async def exercise():
        request_task = asyncio.create_task(run_asgi_request_async(asgi_app, "GET", path))
        try:
            assert await asyncio.to_thread(entered.wait, 3), "Template preparation did not start"
            status, _headers, _body = await asyncio.wait_for(
                run_asgi_request_async(asgi_app, "GET", "/health"), timeout=1,
            )
            assert status == 200
            assert not finished.is_set(), "Health could not respond until template preparation finished"
        finally:
            release.set()
            response = await asyncio.wait_for(request_task, timeout=5)
        return response

    status, _headers, body = asyncio.run(exercise())
    assert status == 200
    assert b"<!doctype html>" in body
    assert finished.is_set()


def test_asgi_index_and_news_render_current_template_shell(app, monkeypatch):
    from music_app.routes import web_asgi

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(
        web_asgi,
        "_build_news_page_payload",
        lambda _request: {
            "shell_layout": {
                "slots": {
                    "main_content": {
                        "content_kind": "discovery_center_page",
                        "surface_ref": "news",
                    },
                    "app_bar": {
                        "header_surfaces": {
                            "discovery_center": {
                                "page_route": "/news",
                            }
                        }
                    },
                },
            },
            "discovery_center": {
                "page_kind": "discovery_center",
                "active_tab": "history",
                "active_source": "suggestion",
                "page_title": "Discovery Center",
                "page_subtitle": "",
                "supported_tabs": ["history"],
                "summary_route": "/news-center/summary",
                "entries_route": "/news-center/entries?tab=history&source=suggestion",
                "preferences_route": "/news-center/preferences",
                "summary": {"drawer_preview": {"empty_state": {"detail": ""}}},
            },
        },
    )
    monkeypatch.setattr(
        web_asgi,
        "PostgresLibraryBrowseRepository",
        lambda _config: SimpleNamespace(
            build_root_startup_preview_payload=lambda **_kwargs: {
                "artists_sidebar": [],
                "artist_groups": [],
                "artist_count": 0,
                "album_count": 0,
                "selected_artist": "",
                "payload_tier": "sidebar",
                "gallery_display_mode": "covers",
            },
            build_root_sidebar_payload=lambda **_kwargs: {
                "artists_sidebar": [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}],
                "artist_count": 1,
                "album_count": 1,
                "selected_artist": "",
                "payload_tier": "sidebar",
                "gallery_display_mode": "covers",
            },
            build_projected_root_sidebar_payload=lambda **_kwargs: {
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                ],
                "artist_count": 1,
                "show_all_artists_sidebar_link": True,
            },
            build_selected_artist_payload=lambda **_kwargs: {
                "selected_artist": "Broadcast",
                "selected_artist_family_display_mode": "chronological",
                "artists_sidebar": [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}],
                "artist_count": 1,
                "album_count": 1,
                "gallery_display_mode": "covers",
                "payload_tier": "full",
                "surface": {"active_surface": "albums"},
                "shell_layout": {"active_surface": "albums"},
            },
        ),
    )
    assert not hasattr(web_asgi, "flask_web")

    asgi_app = _make_asgi_app()
    asgi_app.state.flask_app = _FatalFlaskBridge()
    index_status, _index_headers, index_body = _run_asgi_request(asgi_app, "GET", "/")
    bootstrap_status, _bootstrap_headers, bootstrap_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/bootstrap-data",
        query={
            "artist": "Broadcast",
            "gallery_display": "covers",
            "family_display": "chronological",
        },
    )
    news_status, _news_headers, news_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/news",
        query={"tab": "history", "source": "suggestion"},
    )

    assert index_status == 200
    assert b"<!doctype html>" in index_body
    assert re.search(rb'src="/static/app\.js\?v=[^"]+"', index_body)
    assert b"window.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__" in index_body
    assert bootstrap_status == 200
    bootstrap_payload = _decode_json(bootstrap_body)
    assert bootstrap_payload["initial_view"]["gallery_display_mode"] == "covers"
    assert bootstrap_payload["initial_view"]["selected_artist_family_display_mode"] == "chronological"
    assert news_status == 200
    assert b'data-shell-content-kind="discovery_center_page"' in news_body
    assert b"Discovery Center" in news_body


def test_selected_artist_search_reload_requests_lightweight_summary(monkeypatch):
    from starlette.datastructures import QueryParams
    from music_app.routes import web_asgi

    captured = []

    class SummaryRepository:
        def __init__(self, _config):
            pass

        def build_selected_artist_payload(self, *, query_params, library_state):
            captured.append(query_params)
            return {"selected_artist": "Hans Zimmer", "artist_groups": [], "artists_sidebar": []}

    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", SummaryRepository)
    web_asgi._build_postgres_selected_artist_startup_view(
        config={}, library_state={},
        query_args=QueryParams("artist=Hans+Zimmer&q=hans+zimmer&category=hoard&category=main_library"),
    )
    assert captured[0].get("payload_tier") == "gallery_summary"
    assert captured[0].get("q") == "hans zimmer"
    assert captured[0].getlist("category") == ["hoard", "main_library"]
    assert captured[0].get("root_sidebar") is None


def test_index_bootstrap_defers_selected_artist_gallery_until_runtime_hydration(monkeypatch):
    from starlette.datastructures import QueryParams

    from music_app.routes import web_asgi

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(
        web_asgi,
        "_build_postgres_selected_artist_startup_view",
        lambda **_kwargs: pytest.fail("index bootstrap must not build the selected-artist gallery"),
    )

    payload, _, startup_preview = web_asgi._build_bootstrap_payload(
        query_args=QueryParams("surface=albums&artist=Broadcast"),
        config={"MUSIC_DIR": "C:/Music", "APP_NAME": "Album Haven"},
        logger=None,
        library_state={},
        query_raw="",
        selected_artist="Broadcast",
        refreshed=False,
        request_started_epoch_ms=1,
        defer_selected_artist_startup=True,
    )

    assert payload["initial_view"]["selected_artist"] == "Broadcast"
    assert payload["initial_view"]["artist_groups"] == []
    assert payload["bootstrap"]["startupHydration"]["required"] is True
    assert payload["bootstrap"]["startupHydration"]["endpoint"] == (
        "/view-data?surface=albums&root_sidebar=1&artist=Broadcast"
    )
    assert payload["bootstrap"]["startupPreview"]["renderedGalleryMarkup"] is False
    assert startup_preview["gallery_html"] == ""


def _saved_sources_context(sources, surface="private_web"):
    return {"client_surface_class": surface, "profiles": {
        "web_desktop": {"gallerySources": sources},
        "mobile": {"gallerySources": {"main_library": True, "new_arrivals": True, "hoard": True}},
    }}


@pytest.mark.parametrize("address, expected", [
    ("surface=albums&q=Roots", ["main_library", "new_arrivals"]),
    ("surface=albums&q=Roots&category=hoard", ["hoard"]),
    ("surface=albums&gallery_scope=new_arrivals", []),
    ("surface=home", []),
])
def test_a_gallery_address_naming_no_source_opens_with_the_saved_sources(address, expected):
    from starlette.datastructures import QueryParams
    from music_app.routes import web_asgi

    context = _saved_sources_context({"main_library": True, "new_arrivals": True, "hoard": False})
    query_args = web_asgi._with_saved_gallery_sources(QueryParams(address), context, "Mozilla/5.0 (Windows NT 10.0)")

    assert query_args.getlist("category") == (expected or QueryParams(address).getlist("category"))
    assert query_args.get("q") == QueryParams(address).get("q")


def test_saved_sources_follow_the_request_profile_and_ignore_all_or_none():
    from music_app.services.client_layout_preferences import request_client_profile, saved_gallery_categories

    assert request_client_profile("Mozilla/5.0 (Windows NT 10.0)", "private_web") == "web_desktop"
    assert request_client_profile("Mozilla/5.0 (Linux; Android 14)", "private_web") == "mobile"
    assert request_client_profile("anything", "mobile") == "mobile"
    assert request_client_profile("Mozilla/5.0 (Linux; Android 14)", "tv") == "tv"
    hoard_only = _saved_sources_context({"main_library": False, "new_arrivals": False, "hoard": True})
    assert saved_gallery_categories(hoard_only, "web_desktop") == ["hoard"]
    assert saved_gallery_categories(hoard_only, "mobile") == []
    assert saved_gallery_categories(_saved_sources_context({"main_library": False, "new_arrivals": False, "hoard": False}), "web_desktop") == []
    assert saved_gallery_categories({"profiles": {}}, "tv") == []


def test_saved_sources_reach_the_startup_hydration_request(monkeypatch):
    from music_app.routes import web_asgi

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    query_args = web_asgi._with_saved_gallery_sources(
        web_asgi.QueryParams("surface=albums&q=Roots"),
        _saved_sources_context({"main_library": True, "new_arrivals": False, "hoard": False}),
        "Mozilla/5.0 (Windows NT 10.0)",
    )
    payload, _, _ = web_asgi._build_bootstrap_payload(
        query_args=query_args,
        config={"MUSIC_DIR": "C:/Music", "APP_NAME": "Album Haven"},
        logger=None,
        library_state={},
        query_raw="Roots",
        selected_artist="",
        refreshed=False,
        request_started_epoch_ms=1,
        defer_selected_artist_startup=True,
    )

    assert payload["initial_view"]["visible_library_categories"] == ["main_library"]
    endpoint = payload["bootstrap"]["startupHydration"]["endpoint"]
    assert parse_qs(urlsplit(endpoint).query)["category"] == ["main_library"]


@pytest.mark.parametrize("requested_tier, expected_tier", [(None, "gallery_summary"), ("full", "full")])
def test_selected_artist_startup_requests_summary_without_losing_repeated_filters(monkeypatch, requested_tier, expected_tier):
    from starlette.datastructures import QueryParams
    from music_app.routes import web_asgi

    captured = []
    projected = []

    class SummaryRepository:
        def __init__(self, _config):
            pass

        def build_selected_artist_payload(self, *, query_params, library_state):
            captured.append(query_params)
            return {
                "selected_artist": "Broadcast",
                "artist_groups": [
                    {
                        "artist": "Broadcast",
                        "artist_display": "Broadcast",
                        "albums": [{"key": "album-1"}],
                    },
                ],
                "primary_artist_groups": [
                    {
                        "artist": "Broadcast",
                        "artist_display": "Broadcast",
                        "albums": [{"key": "album-1"}],
                    },
                ],
            }

        def build_root_startup_preview_payload(self, **_kwargs):
            raise AssertionError("selected startup must defer the complete root sidebar")

        def build_root_sidebar_payload(self, *, query_params):
            raise AssertionError("selected startup must not build the full root payload")

        def build_projected_root_sidebar_payload(self, *, query_params):
            projected.append(query_params)
            return {
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                    {"artist": "Mono", "artist_display": "Mono", "count": 2},
                ],
                "artist_count": 2,
                "album_count": 3,
                "show_all_artists_sidebar_link": True,
            }

    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", SummaryRepository)
    params = [("artist", "Broadcast"), ("category", "hoard"), ("category", "main_library")]
    if requested_tier:
        params.append(("payload_tier", requested_tier))
    initial_view, _elapsed_ms = web_asgi._build_postgres_selected_artist_startup_view(
        config={}, query_args=QueryParams(params), library_state={},
    )
    assert captured[0].get("payload_tier") == expected_tier
    assert captured[0].get("root_sidebar") == "1"
    assert captured[0].getlist("category") == ["hoard", "main_library"]
    assert len(captured) == 1
    assert projected[0].getlist("category") == ["hoard", "main_library"]
    assert initial_view["selected_artist"] == "Broadcast"
    assert initial_view["artists_sidebar"] == [
        {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
        {"artist": "Mono", "artist_display": "Mono", "count": 2},
    ]
    assert initial_view["initial_view_partial"] is True


def test_bootstrap_direct_selected_artist_urls_keep_query_and_sidebar_context_distinct(
    app,
    monkeypatch,
):
    from music_app.routes import web_asgi

    full_root_sidebar = [
        {"artist": "Broadcast", "artist_display": "Broadcast", "count": 2},
        {"artist": "Mono", "artist_display": "Mono", "count": 1},
        {"artist": "Stereolab", "artist_display": "Stereolab", "count": 3},
    ]
    filtered_search_sidebar = [
        {"artist": "Broadcast", "artist_display": "Broadcast", "count": 2},
        {"artist": "Stereolab", "artist_display": "Stereolab", "count": 3},
    ]

    class DirectUrlBrowseRepository:
        def __init__(self, config):
            self.config = config

        def build_root_startup_preview_payload(
            self,
            *,
            query_params=None,
            library_state=None,
            sidebar_only=False,
        ):
            raise AssertionError("selected startup must defer the complete root sidebar")

        def build_projected_root_sidebar_payload(self, *, query_params=None):
            assert not str((query_params or {}).get("q") or "").strip()
            return {
                "artists_sidebar": full_root_sidebar,
                "artist_count": len(full_root_sidebar),
                "album_count": 6,
                "show_all_artists_sidebar_link": True,
            }

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            query = str((query_params or {}).get("q") or "").strip()
            payload = web_asgi._build_empty_initial_view(
                config=self.config,
                query_raw=query,
                selected_artist="Broadcast",
                active_surface="albums",
            )
            payload.update(
                {
                    **(
                        {
                            "artists_sidebar": filtered_search_sidebar,
                            "artist_count": len(filtered_search_sidebar),
                        }
                        if query
                        else {}
                    ),
                    "album_count": 1,
                    "payload_tier": "full",
                }
            )
            if not query:
                selected_group = {
                    "artist": "Broadcast",
                    "artist_display": "Broadcast",
                    "albums": [{"key": "album-1"}, {"key": "album-2"}],
                }
                payload["artist_groups"] = [selected_group]
                payload["primary_artist_groups"] = [selected_group]
            if query:
                payload["search_context"] = {
                    "committed_query": query,
                    "selected_artist": "Broadcast",
                    "selected_artist_source": "requested_artist",
                }
            return payload

    monkeypatch.setattr(
        web_asgi,
        "library_browse_postgres_is_effective",
        lambda _config: True,
    )
    monkeypatch.setattr(
        web_asgi,
        "PostgresLibraryBrowseRepository",
        DirectUrlBrowseRepository,
    )
    asgi_app = _make_asgi_app()

    no_query_status, _headers, no_query_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/bootstrap-data",
        query={"surface": "albums", "artist": "Broadcast"},
    )
    query_status, _headers, query_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/bootstrap-data",
        query={
            "surface": "albums",
            "artist": "Broadcast",
            "q": "Tender Buttons",
        },
    )

    assert (no_query_status, query_status) == (200, 200)
    no_query_payload = _decode_json(no_query_body)
    query_payload = _decode_json(query_body)
    no_query_view = no_query_payload["initial_view"]
    query_view = query_payload["initial_view"]
    assert {
        "no_query": {
            "query": no_query_view["query"],
            "has_search_context": "search_context" in no_query_view,
            "selected_artist": no_query_view["selected_artist"],
            "artists_sidebar": no_query_view["artists_sidebar"],
        },
        "with_query": {
            "query": query_view["query"],
            "search_context": query_view.get("search_context"),
            "selected_artist": query_view["selected_artist"],
            "artists_sidebar": query_view["artists_sidebar"],
        },
    } == {
        "no_query": {
            "query": "",
            "has_search_context": False,
            "selected_artist": "Broadcast",
            "artists_sidebar": full_root_sidebar,
        },
        "with_query": {
            "query": "Tender Buttons",
            "search_context": {
                "committed_query": "Tender Buttons",
                "selected_artist": "Broadcast",
                "selected_artist_source": "requested_artist",
            },
            "selected_artist": "Broadcast",
            "artists_sidebar": filtered_search_sidebar,
        },
    }
    assert no_query_payload["bootstrap"]["startupHydration"] == {
        "required": True,
        "trigger": "after_runtime_boot",
        "endpoint": "/view-data?surface=albums&root_sidebar=1&artist=Broadcast",
        "followupEndpoint": "",
        "embeddedViewPatch": None,
        "tier": "full",
        "reason": "preview_requires_full_view_fetch",
    }


def test_asgi_index_claims_pending_cold_scan_and_starts_after_response_without_bridge(app, monkeypatch):
    from music_app.routes import web_asgi

    refresh_calls = []

    def fake_start_background_refresh_for_state(
        library_state,
        config,
        logger,
        *,
        force=False,
        scan_mode="background",
    ):
        refresh_calls.append(
            {
                "library_state": library_state,
                "config": config,
                "logger": logger,
                "force": force,
                "scan_mode": scan_mode,
            }
        )
        library_state["scan_in_progress"] = True
        library_state["scan_mode"] = scan_mode

    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    monkeypatch.setattr(
        web_asgi.state_service,
        "start_background_refresh_for_state",
        fake_start_background_refresh_for_state,
    )

    asgi_app = _make_asgi_app()
    asgi_logger = _RecordingLogger()
    asgi_app.state.logger = asgi_logger
    library_state = asgi_app.state.library_state
    library_state["albums"] = []
    library_state["file_cache"] = {}
    library_state["scan_in_progress"] = False
    library_state["cold_scan_pending"] = True
    library_state["cold_scan_handoff_status"] = "pending"
    asgi_app.state.flask_app = _FatalFlaskBridge()

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/")
    second_status, _second_headers, second_body = _run_asgi_request(asgi_app, "GET", "/")

    assert status == 200
    assert second_status == 200
    assert not re.search(rb'<section\b(?=[^>]*\bid="library-loader")(?=[^>]*\bhidden\b)[^>]*>', body)
    assert b"Waiting for the first albums to become available..." in body
    assert b'<div class="albums-scroll" id="albums-scroll" hidden>' in body
    payload = _extract_bootstrap_payload_from_shell(body)
    second_payload = _extract_bootstrap_payload_from_shell(second_body)
    assert payload["bootstrap"]["scanInProgress"] is True
    assert payload["bootstrap"]["scanMode"] == "background"
    assert payload["bootstrap"]["scanPhase"] == "discovering"
    assert second_payload["bootstrap"]["scanInProgress"] is True
    cover_cache_token = payload["bootstrap"]["coverCacheToken"]
    assert isinstance(cover_cache_token, str)
    assert re.fullmatch(r"[0-9a-f]+", cover_cache_token)
    assert cover_cache_token == startup_bootstrap.COVER_CACHE_PROCESS_TOKEN
    assert second_payload["bootstrap"]["coverCacheToken"] == cover_cache_token
    assert library_state["cold_scan_pending"] is False
    assert library_state["cold_scan_handoff_status"] == "started"
    assert refresh_calls == [
        {
            "library_state": library_state,
            "config": asgi_app.state.config,
            "logger": asgi_logger,
            "force": False,
            "scan_mode": "background",
        }
    ]


def test_asgi_index_does_not_cold_scan_when_a_filter_hides_existing_inventory(
    monkeypatch,
):
    from music_app.routes import web_asgi

    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    refresh_calls = []
    monkeypatch.setattr(
        web_asgi.state_service,
        "start_background_refresh_for_state",
        lambda *args, **kwargs: refresh_calls.append((args, kwargs)),
    )
    asgi_app = _make_asgi_app()
    library_state = asgi_app.state.library_state
    library_state.update(
        {
            "albums": [{"key": "existing-album"}],
            "file_cache": {
                "C:/Music/Existing Artist/Existing Album/01 Existing.mp3": {}
            },
            "scan_in_progress": False,
            "cold_scan_pending": False,
            "cold_scan_handoff_status": "idle",
        }
    )

    status, _headers, _body = _run_asgi_request(
        asgi_app,
        "GET",
        "/",
        query={"category": "hoard"},
    )

    assert status == 200
    assert refresh_calls == []
    assert library_state["cold_scan_pending"] is False
    assert library_state["cold_scan_handoff_status"] == "idle"


@pytest.mark.parametrize(
    ("full_rescan", "expected_force", "expected_scan_mode"),
    [
        (False, True, "background"),
        (True, True, "manual_full_rescan"),
    ],
)
def test_asgi_refresh_api_preserves_incremental_and_full_rescan_modes(
    app,
    monkeypatch,
    full_rescan,
    expected_force,
    expected_scan_mode,
):
    from music_app.routes import web_asgi

    refresh_calls = []

    def fake_start_background_refresh_for_state(
        library_state,
        config,
        logger,
        *,
        force=False,
        scan_mode="background",
        accepted_state_updates=None,
    ):
        refresh_calls.append({"force": force, "scan_mode": scan_mode})
        library_state.update(accepted_state_updates or {})
        return True

    monkeypatch.setattr(
        web_asgi.state_service,
        "start_background_refresh_for_state",
        fake_start_background_refresh_for_state,
    )

    asgi_app = _make_asgi_app()
    asgi_app.state.library_state["albums"] = [{"name": "Existing album"}]
    asgi_app.state.flask_app = _FatalFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/refresh-api",
        json_body={"full_rescan": full_rescan},
    )

    assert status == 200
    assert _decode_json(body) == {"ok": True, "full_rescan": full_rescan}
    assert refresh_calls == [
        {"force": expected_force, "scan_mode": expected_scan_mode},
    ]
    assert asgi_app.state.library_state.get("rescan_ignore_existing_cache") is full_rescan


def test_asgi_full_rescan_acknowledges_without_hydrating_legacy_runtime_albums(
    app,
    monkeypatch,
):
    from music_app.routes import web_asgi

    monkeypatch.setattr(
        web_asgi.state_service,
        "hydrate_library_state_for_config",
        lambda *args, **kwargs: pytest.fail("full rescan route must not hydrate synchronously"),
    )
    monkeypatch.setattr(
        web_asgi.state_service,
        "start_background_refresh_for_state",
        lambda *args, **kwargs: True,
    )

    asgi_app = _make_asgi_app()
    asgi_app.state.library_state["albums"] = []
    asgi_app.state.flask_app = _FatalFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/refresh-api",
        json_body={"full_rescan": True},
    )

    assert status == 200
    assert _decode_json(body) == {"ok": True, "full_rescan": True}


def test_asgi_refresh_api_rejects_duplicate_full_rescan_without_resetting_active_progress(
    app,
    monkeypatch,
):
    from music_app.routes import web_asgi

    def reject_active_refresh(
        library_state,
        config,
        logger,
        *,
        force=False,
        scan_mode="background",
        accepted_state_updates=None,
    ):
        assert force is True
        assert scan_mode == "manual_full_rescan"
        assert accepted_state_updates["scan_processed"] == 0
        return False

    monkeypatch.setattr(
        web_asgi.state_service,
        "start_background_refresh_for_state",
        reject_active_refresh,
    )

    asgi_app = _make_asgi_app()
    library_state = asgi_app.state.library_state
    library_state.update(
        {
            "albums": [{"name": "Existing album"}],
            "scan_in_progress": True,
            "scan_mode": "manual_full_rescan",
            "scan_processed": 578,
            "scan_total": 5389,
            "scan_current_path": "Artist/Album",
            "scan_progress_samples": [1, 2, 3],
        }
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/refresh-api",
        json_body={"full_rescan": True},
    )

    assert status == 409
    assert _decode_json(body) == {
        "ok": False,
        "already_running": True,
        "error_code": "already_running",
        "error": "Library scan is already running.",
        "full_rescan": True,
    }
    assert library_state["scan_processed"] == 578
    assert library_state["scan_total"] == 5389
    assert library_state["scan_current_path"] == "Artist/Album"
    assert library_state["scan_progress_samples"] == [1, 2, 3]


def test_asgi_index_records_cold_scan_handoff_failure(app, monkeypatch):
    from music_app.routes import web_asgi

    start_calls = 0
    handoff_error = RuntimeError("executor unavailable")

    def fail_once(*_args, **_kwargs):
        nonlocal start_calls
        start_calls += 1
        if start_calls == 1:
            raise handoff_error

    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    monkeypatch.setattr(web_asgi.state_service, "start_background_refresh_for_state", fail_once)
    asgi_app = _make_asgi_app()
    asgi_logger = _RecordingLogger()
    asgi_app.state.logger = asgi_logger
    library_state = asgi_app.state.library_state
    library_state["cold_scan_pending"] = True
    library_state["cold_scan_handoff_status"] = "pending"

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/")

    assert status == 200
    assert _extract_bootstrap_payload_from_shell(body)["bootstrap"]["scanPhase"] == "discovering"
    assert library_state["cold_scan_handoff_status"] == "failed"
    assert library_state["cold_scan_pending"] is True
    assert library_state["scan_in_progress"] is False
    assert library_state["scan_phase"] == "idle"
    assert library_state["scan_mode"] == "idle"
    assert library_state["cold_scan_handoff_error"] == "Cold-start scan handoff failed: executor unavailable"
    assert library_state["last_error"] == library_state["cold_scan_handoff_error"]
    assert asgi_logger.exceptions == [("Cold-start scan handoff failed", ())]
    assert asgi_logger.exception_kwargs == [{"exc_info": handoff_error}]
    assert handoff_error.__traceback__ is not None

    retry_status, _retry_headers, _retry_body = _run_asgi_request(asgi_app, "GET", "/")
    assert retry_status == 200
    assert start_calls == 2
    assert library_state["cold_scan_pending"] is False
    assert library_state["cold_scan_handoff_status"] == "started"


def test_pending_cold_scan_claim_is_atomic_across_concurrent_roots():
    from concurrent.futures import ThreadPoolExecutor

    from music_app.routes import web_asgi

    asgi_app = _make_asgi_app()
    request = SimpleNamespace(app=asgi_app)
    library_state = asgi_app.state.library_state
    library_state["cold_scan_pending"] = True
    library_state["cold_scan_handoff_status"] = "pending"

    with ThreadPoolExecutor(max_workers=8) as executor:
        claims = list(executor.map(lambda _index: web_asgi._claim_pending_cold_scan(request), range(16)))

    assert len([claim for claim in claims if claim is not None]) == 1
    assert claims.count(None) == 15
    assert library_state["cold_scan_pending"] is False
    assert library_state["cold_scan_handoff_status"] == "claimed"


def test_stale_cold_scan_claim_can_be_reclaimed_without_old_task_starting(monkeypatch):
    from music_app.routes import web_asgi

    asgi_app = _make_asgi_app()
    request = SimpleNamespace(app=asgi_app)
    state = asgi_app.state.library_state
    state["cold_scan_pending"] = True
    first_token = web_asgi._claim_pending_cold_scan(request)
    state["cold_scan_claimed_at"] = 0.0

    second_token = web_asgi._claim_pending_cold_scan(request)
    starts = []
    monkeypatch.setattr(web_asgi.state_service, "start_background_refresh_for_state", lambda *_a, **_k: starts.append(True))
    web_asgi._start_claimed_cold_scan(request, first_token)
    web_asgi._start_claimed_cold_scan(request, second_token)

    assert second_token == first_token + 1
    assert starts == [True]


def test_cold_scan_start_failure_rolls_back_atomically_before_stale_reclaim(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from music_app.routes import web_asgi

    asgi_app = _make_asgi_app()
    request = SimpleNamespace(app=asgi_app)
    state = asgi_app.state.library_state
    state["cold_scan_pending"] = True
    first_token = web_asgi._claim_pending_cold_scan(request)
    state["cold_scan_claimed_at"] = 0.0
    start_entered = Event()
    reclaim_attempted = Event()
    allow_failure = Event()
    start_calls = 0

    def fail_then_start(*_args, **_kwargs):
        nonlocal start_calls
        start_calls += 1
        if start_calls == 1:
            start_entered.set()
            assert allow_failure.wait(timeout=5)
            state["scan_in_progress"] = True
            state["scan_phase"] = "discovering"
            state["scan_mode"] = "background"
            raise RuntimeError("submit failed")
        state["scan_in_progress"] = True
        state["scan_phase"] = "discovering"
        state["scan_mode"] = "background"

    def attempt_reclaim():
        reclaim_attempted.set()
        return web_asgi._claim_pending_cold_scan(request)

    monkeypatch.setattr(web_asgi.state_service, "start_background_refresh_for_state", fail_then_start)
    with ThreadPoolExecutor(max_workers=2) as executor:
        start_future = executor.submit(web_asgi._start_claimed_cold_scan, request, first_token)
        assert start_entered.wait(timeout=5)
        reclaim_future = executor.submit(attempt_reclaim)
        assert reclaim_attempted.wait(timeout=5)
        allow_failure.set()
        start_future.result(timeout=5)
        second_token = reclaim_future.result(timeout=5)

    assert second_token == first_token + 1
    assert state["scan_in_progress"] is False
    assert state["scan_phase"] == "idle"
    assert state["scan_mode"] == "idle"
    assert state["cold_scan_handoff_status"] == "claimed"
    web_asgi._start_claimed_cold_scan(request, second_token)
    assert start_calls == 2
    assert state["scan_in_progress"] is True
    assert state["cold_scan_handoff_status"] == "started"


def test_status_projects_pending_discovery_without_claiming_or_starting():
    asgi_app = _make_asgi_app()
    state = asgi_app.state.library_state
    state["cold_scan_pending"] = True
    state["cold_scan_handoff_status"] = "pending"

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/status")

    assert status == 200
    payload = _decode_json(body)
    assert payload["scan_in_progress"] is True
    assert payload["scan_phase"] == "discovering"
    assert state["cold_scan_pending"] is True
    assert state["cold_scan_handoff_status"] == "pending"


def test_root_render_failure_leaves_cold_scan_pending_for_next_root(monkeypatch):
    from music_app.routes import web_asgi

    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    asgi_app = _make_asgi_app()
    state = asgi_app.state.library_state
    state["cold_scan_pending"] = True
    state["cold_scan_handoff_status"] = "pending"
    original_template_response = web_asgi._template_response
    calls = 0

    def fail_once(request, context):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("template failed")
        return original_template_response(request, context)

    starts = []
    monkeypatch.setattr(web_asgi, "_template_response", fail_once)
    monkeypatch.setattr(web_asgi.state_service, "start_background_refresh_for_state", lambda *_a, **_k: starts.append(True))

    with pytest.raises(RuntimeError, match="template failed"):
        _run_asgi_request(asgi_app, "GET", "/")
    assert state["cold_scan_pending"] is True

    status, _headers, _body = _run_asgi_request(asgi_app, "GET", "/")
    assert status == 200
    assert starts == [True]


def test_asgi_bootstrap_and_refresh_routes_preserve_payloads_and_redirect(app, monkeypatch):
    from music_app.routes import web_asgi

    refresh_calls = []
    cancel_calls = []
    selected_view_calls = []
    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)

    class SelectedSearchBrowseRepository:
        def __init__(self, config):
            self.config = config

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            selected_view_calls.append(
                {
                    "query": str(query_params.get("q") or ""),
                    "artist": str(query_params.get("artist") or ""),
                    "related_artists": list(query_params.getlist("related_artist")),
                    "categories": list(query_params.getlist("category")),
                    "gallery_scope": str(query_params.get("gallery_scope") or ""),
                    "gallery_display": str(query_params.get("gallery_display") or ""),
                    "gallery_scale_percent": str(
                        query_params.get("gallery_scale_percent") or ""
                    ),
                    "family_display": str(query_params.get("family_display") or ""),
                    "library_state": library_state,
                }
            )
            artist_group = {
                "artist": "Mono",
                "artist_display": "Mono",
                "albums": [],
            }
            payload = web_asgi._build_empty_initial_view(
                config=self.config,
                query_raw="mono",
                selected_artist="Mono",
                active_surface="albums",
                related_filter_artists=["Explosions in the Sky", "Mogwai"],
                selected_artist_family_display_mode="chronological",
                gallery_scope="new_arrivals",
                gallery_display_mode="covers",
                gallery_scale_percent=135,
                visible_library_categories=["new_arrivals"],
            )
            payload.update(
                {
                    "artist_groups": [artist_group],
                    "primary_artist_groups": [artist_group],
                    "artists_sidebar": [
                        {
                            "artist": "Mono",
                            "artist_display": "Mono",
                            "count": 1,
                        }
                    ],
                    "artist_count": 1,
                    "album_count": 1,
                    "payload_tier": "full",
                    "search_context": {
                        "committed_query": "mono",
                        "selected_artist": "Mono",
                        "selected_artist_source": "requested_artist",
                    },
                }
            )
            return payload

    monkeypatch.setattr(
        web_asgi,
        "PostgresLibraryBrowseRepository",
        SelectedSearchBrowseRepository,
    )

    def fake_start_background_refresh_for_state(
        library_state,
        config,
        logger,
        *,
        force=False,
        scan_mode="background",
        accepted_state_updates=None,
    ):
        refresh_calls.append(
            {
                "library_state": library_state,
                "config": config,
                "logger": logger,
                "force": force,
                "scan_mode": scan_mode,
            }
        )
        library_state.update(accepted_state_updates or {})
        return True

    def fake_cancel_background_refresh_for_state(library_state):
        cancel_calls.append(library_state)
        return True

    monkeypatch.setattr(
        web_asgi.state_service,
        "start_background_refresh_for_state",
        fake_start_background_refresh_for_state,
    )
    monkeypatch.setattr(
        web_asgi.state_service,
        "cancel_background_refresh_for_state",
        fake_cancel_background_refresh_for_state,
    )

    asgi_app = _make_asgi_app()
    _configure_selected_postgres_library_roots(asgi_app.state.config, monkeypatch)
    asgi_logger = _RecordingLogger()
    asgi_app.state.logger = asgi_logger
    library_state = asgi_app.state.library_state
    library_state["albums"] = []
    library_state["scan_processed"] = 12
    library_state["scan_total"] = 34
    library_state["scan_started_at"] = 56.0
    library_state["scan_current_path"] = "Artist/Album"
    library_state["scan_elapsed_seconds"] = 78.0
    library_state["scan_estimated_remaining_seconds"] = 90.0
    library_state["scan_files_per_second"] = 3.5
    library_state["scan_bytes_processed"] = 1024
    library_state["scan_total_bytes"] = 2048
    library_state["scan_album_folders_processed"] = 4
    library_state["scan_album_folders_total"] = 5
    library_state["scan_progress_samples"] = [1, 2, 3]
    fatal_bridge = _FatalFlaskBridge()
    asgi_app.state.flask_app = fatal_bridge
    bootstrap_status, _bootstrap_headers, bootstrap_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/bootstrap-data",
        query={
            "refreshed": "1",
            "q": "mono",
            "artist": "Mono",
            "related_artist": ["Explosions in the Sky", "Mogwai"],
            "category": ["main_library", "new_arrivals"],
            "gallery_scope": "new_arrivals",
            "gallery_display": "covers",
            "gallery_scale_percent": "135",
            "family_display": "chronological",
        },
    )
    refresh_api_status, _refresh_api_headers, refresh_api_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/refresh-api",
        json_body={"full_rescan": True},
    )
    cancel_status, _cancel_headers, cancel_body = _run_asgi_request(asgi_app, "POST", "/cancel-refresh-api")

    assert bootstrap_status == 200
    payload = _decode_json(bootstrap_body)
    assert payload["bootstrap"]["refreshed"] is True
    assert payload["bootstrap"]["startupPreview"]["mode"] == "full_view"
    assert payload["bootstrap"]["startupHydration"]["required"] is False
    assert payload["bootstrap"]["startupHydration"]["trigger"] == "none"
    assert payload["initial_view"]["query"] == "mono"
    assert payload["initial_view"]["selected_artist"] == "Mono"
    assert payload["initial_view"]["search_context"] == {
        "committed_query": "mono",
        "selected_artist": "Mono",
        "selected_artist_source": "requested_artist",
    }
    hydration_endpoint = payload["bootstrap"]["startupHydration"]["endpoint"]
    assert hydration_endpoint.startswith("/view-data?")
    assert "payload_tier=sidebar" not in hydration_endpoint
    assert "q=mono" in hydration_endpoint
    assert "artist=Mono" in hydration_endpoint
    assert "related_artist=Explosions+in+the+Sky" in hydration_endpoint
    assert "related_artist=Mogwai" in hydration_endpoint
    assert "category=new_arrivals" in hydration_endpoint
    assert "category=main_library" not in hydration_endpoint
    assert "gallery_scope=new_arrivals" in hydration_endpoint
    assert "gallery_display=covers" in hydration_endpoint
    assert "gallery_scale_percent=135" in hydration_endpoint
    assert "family_display=chronological" in hydration_endpoint
    assert payload["bootstrap"]["startupHydration"]["followupEndpoint"] == ""
    assert payload["bootstrap"]["startupHydration"]["tier"] == "full"
    assert selected_view_calls == [
        {
            "query": "mono",
            "artist": "Mono",
            "related_artists": ["Explosions in the Sky", "Mogwai"],
            "categories": ["main_library", "new_arrivals"],
            "gallery_scope": "new_arrivals",
            "gallery_display": "covers",
            "gallery_scale_percent": "135",
            "family_display": "chronological",
            "library_state": library_state,
        }
    ]
    assert refresh_api_status == 200
    assert _decode_json(refresh_api_body) == {"ok": True, "full_rescan": True}
    assert cancel_status == 200
    assert _decode_json(cancel_body) == {"ok": True, "cancelled": True}
    assert refresh_calls == [
        {
            "library_state": library_state,
            "config": asgi_app.state.config,
            "logger": asgi_logger,
            "force": True,
            "scan_mode": "manual_full_rescan",
        },
    ]
    assert cancel_calls == [library_state]
    assert library_state["rescan_ignore_existing_cache"] is True
    assert library_state["scan_processed"] == 0
    assert library_state["scan_total"] == 0
    assert library_state["scan_started_at"] == 0.0
    assert library_state["scan_current_path"] == ""
    assert library_state["scan_elapsed_seconds"] == 0.0
    assert library_state["scan_estimated_remaining_seconds"] == 0.0
    assert library_state["scan_files_per_second"] == 0.0
    assert library_state["scan_bytes_processed"] == 0
    assert library_state["scan_total_bytes"] == 0
    assert library_state["scan_album_folders_processed"] == 0
    assert library_state["scan_album_folders_total"] == 0
    assert library_state["scan_progress_samples"] == []


def _stub_view_data_shapes_none_of_postgres(monkeypatch, api_read_asgi_routes):
    """A /view-data request that none of the Postgres reads answers, with in-memory hydration and building recorded."""
    calls = []
    monkeypatch.setattr(api_read_asgi_routes, "_is_postgres_root_sidebar_request", lambda _request: False)
    monkeypatch.setattr(api_read_asgi_routes, "_is_postgres_selected_artist_request", lambda _request: False)
    monkeypatch.setattr(api_read_asgi_routes, "_is_postgres_album_search_request", lambda _request: False)
    monkeypatch.setattr(api_read_asgi_routes, "_is_postgres_root_album_browse_request", lambda _request: False)
    monkeypatch.setattr(api_read_asgi_routes, "_unsupported_postgres_album_search_response", lambda _request: None)
    monkeypatch.setattr(api_read_asgi_routes, "_unsupported_postgres_root_album_browse_response", lambda _request: None)
    monkeypatch.setattr(api_read_asgi_routes, "request_library_hydration_for_state",
                        lambda *_args, **_kwargs: calls.append("hydrate") or True)
    return calls


@pytest.mark.parametrize("query", [{"surface": "albums"}, {"surface": "albums", "omit_sidebar": "1"}])
def test_asgi_view_data_never_hydrates_or_builds_the_in_memory_library(app, monkeypatch, query):
    """Audit 2026-12-09 L20: persistence is Postgres-only. A request shape no Postgres read answers is a 400; it never
    hydrates the in-memory library or builds a view from it (formerly: it hydrated, then built from the file payload)."""
    from music_app.routes import api_read_asgi_routes

    calls = _stub_view_data_shapes_none_of_postgres(monkeypatch, api_read_asgi_routes)
    asgi_app = _make_asgi_app(app)
    asgi_app.state.library_state["albums"] = []
    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/view-data", query=query)

    assert status == 400
    assert _decode_json(body)["error_code"] == "unsupported_view_data_request"
    assert calls == []


def test_a_page_loaded_before_its_track_moved_plays_it_from_its_new_file(app, monkeypatch):
    # The page still names the old path; the track's moved-path row points it at the file the track has now.
    _authorize_loop_fixture(monkeypatch)
    from music_app.services.library_roots import normalize_library_root_settings

    settings = normalize_library_root_settings(
        {}, fallback_main_root=Path(app.config["MUSIC_DIR"]).expanduser().resolve(strict=False))
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    monkeypatch.setattr("music_app.services.library_roots.PostgresLibraryRootSettingsStore",
                        lambda config: SimpleNamespace(load_settings=lambda: dict(settings)))
    old_path = (Path(app.config["MUSIC_DIR"]) / "Shared Album" / "05 - Lantern.mp3").resolve()
    new_path = (Path(app.config["MUSIC_DIR"]) / "2019 - Various Artists - Northern Tales"
                / "07 - Lantern Song.mp3").resolve()
    new_path.parent.mkdir(parents=True, exist_ok=True)
    new_path.write_bytes(b"moved-track")
    asgi_app = _make_asgi_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    name_track_file(asgi_app, new_path)
    asgi_app.state.track_reference_store.moved[(1, str(old_path))] = str(new_path)

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/track", query={"path": str(old_path)})
    unknown_status, *_rest = _run_asgi_request(
        asgi_app, "GET", "/track", query={"path": str(old_path.with_name("never.mp3"))})

    assert (status, body) == (200, b"moved-track")
    assert unknown_status == 404


def test_asgi_track_cover_and_loop_media_preserve_private_file_policy(app, monkeypatch):
    _authorize_loop_fixture(monkeypatch)
    from music_app.services.library_roots import normalize_library_root_settings

    persisted_root_settings = normalize_library_root_settings(
        {},
        fallback_main_root=Path(app.config["MUSIC_DIR"]).expanduser().resolve(strict=False),
    )
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"

    class FakePostgresLibraryRootSettingsStore:
        def __init__(self, config):
            self._config = config

        def load_settings(self):
            return dict(persisted_root_settings)

    persisted_loops: list[dict[str, object]] = []

    class FakeSavedLoopsPostgresAdapter:
        def __init__(self, config):
            self._config = config

        def load_loops(self):
            return list(persisted_loops)

        def load_scoped_loops(self, **scope):
            assert scope == {"account_id": 7, "library_id": 9}
            return list(persisted_loops)

        def is_unique_scoped_artifact(self, **scope):
            return True

        def save_loops(self, loops):
            persisted_loops[:] = [dict(item) for item in loops]

    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresLibraryRootSettingsStore,
    )
    monkeypatch.setattr(
        "music_app.services.loops.SavedLoopsPostgresAdapter",
        FakeSavedLoopsPostgresAdapter,
    )
    monkeypatch.setattr(
        "music_app.services.loops.select_runtime_persistence_adapter",
        lambda seam_id, config: SimpleNamespace(seam_id=seam_id, effective_backend="postgres"),
    )

    track_path = (Path(app.config["MUSIC_DIR"]) / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track-bytes")
    cover_path = track_path.with_name("cover.jpg")
    cover_path.write_bytes(b"cover-bytes")
    outside_path = (Path(app.config["MUSIC_DIR"]).parent / "Outside" / "song.mp3").resolve()
    outside_path.parent.mkdir(parents=True, exist_ok=True)
    outside_path.write_bytes(b"outside")

    loop_path = (loops_dir(app.config) / "loop-1.mp3").resolve()
    loop_path.write_bytes(b"loop-bytes")
    outside_loop_path = (Path(app.config["DATA_DIR"]) / "outside-loop.mp3").resolve()
    outside_loop_path.write_bytes(b"outside-loop")
    save_loops(
        app.config,
        [
            {"id": "loop-1", "path": str(loop_path)},
            {"id": "outside-loop", "path": str(outside_loop_path)},
        ],
    )

    preview_path = (loop_previews_dir(app.config, account_id=7, library_id=9) / "loop-1_pplus1.mp3").resolve()
    preview_path.write_bytes(b"preview-bytes")

    asgi_app = _make_asgi_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    name_track_file(asgi_app, track_path)
    name_track_file(asgi_app, outside_path)
    name_track_file(asgi_app, cover_path, library_id=2)
    track_status, track_headers, track_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/track",
        query={"path": str(track_path)},
    )
    rejected_track_status, _rejected_track_headers, _rejected_track_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/track",
        query={"path": str(outside_path)},
    )
    # An image under the root is not a track of this library (only another's): never served.
    non_track_status, _non_track_headers, _non_track_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/track",
        query={"path": str(cover_path)},
    )
    cover_status, cover_headers, cover_body = _run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={},
    )
    rejected_cover_status, rejected_cover_headers, rejected_cover_body = _run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, outside_path),
        query={},
    )
    revalidated_cover_status, revalidated_cover_headers, revalidated_cover_body = _run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={},
        headers={"if-none-match": cover_headers["etag"]},
    )
    revalidated_cover_mtime_status, revalidated_cover_mtime_headers, revalidated_cover_mtime_body = (
        _run_asgi_request(
            asgi_app,
            "GET",
            cover_reference_url(asgi_app, cover_path),
            query={},
            headers={"if-modified-since": cover_headers["last-modified"]},
        )
    )
    revalidated_track_status, revalidated_track_headers, revalidated_track_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/track",
        query={"path": str(track_path)},
        headers={"if-modified-since": track_headers["last-modified"]},
    )
    loop_status, loop_headers, loop_body = _run_asgi_request(asgi_app, "GET", "/loops/media/loop-1")
    revalidated_loop_status, revalidated_loop_headers, revalidated_loop_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/loops/media/loop-1",
        headers={"if-modified-since": loop_headers["last-modified"]},
    )
    rejected_loop_status, rejected_loop_headers, rejected_loop_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/loops/media/outside-loop",
    )
    preview_status, preview_headers, preview_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/loops/pitch-preview/loop-1_pplus1",
    )
    revalidated_preview_status, revalidated_preview_headers, revalidated_preview_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/loops/pitch-preview/loop-1_pplus1",
        headers={"if-modified-since": preview_headers["last-modified"]},
    )
    missing_preview_status, missing_preview_headers, missing_preview_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/loops/pitch-preview/missing-preview",
    )

    assert track_status == 200
    assert track_body == b"track-bytes"
    assert track_headers.get("cache-control") == "private, no-store"
    assert track_headers.get("content-disposition") == 'inline; filename="song.mp3"'
    assert revalidated_track_status == 304
    assert revalidated_track_headers.get("cache-control") == "private, no-store"
    assert revalidated_track_body == b""
    assert rejected_track_status == 404
    assert non_track_status == 404
    _assert_flask_like_private_media_not_found(_rejected_track_headers, _rejected_track_body)
    assert cover_status == 200
    assert cover_body == b"cover-bytes"
    assert "max-age=300" in cover_headers.get("cache-control", "")
    assert cover_headers.get("etag")
    assert rejected_cover_status == 404
    _assert_flask_like_private_media_not_found(rejected_cover_headers, rejected_cover_body)
    assert revalidated_cover_status == 304
    assert revalidated_cover_headers.get("etag") == cover_headers["etag"]
    assert revalidated_cover_body == b""
    assert revalidated_cover_mtime_status == 304
    assert revalidated_cover_mtime_headers.get("etag") == cover_headers["etag"]
    assert revalidated_cover_mtime_body == b""
    assert loop_status == 200
    assert loop_body == b"loop-bytes"
    assert loop_headers.get("cache-control") == "private, no-store"
    assert loop_headers.get("content-disposition") == 'inline; filename="loop-1.mp3"'
    assert revalidated_loop_status == 304
    assert revalidated_loop_headers.get("cache-control") == "private, no-store"
    assert revalidated_loop_headers.get("content-disposition") == 'inline; filename="loop-1.mp3"'
    assert revalidated_loop_body == b""
    assert rejected_loop_status == 404
    _assert_flask_like_private_media_not_found(rejected_loop_headers, rejected_loop_body)
    assert preview_status == 200
    assert preview_body == b"preview-bytes"
    assert preview_headers.get("cache-control") == "private, no-store"
    assert preview_headers.get("content-disposition") == 'inline; filename="loop-1_pplus1.mp3"'
    assert revalidated_preview_status == 304
    assert revalidated_preview_headers.get("cache-control") == "private, no-store"
    assert revalidated_preview_headers.get("content-disposition") == 'inline; filename="loop-1_pplus1.mp3"'
    assert revalidated_preview_body == b""
    assert missing_preview_status == 404
    _assert_flask_like_private_media_not_found(missing_preview_headers, missing_preview_body)


def test_asgi_saved_loop_media_uses_owned_stored_legacy_artifact(
    app,
    monkeypatch,
):
    _authorize_loop_fixture(monkeypatch)
    persisted_loops = []

    class FakeSavedLoopsPostgresAdapter:
        def __init__(self, config):
            self._config = config

        def load_loops(self):
            return list(persisted_loops)

        def load_scoped_loops(self, **scope):
            assert scope == {"account_id": 7, "library_id": 9}
            return list(persisted_loops)

        def is_unique_scoped_artifact(self, **scope):
            return True

        def save_loops(self, loops):
            persisted_loops[:] = [dict(item) for item in loops]

    monkeypatch.setattr(
        "music_app.services.loops.SavedLoopsPostgresAdapter",
        FakeSavedLoopsPostgresAdapter,
    )
    monkeypatch.setattr(
        "music_app.services.loops.select_runtime_persistence_adapter",
        lambda seam_id, config: SimpleNamespace(seam_id=seam_id, effective_backend="postgres"),
    )
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    canonical_loop = (loops_dir(app.config) / "legacy-loop.mp3").resolve()
    canonical_loop.write_bytes(b"canonical-loop-bytes")
    legacy_loop = (
        Path(app.config["DATA_DIR"]).parent
        / "legacy-data"
        / "loops"
        / "legacy-loop.mp3"
    ).resolve()
    legacy_loop.parent.mkdir(parents=True, exist_ok=True)
    legacy_loop.write_bytes(b"legacy-loop-bytes")
    save_loops(app.config, [{"id": "legacy-loop", "path": str(canonical_loop)}])

    asgi_app = _make_asgi_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    status, headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/loops/media/legacy-loop",
    )

    assert status == 200
    assert body == b"canonical-loop-bytes"
    assert headers.get("cache-control") == "private, no-store"


def test_asgi_cover_uses_dedicated_capacity_instead_of_the_shared_request_worker(
    monkeypatch,
):
    import anyio
    from music_app.routes import web_asgi
    from starlette.concurrency import run_in_threadpool

    shared_worker_started = threading.Event()
    release_shared_worker = threading.Event()
    expected_response = object()

    def occupy_shared_worker():
        shared_worker_started.set()
        release_shared_worker.wait(timeout=5)

    monkeypatch.setattr(web_asgi, "_legacy_cover_response", lambda *_args: expected_response)

    async def request_cover():
        limiter = anyio.to_thread.current_default_thread_limiter()
        original_tokens = limiter.total_tokens
        limiter.total_tokens = 1
        shared_worker = asyncio.create_task(run_in_threadpool(occupy_shared_worker))
        try:
            await asyncio.get_running_loop().run_in_executor(None, shared_worker_started.wait)
            return await asyncio.wait_for(
                web_asgi.cover(SimpleNamespace(), path="C:/Music/cover.jpg", size="300"),
                timeout=2,
            )
        finally:
            release_shared_worker.set()
            await shared_worker
            limiter.total_tokens = original_tokens

    assert asyncio.run(request_cover()) is expected_response


@pytest.mark.parametrize(
    "filename",
    [
        "Neal Morse - The Dreamer - Joseph, Pt. One.png",
        "Нил Морс - Джозеф, часть первая.png",
    ],
)
def test_asgi_cover_names_no_library_file_in_content_disposition(
    app,
    filename,
    monkeypatch,
):
    cover_path = (Path(app.config["MUSIC_DIR"]) / "Artist" / "Album" / filename).resolve()
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    cover_path.write_bytes(b"cover-bytes")
    _configure_selected_postgres_library_roots(app.config, monkeypatch)
    asgi_app = _make_asgi_app(app)

    status, headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={},
    )
    # A cover may be stored, and a cache keeps the headers with the image.
    expected_disposition = 'inline; filename="cover.png"'

    assert status == 200
    assert body == b"cover-bytes"
    assert headers.get("content-disposition") == expected_disposition
    assert headers.get("etag")
    assert headers.get("content-type") == "image/png"
    assert "max-age=300" in headers.get("cache-control", "")

    revalidated_status, revalidated_headers, revalidated_body = _run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={},
        headers={"if-none-match": headers["etag"]},
    )

    assert revalidated_status == 304
    assert revalidated_body == b""
    assert revalidated_headers.get("content-disposition") == expected_disposition
    assert revalidated_headers.get("etag") == headers["etag"]
    assert revalidated_headers.get("cache-control") == headers["cache-control"]


def test_asgi_cover_serves_opaque_png_display_variant_as_jpeg(app, monkeypatch):
    image_module = pytest.importorskip("PIL.Image")
    cover_path = (Path(app.config["MUSIC_DIR"]) / "Artist" / "Album" / "cover.png").resolve()
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    image_module.new("RGB", (1200, 1200), color=(32, 96, 160)).save(
        cover_path,
        format="PNG",
    )
    _configure_selected_postgres_library_roots(app.config, monkeypatch)
    asgi_app = _make_asgi_app(app)

    status, headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "480"},
    )

    assert status == 200
    assert headers.get("content-type") == "image/jpeg"
    assert headers.get("content-disposition", "").endswith('.jpg"')
    with image_module.open(io.BytesIO(body)) as rendered:
        assert rendered.format == "JPEG"
        assert rendered.size == (480, 480)
    assert list((app.config["DATA_DIR"] / "display-cover-cache").rglob("*.jpg"))
    assert not (cover_path.parent / ".album-haven").exists()


@pytest.mark.parametrize("version", [None, "process-made-up-start"])
def test_asgi_small_cover_without_a_known_revision_is_kept_by_the_browser_only_as_long_as_the_original(
    app, monkeypatch, version,
):
    image_module = pytest.importorskip("PIL.Image")
    cover_path = (Path(app.config["MUSIC_DIR"]) / "Artist" / "Album" / "cover.png").resolve()
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    image_module.new("RGB", (1200, 1200), color=(32, 96, 160)).save(cover_path, format="PNG")
    _configure_selected_postgres_library_roots(app.config, monkeypatch)
    asgi_app = _make_asgi_app(app)
    url = cover_reference_url(asgi_app, cover_path)

    def cache_time(query):
        status, headers, _ = _run_asgi_request(asgi_app, "GET", url, query=query)
        assert status == 200
        return headers["cache-control"]

    small = {"size": "480", **({"v": version} if version else {})}
    # Made on the first request, found ready on the second.
    assert [cache_time({}), cache_time(small), cache_time(small)] == ["private, max-age=300"] * 3
    assert cache_time({"size": "480", "v": "a" * 64}) == "private, max-age=31536000, immutable"


def test_asgi_cover_snapshots_new_variant_before_relocation_can_remove_it(
    app,
    monkeypatch,
):
    from music_app.routes import web_asgi

    image_module = pytest.importorskip("PIL.Image")
    cover_path = (Path(app.config["MUSIC_DIR"]) / "relocating-cover.png").resolve()
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    image_module.new("RGB", (1200, 1200), color=(64, 128, 192)).save(
        cover_path,
        format="PNG",
    )
    _configure_selected_postgres_library_roots(app.config, monkeypatch)
    original_response = web_asgi._conditional_file_response
    relocated_paths = []

    def relocate_before_send(request, path, **kwargs):
        if path != cover_path:
            assert kwargs.get("content") == path.read_bytes()
            assert kwargs.get("stat_result") is not None
            relocated_paths.append(path)
            path.unlink()
        return original_response(request, path, **kwargs)

    monkeypatch.setattr(web_asgi, "_conditional_file_response", relocate_before_send)

    asgi_app = _make_asgi_app(app)
    status, headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "480"},
    )

    assert status == 200
    assert relocated_paths
    assert headers.get("content-type") == "image/jpeg"
    with image_module.open(io.BytesIO(body)) as rendered:
        assert rendered.size == (480, 480)


def test_asgi_cover_snapshots_existing_active_variant_before_relocation_can_remove_it(
    app,
    monkeypatch,
):
    from music_app.routes import web_asgi
    from music_app.services.covers import resolve_cover_display_variant

    image_module = pytest.importorskip("PIL.Image")
    cover_path = (Path(app.config["MUSIC_DIR"]) / "active-relocating-cover.png").resolve()
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    image_module.new("RGB", (1200, 1200), color=(96, 64, 192)).save(
        cover_path,
        format="PNG",
    )
    _configure_selected_postgres_library_roots(app.config, monkeypatch)
    active_variant = resolve_cover_display_variant(
        cover_path,
        cache_root=Path(app.config["DATA_DIR"]) / "display-cover-cache",
        max_size=480,
    )

    original_response = web_asgi._conditional_file_response
    relocated_paths = []

    def relocate_before_send(request, path, **kwargs):
        if path == active_variant:
            assert kwargs.get("content") == path.read_bytes()
            assert kwargs.get("stat_result") is not None
            relocated_paths.append(path)
            path.unlink()
        return original_response(request, path, **kwargs)

    monkeypatch.setattr(web_asgi, "_conditional_file_response", relocate_before_send)
    asgi_app = _make_asgi_app(app)
    status, headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "480"},
    )

    assert status == 200
    assert relocated_paths == [active_variant]
    assert headers.get("content-type") == "image/jpeg"
    with image_module.open(io.BytesIO(body)) as rendered:
        assert rendered.size == (480, 480)


def test_asgi_cover_snapshots_legacy_fallback_before_relocation_can_remove_it(
    app,
    monkeypatch,
):
    from music_app.routes import web_asgi
    from music_app.services.covers import build_cover_variant_base_path
    from music_app.services.generated_preview_storage import (
        PreviewStoragePolicy,
        PreviewStorageSnapshot,
    )

    source_path = (Path(app.config["MUSIC_DIR"]) / "legacy-cover.jpg").resolve()
    revision = "a" * 64
    legacy_variant = build_cover_variant_base_path(
        source_path,
        cache_root=Path(app.config["DATA_DIR"]) / "display-cover-cache",
        max_size=480,
        revision=revision,
    ).with_suffix(".jpg")
    expected = b"legacy-relocation-safe-cover-bytes"
    legacy_variant.parent.mkdir(parents=True, exist_ok=True)
    legacy_variant.write_bytes(expected)
    _configure_selected_postgres_library_roots(app.config, monkeypatch)
    asgi_app = _make_asgi_app(app)
    asgi_app.state.generated_preview_storage_policy = PreviewStoragePolicy(
        PreviewStorageSnapshot(mode="album_folders")
    )

    original_response = web_asgi._conditional_file_response

    def relocate_before_send(request, path, **kwargs):
        assert path == legacy_variant
        assert kwargs.get("content") == expected
        assert kwargs.get("stat_result") is not None
        path.unlink()
        return original_response(request, path, **kwargs)

    monkeypatch.setattr(
        web_asgi,
        "_conditional_file_response",
        relocate_before_send,
    )
    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, source_path),
        query={"size": "480", "v": revision},
    )

    assert status == 200
    assert body == expected


def test_asgi_open_album_location_preserves_json_statuses(app, monkeypatch):
    from music_app.routes import web_asgi
    from music_app.services.library_roots import normalize_library_root_settings

    monkeypatch.setenv("DISPLAY", ":0")

    opened = []
    opened_calls = []
    album_dir = (Path(app.config["MUSIC_DIR"]) / "Artist" / "Album").resolve()
    album_dir.mkdir(parents=True, exist_ok=True)
    track_path = album_dir / "song.mp3"
    track_path.write_bytes(b"song-bytes")
    persisted_root_settings = normalize_library_root_settings(
        {},
        fallback_main_root=Path(app.config["MUSIC_DIR"]).expanduser().resolve(strict=False),
    )
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"

    class FakePostgresLibraryRootSettingsStore:
        def __init__(self, config):
            self._config = config

        def load_settings(self):
            return dict(persisted_root_settings)

    def fake_open_in_system_file_explorer(paths):
        opened_calls.append(paths)
        opened.extend(paths)

    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresLibraryRootSettingsStore,
    )
    monkeypatch.setattr(web_asgi, "open_in_system_file_explorer", fake_open_in_system_file_explorer)

    asgi_app = _make_asgi_app(app)
    invalid_status, _invalid_headers, invalid_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/open-album-location",
        json_body={"album": "nope"},
        client_host="127.0.0.1", server_host="localhost",
    )
    asgi_app.state.flask_app = _FatalFlaskBridge()
    missing_status, _missing_headers, missing_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/open-album-location",
        json_body={"album": {"name": "Missing"}},
        client_host="127.0.0.1", server_host="localhost",
    )
    success_status, _success_headers, success_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/open-album-location",
        json_body={"album": {"name": "Album", "tracks": [{"path": str(track_path)}]}},
        client_host="127.0.0.1", server_host="localhost",
    )

    assert invalid_status == 400
    assert _decode_json(invalid_body) == {"ok": False, "error": "Invalid album payload"}
    assert missing_status == 404
    assert _decode_json(missing_body) == {"ok": False, "error": "No valid album paths found"}
    assert success_status == 200
    assert _decode_json(success_body) == {"ok": True, "opened": [str(album_dir)]}
    assert opened_calls == [[album_dir]]
    assert opened == [album_dir]

def _authorize_loop_fixture(monkeypatch):
    from music_app.services import current_actor_asgi
    from types import SimpleNamespace
    actor = SimpleNamespace(account_id=7, current_library_id=9, is_authenticated=True,
        library_relationships=(SimpleNamespace(library_id=9, membership_role="owner", is_primary_owner=True),))
    async def resolve_actor(_request): return actor
    monkeypatch.setattr(current_actor_asgi, "current_actor_from_request", resolve_actor)


def test_root_startup_requests_bounded_first_page_and_preserves_filters(monkeypatch):
    from music_app.routes import web_asgi
    from starlette.datastructures import QueryParams
    captured = {}
    def build(**kwargs):
        captured.update(kwargs)
        return {"artist_groups": [], "artists_sidebar": [], "gallery_page": {"has_more": False}}
    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", lambda _config: SimpleNamespace(build_root_startup_preview_payload=build))
    web_asgi._build_postgres_root_startup_view(
        config={}, query_args=QueryParams("category=local&category=missing&gallery_cursor=old&gallery_page_size=100"), library_state={},
    )
    params = captured["query_params"]
    assert params.get("gallery_page_size") == "8"
    assert params.get("gallery_cursor") is None
    assert params.getlist("category") == ["local", "missing"]


def test_explicit_default_gallery_filters_still_target_root_albums_during_scan():
    from music_app.routes import web_asgi
    from starlette.datastructures import QueryParams

    query_params = QueryParams([
        ("surface", "albums"),
        ("all_artists", "1"),
        ("gallery_scope", "all"),
        ("category", "main_library"),
        ("category", "hoard"),
        ("category", "new_arrivals"),
    ])

    assert web_asgi._request_targets_root_albums_surface(query_params, "", "") is True


def test_active_scan_keeps_persisted_root_gallery_in_bootstrap(monkeypatch):
    from music_app.routes import web_asgi
    from starlette.datastructures import QueryParams

    query_params = QueryParams([
        ("surface", "albums"),
        ("all_artists", "1"),
        ("gallery_scope", "all"),
        ("category", "main_library"),
        ("category", "hoard"),
        ("category", "new_arrivals"),
    ])
    persisted_view = {
        "artist_groups": [{"artist": "Existing Artist", "albums": [{"name": "Existing Album"}]}],
        "primary_artist_groups": [],
        "family_artist_groups": [],
        "artists_sidebar": [{"artist": "Existing Artist", "count": 1}],
        "album_count": 14398,
        "artist_count": 6240,
        "query": "",
        "selected_artist": "",
        "related_filter_artists": [],
        "primary_filter_active": False,
        "selected_artist_family_display_mode": "grouped",
        "gallery_scope": "all",
        "gallery_display_mode": "cards",
        "gallery_scale_percent": 100,
        "visible_library_categories": ["main_library", "hoard", "new_arrivals"],
        "initial_view_partial": False,
    }
    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(
        web_asgi,
        "_build_postgres_root_startup_view",
        lambda **_kwargs: (persisted_view, None, 1.0),
    )

    payload, _, startup_preview = web_asgi._build_bootstrap_payload(
        query_args=query_params,
        config={"MUSIC_DIR": "C:/Music", "APP_NAME": "Album Haven"},
        logger=None,
        library_state={
            "scan_in_progress": True,
            "scan_phase": "metadata",
            "covers_in_progress": True,
        },
        query_raw="",
        selected_artist="",
        refreshed=False,
        request_started_epoch_ms=1,
    )

    assert payload["initial_view"]["album_count"] == 14398
    assert payload["initial_view"]["artist_count"] == 6240
    assert payload["bootstrap"]["scanInProgress"] is True
    assert payload["bootstrap"]["coversInProgress"] is True
    assert payload["bootstrap"]["coversCancelable"] is True
    assert payload["bootstrap"]["startupPreview"]["mode"] == "full_view"
    assert startup_preview["mode"] == "full_view"


def test_bootstrap_reports_the_revisions_read_before_its_view(monkeypatch):
    from music_app.routes import web_asgi
    from music_app.services import gallery_projection_postgres as gallery
    from starlette.datastructures import QueryParams

    library_state = {"inventory_mutation_revision": 41}
    monkeypatch.setattr(gallery, "_PROCESS_REVISION", 7)

    def build_view_while_a_mutation_commits(**_kwargs):
        library_state["inventory_mutation_revision"] = 42
        gallery._PROCESS_REVISION = 8  # a stale tree served here is republished meanwhile
        return {"artist_groups": [], "album_count": 0, "artist_count": 0}, None, 1.0

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(
        web_asgi,
        "_build_postgres_root_startup_view",
        build_view_while_a_mutation_commits,
    )

    payload, _, _ = web_asgi._build_bootstrap_payload(
        query_args=QueryParams([("surface", "albums")]),
        config={"MUSIC_DIR": "C:/Music", "APP_NAME": "Album Haven"},
        logger=None,
        library_state=library_state,
        query_raw="",
        selected_artist="",
        refreshed=False,
        request_started_epoch_ms=1,
    )

    # The first status poll then sees 42 (or publication 8) as newer and refreshes the rendered view.
    assert payload["bootstrap"]["inventoryMutationRevision"] == 41
    assert payload["bootstrap"]["galleryProcessRevision"] == 7


def test_explicit_home_startup_pages_through_the_published_gallery(monkeypatch):
    """Audit 2026-12-09 H4: Home's startup reads one page of the published gallery (formerly unpaged, which counted
    the whole library); the rest of its view state still reaches the repository."""
    from music_app.routes import web_asgi
    from starlette.datastructures import QueryParams
    captured = {}
    def build(**kwargs):
        captured.update(kwargs)
        return {"artist_groups": [], "artists_sidebar": [], "initial_view_partial": True}
    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", lambda _config: SimpleNamespace(build_root_startup_preview_payload=build))
    initial, _, _ = web_asgi._build_postgres_root_startup_view(
        config={}, query_args=QueryParams("surface=home&category=local"), library_state={},
    )
    assert captured["query_params"].get("gallery_page_size") == "8"
    assert captured["query_params"].get("surface") == "home"
    assert captured["query_params"].get("category") == "local"
    assert initial["initial_view_partial"] is True


def test_index_logs_actual_bootstrap_counts(app, monkeypatch):
    from music_app.routes import web_asgi

    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    build = web_asgi._build_postgres_root_startup_view

    def populated(**kwargs):
        initial, patch, elapsed = build(**kwargs)
        initial.update(album_count=14673, artist_count=6345)
        return initial, patch, elapsed

    events = []
    monkeypatch.setattr(web_asgi, "_build_postgres_root_startup_view", populated)
    monkeypatch.setattr(web_asgi, "log_app_message",
                        lambda _logger, action, **fields: events.append((action, fields)))
    status, _, _ = _run_asgi_request(_make_asgi_app(app), "GET", "/")
    assert status == 200
    event = next(fields for action, fields in events if action == "Index request completed")
    assert event["album_count"] == 14673
    assert event["artist_count"] == 6345
    assert event["template_response_bytes"] > 0
    for name in ("template_worker_wait_ms", "template_work_elapsed_ms",
                 "template_thread_cpu_ms", "template_asset_hash_ms",
                 "template_context_ms", "template_render_ms"):
        assert isinstance(event[name], (float, int))
        assert event[name] >= 0
    assert event["template_elapsed_ms"] + 0.02 >= (
        event["template_worker_wait_ms"] + event["template_work_elapsed_ms"])

def test_pending_gallery_bootstrap_with_no_artist_to_preview_starts_the_first_scan(app, monkeypatch):
    """FTC-OPS-014: before the gallery is published and with no artist that has a visible album, the library is
    empty rather than waiting on its gallery: / renders the empty view and its cold-scan handoff starts the first
    scan, as an empty library always did."""
    from music_app.routes import web_asgi

    original_builder = web_asgi._build_postgres_root_startup_view
    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    monkeypatch.setattr(web_asgi, "_build_postgres_root_startup_view", original_builder)
    calls = []

    class PendingRepository:
        def __init__(self, _config):
            pass

        def build_root_startup_preview_payload(self, *, query_params, library_state):
            calls.append(query_params.get("gallery_page_size"))
            raise web_asgi.GalleryProjectionPending("not ready")

        def build_first_start_preview_payload(self, *, query_params):
            calls.append("first-start")
            return None

    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", PendingRepository)
    scans = []
    monkeypatch.setattr(web_asgi.state_service, "start_background_refresh_for_state",
                        lambda *_a, **kwargs: scans.append(kwargs))
    asgi_app = _make_asgi_app(app)
    status, _, body = _run_asgi_request(asgi_app, "GET", "/")
    assert status == 200
    payload = _extract_bootstrap_payload_from_shell(body)
    assert calls == ["8", "first-start"]
    assert not payload["initial_view"].get("gallery_projection_pending")
    assert payload["initial_view"]["artist_groups"] == []
    assert payload["initial_view"]["artists_sidebar"] == []
    assert scans == [{"force": False, "scan_mode": "background"}]
    assert asgi_app.state.library_state["cold_scan_pending"] is False
    assert asgi_app.state.library_state["cold_scan_handoff_status"] == "started"


def test_pending_home_startup_keeps_the_pending_shell(monkeypatch):
    """Home reads no first-start preview, so before its gallery is published it renders the
    pending shell, which /view-data hydrates once the gallery is published; it never reads the whole library."""
    from music_app.routes import web_asgi
    from starlette.datastructures import QueryParams

    def pending(**_kwargs):
        raise web_asgi.GalleryProjectionPending("not ready")

    def first_start(**_kwargs):
        pytest.fail("Home read the first-start preview")

    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", lambda _config: SimpleNamespace(
        build_root_startup_preview_payload=pending, build_first_start_preview_payload=first_start))
    initial, patch, _ = web_asgi._build_postgres_root_startup_view(
        config={}, query_args=QueryParams("surface=home"), library_state={},
    )
    assert initial["gallery_projection_pending"] is True
    assert initial["artist_groups"] == []
    assert patch is None


def test_first_start_bootstrap_shows_the_first_artists_before_the_gallery_is_published(app, monkeypatch):
    """FTC-GALLERY-STARTUP-008P: on the first start after a deploy, before the gallery is first published, / shows the
    first artists (read through their index, 0379) as a startup preview and hydrates from /view-data; no scan."""
    from music_app.routes import web_asgi

    original_builder = web_asgi._build_postgres_root_startup_view
    _configure_selected_postgres_empty_root_bootstrap(monkeypatch, web_asgi)
    monkeypatch.setattr(web_asgi, "_build_postgres_root_startup_view", original_builder)
    group = {"artist": "Aardvark", "artist_display": "Aardvark", "sections": [],
             "albums": [{"key": "aardvark-first", "title": "First", "artist": "Aardvark", "tracks": []}]}

    class FirstStartRepository:
        def __init__(self, _config):
            pass

        def build_root_startup_preview_payload(self, *, query_params, library_state):
            raise web_asgi.GalleryProjectionPending("not ready")

        def build_first_start_preview_payload(self, *, query_params):
            assert "gallery_page_size" not in query_params
            return {"artist_groups": [group], "primary_artist_groups": [group], "family_artist_groups": [],
                    "artists_sidebar": [{"artist": "Aardvark", "artist_display": "Aardvark", "count": 1}],
                    "artists_sidebar_start": 0, "album_count": 1, "artist_count": 1,
                    "payload_tier": "startup_preview", "initial_view_partial": True}

    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", FirstStartRepository)
    monkeypatch.setattr(web_asgi.state_service, "start_background_refresh_for_state",
                        lambda *_a, **_k: pytest.fail("the first-start preview started a scan"))
    asgi_app = _make_asgi_app(app)
    status, _, body = _run_asgi_request(asgi_app, "GET", "/")
    assert status == 200
    payload = _extract_bootstrap_payload_from_shell(body)
    assert not payload["initial_view"].get("gallery_projection_pending")
    assert [item["artist"] for item in payload["initial_view"]["artists_sidebar"]] == ["Aardvark"]
    assert [album["key"] for album in payload["initial_view"]["artist_groups"][0]["albums"]] == ["aardvark-first"]
    assert payload["bootstrap"]["startupPreview"]["mode"] == "fresh_preview"
    assert payload["bootstrap"]["startupHydration"]["required"] is True
    assert asgi_app.state.library_state["cold_scan_pending"] is False


def test_pending_edit_scope_is_per_account_and_library_and_empty_when_signed_out():
    """T3 (owner's overlay rule, 2026-11-23): a page's pending tag edits are kept per account and library."""
    from types import SimpleNamespace

    from music_app.routes.web_asgi import _pending_edit_scope

    def actor(account_id, library_id):
        return SimpleNamespace(is_authenticated=True, account_id=account_id, current_library_id=library_id)

    scopes = {_pending_edit_scope(actor(1, 10)), _pending_edit_scope(actor(2, 10)), _pending_edit_scope(actor(1, 11))}
    assert len(scopes) == 3 and all(scopes)
    assert _pending_edit_scope(actor(1, 10)) == _pending_edit_scope(actor(1, 10))
    assert _pending_edit_scope(SimpleNamespace(is_authenticated=False, account_id=None)) == ""
    assert _pending_edit_scope(None) == ""


def _news_request(app, library_state, query=""):
    from starlette.datastructures import QueryParams

    return SimpleNamespace(
        query_params=QueryParams(query),
        app=SimpleNamespace(state=SimpleNamespace(config=app.config, logger=app.logger, library_state=library_state)),
    )


def test_news_page_builds_over_the_postgres_home_without_the_in_memory_library(app, monkeypatch):
    # News embedded the in-memory Home build: every root artist group of the library, then discarded.
    from music_app.routes import web_asgi

    home_calls: list[dict[str, object]] = []

    class FakeRepository:
        def __init__(self, config):
            assert config is app.config

        def build_home_payload(self, *, query_params, library_state=None, projected=True):
            home_calls.append({"tab": query_params.get("tab"), "projected": projected})
            return {
                "surface": {"active": "home"},
                "shell_layout": {"slots": {"main_content": {"surface_ref": "albums"}}},
                "artist_groups": [],
                "artists_sidebar": [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}],
            }

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", FakeRepository)

    payload = web_asgi._build_news_page_payload(
        _news_request(app, {"albums": [], "scan_in_progress": False}, "tab=history&source=suggestion"),
    )

    assert home_calls == [{"tab": "history", "projected": True}]
    assert payload["artists_sidebar"] == [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}]
    assert payload["shell_layout"]["slots"]["main_content"] == {
        "surface_ref": "news", "content_kind": "discovery_center_page",
    }
    assert payload["discovery_center"]["active_tab"] == "history"


def test_news_page_renders_the_pending_shell_without_an_unpublished_projection(app, monkeypatch):
    """Audit 2026-12-09 H4: before the gallery is published, News renders its page over the pending root view
    (formerly an unprojected read of the whole library); it reads the projection once."""
    from music_app.routes import web_asgi

    home_calls: list[str] = []

    class PendingProjectionRepository:
        def __init__(self, _config):
            pass

        def build_home_payload(self, *, query_params, library_state=None):
            home_calls.append("projected")
            raise web_asgi.GalleryProjectionPending("Gallery is being prepared.")

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", PendingProjectionRepository)

    payload = web_asgi._build_news_page_payload(_news_request(app, {"scan_in_progress": False}))

    assert home_calls == ["projected"]
    assert payload["gallery_projection_pending"] is True
    assert payload["artist_groups"] == []
    assert payload["shell_layout"]["slots"]["main_content"]["content_kind"] == "discovery_center_page"


def test_news_page_reads_the_postgres_home_while_a_scan_runs(app, monkeypatch):
    # 12-05 (sandbox1): during a scan the in-memory Home grouped the whole library on every request (47-65 s).
    from music_app.routes import web_asgi

    class FakeRepository:
        def __init__(self, _config):
            pass

        def build_home_payload(self, *, query_params, library_state=None, projected=True):
            assert library_state["scan_in_progress"] is True
            return {"surface": {"active": "home"}, "shell_layout": {"slots": {"main_content": {}}}}

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", FakeRepository)

    payload = web_asgi._build_news_page_payload(_news_request(app, {"scan_in_progress": True}, "tab=history"))

    assert payload["shell_layout"]["slots"]["main_content"]["surface_ref"] == "news"


def test_news_page_never_builds_the_in_memory_home(app, monkeypatch):
    """Audit 2026-12-09 L20: persistence is Postgres-only, so News always reads Home's Postgres payload, also during a
    scan; it never builds from the in-memory library (formerly it did without Postgres browse)."""
    from music_app.routes import web_asgi

    class HomeRepository:
        def __init__(self, _config):
            pass

        def build_home_payload(self, *, query_params, library_state=None):
            return {"surface": {"active": "home"}, "shell_layout": {}, "artists_sidebar": []}

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: False)
    monkeypatch.setattr(web_asgi, "PostgresLibraryBrowseRepository", HomeRepository)

    payload = web_asgi._build_news_page_payload(_news_request(app, {"scan_in_progress": True}, "tab=history"))

    assert payload["shell_layout"]["slots"]["main_content"]["content_kind"] == "discovery_center_page"


@pytest.mark.parametrize("address, saved, expected", [
    ("surface=albums&artist=Velnar", True, "all"),
    ("surface=albums&artist=Velnar", False, None),
    ("surface=albums&artist=Velnar&family_albums=connected", True, "connected"),
    ("surface=albums&q=Roots", True, None),
])
def test_an_artist_address_opens_with_the_saved_all_albums_choice(address, saved, expected):
    from starlette.datastructures import QueryParams
    from music_app.routes import web_asgi

    context = {"client_surface_class": "private_web", "profiles": {
        "web_desktop": {"familyAllAlbums": saved}, "mobile": {"familyAllAlbums": not saved}}}
    query_args = web_asgi._with_saved_family_albums(QueryParams(address), context, "Mozilla/5.0 (Windows NT 10.0)")

    assert query_args.get("family_albums") == expected
    assert query_args.get("artist") == QueryParams(address).get("artist")


def test_the_all_albums_choice_is_saved_as_a_yes_or_no_only():
    from music_app.services.client_layout_preferences import normalize_changes, saved_family_all_albums

    assert normalize_changes({"familyAllAlbums": True}) == {"familyAllAlbums": True}
    for wrong in ("all", 1, None, {"on": True}):
        with pytest.raises(ValueError):
            normalize_changes({"familyAllAlbums": wrong})
    assert saved_family_all_albums({"profiles": {"tv": {"familyAllAlbums": True}}}, "tv") is True
    assert saved_family_all_albums({"profiles": {"tv": {"familyAllAlbums": "true"}}}, "tv") is False
    assert saved_family_all_albums({"profiles": {}}, "tv") is False
    assert saved_family_all_albums({}, "tv") is False
