from __future__ import annotations

import os
import re
from html import unescape
import io
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from urllib.parse import quote

from PIL import Image
import pytest

from music_app.services import startup_bootstrap
from music_app.services.library_roots import library_root_cache_identity
from music_app.services.loops import loop_previews_dir, loops_dir, save_loops
from fastapi.routing import iter_route_contexts

from tests.py.asgi_testing import cover_reference_url, create_test_asgi_app, name_track_file
from tests.py.asgi_testing import collect_route_paths
from tests.py.asgi_testing import decode_json
from tests.py.asgi_testing import runtime_app_from_asgi_app
from tests.py.asgi_testing import run_asgi_request


@pytest.fixture
def app(tmp_path, monkeypatch):
    return runtime_app_from_asgi_app(create_test_asgi_app(tmp_path, monkeypatch))


@pytest.fixture(autouse=True)
def postgres_library_roots_for_shell_tests(app, monkeypatch):
    from music_app.services.library_roots import normalize_library_root_settings

    class FakePsycopg:
        @staticmethod
        def connect(*args, **kwargs):
            raise AssertionError("shell bootstrap tests should not open a database connection")

    class FakePostgresLibraryRootSettingsStore:
        def __init__(self, config):
            self._config = config

        def load_settings(self):
            return normalize_library_root_settings(
                {},
                fallback_main_root=Path(self._config["MUSIC_DIR"]).expanduser().resolve(strict=False),
            )

        def save_settings(self, raw_payload):
            return normalize_library_root_settings(
                raw_payload,
                fallback_main_root=Path(self._config["MUSIC_DIR"]).expanduser().resolve(strict=False),
            )

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    monkeypatch.setattr("music_app.services.library_roots_postgres.psycopg", FakePsycopg())
    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresLibraryRootSettingsStore,
    )


def _extract_bootstrap_payload_from_shell(body: bytes) -> dict[str, object]:
    marker = "window.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__ = "
    text = body.decode("utf-8")
    start = text.index(marker) + len(marker)
    end = text.index(";", start)
    payload = json.loads(text[start:end])
    assert isinstance(payload, dict)
    return payload


def test_asgi_bootstrap_registers_pcm_websocket_and_bounded_registry(asgi_app):
    assert "/playback/pcm" in collect_route_paths(asgi_app)
    registry = asgi_app.state.playback_pcm_registry
    assert callable(registry.acquire_connection)
    assert callable(registry.release_connection)
    assert callable(registry.shutdown)
    assert registry.active_connection_count == 0
    assert registry.active_decoder_count == 0


@pytest.mark.parametrize(
    "path",
    [
        "/static/app.js",
        "/static/js/runtime-bundle.js",
        "/static/js/audio-worklets/gapless-playback-processor.js",
    ],
)
@pytest.mark.parametrize(
    ("version_query", "expected_cache_control"),
    [
        ("current", "public, max-age=31536000, immutable"),
        ("missing", "no-store, max-age=0"),
        ("wrong", "no-store, max-age=0"),
        ("duplicate", "no-store, max-age=0"),
        ("more than the version", "no-store, max-age=0"),
    ],
)
def test_runtime_javascript_cache_policy_requires_exact_current_asset_version(
    asgi_app,
    path,
    version_query,
    expected_cache_control,
):
    runtime_asset_version = asgi_app.state.runtime_asset_version
    query = {
        "current": {"v": runtime_asset_version},
        "missing": None,
        "wrong": {"v": f"{runtime_asset_version}-stale"},
        "duplicate": {"v": [runtime_asset_version, runtime_asset_version]},
        "more than the version": {"v": runtime_asset_version, "path": "Q:/Made Up/01.flac"},
    }[version_query]

    status, headers, _body = run_asgi_request(asgi_app, "GET", path, query=query)

    assert status == 200
    assert headers["cache-control"] == expected_cache_control


def test_unhashed_split_runtime_javascript_stays_no_store_with_current_version(asgi_app):
    status, headers, _body = run_asgi_request(
        asgi_app,
        "GET",
        "/static/js/runtime/core-state-and-helpers.js",
        query={"v": asgi_app.state.runtime_asset_version},
    )

    assert status == 200
    assert headers["cache-control"] == "no-store, max-age=0"


@pytest.mark.parametrize(
    "path",
    [
        "/static/js/appearance-backgrounds.js",
        "/static/js/settings-navigation.js",
        "/static/js/runtime/alert-components.js",
        "/static/css/gallery-main.css",
    ],
)
def test_versioned_live_static_assets_are_immutable(asgi_app, path):
    status, headers, _body = run_asgi_request(
        asgi_app,
        "GET",
        path,
        query={"v": asgi_app.state.runtime_asset_version},
    )

    assert status == 200
    assert headers["cache-control"] == "public, max-age=31536000, immutable"


LOGO = "/static/images/album-haven-cloud-vinyl.png"


def test_the_logo_at_the_current_version_is_immutable(asgi_app):
    status, headers, _body = run_asgi_request(asgi_app, "GET", LOGO, query={"v": asgi_app.state.runtime_asset_version})

    assert status == 200
    assert headers["cache-control"] == "public, max-age=31536000, immutable"


@pytest.mark.parametrize("path", [LOGO, "/static/css/login.css", "/static/js/login.js"])
@pytest.mark.parametrize("token", ["rebuild-18f1a2-1", "missing"])
def test_an_interim_or_missing_token_never_makes_a_sign_in_asset_immutable(asgi_app, path, token):
    asgi_app.state.runtime_asset_version = token

    for query in ({"v": token}, {"v": ""}, None):
        status, headers, _body = run_asgi_request(asgi_app, "GET", path, query=query)

        assert status == 200
        assert headers["cache-control"] == "no-store, max-age=0"


def test_the_logo_without_the_current_version_is_never_cached(asgi_app):
    for query in (None, {"v": ""}, {"v": "0123abcd"}):
        status, headers, _body = run_asgi_request(asgi_app, "GET", LOGO, query=query)

        assert status == 200
        assert headers["cache-control"] == "no-store, max-age=0"


def test_missing_runtime_javascript_stays_no_store_with_current_version(asgi_app):
    status, headers, _body = run_asgi_request(
        asgi_app,
        "GET",
        "/static/js/runtime/not-a-runtime-asset.js",
        query={"v": asgi_app.state.runtime_asset_version},
    )

    assert status == 404
    assert headers["cache-control"] == "no-store, max-age=0"


def test_not_modified_runtime_javascript_stays_no_store_with_current_version(asgi_app):
    query = {"v": asgi_app.state.runtime_asset_version}
    initial_status, initial_headers, _initial_body = run_asgi_request(
        asgi_app,
        "GET",
        "/static/app.js",
        query=query,
    )

    status, headers, _body = run_asgi_request(
        asgi_app,
        "GET",
        "/static/app.js",
        query=query,
        headers={"if-none-match": initial_headers["etag"]},
    )

    assert initial_status == 200
    assert status == 304
    assert headers["cache-control"] == "no-store, max-age=0"


def test_missing_runtime_digest_never_makes_app_javascript_immutable(asgi_app):
    asgi_app.state.runtime_asset_version = "missing"

    status, headers, _body = run_asgi_request(
        asgi_app,
        "GET",
        "/static/app.js",
        query={"v": "missing"},
    )

    assert status == 200
    assert headers["cache-control"] == "no-store, max-age=0"


def test_runtime_asset_version_is_refreshed_for_each_html_response(
    tmp_path,
    monkeypatch,
):
    from music_app.routes import web_asgi

    digest_calls = []

    def fake_runtime_asset_version():
        digest_calls.append(None)
        return f"runtime-digest-{len(digest_calls)}"

    monkeypatch.setattr(web_asgi, "_runtime_asset_version", fake_runtime_asset_version)
    asgi_app = create_test_asgi_app(tmp_path / "runtime-digest-app", monkeypatch)

    captured_contexts = []

    class CapturingTemplates:
        def TemplateResponse(self, request, template_name, context):
            assert template_name == "index.html"
            captured_contexts.append(context)
            return context

    asgi_app.state.templates = CapturingTemplates()
    request = SimpleNamespace(
        app=asgi_app,
        scope={},
        headers={},
        cookies={"__Host-album_haven_session": "s" * 43},
        state=SimpleNamespace(current_actor=asgi_app.state.current_actor_resolver.resolve(None)),
        client=SimpleNamespace(host="testserver"),
    )
    first_context = web_asgi._template_response(request, {})
    second_context = web_asgi._template_response(request, {})

    assert digest_calls == [None, None, None]
    assert asgi_app.state.runtime_asset_version == "runtime-digest-3"
    assert first_context["runtime_asset_version"] == "runtime-digest-2"
    assert second_context["runtime_asset_version"] == "runtime-digest-3"
    assert captured_contexts == [first_context, second_context]


def test_runtime_asset_version_changes_for_same_size_same_timestamp_content(tmp_path, monkeypatch):
    from music_app.routes import web_asgi
    from music_app.services.runtime_asset_versions import runtime_asset_version_cache

    static = tmp_path / "music_app" / "static"
    (static / "js").mkdir(parents=True)
    app_entry = static / "app.js"
    runtime_bundle = static / "js" / "runtime-bundle.js"
    app_entry.write_bytes(b"first-app")
    runtime_bundle.write_bytes(b"bundle-one")
    fixed_mtime_ns = 1_800_000_000_000_000_000
    os.utime(app_entry, ns=(fixed_mtime_ns, fixed_mtime_ns))
    os.utime(runtime_bundle, ns=(fixed_mtime_ns, fixed_mtime_ns))
    monkeypatch.setattr(web_asgi, "__file__", str(tmp_path / "music_app" / "routes" / "web_asgi.py"))
    runtime_asset_version_cache.close()
    try:
        first_version = web_asgi._runtime_asset_version()

        runtime_bundle.write_bytes(b"bundle-two")
        os.utime(runtime_bundle, ns=(fixed_mtime_ns, fixed_mtime_ns))

        assert web_asgi._runtime_asset_version() != first_version
    finally:
        runtime_asset_version_cache.close()


def test_asgi_bootstrap_registers_waveform_route_and_application_state_registry(asgi_app):
    from music_app.routes import playback_stream_asgi

    assert "/playback/waveform" in collect_route_paths(asgi_app)
    registry = asgi_app.state.waveform_peaks_registry
    assert callable(registry.run)
    assert callable(registry.shutdown)
    assert registry.active_job_count == 0
    assert not hasattr(playback_stream_asgi, "waveform_peaks_registry")


def test_startup_gallery_preview_uses_runtime_display_cover_size_and_two_eager_covers():
    view = {
        "artist_groups": [
            {
                "artist": "Broadcast",
                "artist_display": "Broadcast",
                "albums": [
                    {
                        "key": "album-1",
                        "name": "Tender Buttons",
                        "album_artist": "Broadcast",
                        "cover_path": "X:/SyntheticMusic/Synthetic Artist/First Album/cover.jpg",
                        "track_count_preview": 1,
                    },
                    {
                        "key": "album-2",
                        "name": "Haha Sound",
                        "album_artist": "Broadcast",
                        "cover_path": "X:/SyntheticMusic/Synthetic Artist/Second Album/cover.jpg",
                        "track_count_preview": 1,
                    },
                    {
                        "key": "album-3",
                        "name": "The Noise Made By People",
                        "album_artist": "Broadcast",
                        "cover_path": "X:/SyntheticMusic/Synthetic Artist/Third Album/cover.jpg",
                        "track_count_preview": 1,
                    },
                ],
            }
        ],
        "primary_artist_groups": [],
        "family_artist_groups": [],
        "gallery_display_mode": "cards",
    }

    html = str(startup_bootstrap.build_startup_gallery_html(view))

    assert "size=480" in html
    assert "size=320" not in html
    assert "size=640" not in html
    assert html.count('loading="eager"') == 2
    assert html.count('fetchpriority="high"') == 2
    assert html.count('loading="lazy"') == 1
    assert html.count('fetchpriority="low"') == 1


def test_favicon_route_returns_cacheable_empty_response(asgi_app):
    status, headers, body = run_asgi_request(asgi_app, "GET", "/favicon.ico")

    assert status == 204
    assert headers.get("cache-control") == "public, max-age=86400"
    assert body == b""


def test_loose_tracks_page_route_is_registered(asgi_app):
    assert "/loose-tracks" in {route.path for route in iter_route_contexts(asgi_app.routes)}


def test_legacy_root_albums_query_redirects_to_canonical_path(asgi_app):
    status, headers, _body = run_asgi_request(
        asgi_app,
        "GET",
        "/",
        query={"surface": "albums", "q": "Broadcast", "category": "hoard"},
    )

    assert status == 307
    assert headers["location"] == "/albums?q=Broadcast&category=hoard"


@pytest.mark.parametrize("path", ["/", "/albums", "/loose-tracks"])
def test_index_renders_shell_without_legacy_flask_route_module(asgi_app, monkeypatch, path):
    from music_app.routes import web_asgi

    def fake_build_postgres_root_startup_view(*, config, query_args, library_state):
        assert config is asgi_app.state.config
        assert query_args.get("surface") == ("albums" if path == "/albums" else None)
        assert library_state is asgi_app.state.library_state
        return (
            {
                "surface": {"active": "albums"},
                "shell_layout": {"slots": {"main_content": {"content_kind": "gallery", "surface_ref": "albums"}}},
                "artist_groups": [
                    {
                        "artist": "Broadcast",
                        "artist_display": "Broadcast",
                        "albums": [{"key": "album-1", "name": "Tender Buttons", "tracks": []}],
                        "sections": [],
                    }
                ],
                "primary_artist_groups": [
                    {
                        "artist": "Broadcast",
                        "artist_display": "Broadcast",
                        "albums": [{"key": "album-1", "name": "Tender Buttons", "tracks": []}],
                        "sections": [],
                    }
                ],
                "family_artist_groups": [],
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                    {"artist": "Mono", "artist_display": "Mono", "count": 1},
                ],
                "artist_count": 2,
                "album_count": 2,
                "query": "",
                "selected_artist": "",
                "all_artists_active": False,
                "show_all_artists_sidebar_link": True,
                "related_filter_artists": [],
                "primary_filter_active": False,
                "gallery_scope": "all",
                "gallery_display_mode": "cards",
                "gallery_scale_percent": 100,
                "visible_library_categories": ["main_library", "hoard", "new_arrivals"],
                "music_dir": str(asgi_app.state.config["MUSIC_DIR"]),
                "app_name": "Album Haven",
                "app_version": "0.9.30",
                "ignored_version_keys": [],
                "manual_version_links": {},
                "non_album_tracks": [],
                "non_album_exception_values": [],
                "initial_view_partial": True,
            },
            {
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                    {"artist": "Mono", "artist_display": "Mono", "count": 1},
                ],
                "artist_count": 2,
                "album_count": 2,
                "payload_tier": "sidebar",
            },
            0.0,
        )

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(web_asgi, "_build_postgres_root_startup_view", fake_build_postgres_root_startup_view)
    status, headers, body = run_asgi_request(asgi_app, "GET", path)

    assert status == 200
    assert headers["cache-control"] == "no-store, max-age=0"
    assert headers["pragma"] == "no-cache"
    assert headers["expires"] == "0"
    assert b"<!doctype html>" in body
    assert 'data-gallery-context-summary>2 artists \u00b7 2 albums<' in body.decode("utf-8")
    assert b"Album Haven" in body
    runtime_asset_version = asgi_app.state.runtime_asset_version
    encoded_runtime_asset_version = runtime_asset_version.encode("ascii")
    assert b'<link rel="preload" href="/static/app.js?v=' + encoded_runtime_asset_version + b'"' in body
    assert (
        b'<link rel="preload" href="/static/js/runtime-bundle.js?v='
        + encoded_runtime_asset_version
        + b'"'
        in body
    )
    assert (
        b'<link rel="preload" href="/static/app.js?v='
        + encoded_runtime_asset_version
        + b'" as="script" fetchpriority="high">'
        in body
    )
    assert (
        b'<link rel="preload" href="/static/js/runtime-bundle.js?v='
        + encoded_runtime_asset_version
        + b'" as="script" fetchpriority="high">'
        in body
    )
    assert b'<script src="/static/app.js?v=' + encoded_runtime_asset_version + b'"' in body
    assert (
        b'<script src="/static/js/runtime-bundle.js?v='
        + encoded_runtime_asset_version
        + b'"'
        in body
    )
    assert (
        b'<link rel="stylesheet" href="/static/css/runtime/alert-components.css?v='
        + encoded_runtime_asset_version
        + b'"'
        in body
    )
    assert (
        b'<link rel="stylesheet" href="/static/css/runtime/album-artbox-and-gallery-card.css?v='
        + encoded_runtime_asset_version
        + b'"'
        in body
    )
    assert (
        f'window.__ALBUM_HAVEN_RUNTIME_ASSET_VERSION__ = {json.dumps(runtime_asset_version)};'.encode(
            "utf-8"
        )
        in body
    )
    assert b'id="global-audio-player"' not in body
    assert b'id="global-audio-player-preload"' not in body
    assert body.find(b'<link rel="preload" href="/static/app.js?v=') < body.find(
        b'<link rel="stylesheet"'
    )
    assert body.find(b'<script src="/static/app.js?v=') < body.find(b"</head>")
    assert b"MUSIC_APP_INITIAL_VIEW" not in body
    assert b"MUSIC_APP_BOOTSTRAP" not in body
    assert b"__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__" in body
    assert b'js/runtime/core-state-and-helpers.js' not in body
    payload = _extract_bootstrap_payload_from_shell(body)
    assert "startup_payload" not in payload
    assert (
        payload["bootstrap"]["startupPayloadTiers"]["hydration"]["embeddedViewPatch"]
        is None
    )
    assert payload["initial_view"]["surface"]["active"] == "albums"
    assert payload["bootstrap"]["startupPreview"]["mode"] == "fresh_preview"
    assert [group["artist"] for group in payload["initial_view"]["artist_groups"]] == ["Broadcast"]
    assert [item["artist"] for item in payload["initial_view"]["artists_sidebar"]] == ["Broadcast", "Mono"]
    assert payload["bootstrap"]["startupHydration"]["endpoint"] == "/view-data?surface=albums&payload_tier=sidebar"
    assert payload["bootstrap"]["startupHydration"]["followupEndpoint"] == (
        "/view-data?surface=albums&omit_sidebar=1&gallery_page_size=50"
    )
    assert payload["bootstrap"]["startupHydration"]["tier"] == "sidebar"
    assert re.search(rb'<[^>]+id="library-loader"[^>]*\bhidden(?:\s|>)', body)
    loader_tag = re.search(rb'<section\b[^>]*\bid="library-loader"[^>]*>', body)
    assert loader_tag is not None
    assert re.search(rb'\shidden(?:\s|>)', loader_tag.group())
    assert b'<div class="albums-scroll" id="albums-scroll" hidden>' not in body
    assert b'data-sidebar-artist="Broadcast"' in body
    assert payload["bootstrap"]["startupHydration"]["embeddedViewPatch"] == {
        "artists_sidebar": [
            {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
            {"artist": "Mono", "artist_display": "Mono", "count": 1},
        ],
        "artist_count": 2,
        "album_count": 2,
        "payload_tier": "sidebar",
    }


def test_postgres_root_startup_embedded_patch_preserves_preview_gallery(monkeypatch):
    from music_app.routes import web_asgi

    preview_payload = {
        "surface": {"active": "albums"},
        "artist_groups": [
            {
                "artist": "Broadcast",
                "artist_display": "Broadcast",
                "albums": [{"key": "album-1", "name": "Tender Buttons", "tracks": []}],
                "sections": [],
            }
        ],
        "primary_artist_groups": [
            {
                "artist": "Broadcast",
                "artist_display": "Broadcast",
                "albums": [{"key": "album-1", "name": "Tender Buttons", "tracks": []}],
                "sections": [],
            }
        ],
        "family_artist_groups": [],
        "artists_sidebar": [
            {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
        ],
        "artist_count": 1,
        "album_count": 1,
        "payload_tier": "sidebar",
        "initial_view_partial": True,
    }

    class FakePostgresLibraryBrowseRepository:
        def __init__(self, _config):
            pass

        def build_root_startup_preview_payload(
            self,
            *,
            query_params,
            library_state,
        ):
            assert library_state is ready_library_state
            assert query_params.get("gallery_page_size") == "8"
            return preview_payload

        def build_root_sidebar_payload(self, *, query_params):
            raise AssertionError("root bootstrap must defer the complete sidebar payload")

    monkeypatch.setattr(
        web_asgi,
        "PostgresLibraryBrowseRepository",
        FakePostgresLibraryBrowseRepository,
    )

    ready_library_state = {
        "relation_projection_ready": True,
        "relation_views": {
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        },
    }
    initial_view, embedded_view_patch, _elapsed_ms = web_asgi._build_postgres_root_startup_view(
        config={},
        query_args={},
        library_state=ready_library_state,
    )

    assert initial_view["artist_groups"][0]["artist"] == "Broadcast"
    assert embedded_view_patch is not None
    assert "artist_groups" not in embedded_view_patch
    assert "primary_artist_groups" not in embedded_view_patch
    assert "family_artist_groups" not in embedded_view_patch


def test_web_bootstrap_source_has_no_json_or_file_bootstrap_preview_loader():
    from music_app.routes import web_asgi

    source = Path(web_asgi.__file__).read_text(encoding="utf-8")

    assert "from music_app.services.json_files import" not in source
    assert "load_json_file(" not in source
    assert "_bootstrap_cache_path" not in source
    assert "_load_cached_root_startup_preview" not in source
    assert "_start_background_library_hydration_for_state" not in source
    assert 'startup_preview_mode == "cached_preview"' not in source


def test_index_fails_loudly_when_postgres_browse_is_unavailable_without_file_fallback(
    asgi_app,
    tmp_path,
    monkeypatch,
):
    from music_app.routes import web_asgi
    from music_app.services import library_browse_postgres

    def fail_json_load(*_args, **_kwargs):
        raise AssertionError("Production bootstrap must not read a JSON bootstrap preview")

    def fail_hydrate(*_args, **_kwargs):
        raise AssertionError("Unavailable Postgres browse must not hydrate file-backed runtime state")

    asgi_app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    asgi_app.state.config["PERSISTENCE_BACKENDS"] = {
        **asgi_app.state.config.get("PERSISTENCE_BACKENDS", {}),
        "library_browse": "postgres",
    }
    monkeypatch.setattr(library_browse_postgres, "psycopg", None)
    monkeypatch.setattr(web_asgi, "load_json_file", fail_json_load, raising=False)
    monkeypatch.setattr(web_asgi.state_service, "hydrate_library_state_for_config", fail_hydrate)

    bootstrap_path = tmp_path / "library_cache.bootstrap.json"
    bootstrap_path.write_text(
        json.dumps(
            {
                "library_root_identity": library_root_cache_identity(asgi_app.state.config),
                "preview_kind": "root_startup",
                "initial_view": {"artists_sidebar": [{"artist": "JSON fallback must not render"}]},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="Postgres runtime persistence adapter is unavailable for library_browse",
    ):
        run_asgi_request(asgi_app, "GET", "/albums")


def test_bootstrap_data_preserves_startup_hydration_query_contract(asgi_app, monkeypatch):
    from music_app.routes import web_asgi

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(
        web_asgi,
        "_build_postgres_selected_artist_startup_view",
        lambda **_kwargs: (
            {
                "surface": {"active": "albums"},
                "shell_layout": {"slots": {"main_content": {"content_kind": "gallery"}}},
                "artist_groups": [],
                "primary_artist_groups": [],
                "family_artist_groups": [],
                "related_artists": [],
                "artists_sidebar": [],
                "album_count": 0,
                "artist_count": 0,
                "query": "",
                "selected_artist": "Broadcast",
                "all_artists_active": False,
                "show_all_artists_sidebar_link": True,
                "related_filter_artists": ["Stereolab", "Pram"],
                "primary_filter_active": False,
                "gallery_scope": "all",
                "gallery_display_mode": "covers",
                "gallery_scale_percent": 135,
                "visible_library_categories": ["main_library", "hoard", "new_arrivals"],
                "music_dir": str(asgi_app.state.config["MUSIC_DIR"]),
                "app_name": "Album Haven",
                "app_version": "0.9.30",
                "ignored_version_keys": [],
                "manual_version_links": {},
                "non_album_tracks": [],
                "non_album_exception_values": [],
                "initial_view_partial": False,
                "selected_artist_family_display_mode": "chronological",
            },
            0.0,
        ),
    )

    status, _headers, body = run_asgi_request(
        asgi_app,
        "GET",
        "/bootstrap-data",
        query={
            "artist": "Broadcast",
            "gallery_display": "covers",
            "gallery_scale_percent": "135",
            "family_display": "chronological",
            "related_artist": ["Stereolab", "Pram"],
        },
    )

    assert status == 200
    payload = decode_json(body)
    assert payload["initial_view"]["gallery_display_mode"] == "covers"
    assert payload["initial_view"]["gallery_scale_percent"] == 135
    assert payload["initial_view"]["selected_artist_family_display_mode"] == "chronological"
    assert payload["bootstrap"]["startupHydration"]["endpoint"] == (
        "/view-data?surface=albums&root_sidebar=1&artist=Broadcast&family_display=chronological"
        "&gallery_display=covers&gallery_scale_percent=135&related_artist=Stereolab&related_artist=Pram"
    )


def test_index_selected_artist_defers_gallery_until_runtime_hydration(asgi_app, monkeypatch):
    from music_app.routes import web_asgi

    class FakePostgresLibraryBrowseRepository:
        def __init__(self, _config):
            pass

        def build_root_sidebar_payload(self, *, query_params):
            raise AssertionError("selected startup must defer the complete root sidebar")

        def build_projected_root_sidebar_payload(self, *, query_params):
            assert query_params.get("artist") == "Broadcast"
            return {
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                    {"artist": "Stereolab", "artist_display": "Stereolab", "count": 1},
                ],
                "artist_count": 2,
                "show_all_artists_sidebar_link": True,
            }

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("artist") == "Broadcast"
            return {
                "surface": {"active": "albums"},
                "shell_layout": {"slots": {"main_content": {"content_kind": "gallery"}}},
                "artist_groups": [],
                "primary_artist_groups": [
                    {
                        "artist": "Broadcast",
                        "artist_display": "Broadcast",
                        "albums": [{"key": "album-1", "name": "Tender Buttons", "tracks": []}],
                    }
                ],
                "family_artist_groups": [
                    {
                        "artist": "Stereolab",
                        "artist_display": "Stereolab",
                        "albums": [{"key": "album-2", "name": "Dots and Loops", "tracks": []}],
                    }
                ],
                "related_artists": ["Stereolab"],
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                    {"artist": "Stereolab", "artist_display": "Stereolab", "count": 1},
                ],
                "album_count": 2,
                "artist_count": 2,
                "query": "",
                "selected_artist": "Broadcast",
                "all_artists_active": False,
                "show_all_artists_sidebar_link": True,
                "related_filter_artists": [],
                "primary_filter_active": False,
                "gallery_scope": "all",
                "gallery_display_mode": "cards",
                "gallery_scale_percent": 100,
                "visible_library_categories": ["main_library", "hoard", "new_arrivals"],
                "music_dir": str(asgi_app.state.config["MUSIC_DIR"]),
                "app_name": "Album Haven",
                "app_version": "0.9.30",
                "ignored_version_keys": [],
                "manual_version_links": {},
                "non_album_tracks": [],
                "non_album_exception_values": [],
                "initial_view_partial": False,
                "selected_artist_family_display_mode": "grouped",
            }

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(
        web_asgi,
        "PostgresLibraryBrowseRepository",
        FakePostgresLibraryBrowseRepository,
    )
    status, _headers, body = run_asgi_request(asgi_app, "GET", "/", query={"artist": "Broadcast"})

    assert status == 200
    assert b'data-startup-progress="50"' in body
    assert b"data-startup-preview-card" not in body
    payload = _extract_bootstrap_payload_from_shell(body)
    assert payload["bootstrap"]["startupPreview"]["mode"] == "empty_shell"
    assert payload["initial_view"]["selected_artist"] == "Broadcast"
    assert payload["initial_view"]["family_artist_groups"] == []
    assert payload["bootstrap"]["startupHydration"]["endpoint"] == (
        "/view-data?surface=albums&root_sidebar=1&artist=Broadcast"
    )


def test_index_surface_albums_uses_postgres_root_sidebar_startup_patch(asgi_app, monkeypatch):
    from music_app.routes import web_asgi

    monkeypatch.setattr(
        web_asgi,
        "_build_postgres_root_startup_view",
        lambda **_kwargs: (
            {
                "surface": {"active": "albums"},
                "shell_layout": {"slots": {"main_content": {"content_kind": "gallery", "surface_ref": "albums"}}},
                "artist_groups": [
                    {
                        "artist": "Broadcast",
                        "artist_display": "Broadcast",
                        "albums": [{"key": "album-1", "name": "Tender Buttons", "tracks": []}],
                        "sections": [],
                    }
                ],
                "primary_artist_groups": [
                    {
                        "artist": "Broadcast",
                        "artist_display": "Broadcast",
                        "albums": [{"key": "album-1", "name": "Tender Buttons", "tracks": []}],
                        "sections": [],
                    }
                ],
                "family_artist_groups": [],
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                ],
                "artist_count": 1,
                "album_count": 1,
                "query": "",
                "selected_artist": "",
                "all_artists_active": False,
                "show_all_artists_sidebar_link": True,
                "related_filter_artists": [],
                "primary_filter_active": False,
                "gallery_scope": "all",
                "gallery_display_mode": "cards",
                "gallery_scale_percent": 100,
                "visible_library_categories": ["main_library", "hoard", "new_arrivals"],
                "music_dir": str(asgi_app.state.config["MUSIC_DIR"]),
                "app_name": "Album Haven",
                "app_version": "0.9.30",
                "ignored_version_keys": [],
                "manual_version_links": {},
                "non_album_tracks": [],
                "non_album_exception_values": [],
                "initial_view_partial": True,
            },
            {
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                ],
                "artist_count": 1,
                "album_count": 1,
                "payload_tier": "sidebar",
            },
            0.0,
        ),
    )
    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)

    status, _headers, body = run_asgi_request(asgi_app, "GET", "/albums")

    assert status == 200
    payload = _extract_bootstrap_payload_from_shell(body)
    assert payload["bootstrap"]["startupPreview"]["mode"] == "fresh_preview"
    assert payload["bootstrap"]["startupHydration"]["tier"] == "sidebar"
    assert payload["bootstrap"]["startupHydration"]["endpoint"] == "/view-data?surface=albums&payload_tier=sidebar"
    assert payload["bootstrap"]["startupHydration"]["followupEndpoint"] == (
        "/view-data?surface=albums&omit_sidebar=1&gallery_page_size=50"
    )
    assert payload["bootstrap"]["startupHydration"]["embeddedViewPatch"] == {
        "artists_sidebar": [
            {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
        ],
        "artist_count": 1,
        "album_count": 1,
        "payload_tier": "sidebar",
    }


def test_index_surface_albums_ignores_cached_root_startup_preview_when_postgres_browse_is_effective(
    asgi_app,
    tmp_path,
    monkeypatch,
):
    from music_app.routes import web_asgi

    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(
        web_asgi,
        "_build_postgres_root_startup_view",
        lambda **_kwargs: (
            {
                "surface": {"active": "albums"},
                "shell_layout": {"slots": {"main_content": {"content_kind": "gallery", "surface_ref": "albums"}}},
                "artist_groups": [
                    {
                        "artist": "Broadcast",
                        "artist_display": "Broadcast",
                        "albums": [{"key": "album-1", "name": "Tender Buttons", "tracks": []}],
                        "sections": [],
                    }
                ],
                "primary_artist_groups": [
                    {
                        "artist": "Broadcast",
                        "artist_display": "Broadcast",
                        "albums": [{"key": "album-1", "name": "Tender Buttons", "tracks": []}],
                        "sections": [],
                    }
                ],
                "family_artist_groups": [],
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                ],
                "artist_count": 1,
                "album_count": 1,
                "query": "",
                "selected_artist": "",
                "all_artists_active": False,
                "show_all_artists_sidebar_link": True,
                "related_filter_artists": [],
                "primary_filter_active": False,
                "gallery_scope": "all",
                "gallery_display_mode": "cards",
                "gallery_scale_percent": 100,
                "visible_library_categories": ["main_library", "hoard", "new_arrivals"],
                "music_dir": str(asgi_app.state.config["MUSIC_DIR"]),
                "app_name": "Album Haven",
                "app_version": "0.9.30",
                "ignored_version_keys": [],
                "manual_version_links": {},
                "non_album_tracks": [],
                "non_album_exception_values": [],
                "initial_view_partial": True,
            },
            {
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                ],
                "artist_count": 1,
                "album_count": 1,
                "payload_tier": "sidebar",
            },
            0.0,
        ),
    )

    bootstrap_path = tmp_path / "library_cache.bootstrap.json"
    bootstrap_path.write_text(
        json.dumps(
            {
                "library_root_identity": library_root_cache_identity(asgi_app.state.config),
                "preview_kind": "root_startup",
                "initial_view": {
                    "surface": {"active": "albums"},
                    "shell_layout": {"slots": {"main_content": {"content_kind": "gallery"}}},
                    "artist_groups": [],
                    "primary_artist_groups": [],
                    "family_artist_groups": [],
                    "artists_sidebar": [
                        {"artist": "Should Not Render", "artist_display": "Should Not Render", "count": 99},
                    ],
                    "album_count": 99,
                    "artist_count": 99,
                    "query": "",
                    "selected_artist": "",
                    "all_artists_active": False,
                    "show_all_artists_sidebar_link": True,
                    "related_filter_artists": [],
                    "primary_filter_active": False,
                    "gallery_scope": "all",
                    "gallery_display_mode": "cards",
                    "gallery_scale_percent": 100,
                    "visible_library_categories": ["main_library", "hoard", "new_arrivals"],
                    "music_dir": str(asgi_app.state.config["MUSIC_DIR"]),
                    "app_name": "Album Haven",
                    "app_version": "0.9.30",
                    "ignored_version_keys": [],
                    "manual_version_links": {},
                    "non_album_tracks": [],
                    "non_album_exception_values": [],
                    "initial_view_partial": True,
                },
                "full_artists_sidebar": [
                    {"artist": "Should Not Render", "artist_display": "Should Not Render", "count": 99},
                ],
            }
        ),
        encoding="utf-8",
    )

    status, _headers, body = run_asgi_request(asgi_app, "GET", "/albums")

    assert status == 200
    payload = _extract_bootstrap_payload_from_shell(body)
    assert payload["bootstrap"]["startupPreview"]["mode"] == "fresh_preview"
    assert [item["artist"] for item in payload["initial_view"]["artists_sidebar"]] == ["Broadcast"]
    assert payload["bootstrap"]["startupHydration"]["endpoint"] == "/view-data?surface=albums&payload_tier=sidebar"
    assert payload["bootstrap"]["startupHydration"]["embeddedViewPatch"] == {
        "artists_sidebar": [
            {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
        ],
        "artist_count": 1,
        "album_count": 1,
        "payload_tier": "sidebar",
    }


def test_build_initial_view_preview_preserves_explicit_partial_flag():
    preview = startup_bootstrap.build_initial_view_preview(
        {
            "artist_groups": [
                {
                    "artist": "Broadcast",
                    "artist_display": "Broadcast",
                    "albums": [{"key": "album-1", "name": "Tender Buttons"}],
                    "sections": [],
                }
            ],
            "primary_artist_groups": [
                {
                    "artist": "Broadcast",
                    "artist_display": "Broadcast",
                    "albums": [{"key": "album-1", "name": "Tender Buttons"}],
                    "sections": [],
                }
            ],
            "family_artist_groups": [],
            "artists_sidebar": [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}],
            "initial_view_partial": True,
        }
    )

    assert preview["initial_view_partial"] is True


@pytest.mark.parametrize("public_safe", [False, True])
@pytest.mark.parametrize("category", ["hoard", "new_arrivals", "main_library"])
def test_build_initial_view_preview_preserves_library_source_summary(category, public_safe):
    provenance = {
        "primary_category": category,
        "categories": [category],
        "root_ids": ["source-root"],
    }
    preview = startup_bootstrap.build_initial_view_preview(
        {
            "artist_groups": [{
                "artist": "Source Artist",
                "albums": [{
                    "key": "source-album",
                    "name": "Source Album",
                    "root_provenance": provenance,
                    "library_root_category": category,
                    "tracks": [{"title": "Track"}],
                }],
            }],
        },
        public_safe=public_safe,
    )

    album = preview["artist_groups"][0]["albums"][0]
    assert album.get("root_provenance") == provenance
    assert album.get("library_root_category") == category
    assert album["tracks"] == []
    assert album["track_count_preview"] == 1
    assert "open_directory_ref" not in album


def test_build_initial_view_preview_preserves_compact_album_track_count():
    preview = startup_bootstrap.build_initial_view_preview(
        {
            "artist_groups": [
                {
                    "artist": "ДДТ",
                    "artist_display": "ДДТ",
                    "albums": [
                        {
                            "key": "ddt-studio-records",
                            "name": "Студийные записи",
                            "album_artist": "ДДТ",
                            "track_count_preview": 16,
                            "tracks": [],
                            "preview_only": True,
                        }
                    ],
                }
            ],
            "primary_artist_groups": [],
            "family_artist_groups": [],
            "artists_sidebar": [],
        }
    )

    preview_album = preview["artist_groups"][0]["albums"][0]
    markup = str(startup_bootstrap.build_startup_album_card_html(preview_album))

    assert preview_album["track_count_preview"] == 16
    assert preview_album["tracks"] == []
    assert "16 tracks" in markup


@pytest.mark.parametrize("public_safe", [False, True])
def test_build_initial_view_preview_keeps_each_release_album_id(public_safe):
    """Releases sharing one key open by id; a key alone cannot tell them apart."""
    preview = startup_bootstrap.build_initial_view_preview(
        {
            "artist_groups": [{
                "artist": "ДДТ",
                "albums": [
                    {"album_id": 501, "key": "ддт::студийные записи", "name": "Студийные записи", "year": 1990},
                    {"album_id": 502, "key": "ддт::студийные записи", "name": "Студийные записи", "year": 1991},
                ],
            }],
        },
        public_safe=public_safe,
    )

    assert [album["album_id"] for album in preview["artist_groups"][0]["albums"]] == [501, 502]


def test_build_initial_view_preview_preserves_featured_artist_relationship():
    preview = startup_bootstrap.build_initial_view_preview(
        {
            "artist_groups": [{
                "artist": "10cc",
                "albums": [{
                    "key": "various::guardians",
                    "name": "Guardians of the Galaxy: Awesome Mix Vol.1",
                    "album_artist": "Various Artists",
                    "artist_relationship": "featured",
                }],
            }],
        }
    )

    assert preview["artist_groups"][0]["albums"][0]["artist_relationship"] == "featured"


def test_build_initial_view_preview_omits_album_detail_resource_contracts():
    preview = startup_bootstrap.build_initial_view_preview(
        {
            "artist_groups": [
                {
                    "artist": "Neal Morse",
                    "artist_display": "Neal Morse",
                    "albums": [
                        {
                            "key": "neal-morse-one",
                            "name": "One",
                            "album_artist": "Neal Morse",
                            "artists": ["Neal Morse"],
                            "year": 2004,
                            "track_count_preview": 12,
                            "tracks": [],
                            "preview_only": True,
                        }
                    ],
                }
            ],
            "primary_artist_groups": [],
            "family_artist_groups": [],
            "artists_sidebar": [],
        }
    )

    album = preview["artist_groups"][0]["albums"][0]
    assert album["album_ref"] == "neal-morse-one"
    assert not {
        "album_identity",
        "versions",
        "release_family",
        "release_info",
        "page_modes",
        "default_page_mode",
        "gallery_bar",
        "info_drawer",
        "album_note",
        "visible_album_notes",
        "album_info",
        "crowd_opinion",
        "friends_opinion",
        "album_popularity",
    }.intersection(album)
    assert len(json.dumps(album, separators=(",", ":"))) < 2_000


def test_build_initial_view_preview_preserves_missing_album_state_for_gallery_alert():
    preview = startup_bootstrap.build_initial_view_preview(
        {
            "artist_groups": [],
            "primary_artist_groups": [
                {
                    "artist": "Transatlantic",
                    "artist_display": "Transatlantic",
                    "albums": [
                        {
                            "key": "transatlantic::smpte-the-roine-stolt-mixes",
                            "name": "SMPTe - The Roine Stolt Mixes",
                            "album_artist": "Transatlantic",
                            "year": 2003,
                            "inventory_status": "missing",
                            "missing_since": "2026-09-04T18:45:00+00:00",
                            "tracks": [],
                            "preview_only": True,
                        }
                    ],
                }
            ],
            "family_artist_groups": [],
            "artists_sidebar": [],
        }
    )

    preview_album = preview["primary_artist_groups"][0]["albums"][0]

    assert preview_album["inventory_status"] == "missing"
    assert preview_album["missing_since"] == "2026-09-04T18:45:00+00:00"


def test_startup_sidebar_artist_links_keep_album_surface_contract():
    markup = startup_bootstrap.build_startup_sidebar_html(
        {
            "query": "dream pop",
            "selected_artist": "Beach House",
            "show_all_artists_sidebar_link": True,
            "all_artists_active": False,
            "artists_sidebar": [
                {
                    "artist": "Beach House",
                    "artist_display": "Beach House",
                    "count": 8,
                }
            ],
        }
    )

    html = str(markup)

    assert 'href="/albums?q=dream+pop&amp;artist=Beach+House"' in html
    assert 'href="/?q=dream+pop&amp;artist=Beach+House"' not in html


def test_startup_sidebar_uses_artist_count_for_all_artists_total():
    markup = startup_bootstrap.build_startup_sidebar_html(
        {
            "query": "",
            "selected_artist": "",
            "artist_count": 128,
            "show_all_artists_sidebar_link": True,
            "all_artists_active": True,
            "artists_sidebar": [
                {
                    "artist": "3",
                    "artist_display": "3",
                    "count": 1,
                }
            ],
        }
    )

    html = str(markup)

    assert re.search(r'<span class="[^"]*\bartist-count\b[^"]*">128</span>', html)
    assert 'data-sidebar-home="1"' not in html


def test_startup_preview_uses_explicit_gallery_mode_dispatch():
    view = {
        "artist_groups": [
            {
                "artist": "Broadcast",
                "artist_display": "Broadcast",
                "albums": [
                    {
                        "key": "album-1",
                        "name": "Tender Buttons",
                        "album_artist": "Broadcast",
                        "tracks": [],
                    }
                ],
            }
        ],
        "primary_artist_groups": [],
        "family_artist_groups": [],
        "gallery_display_mode": "list",
    }

    assert startup_bootstrap.resolve_startup_gallery_render_mode("cards") == "cards"
    assert startup_bootstrap.resolve_startup_gallery_render_mode("covers") == "covers"
    assert startup_bootstrap.resolve_startup_gallery_render_mode("list") == "list"
    assert startup_bootstrap.resolve_startup_gallery_render_mode("unexpected-mode") == "cards"
    assert (
        startup_bootstrap.get_startup_gallery_renderer("covers")
        is startup_bootstrap.build_startup_cards_gallery_html
    )
    assert 'data-startup-preview-section="1"' in str(startup_bootstrap.build_startup_gallery_html(view))


def test_build_startup_cover_url_uses_stable_process_token_without_filesystem_access(monkeypatch):
    cover_path = r"\\fixture.invalid\album-haven-e2e\Artist\Album\cover.jpg"

    original_stat = Path.stat

    def filesystem_access_forbidden(path, *args, **kwargs):
        if str(path) == cover_path:
            raise AssertionError("startup cover URL construction must not access the filesystem")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", filesystem_access_forbidden)
    expected_url = (
        f"/cover?path={quote(cover_path)}&size=480"
        f"&v=process-{startup_bootstrap.COVER_CACHE_PROCESS_TOKEN}"
    )

    assert startup_bootstrap.build_startup_cover_url({"cover_path": cover_path}) == expected_url
    assert startup_bootstrap.build_startup_cover_url({"cover_path": cover_path}) == expected_url


@pytest.mark.parametrize("album, version", [
    ({"cover_revision": "saved", "cover_file_sha256": "hashed"}, "saved"),
    ({"cover_file_sha256": "hashed"}, "hashed"),
    ({}, None),
])
def test_build_startup_cover_url_versions_by_revision_then_published_file_hash(album, version):
    """FTC-COVERS-011: cover_revision, else the inventory's hash of the cover file, else the process token."""
    cover_path = r"\fixture.invalidlbum-haven-e2e\Artist\Album\cover.jpg"
    expected = version or f"process-{startup_bootstrap.COVER_CACHE_PROCESS_TOKEN}"

    url = startup_bootstrap.build_startup_cover_url({"cover_path": cover_path, **album})

    assert url == f"/cover?path={quote(cover_path)}&size=480&v={expected}"


def test_album_payloads_carry_the_published_cover_file_hash_only_when_a_cover_url_needs_it():
    """Only an album without a cover_revision carries the hash, and only its current cover's: a hash recorded
    for an earlier cover path names other bytes. Other albums carry no field, so gallery pages do not grow."""
    from music_app.services.library_browse_postgres import (
        _root_album_browse_album_payloads,
        _selected_artist_album_payloads,
    )

    def row(recorded_path, revision=None):
        metadata = {"cover_file_hash": {"path": recorded_path, "sha256": "f" * 64}}
        if revision:
            metadata["cover_revision"] = revision
        return {"album_id": 1, "album_key": "artist::album", "album_title": "Album", "artist_name": "Artist",
                "track_count": 1, "album_cover_path": "/music/Artist/Album/cover.jpg", "album_metadata": metadata}

    for build in (_root_album_browse_album_payloads, _selected_artist_album_payloads):
        current = build([row("/music/Artist/Album/cover.jpg")], "Artist")
        assert [album.get("cover_file_sha256") for album in current] == ["f" * 64], build.__name__
        assert [album["cover_revision"] for album in current] == [None], "cover_revision is not filled from it"
        for other in (row("/music/Artist/Album/folder.jpg"), row("/music/Artist/Album/cover.jpg", "saved")):
            assert ["cover_file_sha256" in album for album in build([other], "Artist")] == [False], build.__name__


def test_build_startup_cover_url_keeps_explicit_preview_url_authoritative(tmp_path, monkeypatch):
    cover_path = tmp_path / "cover.jpg"
    cover_path.write_bytes(b"real-cover-bytes")
    explicit_url = "/cover?path=canonical-cover.jpg&size=480&v=authoritative"

    assert startup_bootstrap.build_startup_cover_url(
        {
            "cover_path": str(cover_path),
            "cover_preview_url": explicit_url,
        }
    ) == explicit_url


def test_initial_preview_and_server_markup_share_one_canonical_local_cover_url(tmp_path):
    cover_path = tmp_path / "cover.jpg"
    cover_path.write_bytes(b"canonical-cover")
    payload = {
        "artist_groups": [
            {
                "artist": "Broadcast",
                "albums": [
                    {
                        "key": "broadcast::tender-buttons",
                        "name": "Tender Buttons",
                        "album_artist": "Broadcast",
                        "cover_path": str(cover_path),
                        "tracks": [],
                    }
                ],
            }
        ],
        "primary_artist_groups": [],
        "family_artist_groups": [],
        "artists_sidebar": [],
    }

    preview = startup_bootstrap.build_initial_view_preview(payload)
    album = preview["artist_groups"][0]["albums"][0]
    canonical_url = album["cover_preview_url"]
    markup = unescape(str(startup_bootstrap.build_startup_gallery_html(preview)))

    assert canonical_url
    assert canonical_url in markup
    assert markup.count(canonical_url) == 1


def test_build_startup_album_card_html_includes_remote_fallback_for_local_cover_errors():
    markup = startup_bootstrap.build_startup_album_card_html(
        {
            "key": "album-1",
            "name": "One",
            "album_artist": "Artist",
            "cover_path": r"C:\Music\Artist\Album\cover.jpg",
            "remote_cover_thumbnail_url": "https://images.example/thumb.jpg",
            "track_count_preview": 2,
            "album_rating": 7,
        }
    )

    assert 'data-cover-path="C:\\Music\\Artist\\Album\\cover.jpg"' in markup
    assert 'data-remote-cover-url="https://images.example/thumb.jpg"' in markup
    assert "__ALBUM_HAVEN_FAILED_LOCAL_DISPLAY_COVERS__" in markup
    assert "remoteCoverTried" in markup
    assert 'data-cover-visual-state="pending"' in markup
    assert 'aria-hidden="true"' in markup
    assert "naturalWidth&gt;0" in markup
    assert "cover-placeholder cover-placeholder-blank" in markup
    assert "textContent:'No cover art'" not in markup


@pytest.mark.parametrize("rating", [1, 10])
def test_build_startup_album_card_html_renders_only_valid_app_owned_rating(rating):
    markup = startup_bootstrap.build_startup_album_card_html(
        {
            "key": f"app-rated-{rating}",
            "name": f"App Rated {rating}",
            "album_artist": "Rating Artist",
            "album_rating": 4,
            "tag_album_rating": 9,
            "album_preference": {"rating": rating},
            "tracks": [],
        }
    )

    assert '<div class="rating-row">' in markup
    assert f'<div class="stars" role="img" aria-label="Album rating {rating}/10">' in markup
    assert f'<div class="rating-text">{rating}/10</div>' in markup
    assert f'aria-label="Album rating 4/10"' not in markup
    assert f'aria-label="Album rating 9/10"' not in markup
    assert markup.count('<span class="star') == 10
    assert markup.count('class="star filled"') == rating
    assert markup.count('class="star"') == 10 - rating
    assert markup.count("&#9733;") == rating
    assert markup.count("&#9734;") == 10 - rating


@pytest.mark.parametrize(
    "album_preference",
    [
        pytest.param("missing", id="album-preference-absent"),
        pytest.param(None, id="album-preference-null"),
        pytest.param({}, id="rating-absent"),
        pytest.param({"rating": None}, id="rating-explicitly-cleared"),
        pytest.param({"rating": "7"}, id="numeric-string"),
        pytest.param({"rating": "excellent"}, id="malformed-string"),
        pytest.param({"rating": 7.5}, id="non-integer"),
        pytest.param({"rating": 0}, id="zero"),
        pytest.param({"rating": -1}, id="negative"),
        pytest.param({"rating": 11}, id="above-ten"),
        pytest.param({"rating": True}, id="boolean"),
    ],
)
def test_build_startup_album_card_html_renders_invalid_or_cleared_app_rating_as_unrated(
    album_preference,
):
    album = {
        "key": "unrated-album",
        "name": "Unrated Album",
        "album_artist": "Rating Artist",
        "album_rating": 8,
        "tag_album_rating": 9,
        "tracks": [],
    }
    if album_preference != "missing":
        album["album_preference"] = album_preference

    markup = startup_bootstrap.build_startup_album_card_html(album)

    assert '<div class="rating-row">' in markup
    assert '<div class="stars" role="img" aria-label="Album unrated">' in markup
    assert markup.count('<span class="star') == 10
    assert markup.count('class="star filled"') == 0
    assert markup.count('class="star"') == 10
    assert "&#9733;" not in markup
    assert markup.count("&#9734;") == 10
    assert 'aria-label="Album rating' not in markup
    assert 'class="rating-text"' not in markup
    assert "/10" not in markup


def test_initial_view_preview_can_strip_private_album_preference_overlays_for_public_safe_context():
    preview = startup_bootstrap.build_initial_view_preview(
        {
            "artist_groups": [
                {
                    "artist": "Neal Morse",
                    "artist_display": "Neal Morse",
                    "albums": [
                        {
                            "key": "neal-1",
                            "name": "One",
                            "album_artist": "Neal Morse",
                            "artists": ["Neal Morse"],
                            "cover_path": "neal-morse/one/cover.jpg",
                            "album_rating": 9,
                            "album_preference": {
                                "rating": 10,
                                "favorite_override": "on",
                                "is_favorite": True,
                                "favorite_source": "manual_override",
                                "can_edit": True,
                                "to_listen": True,
                                "is_relisten": True,
                                "can_toggle_to_listen": True,
                            },
                            "top_viewer_overlay": {
                                "item_progress": {
                                    "effective_baseline_at": "2026-06-09T12:00:00Z",
                                    "baseline_rating": 7,
                                    "progress_state": "active",
                                    "follow_up_state": "needs_rating",
                                },
                                "viewer_filters": {
                                    "hide_rated_albums": True,
                                    "hide_listened_albums": True,
                                    "action_needed_focus": True,
                                },
                                "can_edit_viewer_filters": True,
                            },
                            "tracks": [{"title": "Track 1"}, {"title": "Track 2"}],
                        }
                    ],
                }
            ],
            "primary_artist_groups": [],
            "family_artist_groups": [],
            "artists_sidebar": [],
        },
        public_safe=True,
    )

    preview_album = preview["artist_groups"][0]["albums"][0]
    assert preview_album["album_ref"] == "neal-1"
    assert preview_album["album_preference"] == {
        "rating": None,
        "favorite_override": None,
        "is_favorite": False,
        "favorite_source": None,
        "can_edit": False,
        "to_listen": False,
        "is_relisten": False,
        "can_toggle_to_listen": False,
    }
    assert preview_album["top_viewer_overlay"] == {
        "item_progress": {
            "effective_baseline_at": None,
            "baseline_rating": None,
            "progress_state": "not_started",
            "follow_up_state": "none",
        },
        "viewer_filters": {
            "hide_rated_albums": False,
            "hide_listened_albums": False,
            "action_needed_focus": False,
        },
        "can_edit_viewer_filters": False,
    }
    assert preview_album["track_count_preview"] == 2
    assert preview_album["tracks"] == []


def test_asgi_unrevisioned_cover_preview_stays_in_app_data(app, asgi_app):
    cover_path = app.config["MUSIC_DIR"] / "Artist" / "Album" / "Art" / "Front.jpg"
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1200, 1200), color=(32, 96, 160)).save(
        cover_path, format="JPEG", quality=92
    )

    status, _headers, body = run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "480"},
    )

    assert status == 200
    assert body != cover_path.read_bytes()
    assert (app.config["DATA_DIR"] / "display-cover-cache").is_dir()
    assert not (cover_path.parent / ".album-haven").exists()


@pytest.mark.parametrize("mode", ["album_folders", "custom"])
def test_asgi_unrevisioned_cover_preview_honors_policy_and_reuses_cache(app, asgi_app, tmp_path, mode):
    from music_app.services.generated_preview_storage import preview_storage_policy_from_mapping

    cover_path = app.config["MUSIC_DIR"] / "Artist" / "Album" / "cover.jpg"
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1200, 1200), "red").save(cover_path)
    policy = preview_storage_policy_from_mapping({
        "mode": mode, "active_root": str(tmp_path / "ssd"),
    })
    asgi_app.state.generated_preview_storage_policy = policy
    recorded = []
    asgi_app.state.generated_preview_inventory_recorder = lambda source, preview: recorded.append(
        (source, preview)
    )

    # A cover is asked for by reference; an unnamed path is refused (500ac7e02).
    cover_url = cover_reference_url(asgi_app, cover_path)
    status, _headers, body = run_asgi_request(asgi_app, "GET", cover_url, query={"size": "480"})
    assert status == 200
    assert body != cover_path.read_bytes()
    assert len(recorded) == 1
    assert recorded[0][0] == cover_path
    preview_path = recorded[0][1]
    assert preview_path.is_relative_to(policy.write_cache_root(cover_path))
    assert preview_path.read_bytes() == body
    assert not (app.config["DATA_DIR"] / "display-cover-cache").exists()

    status, _headers, cached_body = run_asgi_request(asgi_app, "GET", cover_url, query={"size": "480"})
    assert status == 200
    assert cached_body == body
    assert len(recorded) == 1


@pytest.mark.parametrize("mode", ["album_folders", "custom"])
def test_asgi_unrevisioned_cover_preview_keeps_legacy_app_cache_readable(app, asgi_app, tmp_path, mode):
    from music_app.services.covers import resolve_cover_display_variant
    from music_app.services.generated_preview_storage import preview_storage_policy_from_mapping

    cover_path = app.config["MUSIC_DIR"] / "Artist" / "Album" / "cover.jpg"
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (1200, 1200), "blue").save(cover_path)
    legacy_preview = resolve_cover_display_variant(
        cover_path, cache_root=app.config["DATA_DIR"] / "display-cover-cache", max_size=480,
    )
    policy = preview_storage_policy_from_mapping({
        "mode": mode, "active_root": str(tmp_path / "ssd"),
    })
    asgi_app.state.generated_preview_storage_policy = policy
    asgi_app.state.generated_preview_inventory_recorder = lambda *_args: pytest.fail(
        "a legacy cache hit must not regenerate or register another preview"
    )

    status, _headers, body = run_asgi_request(
        asgi_app, "GET", cover_reference_url(asgi_app, cover_path), query={"size": "480"},
    )
    assert status == 200
    assert body == legacy_preview.read_bytes()
    assert not policy.write_cache_root(cover_path).exists()


def test_asgi_cover_route_probes_exact_cached_variant_off_event_loop(app, asgi_app, monkeypatch):
    cover_path = app.config["MUSIC_DIR"] / "Artist" / "Album" / "cover.jpg"
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (2400, 1800), color=(32, 96, 160)).save(cover_path, format="JPEG", quality=92)

    from music_app.services.covers import display_cover_variant_cache_root
    from music_app.services.covers import find_existing_cover_display_variant
    from music_app.services.covers import resolve_cover_display_variant
    from music_app.routes.web_asgi import _conditional_file_response
    from music_app.routes.web_asgi import resolve_configured_media_path

    cached_variant = resolve_cover_display_variant(
        cover_path,
        cache_root=display_cover_variant_cache_root(cover_path),
        max_size=320,
    )
    assert cached_variant != cover_path

    event_loop_thread_id = threading.get_ident()
    probe_thread_ids: dict[str, list[int]] = {
        "source": [],
        "cache": [],
        "response_stat": [],
    }

    def record_source_probe(*args, **kwargs):
        probe_thread_ids["source"].append(threading.get_ident())
        return resolve_configured_media_path(*args, **kwargs)

    def record_cache_probe(*args, **kwargs):
        probe_thread_ids["cache"].append(threading.get_ident())
        return find_existing_cover_display_variant(*args, **kwargs)

    def record_response_stat(*args, **kwargs):
        probe_thread_ids["response_stat"].append(threading.get_ident())
        return _conditional_file_response(*args, **kwargs)

    monkeypatch.setattr(
        "music_app.routes.web_asgi.resolve_configured_media_path",
        record_source_probe,
    )

    monkeypatch.setattr(
        "music_app.routes.web_asgi.find_existing_cover_display_variant",
        record_cache_probe,
    )

    def fail_if_cache_miss_is_resolved(*_args, **_kwargs):
        raise AssertionError("the exact cached variant should avoid generation")

    monkeypatch.setattr(
        "music_app.routes.web_asgi.resolve_cover_display_variant",
        fail_if_cache_miss_is_resolved,
    )
    monkeypatch.setattr(
        "music_app.routes.web_asgi._conditional_file_response",
        record_response_stat,
    )

    status, headers, body = run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "320"},
    )

    assert status == 200
    assert "max-age=300" in headers.get("cache-control", "")
    assert all(probe_thread_ids.values())
    assert all(
        thread_id != event_loop_thread_id
        for stage_thread_ids in probe_thread_ids.values()
        for thread_id in stage_thread_ids
    )
    rendered = Image.open(io.BytesIO(body))
    assert rendered.size == (320, 240)
    assert body != cover_path.read_bytes()
    assert body == cached_variant.read_bytes()


def test_asgi_cover_route_reuses_loaded_library_root_paths_for_authorization(
    app,
    asgi_app,
    monkeypatch,
):
    cover_path = app.config["MUSIC_DIR"] / "Artist" / "Album" / "cover.jpg"
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (320, 320), color=(32, 96, 160)).save(cover_path, format="JPEG")
    configured_roots = (Path(app.config["MUSIC_DIR"]).resolve(),)
    observed_root_paths = []

    monkeypatch.setattr(
        "music_app.routes.web_asgi.configured_library_root_paths_snapshot",
        lambda config: configured_roots,
    )

    from music_app.routes.web_asgi import resolve_configured_media_path

    def record_source_probe(config, raw_path, **kwargs):
        observed_root_paths.append(kwargs.get("configured_root_paths"))
        return resolve_configured_media_path(config, raw_path, **kwargs)

    monkeypatch.setattr(
        "music_app.routes.web_asgi.resolve_configured_media_path",
        record_source_probe,
    )

    status, _headers, body = run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "480"},
        stays_connected=True,
    )

    assert status == 200
    assert body == cover_path.read_bytes()
    assert observed_root_paths == [configured_roots]


def test_asgi_cover_route_maps_explicit_background_priority_header(app, asgi_app, monkeypatch, tmp_path):
    cover_path = app.config["MUSIC_DIR"] / "Artist" / "Album" / "cover.jpg"
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (640, 640), color=(64, 96, 128)).save(cover_path, format="JPEG")
    bounded_variant = tmp_path / "bounded-background.png"
    Image.new("RGB", (480, 480), color=(64, 96, 128)).save(bounded_variant, format="PNG")
    observed_priorities: list[str] = []

    def fake_resolve(source_path, *, cache_root, max_size, priority):
        observed_priorities.append(str(priority))
        return bounded_variant

    monkeypatch.setattr("music_app.routes.web_asgi.resolve_cover_display_variant", fake_resolve)

    status, headers, body = run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "480"},
        headers={"x-album-haven-cover-priority": "background"},
    )

    assert status == 200
    assert headers["content-type"].startswith("image/png")
    assert body == bounded_variant.read_bytes()
    assert observed_priorities == ["background"]


def test_asgi_cover_route_maps_missing_priority_header_to_foreground(app, asgi_app, monkeypatch, tmp_path):
    cover_path = app.config["MUSIC_DIR"] / "Artist" / "Album" / "cover.jpg"
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (640, 640), color=(64, 96, 128)).save(cover_path, format="JPEG")
    bounded_variant = tmp_path / "bounded-foreground.png"
    Image.new("RGB", (480, 480), color=(64, 96, 128)).save(bounded_variant, format="PNG")
    observed_priorities: list[str] = []

    def fake_resolve(source_path, *, cache_root, max_size, priority):
        observed_priorities.append(str(priority))
        return bounded_variant

    monkeypatch.setattr("music_app.routes.web_asgi.resolve_cover_display_variant", fake_resolve)

    status, headers, body = run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "480"},
    )

    assert status == 200
    assert headers["content-type"].startswith("image/png")
    assert body == bounded_variant.read_bytes()
    assert observed_priorities == ["foreground"]


def test_asgi_cover_route_records_only_revisioned_generated_previews(
    app, asgi_app, monkeypatch, tmp_path
):
    """An unrevisioned preview stays in app data; recording it would queue a relocation."""
    cover_path = app.config["MUSIC_DIR"] / "Artist" / "Album" / "cover.jpg"
    cover_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (640, 640), color=(64, 96, 128)).save(
        cover_path, format="JPEG"
    )
    bounded_variant = tmp_path / "bounded-preview.jpg"
    Image.new("RGB", (480, 480), color=(64, 96, 128)).save(
        bounded_variant, format="JPEG"
    )
    recorder = object()
    observed_recorders = []
    asgi_app.state.generated_preview_inventory_recorder = recorder

    def fake_resolve(
        source_path,
        *,
        cache_root,
        max_size,
        priority,
        revision=None,
        on_published=None,
    ):
        observed_recorders.append(on_published)
        return bounded_variant

    monkeypatch.setattr(
        "music_app.routes.web_asgi.resolve_cover_display_variant", fake_resolve
    )

    status, _headers, body = run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "480", "v": "d" * 64},
    )

    assert status == 200
    assert body == bounded_variant.read_bytes()
    assert observed_recorders == [recorder]

    status, _headers, body = run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "480"},
    )

    assert status == 200
    assert body == bounded_variant.read_bytes()
    assert observed_recorders == [recorder, None]

    status, _headers, body = run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, cover_path),
        query={"size": "480",
            "v": "process-session-cache-token"},
    )

    assert status == 200
    assert body == bounded_variant.read_bytes()
    assert observed_recorders == [recorder, None, None]


def test_asgi_track_and_loop_media_routes_preserve_private_file_policy(app, asgi_app, monkeypatch):
    persisted_loops: list[dict[str, object]] = []

    class FakeSavedLoopsPostgresAdapter:
        def __init__(self, config):
            self._config = config

        def load_loops(self):
            return list(persisted_loops)

        def load_scoped_loops(self, **scope):
            assert scope == {"account_id": 1, "library_id": 1}
            return list(persisted_loops)

        def save_loops(self, loops):
            persisted_loops[:] = [dict(item) for item in loops]

    monkeypatch.setattr(
        "music_app.services.loops.SavedLoopsPostgresAdapter",
        FakeSavedLoopsPostgresAdapter,
    )

    track_path = (Path(app.config["MUSIC_DIR"]) / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track-bytes")
    name_track_file(asgi_app, track_path)

    loop_path = (loops_dir(app.config, account_id=1, library_id=1) / "loop-1.mp3").resolve()
    loop_path.write_bytes(b"loop-bytes")
    save_loops(app.config, [{"id": "loop-1", "path": str(loop_path)}])

    preview_path = (loop_previews_dir(app.config, account_id=1, library_id=1) / "loop-1_pplus1.mp3").resolve()
    preview_path.write_bytes(b"preview-bytes")

    track_status, _track_headers, track_body = run_asgi_request(
        asgi_app,
        "GET",
        "/track",
        query={"path": str(track_path)},
        stays_connected=True,
    )
    outside_status, _outside_headers, _outside_body = run_asgi_request(
        asgi_app,
        "GET",
        "/track",
        query={"path": str(track_path.parent.parent.parent / "outside.mp3")},
        stays_connected=True,
    )
    loop_status, _loop_headers, loop_body = run_asgi_request(asgi_app, "GET", "/loops/media/loop-1", stays_connected=True)
    preview_status, _preview_headers, preview_body = run_asgi_request(
        asgi_app,
        "GET",
        "/loops/pitch-preview/loop-1_pplus1",
        stays_connected=True,
    )

    assert track_status == 200
    assert track_body == b"track-bytes"
    assert outside_status == 404
    assert loop_status == 200
    assert loop_body == b"loop-bytes"
    assert preview_status == 200
    assert preview_body == b"preview-bytes"


def test_app_js_loads_generated_runtime_bundle_after_bootstrap_payload_setup():
    repo_root = Path(__file__).resolve().parents[2]
    app_js_path = repo_root / "music_app" / "static" / "app.js"
    runtime_bundle_path = repo_root / "music_app" / "static" / "js" / "runtime-bundle.js"
    bootstrap_state_path = repo_root / "music_app" / "static" / "js" / "runtime" / "bootstrap-state.js"
    startup_metrics_path = repo_root / "music_app" / "static" / "js" / "runtime" / "startup-metrics-helpers.js"
    legacy_js_dir = repo_root / "music_app" / "static" / "js"
    app_js = app_js_path.read_text(encoding="utf-8")
    runtime_bundle_js = runtime_bundle_path.read_text(encoding="utf-8")
    bootstrap_state_js = bootstrap_state_path.read_text(encoding="utf-8")
    startup_metrics_js = startup_metrics_path.read_text(encoding="utf-8")

    assert "const runtimeAssetVersion = encodeURIComponent(" in app_js
    assert "const runtimeBundlePath = `js/runtime-bundle.js${runtimeAssetVersion" in app_js
    assert "const scriptPaths = [" not in app_js
    assert "Promise.all(scriptPaths.map" not in app_js
    assert "// BEGIN js/runtime/bootstrap-state.js" in runtime_bundle_js
    assert "// BEGIN js/runtime/bootstrap-init.js" in runtime_bundle_js
    assert runtime_bundle_js.index("// BEGIN js/runtime/bootstrap-state.js") < runtime_bundle_js.index(
        "// BEGIN js/runtime/bootstrap-init.js"
    )
    assert "window.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__" in app_js
    assert "__ALBUM_HAVEN_STARTUP_MARKS__" in app_js
    assert "renderStartupGalleryPreview" in app_js
    assert "hasBootstrapPayload" in app_js
    assert "window.MUSIC_APP_INITIAL_VIEW" not in app_js
    assert "window.MUSIC_APP_BOOTSTRAP" not in app_js
    assert "window.MUSIC_APP_INITIAL_VIEW" not in bootstrap_state_js
    assert "window.MUSIC_APP_BOOTSTRAP" not in bootstrap_state_js
    assert "runtime_boot_complete" in startup_metrics_js
    assert {path.name for path in legacy_js_dir.glob("*.js")} == {
        "runtime-bundle.js",
        "login.js",
        "password-recovery.js",
        "path-input.js",
        "account.js",
        "admin-members.js",
        "admin-server.js",
        "appearance-backgrounds.js",
        "appearance-palettes.js",
        "appearance-device-profiles.js",
        "capability-ui.js",
        "client-device-preferences.js",
        "client-layout-bootstrap.js",
        "return-place.js",
        "surface-dismissal.js",
        "button-component.js",
        "editor-page.js",
        "settings-navigation.js",
        "navigation-tree.js",
        "selection-accent.js",
        "unfolding-action-button.js",
        "startup-progress.js",
        "app-copy.js",
        "app-copy-worker.js",
    }


def test_paged_startup_sends_the_first_tree_rows_and_a_contiguous_page():
    """The paged root's document carries the tree rows its first screen shows and marks the whole tree as
    following (loadDeferredRootArtistTree), never a library's thousands of artists; counts stay whole."""
    groups = [{"artist": f"Artist {i}", "albums": [{"key": f"album-{i}", "tracks": [{"title": "Track"}]}]} for i in range(8)]
    sidebar = [{"artist": f"Artist {i}", "count": 1} for i in range(51)]
    page = {"next_cursor": "next", "has_more": True, "revision": "revision", "page_size": 8}
    preview = startup_bootstrap.build_initial_view_preview({
        "artist_groups": groups, "primary_artist_groups": groups, "family_artist_groups": [],
        "artists_sidebar": sidebar, "artist_count": 51, "album_count": 123,
        "gallery_page": page, "initial_view_partial": False,
    })
    assert preview["artists_sidebar"] == sidebar[:startup_bootstrap._INITIAL_VIEW_SIDEBAR_LIMIT]
    assert preview["artists_sidebar_deferred"] is True
    assert len(preview["artist_groups"]) == len(preview["primary_artist_groups"]) == 8
    assert preview["artist_count"] == 51 and preview["album_count"] == 123
    assert preview["gallery_page"] == page
    assert preview["initial_view_partial"] is False
    assert preview["artist_groups"][0]["albums"][0]["tracks"] == []
    assert preview["artist_groups"][0]["albums"][0]["track_count_preview"] == 1


def test_paged_startup_sidebar_markup_is_bounded_without_truncating_metadata():
    sidebar = [{"artist": f"Artist {i:03}", "count": 1} for i in range(51)]
    view = {"artists_sidebar": sidebar, "artist_count": 51, "surface": {"active": "albums"}, "gallery_page": {"has_more": True}}
    markup = str(startup_bootstrap.build_startup_sidebar_html(view))
    assert markup.count('data-sidebar-artist=') == 40
    assert 'Artist 039' in markup and 'Artist 040' not in markup
    assert len(view["artists_sidebar"]) == 51
    assert '>51<' in markup


def test_startup_sidebar_selects_no_artist_row_for_an_album_top():
    view = {"artists_sidebar": [{"artist": "Artist", "count": 1}], "artist_count": 1, "surface": {"active": "albums"}}
    assert "is-selected" in str(startup_bootstrap.build_startup_sidebar_html(view))
    assert "is-selected" not in str(startup_bootstrap.build_startup_sidebar_html({**view, "selected_album_top": "t1"}))


def test_asgi_revisioned_cover_route_serves_local_variant_without_source_file(app, asgi_app):
    from music_app.services.covers import (
        build_cover_variant_base_path,
        display_cover_variant_cache_root,
    )

    source_path = app.config["MUSIC_DIR"] / "Offline Artist" / "Offline Album" / "cover.jpg"
    revision = "b" * 64
    cache_root = display_cover_variant_cache_root(
        source_path,
        data_dir=app.config["DATA_DIR"],
    )
    cached_variant = build_cover_variant_base_path(
        source_path,
        cache_root=cache_root,
        max_size=480,
        revision=revision,
    ).with_suffix(".jpg")
    cached_variant.parent.mkdir(parents=True, exist_ok=True)
    cached_variant.write_bytes(b"local-revision-preview")

    status, headers, body = run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, source_path),
        query={"size": "480", "v": revision},
    )

    assert status == 200
    assert "max-age=31536000" in headers.get("cache-control", "")
    assert body == b"local-revision-preview"


def test_asgi_revisioned_cover_route_prefers_centralized_variant_without_source_read(
    app, asgi_app, tmp_path
):
    from music_app.services.covers import build_cover_variant_base_path
    from music_app.services.generated_preview_storage import (
        PreviewStoragePolicy,
        PreviewStorageSnapshot,
    )

    source_path = (
        app.config["MUSIC_DIR"] / "Offline Artist" / "Offline Album" / "cover.jpg"
    )
    revision = "c" * 64
    custom_root = tmp_path / "Generated Previews"
    policy = PreviewStoragePolicy(
        PreviewStorageSnapshot(
            mode="album_folders",
            requested_mode="custom",
            requested_root=custom_root,
            operation_state="running",
        )
    )
    asgi_app.state.generated_preview_storage_policy = policy
    asgi_app.state.generated_preview_inventory_recorder = lambda *_args: pytest.fail(
        "a centralized cache hit must not perform inventory write work"
    )
    target_variant = build_cover_variant_base_path(
        source_path,
        cache_root=custom_root / "v1",
        max_size=480,
        revision=revision,
    ).with_suffix(".jpg")
    fallback_variant = build_cover_variant_base_path(
        source_path,
        cache_root=source_path.parent / ".album-haven",
        max_size=480,
        revision=revision,
    ).with_suffix(".jpg")
    target_variant.parent.mkdir(parents=True)
    fallback_variant.parent.mkdir(parents=True)
    Image.new("RGB", (480, 480), color="red").save(target_variant, format="JPEG")
    Image.new("RGB", (480, 480), color="blue").save(fallback_variant, format="JPEG")

    status, _headers, body = run_asgi_request(
        asgi_app,
        "GET",
        cover_reference_url(asgi_app, source_path),
        query={"size": "480",
            "v": revision},
    )

    assert not source_path.exists()
    assert status == 200
    assert body == target_variant.read_bytes()
    assert body != fallback_variant.read_bytes()


def test_cover_response_remains_readable_when_relocation_moves_fallback_variant(
    app,
    asgi_app,
    tmp_path,
):
    import asyncio

    from fastapi import Request
    from music_app.routes.web_asgi import _cover_response
    from music_app.services.covers import build_cover_variant_base_path
    from music_app.services.generated_preview_storage import (
        PreviewStoragePolicy,
        PreviewStorageSnapshot,
    )

    source_path = app.config["MUSIC_DIR"] / "Artist" / "Album" / "cover.jpg"
    revision = "d" * 64
    active_root = tmp_path / "active-previews"
    requested_root = tmp_path / "requested-previews"
    asgi_app.state.generated_preview_storage_policy = PreviewStoragePolicy(
        PreviewStorageSnapshot(
            mode="custom",
            active_root=active_root,
            requested_mode="custom",
            requested_root=requested_root,
            operation_state="running",
        )
    )
    active_variant = build_cover_variant_base_path(
        source_path,
        cache_root=active_root / "v1",
        max_size=480,
        revision=revision,
    ).with_suffix(".jpg")
    requested_variant = build_cover_variant_base_path(
        source_path,
        cache_root=requested_root / "v1",
        max_size=480,
        revision=revision,
    ).with_suffix(".jpg")
    expected = b"relocation-safe-cover-bytes"
    active_variant.parent.mkdir(parents=True)
    active_variant.write_bytes(expected)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/cover",
        "raw_path": b"/cover",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "app": asgi_app,
    }
    response = _cover_response(Request(scope), str(source_path), "480", revision)

    requested_variant.parent.mkdir(parents=True)
    active_variant.replace(requested_variant)
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(response(scope, receive, send))

    assert not active_variant.exists()
    assert requested_variant.read_bytes() == expected
    assert b"".join(
        message.get("body", b"")
        for message in messages
        if message["type"] == "http.response.body"
    ) == expected
