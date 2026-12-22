from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from threading import Event, Thread
from types import ModuleType
from types import SimpleNamespace

import pytest
from starlette.concurrency import run_in_threadpool
from tests.py.asgi_testing import InMemoryTrackReferences, create_test_asgi_app, name_track_file
from tests.py.asgi_testing import configure_test_bootstrap_actor
from tests.py.asgi_testing import decode_json as _decode_json
from tests.py.asgi_testing import collect_route_paths as _collect_route_paths
from tests.py.asgi_testing import run_asgi_request as _run_asgi_request
from tests.py.asgi_testing import runtime_app_from_asgi_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    return runtime_app_from_asgi_app(create_test_asgi_app(tmp_path, monkeypatch))


def _assert_off_event_loop() -> None:
    with pytest.raises(RuntimeError):
        asyncio.get_running_loop()


def _make_asgi_app():
    from music_app import create_asgi_app

    asgi_app = create_asgi_app()
    configure_test_bootstrap_actor(asgi_app)
    return asgi_app


def test_asgi_read_routes_register_natively(asgi_app):
    route_paths = _collect_route_paths(asgi_app)
    for route_path in (
        "/status",
        "/home-data",
        "/view-data",
        "/album-details",
        "/utilities/problematic-files",
        "/utilities/problematic-files/detail",
        "/utilities/problematic-files/{album_key:path}",
        "/utilities/loops",
        "/utilities/log-history",
        "/album-notes",
        "/album-notes/{note_ref}",
        "/album-note-replies",
        "/album-note-replies/{reply_ref}",
        "/album-opinions/{album_ref}/crowd",
        "/people/{person_ref}",
        "/works/{work_ref}",
        "/soundtracks/{soundtrack_ref}",
        "/companies/{company_ref}",
    ):
        assert route_path in route_paths


def test_asgi_status_route_preserves_current_payload_shape(app):
    asgi_app = _make_asgi_app()

    status, headers, body = _run_asgi_request(asgi_app, "GET", "/status")

    assert status == 200
    assert headers["content-type"].startswith("application/json")
    payload = _decode_json(body)
    assert payload["scan_in_progress"] is False
    assert payload["scan_percent"] == 0
    assert payload["scan_mode"] == "idle"
    assert payload["scan_outcome"] == "idle"
    assert payload["relations_percent"] == 0
    assert payload["covers_in_progress"] is False
    assert payload["album_total"] == 0
    assert payload["last_scan_display"] == "Never"
    assert payload["log_history_revision"] == ""
    # Without the library database there is no Problematic Files index to fill.
    assert payload["problematic_index_in_progress"] is False
    assert payload["loose_tracks_preparation"] is None, "no library database: no Loose Tracks note"
    assert payload["folder_file_counts_backfill"] is None, "no one-time folder file count is running"


def test_asgi_status_route_keeps_scan_and_cover_failures_separate(asgi_app):
    asgi_app.state.library_state.update(
        last_error="scan failed",
        covers_last_error="cover refresh failed",
    )

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/status")

    assert status == 200
    payload = _decode_json(body)
    assert payload["last_error"] == "scan failed"
    assert payload["covers_last_error"] == "cover refresh failed"


@pytest.mark.parametrize("progress", [None, {"done": 300, "total": 1200}])
def test_asgi_status_shows_the_cover_signature_backfills_progress_from_the_worker(app, progress):
    """0363: the one-time backfill's progress is the worker's own count; /status reads no database for it."""
    asgi_app = _make_asgi_app()
    asgi_app.state.local_cover_inventory = SimpleNamespace(signature_backfill_progress=progress)

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/status")

    assert status == 200
    assert _decode_json(body)["cover_signature_backfill"] == progress


@pytest.mark.parametrize("head", [None, 10])
def test_asgi_status_carries_the_newest_live_change(app, head):
    asgi_app = _make_asgi_app()
    asgi_app.state.library_change_broker = SimpleNamespace(head=head)

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/status")

    assert status == 200
    assert _decode_json(body)["live_events_head"] == head


@pytest.mark.parametrize("owner", [True, False])
def test_asgi_status_allows_musicbrainz_sync_only_for_the_library_owner(app, owner):
    from music_app.services.current_actor import ActorState, CapabilityGrant, CurrentActor, LibraryRelationship

    asgi_app = _make_asgi_app()
    asgi_app.state.musicbrainz_enrichment_api_service = object()
    if not owner:
        listener = CurrentActor(
            state=ActorState.ACTIVE, account_id=8, session_id=12, username_display="listener",
            current_library_id=1, library_relationships=(LibraryRelationship(1, "member", False),),
            capability_grants=(CapabilityGrant("capability.view", "library", 1), CapabilityGrant("capability.play", "library", 1)),
        )
        asgi_app.state.current_actor_resolver = SimpleNamespace(resolve=lambda _token: listener)

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/status")

    assert status == 200
    allowed = _decode_json(body)["allowed_actions"]
    # Denied actions are omitted; the shell shows MusicBrainz sync only for an explicit true.
    assert (allowed.get("catalogue.enrichment.request") is True) is owner


def test_asgi_status_offers_no_musicbrainz_sync_while_enrichment_is_off(app):
    asgi_app = _make_asgi_app()
    asgi_app.state.musicbrainz_enrichment_api_service = None

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/status")

    assert status == 200
    assert "catalogue.enrichment.request" not in _decode_json(body)["allowed_actions"]


def test_status_payload_keeps_post_scan_cover_handoff_busy():
    from music_app.routes.api_read_asgi_routes import _build_status_payload_from_state

    payload = _build_status_payload_from_state({
        "covers_in_progress": False,
        "post_scan_cover_refresh_pending": True,
    })

    assert payload["covers_in_progress"] is True
    assert payload["covers_cancelable"] is False
    assert payload["covers_phase"] == "preparing"


def test_status_reports_the_gallery_process_revision(monkeypatch):
    from music_app.routes.api_read_asgi_routes import _build_status_payload_from_state
    from music_app.services import gallery_projection_postgres as gallery

    monkeypatch.setattr(gallery, "_PROCESS_REVISION", 5)
    assert _build_status_payload_from_state({})["gallery_process_revision"] == 5


def test_status_payload_reports_whether_the_startup_warmup_has_finished():
    from music_app.routes.api_read_asgi_routes import _build_status_payload_from_state

    assert _build_status_payload_from_state({})["startup_warmup_complete"] is False
    assert _build_status_payload_from_state({"startup_warmup_complete": True})["startup_warmup_complete"] is True


def test_asgi_status_route_exposes_only_opaque_database_identity(app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    asgi_app = _make_asgi_app()
    observed = {}

    def fake_load_database_identity_status(config, *, hmac_config):
        observed["config"] = config
        observed["hmac_config"] = hmac_config
        return {
            "ready": True,
            "schema_version": 2,
            "scheme": "hmac-sha256-v1",
            "key_version": 7,
            "proof": "a" * 64,
        }

    monkeypatch.setattr(
        asgi_read_routes,
        "load_database_identity_status",
        fake_load_database_identity_status,
    )

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/status")

    assert status == 200
    payload = _decode_json(body)
    assert payload["database_identity"] == {
        "ready": True,
        "schema_version": 2,
        "scheme": "hmac-sha256-v1",
        "key_version": 7,
        "proof": "a" * 64,
    }
    assert observed == {
        "config": asgi_app.state.config,
        "hmac_config": asgi_app.state.auth_policy_config["hmac"],
    }
    serialized = json.dumps(payload)
    assert "database_name" not in serialized
    assert "server_address" not in serialized
    assert "server_port" not in serialized
    assert "hmac_secret" not in serialized


def test_asgi_status_route_reuses_application_database_identity(app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    asgi_app = _make_asgi_app()
    calls = []

    def fake_load_database_identity_status(config, *, hmac_config):
        calls.append((config, hmac_config))
        return {
            "ready": True,
            "schema_version": 2,
            "scheme": "hmac-sha256-v1",
            "key_version": 1,
            "proof": "a" * 64,
            "catalog_album_count": 23,
        }

    monkeypatch.setattr(
        asgi_read_routes,
        "load_database_identity_status",
        fake_load_database_identity_status,
    )

    first_status, _first_headers, first_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/status",
    )
    second_status, _second_headers, second_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/status",
    )

    assert first_status == second_status == 200
    assert _decode_json(first_body)["database_identity"] == _decode_json(second_body)[
        "database_identity"
    ]
    assert calls == [
        (
            asgi_app.state.config,
            asgi_app.state.auth_policy_config["hmac"],
        )
    ]


def test_database_identity_refreshes_catalog_count_after_cache_expiry(app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as routes

    asgi_app = _make_asgi_app()
    now = [100.0]
    counts = iter([23, 31])
    monkeypatch.setattr(routes.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        routes, "load_database_identity_status",
        lambda *_args, **_kwargs: {
            "ready": True, "proof": "a" * 64,
            "catalog_album_count": next(counts),
        },
    )
    request = SimpleNamespace(app=asgi_app)
    assert routes._load_application_database_identity_status(request)["catalog_album_count"] == 23
    now[0] += 61
    assert routes._load_application_database_identity_status(request)["catalog_album_count"] == 31


def test_asgi_status_route_retries_database_identity_after_transient_failure(
    app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    asgi_app = _make_asgi_app()
    loaded = [
        {"ready": False},
        {
            "ready": True,
            "schema_version": 2,
            "scheme": "hmac-sha256-v1",
            "key_version": 1,
            "proof": "a" * 64,
        },
    ]

    monkeypatch.setattr(
        asgi_read_routes,
        "load_database_identity_status",
        lambda _config, *, hmac_config: loaded.pop(0),
    )

    first_status, _first_headers, first_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/status",
    )
    second_status, _second_headers, second_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/status",
    )

    assert first_status == second_status == 200
    assert _decode_json(first_body)["database_identity"] == {"ready": False}
    assert _decode_json(second_body)["database_identity"]["ready"] is True
    assert loaded == []


def test_status_payload_counts_matching_active_scan_preview_without_leaking_preview_metadata():
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    library_state = {
        "scan_in_progress": True,
        "scan_generation": 3,
        "albums": [],
        "last_scan": 10.0,
        "relation_views": {"artists": ["Durable Artist"]},
        "relations_processed": 4,
        "relations_total": 5,
        "active_scan_preview_state": {
            "scan_generation": 3,
            "publication_state": {
                "albums": [{"key": "unsafe-publication-album"}],
                "last_scan": 999.0,
            },
            "browse_snapshot": {
                "file_cache": {},
                "albums": [{"key": "partial-1"}, {"key": "partial-2"}],
                "separate_release_keys": set(),
            },
        },
    }

    payload = asgi_read_routes._build_status_payload_from_state(library_state)

    assert payload["scan_generation"] == 3
    assert payload["album_total"] == 2
    assert payload["last_scan_display"] == asgi_read_routes.format_timestamp(10.0)
    assert payload["relations_processed"] == 4
    assert payload["relations_total"] == 5


def test_asgi_status_route_does_not_enter_flask_bridge(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    def fail_flask_app(_request):
        raise AssertionError("ASGI status route must not read state through the Flask bridge")

    app.library_state["albums"] = []
    app.library_state["scan_processed"] = 0
    app.library_state["scan_total"] = 10
    asgi_app.state.library_state = {
        **app.library_state,
        "albums": [{"key": "album-1"}, {"key": "album-2"}],
        "scan_processed": 2,
        "scan_total": 4,
    }
    assert not hasattr(asgi_read_routes, "_flask_app")

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/status")

    assert status == 200
    payload = _decode_json(body)
    assert payload["album_total"] == 2
    assert payload["scan_percent"] == 50


def test_asgi_status_remains_responsive_while_view_data_build_is_blocked(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    view_data_entered = Event()
    status_completed = Event()
    release_view_data = Event()
    observation: dict[str, bool] = {}
    asgi_app.state.library_state = {
        **app.library_state,
        "scan_in_progress": True,
        "scan_generation": 1,
        "scan_mode": "background",
        "scan_phase": "indexing",
        "albums": [],
        "active_scan_preview_state": {
            "scan_generation": 1,
            "publication_state": {
                "file_cache": {},
                "albums": [{"key": "unsafe-publication-album"}],
                "separate_release_keys": set(),
            },
            "browse_snapshot": {
                "file_cache": {},
                "albums": [{"key": "partial-album"}],
                "separate_release_keys": set(),
            },
        },
    }

    def blocked_build_view_payload(**kwargs):
        assert kwargs["library_state"] is not asgi_app.state.library_state
        assert kwargs["library_state"]["albums"] == [{"key": "partial-album"}]
        view_data_entered.set()
        assert release_view_data.wait(timeout=3.0)
        return {
            "view_data_source": "transient_scan_state",
            "album_count": 1,
        }

    monkeypatch.setattr(asgi_read_routes, "build_view_payload", blocked_build_view_payload)

    async def request(path: str, query_string: bytes = b"") -> tuple[int, bytes]:
        messages: list[dict[str, object]] = []
        request_sent = False

        async def receive() -> dict[str, object]:
            nonlocal request_sent
            if request_sent:
                return {"type": "http.disconnect"}
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, object]) -> None:
            messages.append(message)

        await asgi_app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": path,
                "raw_path": path.encode("ascii"),
                "query_string": query_string,
                "headers": [(b"host", b"testserver")],
                "client": ("testclient", 50000),
                "server": ("testserver", 80),
            },
            receive,
            send,
        )
        start = next(message for message in messages if message["type"] == "http.response.start")
        body = b"".join(
            message.get("body", b"")
            for message in messages
            if message["type"] == "http.response.body"
        )
        return int(start["status"]), body

    def release_after_status_observation() -> None:
        if not view_data_entered.wait(timeout=3.0):
            observation["view_data_entered"] = False
            release_view_data.set()
            return
        observation["view_data_entered"] = True
        observation["status_completed_before_release"] = status_completed.wait(timeout=1.0)
        release_view_data.set()

    controller = Thread(target=release_after_status_observation, daemon=True)
    controller.start()

    async def exercise_requests() -> tuple[tuple[int, bytes], tuple[int, bytes]]:
        view_data_task = asyncio.create_task(
            request("/view-data", b"surface=albums&omit_sidebar=1")
        )
        assert await asyncio.to_thread(view_data_entered.wait, 3.0)
        status_result = await request("/status")
        status_completed.set()
        return await view_data_task, status_result

    try:
        view_data_result, status_result = asyncio.run(exercise_requests())
    finally:
        release_view_data.set()
        controller.join(timeout=3.0)

    assert not controller.is_alive()
    assert observation == {
        "view_data_entered": True,
        "status_completed_before_release": True,
    }
    assert view_data_result[0] == 200
    assert _decode_json(view_data_result[1]) == {
        "view_data_source": "transient_scan_state",
        "album_count": 1,
    }
    assert status_result[0] == 200
    status_payload = _decode_json(status_result[1])
    assert status_payload["scan_in_progress"] is True
    assert status_payload["scan_mode"] == "background"
    assert status_payload["scan_phase"] == "indexing"
    assert status_payload["album_total"] == 1


def test_asgi_status_projects_watcher_health_outside_lock_and_event_loop(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    health_started = Event()
    heartbeat_ran = Event()
    release_health = Event()
    observed = {}

    def project_health(_request):
        health_started.set()
        acquired = asgi_app.state.cold_scan_handoff_lock.acquire(blocking=False)
        observed["handoff_lock_released"] = acquired
        if acquired:
            asgi_app.state.cold_scan_handoff_lock.release()
        assert release_health.wait(timeout=3.0)
        return {"state": "healthy", "problems": []}

    monkeypatch.setattr(
        asgi_read_routes,
        "_project_library_watch_health_for_request",
        project_health,
    )

    def observe_heartbeat_then_release():
        assert health_started.wait(timeout=3.0)
        observed["heartbeat_before_release"] = heartbeat_ran.wait(timeout=0.5)
        release_health.set()

    controller = Thread(target=observe_heartbeat_then_release, daemon=True)
    controller.start()

    async def exercise():
        from starlette.requests import Request

        request = Request({
            "type": "http", "method": "GET", "scheme": "http", "path": "/status",
            "query_string": b"", "headers": [(b"host", b"testserver")],
            "client": ("testclient", 50000), "server": ("testserver", 80),
            "app": asgi_app,
        })
        status_task = asyncio.create_task(asgi_read_routes.status(request))
        await asyncio.sleep(0)
        heartbeat_ran.set()
        return await status_task

    try:
        response = asyncio.run(exercise())
    finally:
        release_health.set()
        controller.join(timeout=3.0)

    assert not controller.is_alive()
    assert response.status_code == 200
    assert observed == {
        "handoff_lock_released": True,
        "heartbeat_before_release": True,
    }


@pytest.mark.parametrize(
    ("query", "expected_query"),
    [
        pytest.param(
            {"payload_tier": "sidebar", "surface": "library"},
            {"payload_tier": "sidebar", "surface": "library"},
            id="root-sidebar",
        ),
        pytest.param(
            {"artist": "Broadcast", "surface": "albums"},
            {"artist": "Broadcast", "surface": "albums"},
            id="selected-artist",
        ),
        pytest.param(
            {"q": "tender", "surface": "albums", "omit_sidebar": "1"},
            {"q": "tender", "surface": "albums", "omit_sidebar": "1"},
            id="album-search",
        ),
        pytest.param(
            {"surface": "albums", "omit_sidebar": "1"},
            {"surface": "albums", "omit_sidebar": "1"},
            id="root-album-browse",
        ),
    ],
)
def test_asgi_view_data_uses_generation_owned_preview_during_active_scan(
    app,
    asgi_app,
    monkeypatch,
    query,
    expected_query,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    transient_albums = [{"key": "partial-album", "artist": "Broadcast", "title": "Tender Buttons"}]
    preview_browse_snapshot = {
        "file_cache": {"partial.mp3": {"album": "Tender Buttons"}},
        "albums": transient_albums,
        "separate_release_keys": {"partial-release"},
    }
    preview_publication_state = {
        "file_cache": {"unsafe.mp3": {"album": "Unsafe Publication Album"}},
        "albums": [{"key": "unsafe-publication-album"}],
        "separate_release_keys": {"unsafe-publication-release"},
        "last_scan": 999.0,
        "relation_views": {"artists": ["Unsafe Partial Artist"]},
        "album_ratings": {"partial-album": 1},
    }
    asgi_app.state.library_state = {
        **app.library_state,
        "scan_in_progress": True,
        "scan_generation": 4,
        "albums": [],
        "file_cache": {},
        "separate_release_keys": {"durable-release"},
        "last_scan": 10.0,
        "relation_views": {
            "artists": ["Durable Artist"],
            "folder_related": {"Durable Artist": []},
            "casefold_alias_to_canonical": {"STALE": "Stale"},
            "casefold_canonical_to_aliases": {"Stale": ["STALE"]},
        },
        "album_ratings": {"durable-album": 8},
        "active_scan_preview_state": {
            "scan_generation": 4,
            "publication_state": preview_publication_state,
            "browse_snapshot": preview_browse_snapshot,
        },
    }
    build_calls: list[dict[str, object]] = []

    def fail_hydrate(*_args, **_kwargs):
        raise AssertionError("Active-scan view data must not hydrate file or cache state")

    class FailPostgresBrowseRepository:
        def __init__(self, *_args, **_kwargs):
            raise AssertionError("Active-scan view data must use the transient runtime snapshot")

    def fake_build_view_payload(**kwargs):
        build_calls.append(kwargs)
        resolved_state = kwargs["library_state"]
        assert resolved_state is not asgi_app.state.library_state
        assert resolved_state is not preview_publication_state
        assert resolved_state["file_cache"] is preview_browse_snapshot["file_cache"]
        assert resolved_state["albums"] is transient_albums
        assert resolved_state["separate_release_keys"] == {"partial-release"}
        assert resolved_state["scan_in_progress"] is True
        assert resolved_state["scan_generation"] == 4
        assert resolved_state["last_scan"] == 10.0
        assert resolved_state["relation_views"] == {
            "artists": ["Durable Artist"],
            "folder_related": {"Durable Artist": []},
        }
        assert resolved_state["relation_views"] is not (
            asgi_app.state.library_state["relation_views"]
        )
        assert resolved_state["album_ratings"] == {"durable-album": 8}
        assert kwargs["config"] is app.config
        assert kwargs["client_surface_class"] == "private_web"
        query_args = kwargs["query_args"]
        assert {key: query_args.get(key) for key in expected_query} == expected_query
        return {"album_count": len(kwargs["library_state"]["albums"])}

    monkeypatch.setattr("music_app.services.state._HYDRATE_EXECUTOR.submit", fail_hydrate)
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FailPostgresBrowseRepository)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fake_build_view_payload)

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/view-data", query=query)

    assert status == 200
    assert _decode_json(body) == {
        "view_data_source": "transient_scan_state",
        "album_count": 1,
    }
    assert len(build_calls) == 1
    assert asgi_app.state.library_state["albums"] == []
    assert asgi_app.state.library_state["active_scan_preview_state"]["publication_state"] is (
        preview_publication_state
    )
    assert asgi_app.state.library_state["active_scan_preview_state"]["browse_snapshot"] is (
        preview_browse_snapshot
    )


def test_asgi_active_scan_album_search_prefers_postgres_committed_library_over_transient_preview(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    committed_albums = [
        {"key": "committed-album", "artist": "Broadcast", "title": "Tender Buttons"},
    ]
    preview_browse_snapshot = {
        "file_cache": {"preview.mp3": {"album": "Future Tender Buttons"}},
        "albums": [
            {
                "key": "preview-album",
                "artist": "Broadcast",
                "title": "Future Tender Buttons",
            },
        ],
        "separate_release_keys": set(),
    }
    committed_library_state = {
        **app.library_state,
        "scan_in_progress": True,
        "scan_generation": 11,
        "albums": committed_albums,
        "active_scan_preview_state": {
            "scan_generation": 11,
            "publication_state": {
                "file_cache": {},
                "albums": [{"key": "uncommitted-publication-album"}],
                "separate_release_keys": set(),
            },
            "browse_snapshot": preview_browse_snapshot,
        },
    }
    asgi_app.state.library_state = committed_library_state
    postgres_calls: list[tuple[object, object]] = []

    def fail_hydrate(*_args, **_kwargs):
        raise AssertionError(
            "Eligible Postgres search during an active scan must not hydrate file-backed state"
        )

    def fail_build_view_payload(*_args, **_kwargs):
        raise AssertionError(
            "Eligible Postgres search with committed albums must not build the transient preview"
        )

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config is app.config

        def build_search_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("q") == "tender"
            assert query_params.get("surface") == "albums"
            assert query_params.get("omit_sidebar") == "1"
            assert library_state is committed_library_state
            assert library_state["albums"] is committed_albums
            postgres_calls.append((query_params, library_state))
            return {
                "query": "tender",
                "album_count": 1,
                "view_data_source": "postgres_library_browse",
            }

    monkeypatch.setattr("music_app.services.state._HYDRATE_EXECUTOR.submit", fail_hydrate)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={"q": "tender", "surface": "albums", "omit_sidebar": "1"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "query": "tender",
        "album_count": 1,
        "view_data_source": "postgres_library_browse",
        "inventory_mutation_revision": 0,
    }
    assert len(postgres_calls) == 1


@pytest.mark.parametrize(
    ("artist", "count"),
    [("ДДТ", 3), ("Начало Века", 0)],
)
def test_asgi_loose_track_availability_forwards_cyrillic_artist_scope(
    app,
    asgi_app,
    monkeypatch,
    artist,
    count,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config is app.config

        def build_library_loose_tracks_payload(self, *, query_params=None):
            assert query_params.get("artist") == artist
            assert query_params.get("availability") == "1"
            assert query_params.get("category") == "main_library"
            assert query_params.get("q") is None
            return {"non_album_track_count": count}

    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "is_library_browse_postgres_available",
        lambda _config: True,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/library/loose-tracks",
        query={"artist": artist, "availability": "1", "category": "main_library"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "non_album_track_count": count,
        "inventory_mutation_revision": 0,
    }


def test_asgi_custom_collection_catalog_returns_names_and_counts_only(asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    calls = []

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_custom_collection_catalog_payload(self, *, query_params):
            calls.append(dict(query_params))
            return {"custom_collections": [{"name": "Женя машина", "count": 85}]}

        def build_library_loose_tracks_payload(self, **_kwargs):
            raise AssertionError("the tree catalog must not build Loose Tracks")

    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)
    monkeypatch.setattr(asgi_read_routes, "is_library_browse_postgres_available", lambda _config: True)

    status, headers, body = _run_asgi_request(
        asgi_app, "GET", "/library/custom-collections", query={"category": "hoard"},
    )

    assert status == 200
    assert _decode_json(body) == {"custom_collections": [{"name": "Женя машина", "count": 85}]}
    assert calls == [{"category": "hoard"}]
    assert dict(headers).get(b"cache-control", dict(headers).get("cache-control")) in (
        b"private, no-store", "private, no-store")


def test_asgi_search_highlights_only_loose_track_titles(asgi_app, monkeypatch):
    """Owner 2026-11-21: only track names are highlighted, never collection, album or artist names."""
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_custom_collection_catalog_payload(self, *, query_params):
            return {"custom_collections": [{"name": "Salt and Sal", "count": 2}, {"name": "Road trip", "count": 1}]}

        def build_library_loose_tracks_payload(self, *, query_params):
            return {"library_non_album_tracks": [
                {"title": "Alas de Sal", "artist": "Salvador", "album_artist": "Sal", "path": "sal.mp3"},
                {"title": "", "filename": "Sal demo.mp3", "artist": "Argovia", "path": "demo.mp3"},
            ]}

    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)
    monkeypatch.setattr(asgi_read_routes, "is_library_browse_postgres_available", lambda _config: True)

    _status, _headers, catalog = _run_asgi_request(
        asgi_app, "GET", "/library/custom-collections", query={"q": "sal"},
    )
    _status, _headers, loose = _run_asgi_request(asgi_app, "GET", "/library/loose-tracks", query={"q": "sal"})
    _status, _headers, unsearched = _run_asgi_request(asgi_app, "GET", "/library/custom-collections")

    assert "search_highlights" not in _decode_json(catalog)
    assert _decode_json(loose)["search_highlights"] == {
        "query": "sal", "texts": {"Alas de Sal": [[8, 11]], "Sal demo.mp3": [[0, 3]], "Salvador": [[0, 3]]},
    }
    assert "search_highlights" not in _decode_json(unsearched)


def test_asgi_search_highlights_route_answers_only_bounded_requests(app):
    asgi_app = _make_asgi_app()

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/search/highlights", json_body={"q": "sal", "texts": ["Alas de Sal", "Spark"]},
    )
    too_many_status, _headers, _body = _run_asgi_request(
        asgi_app, "POST", "/search/highlights", json_body={"q": "sal", "texts": ["x"] * 1001},
    )

    assert status == 200
    assert _decode_json(body) == {"ok": True, "search_highlights": {"query": "sal", "texts": {"Alas de Sal": [[8, 11]]}}}
    assert too_many_status == 400
@pytest.mark.parametrize("can_read_paths", [False, True])
def test_asgi_loose_tracks_page_sends_readable_paths_only_to_path_readers(app, asgi_app, monkeypatch, can_read_paths):
    """COL-07: a member opening Loose Tracks receives no readable file path; playback identity stays."""
    from types import SimpleNamespace

    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            pass

        def build_library_loose_tracks_payload(self, *, query_params=None):
            return {"non_album_tracks": [{"path": "D:/Music/A/one.flac", "display_path": "A/one.flac", "title": "One"}]}

    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)
    monkeypatch.setattr(asgi_read_routes, "is_library_browse_postgres_available", lambda _config: True)
    monkeypatch.setattr(asgi_read_routes, "allowed_actions_for_request",
                        lambda *args: SimpleNamespace(as_payload=lambda: {"library.paths.read": can_read_paths}))

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/library/loose-tracks", query={"category": "main_library"})

    assert status == 200
    track = _decode_json(body)["non_album_tracks"][0]
    assert ("display_path" in track) is can_read_paths
    # Main's track references (owner, 2026-12-02): the path leaves as its reference for every actor.
    assert track["path"] == InMemoryTrackReferences.reference("D:/Music/A/one.flac") and track["title"] == "One"
    assert "D:/Music" not in json.dumps(track)


def test_asgi_loose_tracks_route_projects_production_rows_without_copying_them_and_logs_its_phases(
    asgi_app, monkeypatch, caplog,
):
    """Owner "Loose tracks load very slow" (2026-12-05): an owner's 754 rows leave the projections as the same
    objects (no copy of every row per projection), encoded once, and the route names its phase times."""
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    rows = [
        {"path": f"D:/Music/A{index % 9}/{index:04d}.flac", "title": f"T{index}", "album_artist": "A", "year": "1999"}
        for index in range(754)
    ]
    payloads = []

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_library_loose_tracks_payload(self, *, query_params=None):
            payloads.append({"library_non_album_tracks": rows, "non_album_tracks": []})
            return payloads[-1]

    projected = []
    real_projection = asgi_read_routes._project_album_payload_for_request
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)
    monkeypatch.setattr(asgi_read_routes, "is_library_browse_postgres_available", lambda _config: True)
    monkeypatch.setattr(
        asgi_read_routes, "_project_album_payload_for_request",
        lambda request, payload: projected.append(real_projection(request, payload)) or projected[-1],
    )
    caplog.set_level(logging.INFO, logger=asgi_read_routes.__name__)

    status, _headers, body = _run_asgi_request(
        asgi_app, "GET", "/library/loose-tracks", query={"category": ["main_library", "hoard"]},
    )

    assert status == 200
    assert len(_decode_json(body)["library_non_album_tracks"]) == 754
    assert projected[0] is payloads[0]
    assert all(track is row for track, row in zip(projected[0]["library_non_album_tracks"], rows))
    [line] = [record.getMessage() for record in caplog.records if "Loose Tracks response prepared" in record.getMessage()]
    logged = json.loads(line.split("prepared ", 1)[1])
    assert set(logged["phase_ms"]) == {"build", "project", "highlights", "encode"}
    assert logged["body_bytes"] > 0


def test_asgi_member_loose_tracks_route_reads_references_by_key_and_no_library_state(monkeypatch):
    """Sandbox1 (2026-12-06): a member's 754 Loose Tracks spent 550 ms (3.6 s cold) in "project", issuing playback
    references with one query and one file resolve per track. The route now reads them for every row in one keyed
    statement after one membership check, opens no file, and reads only the inventory revision from library state."""
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from music_app.services import playback_references
    from music_app.services.current_actor import ActorState, CapabilityGrant, CurrentActor, LibraryRelationship
    from tests.py.bounded_interactions import CountingConnection, OperationCounts

    class LibraryStateGuard(dict):
        revision_reads = 0

        def get(self, key, default=None):
            if key in {"albums", "file_cache"}:
                raise AssertionError(f"Loose Tracks read library state {key!r}")
            if key == "inventory_mutation_revision":
                LibraryStateGuard.revision_reads += 1
            return super().get(key, default)

        def __getitem__(self, key):
            if key in {"albums", "file_cache"}:
                raise AssertionError(f"Loose Tracks read library state {key!r}")
            return super().__getitem__(key)

        def _iteration(self, *_args):
            raise AssertionError("Loose Tracks iterated library state")

        __iter__ = keys = values = items = _iteration

    class Inventory:
        def __init__(self, paths, counts):
            self._ids = {path: index for index, path in enumerate(paths, 1)}
            self._counts = counts
            self._rows = []

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return None

        def execute(self, sql, params):
            if "library.library_memberships" in sql:
                self._rows = [{"library_id": params[1]}]
            else:
                assert params[0] == 1
                self._rows = [{"private_path": path, "id": self._ids[path]} for path in params[1]]
            return self

        def fetchone(self):
            return self._rows[0]

        def fetchall(self):
            return self._rows

    member = CurrentActor(
        state=ActorState.ACTIVE, account_id=8, session_id=12, username_display="listener",
        current_library_id=1, library_relationships=(LibraryRelationship(1, "member", False),),
        capability_grants=(CapabilityGrant("capability.view", "library", 1), CapabilityGrant("capability.play", "library", 1)),
    )

    def run(size):
        rows = [{"path": f"D:/Music/Loose/{index:04d}.flac", "display_path": f"Loose/{index:04d}.flac",
                 "title": f"T{index}"} for index in range(size)]
        counts = OperationCounts()

        class FakePostgresBrowseRepository:
            def __init__(self, _config):
                pass

            def build_library_loose_tracks_payload(self, *, query_params=None):
                return {"library_non_album_tracks": [dict(row) for row in rows], "non_album_tracks": []}

        asgi_app = _make_asgi_app()
        asgi_app.state.current_actor_resolver = SimpleNamespace(resolve=lambda _token: member)
        asgi_app.state.library_state = LibraryStateGuard(inventory_mutation_revision=17)
        LibraryStateGuard.revision_reads = 0
        monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)
        monkeypatch.setattr(asgi_read_routes, "is_library_browse_postgres_available", lambda _config: True)
        monkeypatch.setattr(playback_references, "pooled_connection",
                            lambda _url: CountingConnection(Inventory([row["path"] for row in rows], counts), counts))
        monkeypatch.setattr(playback_references, "resolve_media_path_within_roots",
                            lambda *_args, **_kwargs: pytest.fail("a listing must not resolve track files"))

        status, _headers, body = _run_asgi_request(asgi_app, "GET", "/library/loose-tracks")

        assert status == 200
        payload = _decode_json(body)
        assert payload["inventory_mutation_revision"] == 17
        tracks = payload["library_non_album_tracks"]
        assert [track["title"] for track in tracks] == [row["title"] for row in rows]
        assert all(track["playback_ref"] and track["media_ref"] and track["playback_ref_expires_at"] for track in tracks)
        assert "D:/Music" not in body.decode("utf-8") and "Loose/" not in body.decode("utf-8")
        return counts, LibraryStateGuard.revision_reads

    for size in (20, 754):
        counts, revision_reads = run(size)
        # One membership check and one keyed read of every row's file id, at any size.
        assert (counts.sql_statements, counts.returned_rows, revision_reads) == (2, size + 1, 1), size


@pytest.mark.parametrize("can_read_paths", [False, True])
def test_gallery_album_folders_reach_only_path_readers(monkeypatch, can_read_paths):
    """COL-07 (2026-11-29): a member's gallery payload names no album folder; the owner's keeps them."""
    from types import SimpleNamespace

    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    monkeypatch.setattr(asgi_read_routes, "allowed_actions_for_request",
                        lambda *args: SimpleNamespace(as_payload=lambda: {"library.paths.read": can_read_paths}))
    album = {"key": "a", "title": "A", "open_directory_paths": ["D:/Music/A"]}
    payload = {"primary_artist_groups": [{"albums": [album], "sections": [{"albums": [dict(album)]}]}]}

    asgi_read_routes._project_missing_album_actions_for_request(object(), payload)

    group = payload["primary_artist_groups"][0]
    for projected in (group["albums"][0], group["sections"][0]["albums"][0]):
        assert ("open_directory_paths" in projected) is can_read_paths
        assert projected["title"] == "A"


def test_asgi_search_preview_uses_postgres_without_file_backed_hydration(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    committed_library_state = {
        **app.library_state,
        "albums": [{"key": "committed-album"}],
    }
    asgi_app.state.library_state = committed_library_state
    postgres_calls: list[tuple[object, object]] = []

    def fail_file_backed_path(*_args, **_kwargs):
        raise AssertionError(
            "Postgres search_preview must not hydrate or build the file-backed full payload"
        )

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config is app.config

        def build_search_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("q") == "Neal Morse"
            assert query_params.get("surface") == "albums"
            assert query_params.get("omit_sidebar") == "1"
            assert query_params.get("payload_tier") == "search_preview"
            assert library_state is committed_library_state
            postgres_calls.append((query_params, library_state))
            return {
                "query": "Neal Morse",
                "payload_tier": "search_preview",
                "view_data_source": "postgres_library_browse",
            }

    monkeypatch.setattr(
        asgi_read_routes,
        "request_library_hydration_for_state",
        fail_file_backed_path,
    )
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_file_backed_path)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "q": "Neal Morse",
            "surface": "albums",
            "omit_sidebar": "1",
            "payload_tier": "search_preview",
        },
    )

    assert status == 200
    assert _decode_json(body) == {
        "query": "Neal Morse",
        "payload_tier": "search_preview",
        "view_data_source": "postgres_library_browse",
        "inventory_mutation_revision": 0,
    }
    assert len(postgres_calls) == 1


def test_active_scan_preview_real_view_build_isolates_and_rebuilds_casefold_relation_cache(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.services import view_payloads as view_payloads_module

    monkeypatch.setattr(view_payloads_module, "load_manual_version_links", lambda *_args: {})
    monkeypatch.setattr(view_payloads_module, "load_ignored_version_keys", lambda *_args: set())

    def album(key, artist, name):
        return SimpleNamespace(
            key=key,
            name=name,
            album_artist=artist,
            artists=[artist],
            cover_path=None,
            year=2026,
            edition="",
            album_rating=0,
            total_duration_seconds=0,
            tracks=[],
            is_compilation=False,
        )

    first_albums = [
        album("mono-lower", "Mono", "First Partial"),
        album("mono-upper", "MONO", "Second Partial"),
    ]
    second_albums = [
        album("low-title", "Low", "First Later Partial"),
        album("low-upper", "LOW", "Second Later Partial"),
    ]
    durable_relation_views = {
        "alias_to_canonical": {},
        "canonical_to_aliases": {},
        "folder_related": {},
        "durable_marker": {"preserved": True},
    }
    publication_state = {
        "file_cache": {"unsafe.mp3": {}},
        "albums": [album("unsafe", "Unsafe", "Unsafe Publication Album")],
        "separate_release_keys": {"unsafe-release"},
    }
    preview = {
        "scan_generation": 9,
        "publication_state": publication_state,
        "browse_snapshot": {
            "file_cache": {},
            "albums": first_albums,
            "separate_release_keys": set(),
        },
    }
    asgi_app.state.library_state = {
        **app.library_state,
        "scan_in_progress": True,
        "scan_generation": 9,
        "file_cache": {},
        "albums": [],
        "relation_views": durable_relation_views,
        "active_scan_preview_state": preview,
    }
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = ""

    first_status, _first_headers, first_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={"artist": "MONO", "surface": "albums"},
    )

    assert first_status == 200
    assert _decode_json(first_body)["selected_artist"] == "Mono"
    assert asgi_app.state.library_state["relation_views"] is durable_relation_views
    assert durable_relation_views == {
        "alias_to_canonical": {},
        "canonical_to_aliases": {},
        "folder_related": {},
        "durable_marker": {"preserved": True},
    }

    later_browse_snapshot = {
        "file_cache": {},
        "albums": second_albums,
        "separate_release_keys": set(),
    }
    preview["browse_snapshot"] = later_browse_snapshot
    second_status, _second_headers, second_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={"artist": "LOW", "surface": "albums"},
    )

    assert second_status == 200
    assert _decode_json(second_body)["selected_artist"] == "Low"
    assert preview["browse_snapshot"] is later_browse_snapshot
    assert preview["publication_state"] is publication_state
    assert asgi_app.state.library_state["relation_views"] is durable_relation_views
    assert "casefold_alias_to_canonical" not in durable_relation_views
    assert "casefold_canonical_to_aliases" not in durable_relation_views


def test_asgi_view_data_overlays_app_rating_on_transient_scan_payload(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from music_app.services.listen_through import default_album_preference_overlay

    preview_browse_snapshot = {
        "file_cache": {"rated.mp3": {"album": "Rated Album"}},
        "albums": [{"key": "rated-album", "album_rating": 9}],
        "separate_release_keys": set(),
    }
    preview_publication_state = {
        "file_cache": {"unsafe.mp3": {}},
        "albums": [{"key": "unsafe-publication-album"}],
        "separate_release_keys": {"unsafe-release"},
    }
    asgi_app.state.library_state = {
        **app.library_state,
        "scan_in_progress": True,
        "scan_generation": 5,
        "albums": [],
        "active_scan_preview_state": {
            "scan_generation": 5,
            "publication_state": preview_publication_state,
            "browse_snapshot": preview_browse_snapshot,
        },
    }
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
        "postgresql://album_haven_app@localhost/pytest_album_ratings_e2e"
    )
    rating_loads: list[list[object]] = []

    class FakePostgresAlbumRatingsService:
        def __init__(self, config):
            assert config is app.config

        def load_album_ratings(self, album_keys):
            rating_loads.append(list(album_keys))
            return {
                "rated-album": {
                    "rating": 5,
                    "provenance": "explicit_import",
                }
            }

    def fake_build_view_payload(**kwargs):
        assert kwargs["library_state"]["albums"] is preview_browse_snapshot["albums"]
        assert kwargs["library_state"]["scan_in_progress"] is True
        return {
            "artist_groups": [
                {
                    "artist": "Rated Artist",
                    "albums": [
                        {
                            "key": "rated-album",
                            "album_rating": 9,
                            "tag_album_rating": 9,
                            "tag_album_rating_source": "file_tag",
                            "album_preference": default_album_preference_overlay(),
                            "gallery_list_block": {
                                "summary": {
                                    "album_preference": default_album_preference_overlay(),
                                }
                            },
                        }
                    ],
                }
            ],
            "album_count": 1,
        }

    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresAlbumRatingsService",
        FakePostgresAlbumRatingsService,
        raising=False,
    )
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fake_build_view_payload)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={"surface": "albums", "omit_sidebar": "1"},
    )

    assert status == 200
    album_payload = _decode_json(body)["artist_groups"][0]["albums"][0]
    assert album_payload["album_preference"] == {
        "rating": 5,
        "favorite_override": None,
        "is_favorite": False,
        "favorite_source": None,
        "to_listen": False,
        "is_relisten": False,
        "can_toggle_to_listen": False,
        "provenance": "explicit_import",
        "can_edit": True,
    }
    assert album_payload["tag_album_rating"] == 9
    assert album_payload["tag_album_rating_source"] == "file_tag"
    assert album_payload["gallery_list_block"]["summary"]["album_preference"] == (
        album_payload["album_preference"]
    )
    assert rating_loads == [["rated-album"]]


@pytest.mark.parametrize(
    "scan_state",
    [
        pytest.param({"scan_in_progress": True, "albums": []}, id="empty-partial-state"),
        pytest.param(
            {"scan_in_progress": False, "albums": [{"key": "completed-album"}]},
            id="completed-scan",
        ),
    ],
)
def test_asgi_view_data_scan_guard_preserves_postgres_root_sidebar_routing(
    app,
    asgi_app,
    monkeypatch,
    scan_state,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    asgi_app.state.library_state = {**app.library_state, **scan_state}
    repository_calls: list[dict[str, str]] = []

    def fail_hydrate(*_args, **_kwargs):
        raise AssertionError("Postgres root/sidebar routing must not hydrate file or cache state")

    def fail_build_view_payload(**_kwargs):
        raise AssertionError("The scan guard must preserve Postgres repository routing")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config is app.config

        def build_root_sidebar_payload(self, *, query_params=None):
            repository_calls.append(dict(query_params))
            return {
                "payload_tier": "sidebar",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self, *args, **kwargs: None})(),
    )
    monkeypatch.setattr("music_app.services.state._HYDRATE_EXECUTOR.submit", fail_hydrate)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={"payload_tier": "sidebar", "surface": "library", "gallery_offset": "6"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "payload_tier": "sidebar",
        "view_data_source": "postgres_library_browse",
        "inventory_mutation_revision": 0,
    }
    assert repository_calls == [{"payload_tier": "sidebar", "surface": "library", "gallery_offset": "6"}]


def test_asgi_view_and_home_routes_hydrate_and_log_through_explicit_asgi_dependencies(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[str] = []
    logged_calls: list[tuple[dict[str, object], float]] = []
    build_view_kwargs: dict[str, object] = {}

    def fail_flask_app(_request):
        raise AssertionError("ASGI view-data fallback must not enter the Flask bridge")

    def fail_test_request_context(*_args, **_kwargs):
        raise AssertionError("ASGI view-data fallback must not enter Flask test_request_context")

    def fake_request_library_hydration(library_state, config, logger):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        assert logger is not None
        hydrate_calls.append("published")
        return True

    def fake_build_view_payload(**kwargs) -> dict[str, object]:
        build_view_kwargs.update(kwargs)
        query_args = kwargs["query_args"]
        assert kwargs["config"] is app.config
        assert kwargs["logger"] is not None
        assert kwargs["library_state"] is not None
        assert kwargs["client_surface_class"] == "mobile"
        return {
            "kind": "view",
            "query": query_args.get("q", ""),
            "selected_artist": query_args.get("artist", ""),
            "album_count": 3,
            "artist_count": 2,
        }

    def fake_build_home_payload(**kwargs) -> dict[str, object]:
        assert kwargs["config"]["MUSIC_DIR"] == app.config["MUSIC_DIR"]
        assert kwargs["library_state"] is not None
        assert kwargs["query_args"].get("q") == "ignored"
        return {
            "kind": "home",
            "query": "ignored",
            "selected_artist": "",
            "album_count": 0,
            "artist_count": 0,
        }

    # The Flask compatibility app no longer exists; the ASGI route contract above
    # is now the direct proof that no bridge context is entered.
    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_request_library_hydration)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "memory"},
        )(),
    )
    monkeypatch.setattr(asgi_read_routes, "_log_view_data_request_from_asgi", lambda _request, payload, started: logged_calls.append((payload, started)))
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fake_build_view_payload)
    monkeypatch.setattr(asgi_read_routes, "build_home_payload", fake_build_home_payload)

    perf_values = iter([10.0, 20.0])
    monkeypatch.setattr(asgi_read_routes.time, "perf_counter", lambda: next(perf_values))

    view_status, _view_headers, view_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "q": ["mono", "ignored-last-query-value"],
            "artist": "Mono",
            "client_surface": ["mobile", "tv"],
        },
        headers={"X-Album-Haven-Client-Surface": "tv"},
    )
    home_status, _home_headers, home_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/home-data",
        query={"q": "ignored"},
    )

    view_payload = _decode_json(view_body)
    home_payload = _decode_json(home_body)
    assert view_status == 200
    assert home_status == 200
    assert view_payload == {
        "kind": "view",
        "query": "mono",
        "selected_artist": "Mono",
        "album_count": 3,
        "artist_count": 2,
        "inventory_mutation_revision": 0,
    }
    assert home_payload == {
        "kind": "home",
        "query": "ignored",
        "selected_artist": "",
        "album_count": 0,
        "artist_count": 0,
    }
    assert hydrate_calls == ["published", "published"]
    assert build_view_kwargs["query_args"].get("q") == "mono"
    assert build_view_kwargs["query_args"].getlist("q") == ["mono", "ignored-last-query-value"]
    assert build_view_kwargs["query_args"].get("artist") == "Mono"
    assert logged_calls == [
        (view_payload, 10.0),
        (home_payload, 20.0),
    ]


def test_log_view_data_request_from_asgi_records_request_summary(app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    recorded = {}

    def fake_log_app_event(config, logger, message, **kwargs):
        recorded["config"] = config
        recorded["logger"] = logger
        recorded["message"] = message
        recorded["kwargs"] = kwargs

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(config=app.config, logger=app.logger)))
    monkeypatch.setattr(asgi_read_routes, "log_app_event", fake_log_app_event)
    monkeypatch.setattr(asgi_read_routes.time, "perf_counter", lambda: 10.125)

    asgi_read_routes._log_view_data_request_from_asgi(
        request,
        {
            "query": "mono",
            "selected_artist": "Mono",
            "album_count": 7,
            "artist_count": 2,
        },
        request_started_at=10.0,
    )

    assert recorded["config"] is app.config
    assert recorded["logger"] is app.logger
    assert recorded["message"] == "View data request completed"
    assert recorded["kwargs"]["level"] == "info"
    assert "emit_to_file" not in recorded["kwargs"]
    assert recorded["kwargs"]["elapsed_ms"] == 125.0
    assert recorded["kwargs"]["query"] == "mono"
    assert recorded["kwargs"]["selected_artist"] == "Mono"
    assert recorded["kwargs"]["album_count"] == 7
    assert recorded["kwargs"]["artist_count"] == 2


def test_asgi_home_data_uses_asgi_state_without_flask_bridge(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    logged_calls: list[tuple[dict[str, object], float]] = []

    def fail_flask_app(_request):
        raise AssertionError("ASGI home-data route must not enter the Flask bridge")

    def fail_test_request_context(*_args, **_kwargs):
        raise AssertionError("ASGI home-data route must not enter Flask test_request_context")

    def assert_off_event_loop(step: str) -> None:
        # Owner 2026-11-16: /home-data on the event loop stalled every request for ~20 s.
        import asyncio

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        raise AssertionError(f"{step} must not block the ASGI event loop")

    def fake_build_home_payload(**kwargs) -> dict[str, object]:
        assert_off_event_loop("The home payload")
        assert kwargs["config"]["MUSIC_DIR"] == app.config["MUSIC_DIR"]
        assert kwargs["library_state"] is not None
        return {
            "kind": "home",
            "query": "from-asgi",
            "selected_artist": "",
            "album_count": 0,
            "artist_count": 0,
        }

    def fake_request_library_hydration(library_state, config, _logger):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        hydrate_calls.append(True)
        return True

    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_request_library_hydration)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "memory"},
        )(),
    )
    monkeypatch.setattr(asgi_read_routes, "_log_view_data_request_from_asgi", lambda _request, payload, started: logged_calls.append((payload, started)))
    monkeypatch.setattr(asgi_read_routes, "build_home_payload", fake_build_home_payload)
    monkeypatch.setattr(asgi_read_routes.time, "perf_counter", lambda: 30.0)

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/home-data")

    payload = _decode_json(body)
    assert status == 200
    assert payload["kind"] == "home"
    assert hydrate_calls == [True]
    assert logged_calls == [(payload, 30.0)]


def _assert_off_event_loop() -> None:
    with pytest.raises(RuntimeError):
        asyncio.get_running_loop()


def test_asgi_home_data_builds_the_payload_off_the_event_loop(asgi_app, monkeypatch):
    # A slow Home builder must leave the event loop free, so other requests are
    # served meanwhile (the ASGI test client fails any request blocking it > 250 ms).
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    def slow_build_home_payload(**_kwargs) -> dict[str, object]:
        _assert_off_event_loop()
        time.sleep(0.3)
        return {"kind": "home"}

    _memory_home_data_route(monkeypatch, asgi_read_routes)
    monkeypatch.setattr(asgi_read_routes, "build_home_payload", slow_build_home_payload)
    monkeypatch.setattr(asgi_read_routes, "_library_hydration_pending_for_asgi", lambda _request: None)

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/home-data")

    assert status == 200
    assert _decode_json(body)["kind"] == "home"


def test_asgi_home_data_writes_its_request_log_off_the_event_loop(asgi_app, monkeypatch):
    # Freeze guard (BI-08): the Home request log is a Postgres write; it ran on the event loop.
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    logged = []

    def log_request(*_args):
        _assert_off_event_loop()
        logged.append(True)

    _memory_home_data_route(monkeypatch, asgi_read_routes)
    monkeypatch.setattr(asgi_read_routes, "build_home_payload", lambda **_kwargs: {"kind": "home"})
    monkeypatch.setattr(asgi_read_routes, "_library_hydration_pending_for_asgi", lambda _request: None)
    monkeypatch.setattr(asgi_read_routes, "_log_view_data_request_from_asgi", log_request)

    status, _headers, _body = _run_asgi_request(asgi_app, "GET", "/home-data")

    assert status == 200
    assert logged == [True]


def test_asgi_saved_loops_read_runs_off_the_event_loop(asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    def slow_load_loops(_config, **_scope) -> list[dict[str, object]]:
        _assert_off_event_loop()
        time.sleep(0.3)
        return []

    monkeypatch.setattr(asgi_read_routes, "load_loops", slow_load_loops)

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/utilities/loops")

    assert status == 200
    assert _decode_json(body)["loops"] == []


def _recording_hydrate_executor(monkeypatch, state_service):
    queued: list[tuple[object, tuple, dict]] = []

    class RecordingExecutor:
        def submit(self, function, *args, **kwargs):
            queued.append((function, args, kwargs))

    monkeypatch.setattr(state_service, "_HYDRATE_EXECUTOR", RecordingExecutor())
    return queued


def _memory_home_data_route(monkeypatch, asgi_read_routes):
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type("Selection", (), {"seam_id": seam_id, "effective_backend": "memory"})(),
    )
    monkeypatch.setattr(asgi_read_routes, "_log_view_data_request_from_asgi", lambda *_args: None)
    monkeypatch.setattr(
        asgi_read_routes,
        "build_home_payload",
        lambda **kwargs: {"kind": "home", "album_count": len(kwargs["library_state"]["albums"])},
    )


def test_asgi_home_data_queues_background_hydration_and_answers_pending_until_published(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from music_app.services import state as state_service

    asgi_library_state = {
        **app.library_state,
        "albums": [],
        "file_cache": {},
        "scan_in_progress": False,
        "hydrate_in_progress": False,
        "hydration_settled": False,
    }
    asgi_app.state.library_state = asgi_library_state
    queued = _recording_hydrate_executor(monkeypatch, state_service)
    hydrate_calls: list[tuple[bool, bool]] = []

    def fake_hydrate_library_state_from_disk(library_state, config, *, ensure_relations, validate_cache, **_kwargs):
        assert library_state is asgi_library_state
        assert config is app.config
        hydrate_calls.append((ensure_relations, validate_cache))
        library_state["albums"] = [{"key": "album-1"}]
        return True

    monkeypatch.setattr(state_service, "hydrate_library_state_from_disk", fake_hydrate_library_state_from_disk)
    _memory_home_data_route(monkeypatch, asgi_read_routes)

    first_status, first_headers, first_body = _run_asgi_request(asgi_app, "GET", "/home-data")
    repeat_status, _repeat_headers, _repeat_body = _run_asgi_request(asgi_app, "GET", "/home-data")

    assert (first_status, repeat_status) == (503, 503)
    assert _decode_json(first_body) == {
        "ok": False,
        "code": "gallery_projection_pending",
        "error": "The library is still loading.",
    }
    assert first_headers["retry-after"] == "1"
    assert hydrate_calls == []
    assert len(queued) == 1

    function, args, kwargs = queued.pop()
    function(*args, **kwargs)
    published_status, _published_headers, published_body = _run_asgi_request(asgi_app, "GET", "/home-data")

    assert hydrate_calls == [(False, False)]
    assert published_status == 200
    assert _decode_json(published_body) == {"kind": "home", "album_count": 1}
    assert asgi_library_state["hydrate_in_progress"] is False
    assert queued == []


def test_asgi_home_data_reads_empty_state_once_hydration_settles_without_a_snapshot(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from music_app.services import state as state_service

    asgi_library_state = {
        **app.library_state,
        "albums": [],
        "scan_in_progress": False,
        "hydrate_in_progress": False,
        "hydration_settled": False,
    }
    asgi_app.state.library_state = asgi_library_state
    queued = _recording_hydrate_executor(monkeypatch, state_service)
    monkeypatch.setattr(state_service, "hydrate_library_state_from_disk", lambda *_args, **_kwargs: False)
    _memory_home_data_route(monkeypatch, asgi_read_routes)

    pending_status, _headers, _body = _run_asgi_request(asgi_app, "GET", "/home-data")
    function, args, kwargs = queued.pop()
    function(*args, **kwargs)
    settled_status, _settled_headers, settled_body = _run_asgi_request(asgi_app, "GET", "/home-data")

    assert pending_status == 503
    assert settled_status == 200
    assert _decode_json(settled_body) == {"kind": "home", "album_count": 0}
    assert queued == []


def _install_postgres_home_fakes(app, monkeypatch, *, repository_calls, threadpool_state):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    async def fake_run_in_threadpool(function, *args, **kwargs):
        threadpool_state["functions"].append(function.__name__)
        threadpool_state["active"] = True
        try:
            return function(*args, **kwargs)
        finally:
            threadpool_state["active"] = False

    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    def forbidden_legacy_builder(**_kwargs):
        raise AssertionError("Postgres Home must never rebuild the whole in-memory library view")

    def forbidden_hydration(_request):
        raise AssertionError("Postgres Home must not wait for or queue the in-memory library")

    class FakePostgresHomeRepository:
        # The real Home composition over fake root reads.
        build_home_payload = PostgresLibraryBrowseRepository.build_home_payload

        def __init__(self, config):
            assert config is app.config

        def _record(self, name, query_params):
            assert threadpool_state["active"] is True, f"{name} ran on the event loop"
            repository_calls.append({
                "call": name,
                "surface": query_params.get("surface"),
                "gallery_page_size": query_params.get("gallery_page_size"),
                "gallery_display": query_params.get("gallery_display"),
                "omit_sidebar": query_params.get("omit_sidebar"),
                "include_library_wide_non_album": query_params.get("include_library_wide_non_album"),
                "categories": query_params.getlist("category"),
            })

        def build_root_startup_preview_payload(self, *, query_params=None, library_state=None):
            self._record("root_preview", query_params)
            library_wide = query_params.get("include_library_wide_non_album") == "1"
            return {
                "surface": {"active": "albums"},
                "artist_groups": [{"artist": "Page artist", "albums": []}],
                "gallery_page": {"cursor": "next"},
                "artists_sidebar": [],
                "album_count": 99,
                "non_album_tracks_deferred": not library_wide,
                **({"library_non_album_tracks": [{"path": "loose.mp3"}]} if library_wide else {}),
            }

        def build_root_sidebar_payload(self, *, query_params=None):
            self._record("sidebar", query_params)
            return {
                "artists_sidebar": [
                    {"artist": "Frank Churchill", "artist_display": "Frank Churchill", "count": 1},
                    {"artist": "Larry Morey", "artist_display": "Larry Morey", "count": 1},
                ],
                "artist_count": 2,
                "album_count": 2,
                "show_all_artists_sidebar_link": True,
            }

        def build_root_counts_payload(self, *, query_params=None):
            self._record("counts", query_params)
            return {"artist_count": 2, "album_count": 3, "show_all_artists_sidebar_link": True}

        def build_root_source_totals_payload(self):
            assert threadpool_state["active"] is True
            repository_calls.append({"call": "source_totals"})
            return {
                "source_totals_by_scope": {
                    "": {"artist_count": 0, "album_count": 0},
                    "main_library": {"artist_count": 2, "album_count": 3},
                },
            }

    monkeypatch.setattr(asgi_read_routes, "_library_hydration_pending_for_asgi", forbidden_hydration)
    monkeypatch.setattr(asgi_read_routes, "build_home_payload", forbidden_legacy_builder)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", forbidden_legacy_builder)
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresHomeRepository)
    monkeypatch.setattr(asgi_read_routes, "run_in_threadpool", fake_run_in_threadpool, raising=False)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type("Selection", (), {"seam_id": seam_id, "effective_backend": "postgres"})(),
    )
    monkeypatch.setattr(asgi_read_routes, "_log_view_data_request_from_asgi", lambda *_args: None)


def test_asgi_home_data_uses_postgres_root_sidebar_as_authoritative_state(app, asgi_app, monkeypatch):
    repository_calls: list[dict[str, object]] = []
    threadpool_state = {"functions": [], "active": False}
    _install_postgres_home_fakes(
        app, monkeypatch, repository_calls=repository_calls, threadpool_state=threadpool_state,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/home-data",
        query={"gallery_display": "covers", "category": ["main_library", "new_arrivals"]},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["surface"]["active"] == "home"
    assert payload["artist_groups"] == []
    assert "gallery_page" not in payload
    # The recent-listen rows needed the in-memory albums and no client read them (owner, 2026-11-30).
    assert "recent_local_albums" not in payload
    assert "recent_not_local_albums" not in payload
    assert payload["artists_sidebar"] == [
        {"artist": "Frank Churchill", "artist_display": "Frank Churchill", "count": 1},
        {"artist": "Larry Morey", "artist_display": "Larry Morey", "count": 1},
    ]
    assert payload["artist_count"] == 2
    assert payload["album_count"] == 2
    assert payload["show_all_artists_sidebar_link"] is True
    assert [call["call"] for call in repository_calls] == ["root_preview", "sidebar"]
    assert repository_calls[0]["surface"] == "albums"
    assert repository_calls[0]["gallery_page_size"] == "1"
    assert repository_calls[0]["gallery_display"] == "covers"
    assert repository_calls[0]["categories"] == ["main_library", "new_arrivals"]
    # One threadpool hop owns every synchronous builder; the event loop stays free.
    assert threadpool_state["functions"] == ["_build_home_data_payload"]


def test_asgi_home_data_source_totals_skips_gallery_and_recent_payloads(
    app, asgi_app, monkeypatch,
):
    repository_calls: list[dict[str, object]] = []
    threadpool_state = {"functions": [], "active": False}
    _install_postgres_home_fakes(
        app, monkeypatch, repository_calls=repository_calls, threadpool_state=threadpool_state,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app, "GET", "/home-data", query={"source_totals": "1"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "inventory_mutation_revision": 0,
        "source_totals_by_scope": {
            "": {"artist_count": 0, "album_count": 0},
            "main_library": {"artist_count": 2, "album_count": 3},
        },
    }
    assert repository_calls == [{"call": "source_totals"}]
    assert threadpool_state["functions"] == ["_build_home_data_payload"]


def test_asgi_home_data_omit_sidebar_keeps_postgres_counts_without_readding_sidebar(
    app,
    asgi_app,
    monkeypatch,
):
    repository_calls: list[dict[str, object]] = []
    threadpool_state = {"functions": [], "active": False}
    _install_postgres_home_fakes(
        app, monkeypatch, repository_calls=repository_calls, threadpool_state=threadpool_state,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/home-data",
        query={"omit_sidebar": "1", "gallery_display": "list", "category": ["main_library", "new_arrivals"]},
    )

    payload = _decode_json(body)
    assert status == 200
    assert "artists_sidebar" not in payload
    assert payload["artist_count"] == 2
    assert payload["album_count"] == 3
    assert payload["show_all_artists_sidebar_link"] is True
    assert [call["call"] for call in repository_calls] == ["root_preview", "counts"]
    assert repository_calls[1]["omit_sidebar"] == "1"
    assert repository_calls[1]["gallery_display"] == "list"
    assert threadpool_state["functions"] == ["_build_home_data_payload"]


def test_asgi_home_loose_tracks_use_bounded_postgres_root_not_whole_library_view(app, asgi_app, monkeypatch):
    """Home > Loose Tracks once rebuilt every album and loose track (130 s, event loop blocked)."""
    repository_calls: list[dict[str, object]] = []
    threadpool_state = {"functions": [], "active": False}
    _install_postgres_home_fakes(
        app, monkeypatch, repository_calls=repository_calls, threadpool_state=threadpool_state,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/home-data",
        query={"omit_sidebar": "1", "include_non_album": "1", "include_library_wide_non_album": "1"},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["library_non_album_tracks"] == [{"path": "loose.mp3"}]
    assert payload["non_album_tracks_deferred"] is False
    # The client reads only the loose tracks from this response: no counts,
    # library hydration or recent-listen indexing over every track (INT-033).
    assert [call["call"] for call in repository_calls] == ["root_preview"]
    assert "recent_local_albums" not in payload
    assert repository_calls[0]["include_library_wide_non_album"] == "1"
    assert repository_calls[0]["gallery_page_size"] == "1"
    assert threadpool_state["functions"] == ["_build_home_data_payload"]


def test_asgi_home_data_preserves_transient_sidebar_while_scan_is_active(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    transient_sidebar = [
        {"artist": "New scan artist", "artist_display": "New scan artist", "count": 1},
    ]
    preview_browse_snapshot = {
        "file_cache": {"new.mp3": {"album": "New Scan Album"}},
        "albums": [{"key": "new-scan-album"}],
        "separate_release_keys": {"new-release"},
    }
    preview_publication_state = {
        "file_cache": {"unsafe.mp3": {}},
        "albums": [{"key": "unsafe-publication-album"}],
        "separate_release_keys": {"unsafe-release"},
    }
    asgi_app.state.library_state.update({
        "scan_in_progress": True,
        "scan_generation": 6,
        "albums": [],
        "file_cache": {},
        "active_scan_preview_state": {
            "scan_generation": 6,
            "publication_state": preview_publication_state,
            "browse_snapshot": preview_browse_snapshot,
        },
    })

    # Without a library database only; with one, Postgres answers (the contract test below).
    monkeypatch.setattr(asgi_read_routes, "is_library_browse_postgres_available", lambda _config: False)

    def fail_postgres_selection(*_args, **_kwargs):
        raise AssertionError("A scan without a library database must keep its transient home sidebar")

    def fake_build_home_payload(**kwargs):
        resolved_state = kwargs["library_state"]
        assert resolved_state is not asgi_app.state.library_state
        assert resolved_state["albums"] is preview_browse_snapshot["albums"]
        assert resolved_state["file_cache"] is preview_browse_snapshot["file_cache"]
        assert resolved_state["scan_in_progress"] is True
        return {
            "kind": "home",
            "artists_sidebar": transient_sidebar,
            "artist_count": 1,
            "show_all_artists_sidebar_link": True,
        }

    monkeypatch.setattr(asgi_read_routes, "build_home_payload", fake_build_home_payload)
    monkeypatch.setattr(asgi_read_routes, "select_runtime_persistence_adapter", fail_postgres_selection)
    monkeypatch.setattr(asgi_read_routes, "_log_view_data_request_from_asgi", lambda *_args: None)

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/home-data")

    payload = _decode_json(body)
    assert status == 200
    assert payload["artists_sidebar"] == transient_sidebar
    assert payload["artist_count"] == 1


def test_home_data_during_a_scan_reads_postgres_without_building_the_whole_library_view(
    app, asgi_app, monkeypatch,
):
    """sandbox1, 2026-12-05: while the forced metadata-repair scan ran, each /home-data rebuilt every root
    artist group from the in-memory library (six builds of 47-65 s in two minutes). With a library database,
    Postgres browse answers Home during a scan exactly as it does outside one."""
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    repository_calls: list[dict[str, object]] = []
    threadpool_state = {"functions": [], "active": False}
    _install_postgres_home_fakes(
        app, monkeypatch, repository_calls=repository_calls, threadpool_state=threadpool_state,
    )
    monkeypatch.setattr(asgi_read_routes, "is_library_browse_postgres_available", lambda _config: True)
    active_counts: list[OperationCounts] = []

    def counted_whole_library_builder(**_kwargs):
        for counts in active_counts:
            counts.count("builder_calls")
        return {"kind": "home", "artists_sidebar": [], "artist_count": 0}

    monkeypatch.setattr(asgi_read_routes, "build_home_payload", counted_whole_library_builder)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", counted_whole_library_builder)

    def run(track_count: int) -> OperationCounts:
        albums = [{"key": f"album-{index:06d}"} for index in range(max(1, track_count // 10))]
        file_cache = {
            f"track-{index:06d}.mp3": {"album": f"Album {index // 10:06d}", "artist": f"Artist {index % 500:03d}"}
            for index in range(track_count)
        }
        state = asgi_app.state.library_state
        state.update({
            "scan_in_progress": True,
            "scan_generation": 7,
            "albums": albums,
            "file_cache": file_cache,
            "active_scan_preview_state": {
                "scan_generation": 7,
                "publication_state": {"albums": albums, "file_cache": file_cache, "separate_release_keys": set()},
                "browse_snapshot": {"albums": albums, "file_cache": file_cache, "separate_release_keys": set()},
            },
        })
        repository_calls.clear()
        counts = OperationCounts()
        active_counts.append(counts)
        try:
            with count_filesystem_and_media(monkeypatch, counts):
                status, _headers, body = _run_asgi_request(asgi_app, "GET", "/home-data")
        finally:
            active_counts.clear()
        assert status == 200
        answers.append((_decode_json(body), [call["call"] for call in repository_calls]))
        return counts

    answers: list[tuple[dict[str, object], list[str]]] = []
    measure_scale_pair(
        interaction_id="py:routes/api_read_asgi_routes.py#home_data",
        small=20,
        large=160_000,
        run=run,
        budgets={"builder_calls": 0, "filesystem_enumerations": 0, "stat_calls": 0, "open_calls": 0},
        growth=("builder_calls", 0),
    )
    for payload, calls in answers:
        assert payload["surface"]["active"] == "home"
        assert payload["artists_sidebar"][0]["artist"] == "Frank Churchill"
        assert calls == ["root_preview", "sidebar"]


def test_asgi_sidebar_root_uses_postgres_browse_without_flask_bridge(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    def fail_hydrate():
        raise AssertionError("Postgres sidebar path must not hydrate the JSON cache")

    def fail_build_view_payload():
        raise AssertionError("Postgres sidebar path must not call build_view_payload")

    class FailingBridgeContext:
        def __enter__(self):
            raise AssertionError("Postgres sidebar path must not enter Flask test_request_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_test_request_context(*_args, **_kwargs):
        return FailingBridgeContext()

    def fail_flask_app(_request):
        raise AssertionError("Postgres sidebar path must not read config through the Flask bridge")

    class FakePostgresSidebarRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_root_sidebar_payload(self, *, query_params=None):
            assert query_params.get("gallery_display") == "covers"
            assert query_params.get("gallery_scale_percent") == "120"
            assert query_params.getlist("category") == ["main_library", "new_arrivals"]
            return {
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 2},
                    {"artist": "Mono", "artist_display": "Mono", "count": 1},
                ],
                "album_count": 3,
                "artist_count": 2,
                "gallery_display_mode": "covers",
                "gallery_scale_percent": 120,
                "visible_library_categories": ["main_library", "new_arrivals"],
                "selected_artist": "",
                "all_artists_active": False,
                "show_all_artists_sidebar_link": True,
                "payload_tier": "sidebar",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", type("FakePsycopg", (), {"connect": lambda self: None})())
    monkeypatch.setattr("music_app.services.state._HYDRATE_EXECUTOR.submit", fail_hydrate)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresSidebarRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "payload_tier": "sidebar",
            "surface": "albums",
            "gallery_display": "covers",
            "gallery_scale_percent": "120",
            "category": ["main_library", "new_arrivals"],
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["payload_tier"] == "sidebar"
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"
    assert payload["album_count"] == 3
    assert payload["artist_count"] == 2
    assert payload["gallery_display_mode"] == "covers"
    assert payload["gallery_scale_percent"] == 120
    assert payload["visible_library_categories"] == ["main_library", "new_arrivals"]
    assert [item["artist"] for item in payload["artists_sidebar"]] == ["Broadcast", "Mono"]


def test_asgi_selected_artist_uses_postgres_browse_without_flask_bridge(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    asgi_app.state.library_state = {
        "albums": ["loaded"],
        "relation_views": {},
    }

    def fake_hydrate_library_state_for_config(library_state, config, _logger=None):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        library_state["relation_views"] = {"artists": ["Broadcast"]}
        library_state["relations_last_built"] = 123.0
        hydrate_calls.append(True)
        return True

    def fail_build_view_payload():
        raise AssertionError("Postgres selected artist path must not call build_view_payload")

    class FailingBridgeContext:
        def __enter__(self):
            raise AssertionError("Postgres selected artist path must not enter Flask test_request_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_test_request_context(*_args, **_kwargs):
        return FailingBridgeContext()

    def fail_flask_app(_request):
        raise AssertionError("Postgres selected artist path must not read config through the Flask bridge")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("artist") == "Broadcast"
            assert query_params.get("surface") == "albums"
            assert query_params.get("gallery_display") == "covers"
            assert query_params.get("omit_sidebar") == "1"
            assert query_params.getlist("category") == ["main_library"]
            assert library_state is asgi_app.state.library_state
            return {
                "selected_artist": "Broadcast",
                "artist_groups": [{"artist": "Broadcast", "albums": []}],
                "primary_artist_groups": [{"artist": "Broadcast", "albums": []}],
                "family_artist_groups": [],
                "related_artists": [],
                "artist_family_filters": [],
                "album_count": 1,
                "artist_count": 1,
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", type("FakePsycopg", (), {"connect": lambda self: None})())
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "artist": "Broadcast",
            "surface": "albums",
            "gallery_display": "covers",
            "omit_sidebar": "1",
            "category": ["main_library"],
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert hydrate_calls == []
    assert payload["selected_artist"] == "Broadcast"
    assert payload["payload_tier"] == "full"
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"


def test_asgi_selected_artist_without_omit_sidebar_uses_postgres_browse(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    asgi_app.state.library_state = {
        "albums": ["loaded"],
        "relation_views": {},
        "inventory_mutation_revision": 13,
    }

    def fake_hydrate_library_state_for_config(library_state, config, _logger=None):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        library_state["relation_views"] = {"artists": ["Broadcast"]}
        hydrate_calls.append(True)
        return True

    def fail_build_view_payload(*args, **kwargs):
        raise AssertionError("Ordinary Postgres selected artist requests must not fall back to build_view_payload")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_root_sidebar_payload(self, *, query_params=None):
            raise AssertionError("Ordinary selected artist requests must not build the root sidebar payload")

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("artist") == "Broadcast"
            assert query_params.get("surface") == "albums"
            assert query_params.get("omit_sidebar") is None
            assert library_state is asgi_app.state.library_state
            return {
                "selected_artist": "Broadcast",
                "artist_groups": [{"artist": "Broadcast", "albums": []}],
                "primary_artist_groups": [{"artist": "Broadcast", "albums": []}],
                "family_artist_groups": [],
                "related_artists": [],
                "artist_family_filters": [],
                "artists_sidebar": [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}],
                "album_count": 1,
                "artist_count": 1,
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "artist": "Broadcast",
            "surface": "albums",
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert hydrate_calls == []
    assert payload["selected_artist"] == "Broadcast"
    assert payload["artists_sidebar"] == [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}]
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["inventory_mutation_revision"] == 13


def test_asgi_selected_artist_root_sidebar_composes_only_root_sidebar_fields(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    asgi_app.state.library_state = {
        "albums": ["loaded"],
        "relation_views": {},
    }
    repository_instances: list[object] = []
    calls: list[str] = []

    def fail_build_view_payload(*args, **kwargs):
        raise AssertionError("Root-sidebar composition must remain on the Postgres selected-artist route")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"
            repository_instances.append(self)

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("artist") == "Broadcast"
            assert query_params.get("surface") == "albums"
            assert query_params.get("root_sidebar") == "1"
            assert query_params.getlist("category") == ["main_library"]
            assert library_state is asgi_app.state.library_state
            calls.append("selected")
            return {
                "selected_artist": "Broadcast",
                "artist_groups": [
                    {
                        "artist": "Broadcast",
                        "albums": [{"key": "broadcast-tender-buttons", "title": "Tender Buttons"}],
                    }
                ],
                "primary_artist_groups": [],
                "family_artist_groups": [],
                "related_artists": [],
                "artist_family_filters": [],
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}
                ],
                "album_count": 1,
                "artist_count": 1,
                "show_all_artists_sidebar_link": False,
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

        def build_projected_root_sidebar_payload(self, *, query_params=None):
            assert query_params.get("artist") == "Broadcast"
            assert query_params.get("surface") == "albums"
            assert query_params.get("root_sidebar") == "1"
            assert query_params.getlist("category") == ["main_library"]
            calls.append("projected_root_sidebar")
            return {
                "artist_groups": [{"artist": "Wrong Root Preview", "albums": []}],
                "artists_sidebar": [
                    {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
                    {"artist": "Mono", "artist_display": "Mono", "count": 2},
                ],
                "album_count": 73,
                "artist_count": 2,
                "show_all_artists_sidebar_link": True,
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "artist": "Broadcast",
            "surface": "albums",
            "root_sidebar": "1",
            "category": ["main_library"],
        },
    )

    assert status == 200
    assert len(repository_instances) == 1
    assert calls == ["selected", "projected_root_sidebar"]
    payload = _decode_json(body)
    assert payload["selected_artist"] == "Broadcast"
    assert payload["artist_groups"] == [
        {
            "artist": "Broadcast",
            "albums": [{"key": "broadcast-tender-buttons", "title": "Tender Buttons"}],
        }
    ]
    assert payload["album_count"] == 1
    assert payload["artists_sidebar"] == [
        {"artist": "Broadcast", "artist_display": "Broadcast", "count": 1},
        {"artist": "Mono", "artist_display": "Mono", "count": 2},
    ]
    assert payload["artist_count"] == 2
    assert payload["show_all_artists_sidebar_link"] is True
    assert payload["view_data_source"] == "postgres_library_browse"


def test_asgi_selected_artist_serves_its_gallery_while_the_root_sidebar_is_rebuilding(
    monkeypatch,
):
    """The selected artist's gallery never waits for the root sidebar header: while that header is being
    rebuilt, the response carries the gallery and names the sidebar request the page makes next."""
    from starlette.datastructures import QueryParams
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class PendingRepository:
        def __init__(self, _config):
            pass

        def build_selected_artist_payload(self, **_kwargs):
            return {
                "selected_artist": "Broadcast",
                "artist_groups": [{"artist": "Broadcast", "albums": [{"key": "broadcast-tender-buttons"}]}],
            }

        def build_projected_root_sidebar_payload(self, **_kwargs):
            raise asgi_read_routes.GalleryProjectionPending("Gallery is being prepared.")

    request = SimpleNamespace(
        query_params=QueryParams(
            "surface=albums&artist=Broadcast&root_sidebar=1&payload_tier=gallery_summary"
            "&gallery_scope=new_arrivals&gallery_display=list&category=main_library&category=hoard"
        ),
        app=SimpleNamespace(state=SimpleNamespace(config={}, library_state={})),
    )
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", PendingRepository)
    monkeypatch.setattr(asgi_read_routes, "_is_postgres_root_album_browse_request", lambda _request: False)
    monkeypatch.setattr(asgi_read_routes, "_should_use_transient_scan_browse_state", lambda *_args: False)
    monkeypatch.setattr(asgi_read_routes, "_is_postgres_root_sidebar_request", lambda _request: False)
    monkeypatch.setattr(asgi_read_routes, "_is_postgres_selected_artist_request", lambda _request: True)
    _skip_view_data_actor_projection(monkeypatch, asgi_read_routes)

    response = asyncio.run(asgi_read_routes.view_data(request))

    assert response.status_code == 200
    payload = json.loads(response.body)
    assert payload["selected_artist"] == "Broadcast"
    assert payload["artist_groups"][0]["albums"] == [{"key": "broadcast-tender-buttons"}]
    assert "artists_sidebar" not in payload
    # Only the root sidebar's own parameters: the selection and payload tier stay with this response.
    assert payload["root_sidebar_followup_endpoint"] == (
        "/view-data?surface=albums&payload_tier=sidebar&gallery_scope=new_arrivals"
        "&gallery_display=list&category=main_library&category=hoard"
    )


def _skip_view_data_actor_projection(monkeypatch, asgi_read_routes):
    """These fake requests carry no actor: the route's authorization refresh and actor projections are
    covered by their own tests."""
    async def authorized(_request):
        return None

    monkeypatch.setattr(asgi_read_routes, "require_action", lambda *_args, **_kwargs: authorized)
    monkeypatch.setattr(asgi_read_routes, "reauthorize_action", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(asgi_read_routes, "_project_album_payload_for_request", lambda _request, payload, **_kw: payload)


@pytest.mark.parametrize("pending", [False, True])
def test_asgi_root_artist_tree_answers_the_projected_tree_alone(monkeypatch, pending):
    """The paged root's whole tree, fetched after its first screen, is the projection's tree and nothing
    else; while the projection is rebuilt it answers pending, so the page retries."""
    from starlette.datastructures import QueryParams
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    tree = [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 3}]

    class TreeRepository:
        def __init__(self, _config):
            pass

        def build_projected_root_sidebar_payload(self, *, query_params=None, allow_stale=False):
            assert query_params.getlist("category") == ["main_library", "hoard"], "the page's own root view"
            assert allow_stale, "the deferred tree serves the published header an edit has moved past"
            if pending:
                raise asgi_read_routes.GalleryProjectionPending("Gallery is being prepared.", publication_revision=7)
            return {"artists_sidebar": tree, "artist_count": 1, "album_count": 3,
                    "show_all_artists_sidebar_link": True}

        def build_root_sidebar_payload(self, **_kwargs):
            raise AssertionError("the tree request never builds the root gallery's sidebar view")

    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", TreeRepository)
    monkeypatch.setattr(asgi_read_routes, "select_runtime_persistence_adapter", lambda *_args: SimpleNamespace(
        effective_backend=asgi_read_routes.PERSISTENCE_BACKEND_POSTGRES))
    monkeypatch.setattr(asgi_read_routes, "_should_use_transient_scan_browse_state", lambda *_args: False)
    request = SimpleNamespace(
        # The URL exactly as the client's buildApiUrl writes it for the root view.
        query_params=QueryParams(
            "surface=albums&all_artists=1&gallery_scope=all&gallery_display=list"
            "&category=main_library&category=hoard&payload_tier=artist_tree"
        ),
        app=SimpleNamespace(state=SimpleNamespace(config={}, library_state={})),
    )

    _skip_view_data_actor_projection(monkeypatch, asgi_read_routes)
    response = asyncio.run(asgi_read_routes.view_data(request))

    payload = json.loads(response.body)
    if pending:
        assert response.status_code == 503
        assert payload["code"] == "gallery_projection_pending"
        # The tree asks again when /status reports a later publication than the one it missed.
        assert payload["publication_revision"] == "7"
    else:
        assert response.status_code == 200
        assert payload["artists_sidebar"] == tree
        assert payload["artist_count"] == 1
        assert "artist_groups" not in payload


def _selected_page_with_pending_root_header(monkeypatch, root_sidebar):
    """The selected artist's gallery request while the root header rebuilds, then the sidebar follow-up it names,
    both through the real route selection. ``root_sidebar`` answers the root sidebar route's own builder."""
    from starlette.datastructures import QueryParams
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class PendingHeaderRepository:
        def __init__(self, _config):
            pass

        def build_selected_artist_payload(self, **_kwargs):
            return {
                "selected_artist": "Broadcast",
                "artist_groups": [{"artist": "Broadcast", "albums": [{"key": "broadcast-tender-buttons"}]}],
            }

        def build_projected_root_sidebar_payload(self, **_kwargs):
            raise asgi_read_routes.GalleryProjectionPending("Gallery is being prepared.")

        def build_root_sidebar_payload(self, *, query_params=None):
            assert query_params.getlist("category") == ["main_library"], "the page's own root view"
            assert "artist" not in query_params, "the root sidebar, never the selected artist's"
            return root_sidebar()

    def request(query):
        return SimpleNamespace(query_params=QueryParams(query),
                               app=SimpleNamespace(state=SimpleNamespace(config={}, library_state={})))

    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", PendingHeaderRepository)
    monkeypatch.setattr(asgi_read_routes, "select_runtime_persistence_adapter", lambda *_args: SimpleNamespace(
        effective_backend=asgi_read_routes.PERSISTENCE_BACKEND_POSTGRES))
    monkeypatch.setattr(asgi_read_routes, "_should_use_transient_scan_browse_state", lambda *_args: False)
    _skip_view_data_actor_projection(monkeypatch, asgi_read_routes)
    selected = asyncio.run(asgi_read_routes.view_data(
        request("surface=albums&artist=Broadcast&root_sidebar=1&category=main_library")))
    followup = json.loads(selected.body)["root_sidebar_followup_endpoint"] if selected.status_code == 200 else None
    sidebar = asyncio.run(asgi_read_routes.view_data(request(followup.split("?", 1)[1]))) if followup else None
    return selected, sidebar


def test_asgi_selected_artist_page_ends_with_the_complete_root_sidebar_after_its_follow_up(monkeypatch):
    """A pending root header doesn't hold the selected gallery, and the sidebar request the page makes next
    answers with the complete root sidebar of the page's own view."""
    selected, sidebar = _selected_page_with_pending_root_header(monkeypatch, lambda: {
        "artist_groups": [{"artist": "Root preview", "albums": []}],
        "artists_sidebar": [{"artist": "Broadcast", "count": 1}, {"artist": "Mono", "count": 2}],
        "artist_count": 2,
        "show_all_artists_sidebar_link": True,
    })

    assert selected.status_code == 200
    payload = json.loads(selected.body)
    assert payload["selected_artist"] == "Broadcast"
    assert payload["artist_groups"] == [{"artist": "Broadcast", "albums": [{"key": "broadcast-tender-buttons"}]}]
    assert sidebar.status_code == 200
    root_sidebar = json.loads(sidebar.body)
    assert root_sidebar["artists_sidebar"] == [{"artist": "Broadcast", "count": 1}, {"artist": "Mono", "count": 2}]
    assert root_sidebar["artist_count"] == 2
    assert root_sidebar["show_all_artists_sidebar_link"] is True


def test_asgi_selected_artist_gallery_never_waits_and_its_sidebar_follow_up_waits_for_the_publication(monkeypatch):
    """Even when no root sidebar can be built yet, the gallery answers at once; the follow-up answers pending
    with the publication revision it missed, which the page waits past (never an error, never a timer)."""
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    def scope_unpublished():
        raise asgi_read_routes.GalleryProjectionPending("Gallery is being prepared.", publication_revision=12)

    selected, sidebar = _selected_page_with_pending_root_header(monkeypatch, scope_unpublished)

    assert selected.status_code == 200
    assert json.loads(selected.body)["artist_groups"][0]["albums"] == [{"key": "broadcast-tender-buttons"}]
    assert sidebar.status_code == 503
    body = json.loads(sidebar.body)
    assert body["code"] == "gallery_projection_pending"
    assert body["publication_revision"] == "12"


def test_asgi_selected_artist_query_context_uses_postgres_browse(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    asgi_app.state.library_state = {
        "albums": ["loaded"],
        "relation_views": {},
    }

    def fake_hydrate_library_state_for_config(library_state, config, _logger=None):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        library_state["relation_views"] = {"artists": ["Broadcast"]}
        hydrate_calls.append(True)
        return True

    def fail_build_view_payload(*args, **kwargs):
        raise AssertionError("Postgres selected artist query-context requests must not fall back to build_view_payload")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("artist") == "Broadcast"
            assert query_params.get("surface") == "albums"
            assert query_params.get("q") == "tender"
            assert query_params.get("omit_sidebar") == "1"
            assert library_state is asgi_app.state.library_state
            return {
                "selected_artist": "Broadcast",
                "query": "tender",
                "artist_groups": [],
                "primary_artist_groups": [{"artist": "Broadcast", "albums": []}],
                "family_artist_groups": [],
                "related_artists": [],
                "artist_family_filters": [],
                "album_count": 1,
                "artist_count": 1,
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "artist": "Broadcast",
            "surface": "albums",
            "q": "tender",
            "omit_sidebar": "1",
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert hydrate_calls == []
    assert payload["selected_artist"] == "Broadcast"
    assert payload["query"] == "tender"
    assert payload["payload_tier"] == "full"
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"


def test_asgi_selected_artist_family_display_uses_postgres_browse(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    asgi_app.state.library_state = {
        "albums": ["loaded"],
        "relation_views": {},
    }

    def fake_hydrate_library_state_for_config(library_state, config, _logger=None):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        hydrate_calls.append(True)
        return True

    def fail_build_view_payload(*args, **kwargs):
        raise AssertionError("Selected-artist family-display requests must not fall back to build_view_payload")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("artist") == "Broadcast"
            assert query_params.get("surface") == "albums"
            assert query_params.get("family_display") == "chronological"
            assert query_params.get("omit_sidebar") == "1"
            assert library_state is asgi_app.state.library_state
            return {
                "selected_artist": "Broadcast",
                "selected_artist_family_display_mode": "chronological",
                "artist_groups": [],
                "primary_artist_groups": [{"artist": "Broadcast", "albums": []}],
                "family_artist_groups": [{"artist": "Trish Keenan", "albums": []}],
                "related_artists": ["Trish Keenan"],
                "artist_family_filters": [],
                "album_count": 1,
                "artist_count": 2,
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "artist": "Broadcast",
            "surface": "albums",
            "family_display": "chronological",
            "omit_sidebar": "1",
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert hydrate_calls == []
    assert payload["selected_artist"] == "Broadcast"
    assert payload["selected_artist_family_display_mode"] == "chronological"
    assert payload["view_data_source"] == "postgres_library_browse"


def test_asgi_selected_artist_related_artist_filter_uses_postgres_browse(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    asgi_app.state.library_state = {
        "albums": ["loaded"],
        "relation_views": {},
    }

    def fake_hydrate_library_state_for_config(library_state, config, _logger=None):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        hydrate_calls.append(True)
        return True

    def fail_build_view_payload(*args, **kwargs):
        raise AssertionError("Selected-artist related-artist requests must not fall back to build_view_payload")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("artist") == "Broadcast"
            assert query_params.get("surface") == "albums"
            assert query_params.getlist("related_artist") == ["James Cargill"]
            assert query_params.get("omit_sidebar") == "1"
            assert library_state is asgi_app.state.library_state
            return {
                "selected_artist": "Broadcast",
                "related_filter_artists": ["James Cargill"],
                "primary_filter_active": False,
                "artist_groups": [{"artist": "James Cargill", "albums": []}],
                "primary_artist_groups": [],
                "family_artist_groups": [{"artist": "James Cargill", "albums": []}],
                "related_artists": ["Trish Keenan", "James Cargill"],
                "artist_family_filters": [],
                "album_count": 1,
                "artist_count": 1,
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "artist": "Broadcast",
            "surface": "albums",
            "related_artist": ["James Cargill"],
            "omit_sidebar": "1",
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert hydrate_calls == []
    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_filter_artists"] == ["James Cargill"]
    assert payload["primary_filter_active"] is False
    assert payload["view_data_source"] == "postgres_library_browse"


def test_asgi_selected_artist_primary_filter_uses_postgres_browse(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    asgi_app.state.library_state = {
        "albums": ["loaded"],
        "relation_views": {},
    }

    def fake_hydrate_library_state_for_config(library_state, config, _logger=None):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        hydrate_calls.append(True)
        return True

    def fail_build_view_payload(*args, **kwargs):
        raise AssertionError("Selected-artist primary-filter requests must not fall back to build_view_payload")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("artist") == "Broadcast"
            assert query_params.get("surface") == "albums"
            assert query_params.get("primary_filter") == "1"
            assert query_params.get("omit_sidebar") == "1"
            assert library_state is asgi_app.state.library_state
            return {
                "selected_artist": "Broadcast",
                "related_filter_artists": [],
                "primary_filter_active": True,
                "artist_groups": [{"artist": "Broadcast", "albums": []}],
                "primary_artist_groups": [{"artist": "Broadcast", "albums": []}],
                "family_artist_groups": [],
                "related_artists": ["Trish Keenan"],
                "artist_family_filters": [],
                "album_count": 1,
                "artist_count": 1,
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "artist": "Broadcast",
            "surface": "albums",
            "primary_filter": "1",
            "omit_sidebar": "1",
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert hydrate_calls == []
    assert payload["selected_artist"] == "Broadcast"
    assert payload["related_filter_artists"] == []
    assert payload["primary_filter_active"] is True
    assert payload["view_data_source"] == "postgres_library_browse"


@pytest.mark.parametrize("loose_track_flags", [{}, {"include_non_album": "1", "include_library_wide_non_album": "1"}])
@pytest.mark.parametrize("query", ["tender", "Hilda: Season 2 (Original Series Soundtrack)", "AC:DC", '"Hilda: Season 2"', "I'm Wide Awake", '"Unknown: Title'])
def test_asgi_album_search_uses_postgres_browse_without_flask_bridge(app, asgi_app, monkeypatch, loose_track_flags, query):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    asgi_app.state.library_state = {
        "albums": ["loaded"],
        "relation_views": {},
    }

    def fake_hydrate_library_state_for_config(library_state, config, _logger=None):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        library_state["relation_views"] = {"artists": ["Broadcast"]}
        library_state["relations_last_built"] = 123.0
        hydrate_calls.append(True)
        return True

    def fail_build_view_payload():
        raise AssertionError("Postgres album search path must not call build_view_payload")

    class FailingBridgeContext:
        def __enter__(self):
            raise AssertionError("Postgres album search path must not enter Flask test_request_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_test_request_context(*_args, **_kwargs):
        return FailingBridgeContext()

    def fail_flask_app(_request):
        raise AssertionError("Postgres album search path must not read config through the Flask bridge")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_search_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("q") == query
            assert query_params.get("surface") == "albums"
            assert query_params.get("gallery_display") == "covers"
            for key, value in loose_track_flags.items():
                assert query_params.get(key) == value
            assert query_params.getlist("category") == ["main_library"]
            assert library_state is asgi_app.state.library_state
            return {
                "query": query,
                "selected_artist": "",
                "artist_groups": [{"artist": "Broadcast", "albums": []}],
                "primary_artist_groups": [{"artist": "Broadcast", "albums": []}],
                "family_artist_groups": [],
                "related_artists": [],
                "artist_family_filters": [],
                "album_count": 1,
                "artist_count": 1,
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", type("FakePsycopg", (), {"connect": lambda self: None})())
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "q": query,
            "surface": "albums",
            "gallery_display": "covers",
            "category": ["main_library"],
            **loose_track_flags,
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert hydrate_calls == []
    assert payload["query"] == query
    assert payload["selected_artist"] == ""
    assert payload["payload_tier"] == "full"
    assert payload["view_data_source"] == "postgres_library_browse"


def test_asgi_search_loose_tracks_prefetch_skips_gallery_search(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as routes

    search_calls = []

    class LooseTracksRepository:
        def __init__(self, config):
            assert config is app.config

        def build_search_payload(self, **kwargs):
            search_calls.append(kwargs)
            return {"view_data_source": "postgres_library_browse"}

        def build_library_loose_tracks_payload(self, *, query_params=None):
            assert query_params.get("q") == "Neal Morse"
            assert query_params.getlist("category") == ["main_library"]
            return {
                "library_non_album_tracks": [{"title": "Search loose track"}],
                "non_album_tracks_deferred": False,
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", LooseTracksRepository)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "q": "Neal Morse",
            "surface": "albums",
            "category": ["main_library"],
            "omit_sidebar": "1",
            "include_non_album": "1",
            "include_library_wide_non_album": "1",
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["library_non_album_tracks"] == [{"title": "Search loose track"}]
    assert payload["inventory_mutation_revision"] == 0
    assert search_calls == []

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "q": "Neal Morse",
            "surface": "albums",
            "payload_tier": "full",
            "omit_sidebar": "1",
            "include_non_album": "1",
            "include_library_wide_non_album": "1",
        },
    )

    assert status == 200
    assert _decode_json(body)["view_data_source"] == "postgres_library_browse"
    assert len(search_calls) == 1


def test_asgi_search_pending_projection_schedules_recovery_and_returns_retryable_response(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as routes
    from music_app.services import gallery_projection_postgres as projection

    scheduled = []

    class PendingRepository:
        def __init__(self, config):
            pass

        def build_search_payload(self, **kwargs):
            raise routes.SearchProjectionPending("not ready")

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", PendingRepository)
    monkeypatch.setattr(projection, "_schedule_gallery_projection_refresh", lambda config: scheduled.append(config))
    status, headers, body = _run_asgi_request(
        asgi_app, "GET", "/view-data", query={"q": "Broadcast", "surface": "albums"},
    )
    assert status == 503
    assert _decode_json(body)["code"] == "search_projection_pending"
    assert headers["retry-after"] == "1"
    assert headers["cache-control"] == "no-store"
    # 6.5 (option 1): a search request never schedules the gallery refresh; its owners do.
    assert scheduled == []


def test_asgi_album_search_all_artists_without_omit_sidebar_uses_postgres_browse(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    asgi_app.state.library_state = {
        "albums": ["loaded"],
        "relation_views": {},
    }

    def fake_hydrate_library_state_for_config(library_state, config, _logger=None):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        library_state["relation_views"] = {"artists": ["Broadcast"]}
        hydrate_calls.append(True)
        return True

    def fail_build_view_payload(*args, **kwargs):
        raise AssertionError("Ordinary Postgres all-artists search requests must not fall back to build_view_payload")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_search_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("q") == "tender"
            assert query_params.get("surface") == "albums"
            assert query_params.get("all_artists") == "1"
            assert query_params.get("omit_sidebar") is None
            assert library_state is asgi_app.state.library_state
            return {
                "query": "tender",
                "selected_artist": "",
                "all_artists_active": True,
                "artist_groups": [{"artist": "Broadcast", "albums": []}],
                "primary_artist_groups": [],
                "family_artist_groups": [],
                "related_artists": [],
                "artist_family_filters": [],
                "artists_sidebar": [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}],
                "album_count": 1,
                "artist_count": 1,
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "q": "tender",
            "surface": "albums",
            "all_artists": "1",
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert hydrate_calls == []
    assert payload["query"] == "tender"
    assert payload["selected_artist"] == ""
    assert payload["all_artists_active"] is True
    assert payload["artists_sidebar"] == [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}]
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"


def test_postgres_browse_library_state_does_not_hydrate_when_postgres_family_lookup_is_unavailable(app, asgi_app, monkeypatch):
    from starlette.requests import Request
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    asgi_app.state.library_state = {}
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"

    def fake_hydrate_cached_library_for_asgi(_request):
        raise AssertionError("Postgres browse state should not hydrate cached relation views during read routing")

    monkeypatch.setattr(asgi_read_routes, "_library_hydration_pending_for_asgi", fake_hydrate_cached_library_for_asgi)

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/view-data",
            "query_string": b"artist=Broadcast&surface=albums&omit_sidebar=1",
            "headers": [],
            "app": asgi_app,
        }
    )

    returned_state = asgi_read_routes._postgres_browse_library_state(request)

    assert hydrate_calls == []
    assert returned_state is asgi_app.state.library_state
    assert returned_state == {}


def test_postgres_album_search_request_allows_search_scoped_all_artists(app, asgi_app, monkeypatch):
    from starlette.requests import Request
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/view-data",
            "query_string": b"q=tender&surface=albums&all_artists=1&omit_sidebar=1",
            "headers": [],
            "app": asgi_app,
        }
    )

    assert asgi_read_routes._is_postgres_album_search_request(request) is True


def test_postgres_album_search_request_allows_the_searched_loose_tracks_request(app, asgi_app, monkeypatch):
    # Owner 2026-11-15: with "dragonland" searched, opening a Custom Collection
    # showed "Unsupported Postgres album-search request shape" and 0 tracks.
    from starlette.requests import Request
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/view-data",
            "query_string": (
                b"surface=albums&q=dragonland&omit_sidebar=1"
                b"&include_non_album=1&include_library_wide_non_album=1"
            ),
            "headers": [],
            "app": asgi_app,
        }
    )

    assert asgi_read_routes._is_postgres_album_search_request(request) is True


def test_postgres_album_search_request_allows_search_scoped_all_artists_without_omit_sidebar(app, asgi_app, monkeypatch):
    from starlette.requests import Request
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/view-data",
            "query_string": b"q=tender&surface=albums&all_artists=1",
            "headers": [],
            "app": asgi_app,
        }
    )

    assert asgi_read_routes._is_postgres_album_search_request(request) is True


def test_postgres_album_search_request_allows_search_preview_tier(app, asgi_app, monkeypatch):
    from starlette.requests import Request
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/view-data",
            "query_string": (
                b"q=Neal+Morse&surface=albums&omit_sidebar=1"
                b"&payload_tier=search_preview"
            ),
            "headers": [],
            "app": asgi_app,
        }
    )

    assert asgi_read_routes._is_postgres_album_search_request(request) is True


def test_postgres_album_search_request_allows_the_loose_track_follow_up(app, asgi_app, monkeypatch):
    from starlette.requests import Request
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/view-data",
            "query_string": (
                "q=%D0%90%D1%80%D0%B8%D1%8F&surface=albums&all_artists=1&omit_sidebar=1"
                "&include_non_album=1&include_library_wide_non_album=1"
            ).encode(),
            "headers": [],
            "app": asgi_app,
        }
    )

    assert asgi_read_routes._is_postgres_album_search_request(request) is True


def test_postgres_album_search_request_allows_a_title_with_a_colon():
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    assert not asgi_read_routes._query_requires_file_backed_search_semantics(
        "Hilda: Season 2 (Original Series Soundtrack)"
    )
    assert asgi_read_routes._query_requires_file_backed_search_semantics("artist:Broadcast")


def test_postgres_album_search_request_allows_full_hydration_tier(app, asgi_app, monkeypatch):
    from starlette.requests import Request
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    request = Request({
        "type": "http", "method": "GET", "path": "/view-data",
        "query_string": b"q=Neal+Morse&surface=albums&omit_sidebar=1&payload_tier=full",
        "headers": [], "app": asgi_app,
    })

    assert asgi_read_routes._is_postgres_album_search_request(request) is True
def test_postgres_selected_artist_request_allows_query_context(app, asgi_app, monkeypatch):
    from starlette.requests import Request
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/view-data",
            "query_string": "q=%D0%90%D1%80%D0%B8%D1%8F&artist=%D0%91%D0%98-2&surface=albums&omit_sidebar=1".encode("ascii"),
            "headers": [],
            "app": asgi_app,
        }
    )

    assert asgi_read_routes._is_postgres_selected_artist_request(request) is True


@pytest.mark.parametrize("payload_tier", ["", "full", "gallery_summary"])
def test_postgres_selected_artist_request_does_not_require_omit_sidebar(app, asgi_app, monkeypatch, payload_tier):
    from starlette.requests import Request
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/view-data",
            "query_string": (
                "artist=Broadcast&surface=albums&include_library_wide_non_album=1"
                f"&payload_tier={payload_tier}"
            ).encode("ascii"),
            "headers": [],
            "app": asgi_app,
        }
    )

    assert asgi_read_routes._is_postgres_selected_artist_request(request) is True


@pytest.mark.parametrize("all_artists", [None, "1"])
def test_asgi_full_root_album_browse_uses_postgres_browse_without_flask_bridge(app, asgi_app, monkeypatch, all_artists):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    payload_tier = "full"

    def fail_hydrate():
        raise AssertionError("Postgres root album browse path must not hydrate the JSON cache")

    def fail_build_view_payload():
        raise AssertionError("Postgres root album browse path must not call build_view_payload")

    class FailingBridgeContext:
        def __enter__(self):
            raise AssertionError("Postgres root album browse path must not enter Flask test_request_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_test_request_context(*_args, **_kwargs):
        return FailingBridgeContext()

    def fail_flask_app(_request):
        raise AssertionError("Postgres root album browse path must not read config through the Flask bridge")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_root_album_browse_payload(self, *, query_params=None):
            assert query_params.get("surface") == "albums"
            assert query_params.get("payload_tier") == payload_tier
            assert query_params.get("gallery_display") == "covers"
            assert query_params.get("gallery_scale_percent") == "120"
            assert query_params.get("omit_sidebar") == "1"
            assert query_params.getlist("category") == ["main_library", "new_arrivals"]
            return {
                "surface": {"active_surface": "albums"},
                "shell_layout": {"active_surface": "albums"},
                "artist_groups": [{"artist": "Broadcast", "albums": []}],
                "primary_artist_groups": [{"artist": "Broadcast", "albums": []}],
                "family_artist_groups": [],
                "related_artists": [],
                "artist_family_filters": [],
                "artists_sidebar": [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}],
                "album_count": 1,
                "artist_count": 1,
                "query": "",
                "selected_artist": "",
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", type("FakePsycopg", (), {"connect": lambda self: None})())
    monkeypatch.setattr("music_app.services.state._HYDRATE_EXECUTOR.submit", fail_hydrate)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "surface": "albums",
            **({"all_artists": all_artists} if all_artists else {}),
            **({"payload_tier": payload_tier} if payload_tier else {}),
            "gallery_display": "covers",
            "gallery_scale_percent": "120",
            "omit_sidebar": "1",
            "category": ["main_library", "new_arrivals"],
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["query"] == ""
    assert payload["selected_artist"] == ""
    assert payload["payload_tier"] == "full"
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"
    assert payload["album_count"] == 1
    assert "connection" not in headers
    assert payload["artist_count"] == 1


@pytest.mark.parametrize(
    "extra_query",
    [
        {},
        {"all_artists": "1"},
        {"gallery_page_size": "50", "omit_sidebar": "1", "include_non_album": "1"},
        {
            "gallery_page_size": "50",
            "omit_sidebar": "1",
            "include_non_album": "1",
            "include_library_wide_non_album": "1",
        },
    ],
)
@pytest.mark.parametrize(
    "include_surface",
    [True, False],
    ids=["explicit-surface", "implicit-albums-surface"],
)
def test_asgi_queryless_root_album_browse_defaults_to_bounded_gallery_page(
    app, asgi_app, monkeypatch, extra_query, include_surface
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_root_album_browse_payload(self, *, query_params=None):
            raise AssertionError("Queryless Home must not build the full root album payload")

        def build_root_startup_preview_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("surface") == ("albums" if include_surface else None)
            assert query_params.get("gallery_page_size") == "50"
            for key, value in extra_query.items():
                assert query_params.get(key) == value
            assert library_state is asgi_app.state.library_state
            return {
                "surface": {"active_surface": "albums"},
                "shell_layout": {"active_surface": "albums"},
                "artist_groups": [{"artist": "Broadcast", "albums": []}],
                "artists_sidebar": [{"artist": "Broadcast", "artist_display": "Broadcast", "count": 1}],
                "album_count": 1,
                "artist_count": 1,
                "query": "",
                "selected_artist": "",
                "all_artists_active": bool(extra_query.get("all_artists")),
                "payload_tier": "gallery_page",
                "gallery_page": {"offset": 0, "has_more": True, "next_cursor": "next"},
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self: None})(),
    )
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            **({"surface": "albums"} if include_surface else {}),
            **extra_query,
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["payload_tier"] == "gallery_page"
    assert payload["gallery_page"]["has_more"] is True


def test_asgi_sidebar_postgres_selection_raises_when_adapter_unavailable(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[str] = []

    def fake_hydrate_library_from_disk(*, ensure_relations=False, validate_cache=False):
        hydrate_calls.append(f"{ensure_relations}:{validate_cache}")
        return False

    def fake_build_view_payload() -> dict[str, object]:
        return {
            "payload_tier": "sidebar",
            "view_data_source": "file_fixture",
            "artists_sidebar": [],
            "album_count": 0,
            "artist_count": 0,
        }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", None)

    def unavailable_library_browse_selection(seam_id, config):
        from music_app.services.persistence_selection import select_runtime_persistence_adapter

        return select_runtime_persistence_adapter(
            seam_id,
            config,
            available_backends={"library_browse": set()},
        )

    monkeypatch.setattr(asgi_read_routes, "select_runtime_persistence_adapter", unavailable_library_browse_selection)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fake_build_view_payload)

    with pytest.raises(
        ValueError,
        match="Postgres runtime persistence adapter is unavailable for library_browse.",
    ):
        _run_asgi_request(
            asgi_app,
            "GET",
            "/view-data",
            query={"payload_tier": "sidebar"},
        )

    assert hydrate_calls == []


def test_asgi_sidebar_postgres_selection_requires_exact_root_sidebar_request(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[str] = []

    def fake_hydrate_library_state_for_config(_library_state, _config, _logger=None):
        hydrate_calls.append("requested")
        return True

    def fake_build_view_payload(**kwargs) -> dict[str, object]:
        query_args = kwargs["query_args"]
        return {
            "payload_tier": "sidebar",
            "selected_artist": query_args.get("artist", ""),
            "view_data_source": "file_fixture",
        }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", type("FakePsycopg", (), {"connect": lambda self: None})())
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fake_build_view_payload)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={"payload_tier": "sidebar", "artist": "Broadcast"},
    )

    assert status == 400
    assert _decode_json(body) == {
        "ok": False,
        "error": "Unsupported Postgres selected-artist browse request shape",
        "error_code": "unsupported_postgres_selected_artist_browse_request",
        "selected_artist": "Broadcast",
    }
    assert hydrate_calls == []


def test_asgi_selected_artist_postgres_selection_rejects_unsupported_browse_requests(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    def fail_hydrate_library_state_for_config(*_args, **_kwargs):
        raise AssertionError("Unsupported Postgres selected-artist browse requests must not hydrate file-backed state")

    def fail_build_view_payload(**_kwargs):
        raise AssertionError("Unsupported Postgres selected-artist browse requests must not fall back to build_view_payload")

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self, *args, **kwargs: None})(),
    )
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fail_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)

    unsupported_queries = [
        {"artist": "Broadcast", "payload_tier": "sidebar"},
        {"artist": "Broadcast", "surface": "albums", "payload_tier": "sidebar"},
        {"artist": "Broadcast", "surface": "albums", "genre": "psych"},
        {"artist": "Broadcast", "surface": "albums", "search": "tender"},
    ]

    for query in unsupported_queries:
        status, _headers, body = _run_asgi_request(
            asgi_app,
            "GET",
            "/view-data",
            query=query,
        )
        assert status == 400
        payload = _decode_json(body)
        assert payload == {
            "ok": False,
            "error": "Unsupported Postgres selected-artist browse request shape",
            "error_code": "unsupported_postgres_selected_artist_browse_request",
            "selected_artist": "Broadcast",
        }


def test_asgi_selected_artist_page_shapes_without_surface_use_postgres_browse(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []

    def fake_hydrate_library_state_for_config(library_state, config, _logger=None):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        hydrate_calls.append(True)
        return True

    def fail_build_view_payload(**_kwargs):
        raise AssertionError("Selected-artist page-shape requests must not hydrate file-backed view payloads")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_selected_artist_payload(self, *, query_params=None, library_state=None):
            assert query_params.get("artist") == "Broadcast"
            assert query_params.get("surface") is None
            assert query_params.get("page_mode") == "info"
            assert query_params.get("family_display") == "chronological"
            assert query_params.get("timeline_at") == "2000-05-01"
            assert query_params.get("client_surface_class") == "tv"
            assert library_state is asgi_app.state.library_state
            return {
                "selected_artist": "Broadcast",
                "page_mode": "info",
                "selected_artist_family_display_mode": "chronological",
                "timeline_at": "2000-05-01",
                "payload_tier": "full",
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(
        "music_app.services.library_browse_postgres.psycopg",
        type("FakePsycopg", (), {"connect": lambda self, *args, **kwargs: None})(),
    )
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/view-data",
        query={
            "artist": "Broadcast",
            "page_mode": "info",
            "family_display": "chronological",
            "timeline_at": "2000-05-01",
            "client_surface_class": "tv",
        },
    )

    assert status == 200
    assert _decode_json(body) == {
        "selected_artist": "Broadcast",
        "page_mode": "info",
        "selected_artist_family_display_mode": "chronological",
        "timeline_at": "2000-05-01",
        "payload_tier": "full",
        "persistence_backend": "postgres",
        "persistence_seam": "library_browse",
        "view_data_source": "postgres_library_browse",
        "inventory_mutation_revision": 0,
    }
    assert hydrate_calls == []


def test_asgi_album_search_postgres_selection_rejects_unsupported_search_requests(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    def fail_hydrate_library_state_for_config(*_args, **_kwargs):
        raise AssertionError("Unsupported Postgres album-search requests must not hydrate file-backed state")

    def fail_build_view_payload(**_kwargs):
        raise AssertionError("Unsupported Postgres album-search requests must not fall back to build_view_payload")

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", type("FakePsycopg", (), {"connect": lambda self: None})())
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fail_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)

    complex_queries = [
        {"q": "tender", "surface": "albums", "related_artist": "United States of America"},
        {"q": "tender", "surface": "albums", "primary_filter": "1"},
        {"q": "tender", "surface": "albums", "payload_tier": "invalid-tier"},
        {"q": "artist:Broadcast", "surface": "albums"},
        {"q": "persons:Mike", "surface": "albums"},
        {"q": 'artist:"Watcher Spirit Composer"', "surface": "albums"},
        {"q": '-persons:"Mike Oldfield"', "surface": "albums"},
        {"q": "album:Hilda", "surface": "albums"},
        {"q": "title:Song", "surface": "albums"},
        {"q": ":loved", "surface": "albums"},
        {"q": 'artist:"unclosed', "surface": "albums"},
        {"q": '"artist:Name', "surface": "albums"},
        {"q": '"-persons:Name', "surface": "albums"},
        {"q": '-"persons:Name', "surface": "albums"},
        {"q": '":loved', "surface": "albums"},
        {"q": '"#loved', "surface": "albums"},
        {"q": "#loved", "surface": "albums"},
        {"q": "%", "surface": "albums"},
        {"q": "_", "surface": "albums"},
        {"q": "tender", "surface": "albums", "genre": "psych"},
    ]

    for query in complex_queries:
        status, _headers, body = _run_asgi_request(
            asgi_app,
            "GET",
            "/view-data",
            query=query,
        )
        assert status == 400
        assert _decode_json(body) == {
            "ok": False,
            "error": "Unsupported Postgres album-search request shape",
            "error_code": "unsupported_postgres_album_search_request",
            "query": "tender" if query["q"] == "tender" else query["q"],
        }


def test_asgi_root_album_browse_postgres_selection_rejects_unsupported_requests(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    def fail_hydrate_library_state_for_config(*_args, **_kwargs):
        raise AssertionError("Unsupported Postgres root album browse requests must not hydrate file-backed state")

    def fail_build_view_payload(**_kwargs):
        raise AssertionError("Unsupported Postgres root album browse requests must not fall back to build_view_payload")

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", type("FakePsycopg", (), {"connect": lambda self: None})())
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fail_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_view_payload", fail_build_view_payload)

    complex_queries = [
        {"surface": "albums", "payload_tier": "invalid"},
        {"surface": "albums", "payload_tier": "preview"},
        {"surface": "albums", "related_artist": "United States of America"},
        {"surface": "albums", "primary_filter": "1"},
        {"surface": "albums", "playlist": "favorites"},
        {"surface": "albums", "genre": "psych"},
    ]

    for query in complex_queries:
        status, _headers, body = _run_asgi_request(
            asgi_app,
            "GET",
            "/view-data",
            query=query,
        )
        assert status == 400
        assert _decode_json(body) == {
            "ok": False,
            "error": "Unsupported Postgres root album browse request shape",
            "error_code": "unsupported_postgres_root_album_browse_request",
        }


def test_asgi_album_details_preserves_statuses_and_client_surface(app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    detail_calls: list[tuple[str, object]] = []

    def fake_hydrate_library_state_for_config(_library_state, _config, _logger=None):
        hydrate_calls.append(True)
        return True

    def fake_build_album_detail_payload(album_key, *, client_surface_class, config, library_state):
        assert config["MUSIC_DIR"] == app.config["MUSIC_DIR"]
        assert library_state is not None
        detail_calls.append((album_key, client_surface_class))
        if album_key == "missing":
            return None
        return {"album_key": album_key, "surface": str(client_surface_class)}

    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(asgi_read_routes, "build_album_detail_payload", fake_build_album_detail_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "file"},
        )(),
    )

    asgi_app = _make_asgi_app()
    missing_key_status, _missing_key_headers, missing_key_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
    )
    missing_album_status, _missing_album_headers, missing_album_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "missing"},
    )
    success_status, _success_headers, success_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "album-1", "client_surface": "tv"},
    )

    assert missing_key_status == 400
    assert _decode_json(missing_key_body) == {"ok": False, "error": "Missing album_key"}
    assert missing_album_status == 404
    assert _decode_json(missing_album_body) == {"ok": False, "error": "Album not found"}
    assert success_status == 200
    assert _decode_json(success_body) == {
        "ok": True,
        "album": {"album_key": "album-1", "surface": "tv"},
    }
    assert hydrate_calls == [True, True]
    assert detail_calls == [("missing", "private_web"), ("album-1", "tv")]


def test_asgi_album_details_uses_postgres_repository_when_library_browse_is_postgres(
    asgi_app,
    app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    postgres_calls: list[tuple[str, object]] = []
    worker_calls: list[object] = []

    async def fake_run_in_threadpool(function, *args, **kwargs):
        worker_calls.append(function)
        return await run_in_threadpool(function, *args, **kwargs)

    def fail_hydrate(*_args, **_kwargs):
        raise AssertionError("Postgres album-details should not hydrate file-backed library state first")

    def fail_build_album_detail_payload(*_args, **_kwargs):
        raise AssertionError("Postgres album-details should not use the file-backed album detail builder")

    class FakeRepository:
        def __init__(self, config):
            assert config["MUSIC_DIR"] == app.config["MUSIC_DIR"]

        def build_album_detail_payload(self, album_key, *, client_surface_class=None):
            postgres_calls.append((album_key, client_surface_class))
            off_loop_calls.append(("read", _off_event_loop()))
            if album_key == "missing::album":
                return None
            return {"key": album_key, "surface": client_surface_class, "detail_loaded": True}

    def _off_event_loop():
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return True
        return False

    def recorded(name, real):
        def call(*args, **kwargs):
            off_loop_calls.append((name, _off_event_loop()))
            return real(*args, **kwargs)
        return call

    off_loop_calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(asgi_read_routes, "_repair_album_detail_cover_identity",
                        recorded("repair", asgi_read_routes._repair_album_detail_cover_identity))
    monkeypatch.setattr(asgi_read_routes, "_project_album_payload_for_request",
                        recorded("project", asgi_read_routes._project_album_payload_for_request))
    monkeypatch.setattr(asgi_read_routes.AlbumIdentityLineageRepository, "resolve",
                        recorded("lineage", asgi_read_routes.AlbumIdentityLineageRepository.resolve))
    monkeypatch.setattr(asgi_read_routes, "build_album_detail_payload", fail_build_album_detail_payload)
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakeRepository)
    monkeypatch.setattr(asgi_read_routes, "run_in_threadpool", fake_run_in_threadpool)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    success_status, _success_headers, success_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "3::to the power of three", "client_surface": "tv"},
    )
    missing_status, _missing_headers, missing_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "missing::album"},
    )

    assert success_status == 200
    assert _decode_json(success_body) == {
        "ok": True,
        "album": {"key": "3::to the power of three", "surface": "tv", "detail_loaded": True},
    }
    assert missing_status == 404
    assert _decode_json(missing_body) == {"ok": False, "error": "Album not found"}
    assert postgres_calls == [("3::to the power of three", "tv"), ("missing::album", "private_web")]
    # The found album: its read, cover repair and request projection (09f184aaf: off the event loop);
    # the missing one: its read and the identity lineage. Each request runs in its one route worker: no further hops.
    assert off_loop_calls == [
        ("read", True), ("repair", True), ("project", True), ("read", True), ("lineage", True),
    ]
    assert worker_calls == []


def test_asgi_album_details_finds_the_playing_album_by_its_track_file(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    resolved: list[set[str]] = []
    built: list[int] = []

    async def fake_run_in_threadpool(function, *args, **kwargs):
        return await run_in_threadpool(function, *args, **kwargs)

    class FakeSnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths: set[str]):
            resolved.append(track_paths)
            return 41 if track_paths == {r"N:\Music\Artist\Album\01.flac"} else None

    class FakeRepository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload_by_id(self, album_id, *, client_surface_class=None):
            built.append(album_id)
            return {"key": "artist::album", "album_id": album_id, "tracks": [{"path": r"N:\Music\Artist\Album\01.flac"}]}

    monkeypatch.setattr(asgi_read_routes, "AlbumCoverCandidateSnapshotRepository", FakeSnapshotRepository)
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakeRepository)
    monkeypatch.setattr(asgi_read_routes, "run_in_threadpool", fake_run_in_threadpool)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type("Selection", (), {"seam_id": seam_id, "effective_backend": "postgres"})(),
    )

    reference = name_track_file(asgi_app, r"N:\Music\Artist\Album\01.flac")
    found_status, _headers, found_body = _run_asgi_request(
        asgi_app, "GET", "/album-details", query={"track_path": r"N:\Music\Artist\Album\01.flac"},
    )
    missing_status, _headers, missing_body = _run_asgi_request(
        asgi_app, "GET", "/album-details", query={"track_path": r"N:\Music\Gone\01.flac"},
    )
    # The player names its track by reference; another library's reference opens nothing.
    foreign = name_track_file(asgi_app, r"N:\Music\Artist\Album\01.flac", library_id=2)
    by_reference_status, _headers, by_reference_body = _run_asgi_request(
        asgi_app, "GET", "/album-details", query={"track": reference},
    )
    foreign_status, _headers, _foreign_body = _run_asgi_request(
        asgi_app, "GET", "/album-details", query={"track": foreign},
    )
    both_status, _headers, _both_body = _run_asgi_request(
        asgi_app, "GET", "/album-details",
        query={"track": reference, "track_path": r"N:\Music\Artist\Album\01.flac"},
    )

    assert found_status == 200
    assert _decode_json(found_body)["album"]["album_id"] == 41
    # The response leaves through the reference boundary: each track also carries its reference.
    assert _decode_json(found_body)["album"]["tracks"][0]["track_id"] == reference
    assert built == [41, 41]
    assert missing_status == 404
    assert _decode_json(missing_body) == {"ok": False, "error": "The playing track's album isn't in the library."}
    assert resolved[0] == {r"N:\Music\Artist\Album\01.flac"}
    assert by_reference_status == 200
    assert _decode_json(by_reference_body)["album"]["album_id"] == 41
    assert foreign_status == 404
    assert both_status == 400


def test_asgi_album_details_unknown_query_parameter_never_falls_back_to_full_hydration(
    asgi_app,
    app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    postgres_calls: list[str] = []

    def fail_hydrate(*_args, **_kwargs):
        raise AssertionError(
            "Unknown album-detail parameters must not select full file-backed hydration"
        )

    def fail_file_backed_detail(*_args, **_kwargs):
        raise AssertionError(
            "Unknown album-detail parameters must not select the file-backed detail builder"
        )

    class FakeRepository:
        def __init__(self, config):
            assert config is app.config

        def build_album_detail_payload(self, album_key, *, client_surface_class=None):
            postgres_calls.append(album_key)
            return {"key": album_key, "source": "postgres_repo"}

    monkeypatch.setattr(asgi_read_routes, "build_album_detail_payload", fail_file_backed_detail)
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakeRepository)
    monkeypatch.setattr(asgi_read_routes, "_repair_album_detail_cover_identity", lambda *_args: None)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "artist::album", "cache_buster": "revision-2"},
    )

    assert status in {200, 400, 422}
    if status == 200:
        assert _decode_json(body) == {
            "ok": True,
            "album": {"key": "artist::album", "source": "postgres_repo"},
        }
        assert postgres_calls == ["artist::album"]
    else:
        assert postgres_calls == []


def test_asgi_album_details_resolves_a_stale_identity_through_shared_lineage(
    asgi_app,
    app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    lineage_calls = []
    detail_calls = []

    async def fake_run_in_threadpool(function, *args, **kwargs):
        return await run_in_threadpool(function, *args, **kwargs)

    class FakeLineageRepository:
        def __init__(self, config):
            assert config["MUSIC_DIR"] == app.config["MUSIC_DIR"]

        def resolve(self, **identity):
            lineage_calls.append(identity)
            return {
                "status": "resolved",
                "album": {
                    "album_id": 92,
                    "album_key": "artist::current",
                    "name": "Current Album",
                    "album_artist": "Artist",
                    "year": 2026,
                },
                "choices": [],
            }

    class FakeBrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload_by_id(self, album_id, *, client_surface_class=None):
            detail_calls.append((album_id, client_surface_class))
            return {"album_id": album_id, "key": "artist::current"}

        def build_album_detail_payload(self, _album_key, *, client_surface_class=None):
            return None

    monkeypatch.setattr(asgi_read_routes, "run_in_threadpool", fake_run_in_threadpool)
    monkeypatch.setattr(
        asgi_read_routes,
        "AlbumIdentityLineageRepository",
        FakeLineageRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakeBrowseRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "_repair_album_detail_cover_identity",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "artist::old", "album_id": "17"},
    )

    assert status == 200
    assert _decode_json(body)["album"] == {
        "album_id": 92,
        "key": "artist::current",
    }
    assert lineage_calls == [{"album_id": 17, "album_key": "artist::old"}]
    assert detail_calls == [(17, "private_web"), (92, "private_web")]


def test_asgi_album_details_accepts_matching_current_id_and_key_before_lineage(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    async def fake_run_in_threadpool(function, *args, **kwargs):
        return await run_in_threadpool(function, *args, **kwargs)

    class FakeBrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload_by_id(self, album_id, *, client_surface_class=None):
            assert (album_id, client_surface_class) == (17, "private_web")
            return {"album_id": 17, "key": "artist::current"}

    class FakeLineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, **_identity):
            raise AssertionError("An exact live album id/key pair must bypass lineage")

    monkeypatch.setattr(asgi_read_routes, "run_in_threadpool", fake_run_in_threadpool)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakeBrowseRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "AlbumIdentityLineageRepository",
        FakeLineageRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "_repair_album_detail_cover_identity",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "artist::current", "album_id": "17"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "album": {"album_id": 17, "key": "artist::current"},
    }


@pytest.mark.parametrize("surviving_identity", ["neither", "id_only", "key_only", "both"])
def test_asgi_album_details_resolves_lineage_first_for_a_known_stale_client_identity(
    asgi_app,
    monkeypatch,
    surviving_identity,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    async def fake_run_in_threadpool(function, *args, **kwargs):
        return await run_in_threadpool(function, *args, **kwargs)

    choices = [
        {
            "album_id": 92,
            "album_key": "artist::left",
            "name": "Left Album",
            "album_artist": "Artist",
            "year": 2026,
        },
        {
            "album_id": 93,
            "album_key": "artist::right",
            "name": "Right Album",
            "album_artist": "Artist",
            "year": 2026,
        },
    ]

    if surviving_identity in {"id_only", "both"}:
        choices[0]["album_id"] = 17
    if surviving_identity in {"key_only", "both"}:
        choices[0]["album_key"] = "artist::current"

    class FakeBrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload_by_id(self, album_id, *, client_surface_class=None):
            if surviving_identity == "both":
                assert album_id == 17
                return {"album_id": 17, "key": "artist::current"}
            raise AssertionError(
                f"Known stale identity {album_id} must resolve lineage before current lookup"
            )

    class FakeLineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, **identity):
            assert identity == {"album_id": 17, "album_key": "artist::current"}
            return {"status": "split", "album": None, "choices": choices}

    monkeypatch.setattr(asgi_read_routes, "run_in_threadpool", fake_run_in_threadpool)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakeBrowseRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "AlbumIdentityLineageRepository",
        FakeLineageRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={
            "album_key": "artist::current",
            "album_id": "17",
            "resolve_lineage": "1",
        },
    )

    if surviving_identity == "both":
        assert status == 200
        assert _decode_json(body) == {
            "ok": True,
            "album": {"album_id": 17, "key": "artist::current"},
        }
        return
    assert status == 409
    assert _decode_json(body) == {
        "ok": False,
        "error": "This album was split—choose the current release",
        "resolution_kind": "album_split",
        "current_releases": choices,
    }


def test_asgi_album_details_uses_valid_key_when_numeric_id_is_stale(
    asgi_app,
    app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    detail_calls = []

    async def fake_run_in_threadpool(function, *args, **kwargs):
        return await run_in_threadpool(function, *args, **kwargs)

    class FakeBrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload_by_id(self, album_id, *, client_surface_class=None):
            detail_calls.append(("id", album_id, client_surface_class))
            return {"album_id": album_id, "key": "other::album"}

        def build_album_detail_payload(self, album_key, *, client_surface_class=None):
            detail_calls.append(("key", album_key, client_surface_class))
            return {"album_id": 402, "key": album_key}

    class FakeLineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, **_identity):
            raise AssertionError("A valid current album key must bypass stale-id lineage")

    monkeypatch.setattr(asgi_read_routes, "run_in_threadpool", fake_run_in_threadpool)
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakeBrowseRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "AlbumIdentityLineageRepository",
        FakeLineageRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "_repair_album_detail_cover_identity",
        lambda *_args: None,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "artist::current", "album_id": "401"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "album": {"album_id": 402, "key": "artist::current"},
    }
    assert detail_calls == [
        ("id", 401, "private_web"),
        ("key", "artist::current", "private_web"),
    ]


@pytest.mark.parametrize(
    "query",
    [
        {"album_key": "artist::old", "album_id": "17"},
        {"album_key": "artist::old"},
    ],
    ids=["card-with-id", "key-only"],
)
def test_asgi_album_details_never_offers_the_split_chooser_without_lineage_request(
    asgi_app,
    monkeypatch,
    query,
):
    """Gallery opens show both split results as cards, so only a notification asks."""
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    async def fake_run_in_threadpool(function, *args, **kwargs):
        return await run_in_threadpool(function, *args, **kwargs)

    choices = [
        {
            "album_id": 92,
            "album_key": "artist::left",
            "name": "Left Album",
            "album_artist": "Artist",
            "year": 2026,
        },
        {
            "album_id": 93,
            "album_key": "artist::right",
            "name": "Right Album",
            "album_artist": "Artist",
            "year": 2026,
        },
    ]

    class FakeLineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, **_identity):
            return {"status": "split", "album": None, "choices": choices}

    class FakeBrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload_by_id(self, album_id, *, client_surface_class=None):
            assert (album_id, client_surface_class) == (17, "private_web")
            return None

        def build_album_detail_payload(self, album_key, *, client_surface_class=None):
            assert (album_key, client_surface_class) == ("artist::old", "private_web")
            return None

    monkeypatch.setattr(asgi_read_routes, "run_in_threadpool", fake_run_in_threadpool)
    monkeypatch.setattr(
        asgi_read_routes,
        "AlbumIdentityLineageRepository",
        FakeLineageRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakeBrowseRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query=query,
    )

    assert status == 404
    assert _decode_json(body) == {"ok": False, "error": "Album not found"}


def test_asgi_album_details_uses_transient_runtime_album_during_active_scan(
    asgi_app,
    app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    transient_album = {"key": "partial-album", "title": "Partial Album"}
    preview_browse_snapshot = {
        "file_cache": {"partial.mp3": {"album": "Partial Album"}},
        "albums": [transient_album],
        "separate_release_keys": set(),
    }
    preview_publication_state = {
        "file_cache": {"unsafe.mp3": {}},
        "albums": [{"key": "unsafe-publication-album"}],
        "separate_release_keys": {"unsafe-release"},
    }
    asgi_app.state.library_state = {
        **app.library_state,
        "scan_in_progress": True,
        "scan_generation": 7,
        "albums": [],
        "active_scan_preview_state": {
            "scan_generation": 7,
            "publication_state": preview_publication_state,
            "browse_snapshot": preview_browse_snapshot,
        },
    }
    runtime_calls: list[tuple[str, object]] = []

    class FailPostgresBrowseRepository:
        def __init__(self, *_args, **_kwargs):
            raise AssertionError("Active-scan album details must use the transient runtime album")

    def fail_hydrate(*_args, **_kwargs):
        raise AssertionError("Active-scan album details must not hydrate durable library state")

    def fake_build_album_detail_payload(album_key, *, client_surface_class, config, library_state):
        assert config is app.config
        assert library_state is not asgi_app.state.library_state
        assert library_state["albums"] is preview_browse_snapshot["albums"]
        assert library_state["scan_in_progress"] is True
        runtime_calls.append((album_key, client_surface_class))
        return {"key": album_key, "surface": client_surface_class, "source": "transient_runtime"}

    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FailPostgresBrowseRepository)
    monkeypatch.setattr("music_app.services.state._HYDRATE_EXECUTOR.submit", fail_hydrate)
    monkeypatch.setattr(asgi_read_routes, "build_album_detail_payload", fake_build_album_detail_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "partial-album", "client_surface": "tv"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "album": {"key": "partial-album", "surface": "tv", "source": "transient_runtime"},
    }
    assert runtime_calls == [("partial-album", "tv")]


def test_asgi_active_scan_album_details_prefers_postgres_for_existing_committed_album(
    asgi_app,
    app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    committed_album = {
        "key": "committed-album",
        "artist": "Broadcast",
        "title": "Tender Buttons",
    }
    preview_browse_snapshot = {
        "file_cache": {"preview.mp3": {"album": "Tender Buttons"}},
        "albums": [
            {
                "key": "committed-album",
                "artist": "Broadcast",
                "title": "Uncommitted Preview Title",
            },
        ],
        "separate_release_keys": set(),
    }
    asgi_app.state.library_state = {
        **app.library_state,
        "scan_in_progress": True,
        "scan_generation": 12,
        "albums": [committed_album],
        "active_scan_preview_state": {
            "scan_generation": 12,
            "publication_state": {
                "file_cache": {},
                "albums": [{"key": "uncommitted-publication-album"}],
                "separate_release_keys": set(),
            },
            "browse_snapshot": preview_browse_snapshot,
        },
    }
    postgres_calls: list[tuple[str, object]] = []

    def fail_hydrate(*_args, **_kwargs):
        raise AssertionError(
            "Existing committed album details must not hydrate file-backed state during a scan"
        )

    def fail_build_album_detail_payload(*_args, **_kwargs):
        raise AssertionError(
            "Existing committed album details must not build the transient preview album"
        )

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config is app.config

        def build_album_detail_payload(self, album_key, *, client_surface_class=None):
            postgres_calls.append((album_key, client_surface_class))
            return {
                "key": album_key,
                "surface": client_surface_class,
                "source": "postgres_repo",
            }

    monkeypatch.setattr(
        asgi_read_routes,
        "build_album_detail_payload",
        fail_build_album_detail_payload,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "committed-album", "client_surface": "tv"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "album": {
            "key": "committed-album",
            "surface": "tv",
            "source": "postgres_repo",
        },
    }
    assert postgres_calls == [("committed-album", "tv")]


def test_asgi_album_details_overlays_app_rating_on_transient_scan_payload(
    asgi_app,
    app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from music_app.services.listen_through import default_album_preference_overlay

    preview_browse_snapshot = {
        "file_cache": {"rated.mp3": {"album": "Rated Album"}},
        "albums": [{"key": "rated-album", "album_rating": 9}],
        "separate_release_keys": set(),
    }
    preview_publication_state = {
        "file_cache": {"unsafe.mp3": {}},
        "albums": [{"key": "unsafe-publication-album"}],
        "separate_release_keys": {"unsafe-release"},
    }
    asgi_app.state.library_state = {
        **app.library_state,
        "scan_in_progress": True,
        "scan_generation": 8,
        "albums": [],
        "active_scan_preview_state": {
            "scan_generation": 8,
            "publication_state": preview_publication_state,
            "browse_snapshot": preview_browse_snapshot,
        },
    }
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
        "postgresql://album_haven_app@localhost/pytest_album_ratings_e2e"
    )
    rating_loads: list[list[object]] = []

    class FakePostgresAlbumRatingsService:
        def __init__(self, config):
            assert config is app.config

        def load_album_ratings(self, album_keys):
            rating_loads.append(list(album_keys))
            return {
                "rated-album": {
                    "rating": 5,
                    "provenance": "explicit_import",
                }
            }

    def fake_build_album_detail_payload(
        album_key,
        *,
        client_surface_class,
        config,
        library_state,
    ):
        assert album_key == "rated-album"
        assert client_surface_class == "tv"
        assert config is app.config
        assert library_state is not asgi_app.state.library_state
        assert library_state["albums"] is preview_browse_snapshot["albums"]
        return {
            "key": album_key,
            "album_rating": 9,
            "tag_album_rating": 9,
            "tag_album_rating_source": "file_tag",
            "album_preference": default_album_preference_overlay(),
            "gallery_list_block": {
                "summary": {
                    "album_preference": default_album_preference_overlay(),
                }
            },
        }

    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresAlbumRatingsService",
        FakePostgresAlbumRatingsService,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "build_album_detail_payload",
        fake_build_album_detail_payload,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "rated-album", "client_surface": "tv"},
    )

    assert status == 200
    album_payload = _decode_json(body)["album"]
    assert album_payload["album_preference"]["rating"] == 5
    assert album_payload["album_preference"]["provenance"] == "explicit_import"
    assert album_payload["album_preference"]["can_edit"] is True
    summary_preference = album_payload["gallery_list_block"]["summary"]["album_preference"]
    assert summary_preference["rating"] == 5
    assert summary_preference["provenance"] == "explicit_import"
    assert summary_preference["can_edit"] is True
    assert album_payload["tag_album_rating"] == 9
    assert album_payload["tag_album_rating_source"] == "file_tag"
    assert rating_loads == [["rated-album"]]


def test_asgi_album_details_uses_postgres_repository_for_regular_album_keys_without_separator(
    asgi_app,
    app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    postgres_calls: list[tuple[str, object]] = []
    app.library_state["albums"] = [{"key": "album-1"}]

    def fail_hydrate(*_args, **_kwargs):
        raise AssertionError("Postgres album-details must not hydrate file-backed state for regular album keys")

    def fail_build_album_detail_payload(*_args, **_kwargs):
        raise AssertionError("Postgres album-details must not use the file-backed album detail builder for regular album keys")

    class FakeRepository:
        def __init__(self, config):
            assert config is app.config

        def build_album_detail_payload(self, album_key, *, client_surface_class=None):
            postgres_calls.append((album_key, client_surface_class))
            return {"key": album_key, "surface": client_surface_class, "source": "postgres_repo"}

    monkeypatch.setattr(asgi_read_routes, "build_album_detail_payload", fail_build_album_detail_payload)
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakeRepository)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "album-1", "client_surface": "tv"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "album": {"key": "album-1", "surface": "tv", "source": "postgres_repo"},
    }
    assert postgres_calls == [("album-1", "tv")]


def test_asgi_album_details_postgres_selection_rejects_non_album_requests(
    asgi_app,
    app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    app.library_state["albums"] = [
        {"key": "non-album::mono::type::non-album rarity::"},
    ]

    def fail_hydrate(*_args, **_kwargs):
        raise AssertionError("Postgres non-album modal requests must not hydrate file-backed state")

    def fail_build_album_detail_payload(*_args, **_kwargs):
        raise AssertionError("Postgres non-album modal requests must not use the file-backed album detail builder")

    class FakeRepository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload(self, *_args, **_kwargs):
            raise AssertionError("Non-album album-details requests must not use the Postgres detail repository")

    monkeypatch.setattr(asgi_read_routes, "build_album_detail_payload", fail_build_album_detail_payload)
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakeRepository)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "postgres"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "non-album::mono::type::non-album rarity::", "client_surface": "tv"},
    )

    assert status == 404
    assert _decode_json(body) == {
        "ok": False,
        "error": "Album not found",
        "error_code": "unsupported_postgres_non_album_modal_request",
        "album_key": "non-album::mono::type::non-album rarity::",
    }


def test_asgi_album_details_uses_query_inputs_without_flask_bridge(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    hydrate_calls: list[bool] = []
    detail_calls: list[tuple[str, object]] = []

    def fail_flask_app(_request):
        raise AssertionError("ASGI album-details route must not enter the Flask bridge")

    def fail_test_request_context(*_args, **_kwargs):
        raise AssertionError("ASGI album-details route must not enter Flask test_request_context")

    def fake_build_album_detail_payload(album_key, *, client_surface_class, config, library_state):
        assert config["MUSIC_DIR"] == app.config["MUSIC_DIR"]
        assert library_state is not None
        detail_calls.append((album_key, client_surface_class))
        return {"album_key": album_key, "surface": client_surface_class}

    def fake_hydrate_library_state_for_config(library_state, config, _logger=None):
        assert library_state is asgi_app.state.library_state
        assert config is app.config
        hydrate_calls.append(True)
        return True

    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(asgi_read_routes, "request_library_hydration_for_state", fake_hydrate_library_state_for_config)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "compat"},
        )(),
    )
    monkeypatch.setattr(asgi_read_routes, "build_album_detail_payload", fake_build_album_detail_payload)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "file"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "album-1", "client_surface": "tv"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "album": {"album_key": "album-1", "surface": "tv"},
    }
    assert hydrate_calls == [True]
    assert detail_calls == [("album-1", "tv")]


def test_asgi_album_details_invokes_track_overlay_seams_without_flask_bridge(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from music_app.services import album_details as album_detail_service
    from music_app.services.track_stats import normalize_track_ref

    track_ref = str((Path(app.config["MUSIC_DIR"]) / "Artist One" / "Album One" / "01 Track.flac").resolve())
    normalized_track_ref = normalize_track_ref(track_ref)
    app.library_state["albums"] = [
        SimpleNamespace(
            key="album-1",
            name="Album One",
            album_artist="Artist One",
            artists=["Artist One"],
            cover_path=None,
            local_cover_width=None,
            local_cover_height=None,
            remote_cover_url=None,
            remote_cover_thumbnail_url=None,
            remote_cover_source=None,
            remote_cover_source_label=None,
            remote_cover_album_url=None,
            remote_cover_width=None,
            remote_cover_height=None,
            year=2001,
            release_date="2001-01-01",
            edition="",
            album_rating=8,
            total_duration_seconds=245,
            tracks=[
                SimpleNamespace(
                    path=track_ref,
                    title="Track One",
                    track_number=1,
                    disc_number=1,
                    disc_number_raw="1",
                    artist="Artist One",
                    album="Album One",
                    album_artist="Artist One",
                    year=2001,
                    release_date="2001-01-01",
                    edition="",
                    album_rating=8,
                    exception_type=None,
                    cover_path=None,
                    local_cover_width=None,
                    local_cover_height=None,
                    remote_cover_url=None,
                    remote_cover_thumbnail_url=None,
                    remote_cover_source=None,
                    remote_cover_source_label=None,
                    remote_cover_album_url=None,
                    remote_cover_width=None,
                    remote_cover_height=None,
                    duration_seconds=245,
                    library_root_id=None,
                    library_root_category=None,
                    root_provenance=None,
                )
            ],
            is_compilation=False,
            library_root_id=None,
            library_root_category=None,
            root_provenance=None,
        ),
    ]
    app.library_state["file_cache"] = {}
    app.library_state["scan_in_progress"] = False

    scrobble_calls: list[list[object]] = []
    preference_calls: list[tuple[object, list[object]]] = []

    def fail_flask_app(_request):
        raise AssertionError("ASGI album-details route must not enter the Flask bridge")

    def fail_test_request_context(*_args, **_kwargs):
        raise AssertionError("ASGI album-details route must not enter Flask test_request_context")

    def fake_scrobble_lookup(config, track_refs):
        assert config["MUSIC_DIR"] == app.config["MUSIC_DIR"]
        scrobble_calls.append(list(track_refs))
        return {normalized_track_ref: 7}

    def fake_track_preference_lookup(config, *, client_surface_class=None, track_refs=None):
        assert config["MUSIC_DIR"] == app.config["MUSIC_DIR"]
        preference_calls.append((client_surface_class, list(track_refs or [])))
        return {
            normalized_track_ref: {
                "rating": 5,
                "love_tier": "obsessed",
                "allowed_actions": {
                    "client_surface_class": client_surface_class,
                    "can_rate": True,
                    "can_set_love_tier": True,
                },
            },
        }

    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(album_detail_service, "build_scrobbled_play_count_lookup", fake_scrobble_lookup)
    monkeypatch.setattr(album_detail_service, "build_track_preference_overlay_lookup", fake_track_preference_lookup)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "file"},
        )(),
    )

    original_module_class = album_detail_service.__class__

    class GuardedAlbumDetailModule(ModuleType):
        def __setattr__(self, name, value):
            if name in {"current_app", "has_app_context"}:
                raise AssertionError(
                    "ASGI album-details must pass explicit config/state instead of patching service globals"
                )
            super().__setattr__(name, value)

    album_detail_service.__class__ = GuardedAlbumDetailModule
    try:
        status, _headers, body = _run_asgi_request(
            asgi_app,
            "GET",
            "/album-details",
            query={"album_key": "album-1", "client_surface": "tv"},
        )
    finally:
        album_detail_service.__class__ = original_module_class

    payload = _decode_json(body)
    assert status == 200
    assert scrobble_calls == [[track_ref]]
    assert preference_calls == [("tv", [track_ref])]
    assert payload["album"]["track_rows"][0]["track_stats"]["scrobble_count"] == 7
    assert payload["album"]["track_rows"][0]["track_preference"] == {
        "rating": 5,
        "love_tier": "obsessed",
        "allowed_actions": {
            "client_surface_class": "tv",
            "can_rate": True,
            "can_set_love_tier": True,
        },
    }


def test_asgi_album_details_preserves_album_setup_and_viewer_opinions_without_flask_bridge(app, asgi_app, monkeypatch):
    from music_app.models.library import Album, Track
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from music_app.services import album_details as album_detail_service
    from music_app.services import library as library_service

    track_path = Path(app.config["MUSIC_DIR"]) / "Artist One" / "Album One" / "01 Track.flac"
    track = Track(
        path=track_path,
        title="Track One",
        track_number=1,
        disc_number=1,
        disc_number_raw="1",
        artist="Artist One",
        album="Album One",
        album_artist="Artist One",
        year=2001,
        release_date="2001-01-01",
        album_rating=8,
        duration_seconds=245,
    )
    track.track_popularity = {
        "scrobble_count": 42,
        "listener_count": 12,
        "loved_count": 3,
        "match_key": "artist one::track one",
        "match_coverage_state": "exact",
        "metric_availability": {
            "scrobbles": True,
            "listeners": True,
            "loved": True,
        },
        "freshness_state": "fresh",
    }
    album = Album(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        tracks=[track],
        artists=["Artist One"],
        year=2001,
        release_date="2001-01-01",
        album_rating=8,
        total_duration_seconds=245,
    )
    album.crowd_opinion = {
        "blended_score_10": 8.4,
        "display_stars": 4.2,
        "source_count_used": 2,
        "source_count_total": 3,
        "freshness_state": "fresh",
    }
    album.friends_opinion = {
        "average_rating": 9,
        "rating_count": 4,
        "freshness_state": "fresh",
    }
    album.album_popularity = {
        "scrobble_count": 120,
        "listener_count": 34,
        "matched_track_count": 1,
        "total_track_count": 1,
        "available_sort_metrics": ["scrobbles", "listeners"],
        "freshness_state": "fresh",
    }

    asgi_config = {
        **app.config,
        "ASGI_CONFIG_MARKER": "explicit-album-details-config",
    }
    asgi_library_state = {
        **app.library_state,
        "albums": [album],
        "file_cache": {},
        "scan_in_progress": False,
        "viewer_opinion_preferences": {
            "show_crowd_opinion": True,
            "show_friends_opinions": True,
        },
    }
    app.library_state["viewer_opinion_preferences"] = {
        "show_crowd_opinion": False,
        "show_friends_opinions": False,
    }
    asgi_app.state.config = asgi_config
    asgi_app.state.library_state = asgi_library_state

    def fail_flask_app(_request):
        raise AssertionError("ASGI album-details route must not enter the Flask bridge")

    def fail_test_request_context(*_args, **_kwargs):
        raise AssertionError("ASGI album-details route must not enter Flask test_request_context")

    def fake_move_availability(album_arg, config):
        assert album_arg is album
        assert config["ASGI_CONFIG_MARKER"] == "explicit-album-details-config"
        return {
            "is_available": True,
            "source": "asgi-explicit-config",
        }

    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(album_detail_service, "build_scrobbled_play_count_lookup", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(album_detail_service, "build_track_preference_overlay_lookup", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(library_service, "build_move_availability_payload", fake_move_availability)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "file"},
        )(),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "album-1"},
    )

    payload = _decode_json(body)
    assert status == 200
    album_payload = payload["album"]
    assert album_payload["move_availability"] == {
        "is_available": True,
        "source": "asgi-explicit-config",
    }
    assert album_payload["crowd_opinion"]["is_visible"] is True
    assert album_payload["crowd_opinion"]["blended_score_10"] == 8.4
    assert album_payload["friends_opinion"]["is_visible"] is True
    assert album_payload["friends_opinion"]["average_rating"] == 9
    assert album_payload["album_popularity"]["is_visible"] is True
    assert album_payload["album_popularity"]["scrobble_count"] == 120
    assert album_payload["track_rows"][0]["track_popularity"]["is_visible"] is True
    assert album_payload["track_rows"][0]["track_popularity"]["scrobble_count"] == 42
    assert album_payload["gallery_list_block"]["summary"]["album_popularity"]["is_visible"] is True


def test_asgi_utility_read_routes_preserve_payloads_statuses_and_problematic_fallback_without_flask_bridge(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    loops_path = Path(app.config["DATA_DIR"]) / "loops" / "loops.json"
    loops_path.parent.mkdir(parents=True, exist_ok=True)
    loops_path.write_text(
        json.dumps({"loops": [{"id": "loop-1", "name": "Intro loop"}]}),
        encoding="utf-8",
    )
    asgi_config = {
        **app.config,
        "ASGI_CONFIG_MARKER": "explicit-problematic-fallback-config",
    }
    asgi_library_state = {
        **app.library_state,
        "albums": [{"key": "from-asgi-state"}],
        "file_cache": {"from-asgi-state": {"path": "from-asgi-state"}},
    }
    asgi_logger = SimpleNamespace(name="problematic-fallback-logger")
    asgi_app.state.config = asgi_config
    asgi_app.state.library_state = asgi_library_state
    asgi_app.state.logger = asgi_logger
    asgi_app.state.library_watch_health_service = SimpleNamespace(
        load_problems=lambda: [],
    )

    detail_calls: list[str] = []
    fallback_calls: list[tuple[str, dict[str, object], dict[str, object], object]] = []

    def fail_flask_app(_request):
        raise AssertionError("ASGI problematic-files fallback must not read through the Flask bridge")

    def fail_test_request_context(*_args, **_kwargs):
        raise AssertionError("ASGI problematic-files fallback must not enter Flask test_request_context")

    def fake_build_problematic_albums_payload(
        *,
        config=None,
        library_state=None,
        logger=None,
    ) -> dict[str, object]:
        fallback_calls.append(("list", config, library_state, logger))
        return {
            "count": 1,
            "context_music_dir": str(config["MUSIC_DIR"]),
            "state_album_count": len(library_state["albums"]),
            "logger_name": logger.name,
        }

    def fake_build_problematic_album_detail_payload(
        album_key: str,
        *,
        config=None,
        library_state=None,
        logger=None,
    ) -> dict[str, object] | None:
        detail_calls.append(album_key)
        fallback_calls.append((album_key, config, library_state, logger))
        if album_key == "missing":
            return None
        return {
            "key": album_key,
            "config_marker": config["ASGI_CONFIG_MARKER"],
            "state_album_count": len(library_state["albums"]),
            "logger_name": logger.name,
            "detail_loaded": True,
        }

    monkeypatch.setattr(
        asgi_read_routes,
        "build_problematic_albums_payload",
        fake_build_problematic_albums_payload,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "build_problematic_album_detail_payload",
        fake_build_problematic_album_detail_payload,
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "load_loops",
        lambda config, **_scope: [{"id": "loop-1", "name": "Intro loop"}],
    )
    monkeypatch.setattr(
        asgi_read_routes,
        "load_log_history_snapshot",
        lambda config, **_scope: {
            "items": [{"id": "entry-1", "message": "Refresh started"}],
            "revision": "test-process:4",
        },
    )
    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: type(
            "Selection",
            (),
            {"seam_id": seam_id, "effective_backend": "unavailable"},
        )(),
    )

    list_status, _list_headers, list_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files",
    )
    path_detail_status, _path_detail_headers, path_detail_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files/artist/album",
    )
    query_detail_status, _query_detail_headers, query_detail_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files/detail",
        query={"album_key": "query-album"},
    )
    missing_key_status, _missing_key_headers, missing_key_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files/detail",
    )
    missing_album_status, _missing_album_headers, missing_album_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files/missing",
    )
    loops_status, _loops_headers, loops_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/loops",
    )
    log_status, log_headers, log_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/log-history",
    )

    assert list_status == 200
    assert _decode_json(list_body) == {
        "count": 1,
        "context_music_dir": str(asgi_config["MUSIC_DIR"]),
        "state_album_count": 1,
        "logger_name": "problematic-fallback-logger",
        "watcher_health": {"state": "healthy", "problems": []},
        "operational_items": [],
        "operational_count": 0,
    }
    assert path_detail_status == 200
    assert _decode_json(path_detail_body) == {
        "key": "artist/album",
        "config_marker": "explicit-problematic-fallback-config",
        "state_album_count": 1,
        "logger_name": "problematic-fallback-logger",
        "detail_loaded": True,
    }
    assert query_detail_status == 200
    assert _decode_json(query_detail_body) == {
        "key": "query-album",
        "config_marker": "explicit-problematic-fallback-config",
        "state_album_count": 1,
        "logger_name": "problematic-fallback-logger",
        "detail_loaded": True,
    }
    assert missing_key_status == 400
    assert _decode_json(missing_key_body) == {"ok": False, "error": "Missing album_key."}
    assert missing_album_status == 404
    assert _decode_json(missing_album_body) == {
        "ok": False,
        "error": "Problematic album not found.",
    }
    assert loops_status == 200
    assert _decode_json(loops_body) == {
        "ok": True,
        "loops": [{"id": "loop-1", "name": "Intro loop", "cover_url": ""}],
        "allowed_actions": {
            "library.loops.read": True,
            "library.loops.create": True,
            "library.loops.delete": True,
            "library.loops.reorder": True,
        },
    }
    assert log_status == 200
    assert _decode_json(log_body) == {
        "ok": True,
        "items": [{"id": "entry-1", "message": "Refresh started"}],
        "revision": "test-process:4",
        "allowed_actions": {"library.logs.read": True, "library.logs.export": True, "library.relations.retry": True},
    }
    assert log_headers["cache-control"] == "no-store"
    assert detail_calls == ["artist/album", "query-album", "missing"]
    assert fallback_calls == [
        ("list", asgi_config, asgi_library_state, asgi_logger),
        ("artist/album", asgi_config, asgi_library_state, asgi_logger),
        ("query-album", asgi_config, asgi_library_state, asgi_logger),
        ("missing", asgi_config, asgi_library_state, asgi_logger),
    ]


def test_asgi_loops_and_log_history_use_asgi_config_without_flask_bridge(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    def fail_flask_app(_request):
        raise AssertionError("ASGI utility metadata routes must not read config through the Flask bridge")

    seen_config_markers: list[str] = []

    def fake_load_loops(config, **_scope):
        seen_config_markers.append(str(config["ASGI_CONFIG_MARKER"]))
        return [{"id": "loop-1", "name": "Intro loop"}]

    def fake_load_log_history_snapshot(config, **_scope):
        seen_config_markers.append(str(config["ASGI_CONFIG_MARKER"]))
        return {
            "items": [{"id": "entry-1", "message": "Refresh started"}],
            "revision": "test-process:4",
        }

    app.config["ASGI_CONFIG_MARKER"] = "from-request-app-state"
    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(asgi_read_routes, "load_loops", fake_load_loops)
    monkeypatch.setattr(
        asgi_read_routes,
        "load_log_history_snapshot",
        fake_load_log_history_snapshot,
    )

    loops_status, _loops_headers, loops_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/loops",
    )
    log_status, log_headers, log_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/log-history",
    )

    assert loops_status == 200
    assert _decode_json(loops_body) == {
        "ok": True,
        "loops": [{"id": "loop-1", "name": "Intro loop", "cover_url": ""}],
        "allowed_actions": {
            "library.loops.read": True,
            "library.loops.create": True,
            "library.loops.delete": True,
            "library.loops.reorder": True,
        },
    }
    assert log_status == 200
    assert _decode_json(log_body) == {
        "ok": True,
        "items": [{"id": "entry-1", "message": "Refresh started"}],
        "revision": "test-process:4",
        "allowed_actions": {"library.logs.read": True, "library.logs.export": True, "library.relations.retry": True},
    }
    assert log_headers["cache-control"] == "no-store"
    assert seen_config_markers == ["from-request-app-state", "from-request-app-state"]


def test_asgi_log_history_returns_non_cacheable_empty_transient_snapshot(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    assert not hasattr(asgi_read_routes, "_flask_app")
    monkeypatch.setattr(
        asgi_read_routes,
        "load_log_history_snapshot",
        lambda _config, **_scope: {"items": [], "revision": "test-process:0"},
    )

    status, headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/log-history",
    )

    assert status == 200
    assert headers["cache-control"] == "no-store"
    assert _decode_json(body) == {
        "ok": True, "items": [], "revision": "test-process:0",
        "allowed_actions": {"library.logs.read": True, "library.logs.export": True, "library.relations.retry": True},
    }


def test_asgi_bounded_problematic_files_page_does_not_wait_for_artist_attention(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class FakePostgresRepository:
        def __init__(self, _config):
            pass

        def build_problematic_files_page(self, *, limit, cursor="", reasons=(), musicbrainz_owner=False):
            assert limit == 50
            assert cursor == "page-2"
            return {
                "count": 1,
                "items": [{"key": "bounded-album", "detail_loaded": False}],
                "complete": False,
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresRepository)
    monkeypatch.setattr(
        asgi_read_routes,
        "load_problematic_artist_items",
        lambda _request: (_ for _ in ()).throw(
            AssertionError("the bounded first page must not wait for artist attention")
        ),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files",
        query={"limit": "50", "cursor": "page-2"},
    )

    assert status == 200
    payload = _decode_json(body)
    assert [item["key"] for item in payload["items"]] == ["bounded-album"]


def test_asgi_problematic_files_page_logs_each_phase_once(app, asgi_app, monkeypatch, caplog):
    """Owner, 2026-12-09 ("PF is still seconds"): the sandbox log named no phase of the page, so the slow one
    could not be found. Each page logs its phases once, the repository's own (index refresh with any inline
    evaluation, page read, first detail) included."""
    import logging

    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class FakePostgresRepository:
        def __init__(self, _config):
            self.last_problematic_page_phase_ms = {}

        def build_problematic_files_page(self, *, limit, cursor="", reasons=(), musicbrainz_owner=False):
            self.last_problematic_page_phase_ms = {"index_refresh": 1.0, "read": 2.0, "initial_detail": 3.0}
            return {"count": 1, "items": [{"key": "album", "detail_loaded": False}], "complete": False}

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresRepository)
    monkeypatch.setattr(asgi_read_routes, "load_problematic_artist_items", lambda _request: [])

    with caplog.at_level(logging.INFO, logger=asgi_read_routes.__name__):
        status, _headers, _body = _run_asgi_request(
            asgi_app, "GET", "/utilities/problematic-files", query={"limit": "50"},
        )

    assert status == 200
    lines = [record.getMessage() for record in caplog.records if "Problematic Files page prepared" in record.getMessage()]
    assert len(lines) == 1
    logged = json.loads(lines[0].split("prepared ", 1)[1])
    assert logged["limit"] == 50 and logged["first_page"] is True and logged["item_count"] == 1
    assert set(logged["phase_ms"]) == {
        "page", "project", "artists", "health_and_encode",
        "page_index_refresh", "page_read", "page_initial_detail",
    }
    assert logged["phase_ms"]["page_initial_detail"] == 3.0


def test_asgi_bounded_first_problematic_files_page_carries_the_first_artist_page(
    app,
    asgi_app,
    monkeypatch,
):
    """FTC-MBID-003 (MBD1-10, MBD1-21): an Artist problem and its filter arrive with the first
    page. Only the first Artist page rides along; Artist paging repeats it under the same keys."""
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class FakePostgresRepository:
        def __init__(self, _config):
            pass

        def build_problematic_files_page(self, *, limit, cursor="", reasons=(), musicbrainz_owner=False):
            assert (limit, cursor) == (2, "")
            return {"count": 1, "items": [{"key": "bounded-album", "name": "M Album"}],
                    "complete": False, "has_more": True, "next_cursor": "page-2"}

    artists = [
        {"key": f"musicbrainz-artist:{index}", "name": name, "entity_kind": "artist",
         "problem_reasons": ["MBID: Unconfirmed match"]}
        for index, name in enumerate(["Z Artist", "A Artist", "B Artist"], start=1)
    ]
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresRepository)
    monkeypatch.setattr(asgi_read_routes, "load_problematic_artist_items", lambda _request: list(artists))
    monkeypatch.setattr(
        "music_app.routes.musicbrainz_enrichment_asgi.load_problematic_artist_items",
        lambda _request: list(artists),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app, "GET", "/utilities/problematic-files", query={"limit": "2"},
    )
    assert status == 200
    payload = _decode_json(body)
    assert [item["key"] for item in payload["items"]] == [
        "musicbrainz-artist:2", "musicbrainz-artist:3", "bounded-album",
    ]
    assert payload["next_cursor"] == "page-2"

    status, _headers, body = _run_asgi_request(
        asgi_app, "GET", "/utilities/problematic-files", query={"limit": "2", "artists": "true", "cursor": ""},
    )
    assert status == 200
    assert [item["key"] for item in _decode_json(body)["items"]] == [
        "musicbrainz-artist:2", "musicbrainz-artist:3",
    ]


def test_asgi_problematic_files_rejects_malformed_base_and_search_cursors(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class FakePostgresRepository:
        def __init__(self, _config):
            pass

        def build_problematic_files_page(self, **_options):
            raise ValueError("Invalid Problematic Files page cursor.")

        def build_problematic_files_search(self, *_args, **_options):
            raise ValueError("Invalid Problematic Files search cursor.")

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresRepository)

    base_status, _headers, base_body = _run_asgi_request(
        asgi_app, "GET", "/utilities/problematic-files",
        query={"limit": "50", "cursor": "malformed"},
    )
    search_status, _headers, search_body = _run_asgi_request(
        asgi_app, "GET", "/utilities/problematic-files",
        query={"q": "needle", "limit": "50", "cursor": "malformed"},
    )

    assert base_status == 422
    assert search_status == 422
    assert json.loads(base_body)["error"] == "Invalid Problematic Files page cursor."
    assert json.loads(search_body)["error"] == "Invalid Problematic Files search cursor."


def test_asgi_problematic_files_use_postgres_repository_without_fixture_env_or_runtime_hydration(
    app,
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    repository_configs: list[dict[str, object]] = []
    page_reasons: list[tuple[str, ...]] = []

    class FakePostgresRepository:
        def __init__(self, config):
            repository_configs.append(config)

        def build_problematic_files_payload(self, *, musicbrainz_owner=False):
            return {
                "count": 1,
                "items": [
                    {
                        "key": "broken-album",
                        "detail_loaded": False,
                    }
                ],
                "initial_detail": {
                    "key": "broken-album",
                    "detail_loaded": True,
                    "track_problem_rows": [{"filename": "01.flac"}],
                    "persistence_backend": "postgres",
                    "persistence_seam": "library_browse",
                    "view_data_source": "postgres_library_browse",
                },
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

        def build_problematic_files_page(self, *, limit, cursor="", reasons=(), musicbrainz_owner=False):
            assert limit == 50
            assert cursor == ""
            page_reasons.append(reasons)
            return {
                "count": 1,
                "items": [{"key": "bounded-album", "detail_loaded": False}],
                "initial_detail": {"key": "bounded-album", "detail_loaded": True},
                "complete": False,
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

        def build_problematic_files_search(self, query, *, limit=50, cursor="", reasons=(), musicbrainz_owner=False):
            assert query == "needle"
            assert limit == 50
            assert cursor == ""
            return {
                "count": 1,
                "items": [{"key": "needle-album", "detail_loaded": False}],
                "initial_detail": None,
                "complete": False,
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

        def build_problematic_file_detail_payload_for_track_path(self, track_path):
            if track_path == "missing.flac":
                return None
            return {"key": "track-album", "focused_path": track_path, "detail_loaded": True}

        def build_problematic_file_detail_payload(self, album_key):
            if album_key == "missing":
                return None
            return {
                "key": album_key,
                "detail_loaded": True,
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    def fail_runtime_fallback(*_args, **_kwargs):
        raise AssertionError("Postgres Problematic Files must not use hydrated runtime state")

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.delenv("ALBUM_HAVEN_E2E_PROBLEMATIC_SEED_KEY", raising=False)
    monkeypatch.delenv("ALBUM_HAVEN_E2E_PROBLEMATIC_FIXTURE_PATH", raising=False)
    monkeypatch.setattr(asgi_read_routes, "_library_hydration_pending_for_asgi", fail_runtime_fallback)
    monkeypatch.setattr(asgi_read_routes, "build_problematic_albums_payload", fail_runtime_fallback)
    monkeypatch.setattr(asgi_read_routes, "build_problematic_album_detail_payload", fail_runtime_fallback)
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresRepository)
    # The placeholder database is unreachable: the owner's MusicBrainz Artist rows
    # would wait out the pool timeout on every listing request.
    monkeypatch.setattr(asgi_read_routes, "load_problematic_artist_items", lambda _request: [])
    asgi_app.state.library_watch_health_service = SimpleNamespace(
        load_problems=lambda: [],
    )

    list_status, _list_headers, list_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files",
    )
    bounded_status, _bounded_headers, bounded_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files",
        query={"limit": "50"},
    )
    search_status, _search_headers, search_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files",
        query={"q": "needle", "limit": "50"},
    )
    assert search_status == 200
    assert json.loads(search_body)["items"] == [{"key": "needle-album", "detail_loaded": False}]
    # A problem filter pages on the server with the reasons the filter menu names (BUGFIX-14).
    filtered_status, _filtered_headers, _filtered_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files",
        query={"limit": "50", "reason": " Missing year "},
    )
    assert filtered_status == 200
    assert page_reasons == [(), ("Missing year",)]
    invalid_limit_status, _invalid_limit_headers, invalid_limit_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files",
        query={"limit": "abc"},
    )
    oversized_limit_status, _oversized_limit_headers, oversized_limit_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files",
        query={"limit": "201"},
    )
    path_detail_status, _path_detail_headers, path_detail_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files/broken-album",
    )
    query_detail_status, _query_detail_headers, query_detail_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files/detail",
        query={"album_key": "query-album"},
    )
    missing_key_status, _missing_key_headers, missing_key_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files/detail",
    )
    track_detail_status, _track_detail_headers, track_detail_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files/detail",
        query={"track_path": "D:/Music/Art Zoyd/01.flac"},
    )
    missing_track_status, _missing_track_headers, missing_track_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files/detail",
        query={"track_path": "missing.flac"},
    )
    missing_album_status, _missing_album_headers, missing_album_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/problematic-files/missing",
    )

    # Album Details opens a track's album without the full list.
    assert track_detail_status == 200
    assert _decode_json(track_detail_body)["focused_path"] == InMemoryTrackReferences.reference("D:/Music/Art Zoyd/01.flac")
    assert missing_track_status == 404
    assert list_status == 200
    list_payload = _decode_json(list_body)
    assert list_payload == {
        "count": 1,
        "items": [
            {
                "key": "broken-album",
                "detail_loaded": False,
            }
        ],
        "initial_detail": {
            "key": "broken-album",
            "detail_loaded": True,
            "track_problem_rows": [{"filename": "01.flac"}],
            "persistence_backend": "postgres",
            "persistence_seam": "library_browse",
            "view_data_source": "postgres_library_browse",
        },
        "persistence_backend": "postgres",
        "persistence_seam": "library_browse",
        "view_data_source": "postgres_library_browse",
        "watcher_health": {"state": "healthy", "problems": []},
        "operational_items": [],
        "operational_count": 0,
    }
    assert bounded_status == 200
    assert _decode_json(bounded_body) == {
        "count": 1,
        "items": [{"key": "bounded-album", "detail_loaded": False}],
        "initial_detail": {"key": "bounded-album", "detail_loaded": True},
        "complete": False,
        "persistence_backend": "postgres",
        "persistence_seam": "library_browse",
        "view_data_source": "postgres_library_browse",
        "watcher_health": {"state": "healthy", "problems": []},
        "operational_items": [],
        "operational_count": 0,
    }
    assert invalid_limit_status == 422
    assert _decode_json(invalid_limit_body)["detail"][0]["loc"] == ["query", "limit"]
    assert oversized_limit_status == 422
    assert _decode_json(oversized_limit_body)["detail"][0]["loc"] == ["query", "limit"]
    assert path_detail_status == 200
    assert _decode_json(path_detail_body) == {
        "key": "broken-album",
        "detail_loaded": True,
        "persistence_backend": "postgres",
        "persistence_seam": "library_browse",
        "view_data_source": "postgres_library_browse",
    }
    assert query_detail_status == 200
    assert _decode_json(query_detail_body) == {
        "key": "query-album",
        "detail_loaded": True,
        "persistence_backend": "postgres",
        "persistence_seam": "library_browse",
        "view_data_source": "postgres_library_browse",
    }
    assert missing_key_status == 400
    assert _decode_json(missing_key_body) == {"ok": False, "error": "Missing album_key."}
    assert missing_album_status == 404
    assert _decode_json(missing_album_body) == {
        "ok": False,
        "error": "Problematic album not found.",
    }
    assert repository_configs == [app.config] * 9


def test_asgi_album_note_reserved_mutation_routes_preserve_fail_closed_contract(app):
    asgi_app = _make_asgi_app()

    responses = [
        _run_asgi_request(
            asgi_app,
            "POST",
            "/album-notes",
            json_body={"album_ref": "album-1", "body": "First draft"},
        ),
        _run_asgi_request(
            asgi_app,
            "PATCH",
            "/album-notes/note-1",
            json_body={"body": "Revised draft"},
        ),
        _run_asgi_request(asgi_app, "DELETE", "/album-notes/note-1"),
    ]

    for status, _headers, body in responses:
        assert status == 409
        assert _decode_json(body) == {
            "ok": False,
            "error": "Album note mutations land on the dedicated /album-notes route family in later phases.",
        }


def test_asgi_album_note_reply_reserved_mutation_routes_preserve_fail_closed_contract(app):
    asgi_app = _make_asgi_app()

    responses = [
        _run_asgi_request(
            asgi_app,
            "POST",
            "/album-note-replies",
            json_body={"note_ref": "note-1", "body": "Reply draft"},
        ),
        _run_asgi_request(
            asgi_app,
            "PATCH",
            "/album-note-replies/reply-1",
            json_body={"body": "Reply revision"},
        ),
        _run_asgi_request(asgi_app, "DELETE", "/album-note-replies/reply-1"),
    ]

    for status, _headers, body in responses:
        assert status == 409
        assert _decode_json(body) == {
            "ok": False,
            "error": (
                "Album note reply mutations land on the dedicated "
                "/album-note-replies route family in later phases."
            ),
        }


def test_asgi_album_opinion_and_resource_reserved_read_routes_preserve_payloads(app):
    asgi_app = _make_asgi_app()

    opinion_status, _opinion_headers, opinion_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-opinions/mono-1/crowd",
    )
    person_status, _person_headers, person_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/people/hans-zimmer",
        query={
            "page_mode": "info",
            "family_display": "chronological",
            "timeline_at": "2000-05-01",
            "role_focus": "source_media",
        },
    )
    work_status, _work_headers, work_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/works/work-123",
    )
    soundtrack_status, _soundtrack_headers, soundtrack_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/soundtracks/soundtrack-456",
        query={"page_mode": "gallery"},
    )
    company_status, _company_headers, company_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/companies/company-789",
        query={"page_mode": "invalid"},
    )

    opinion_payload = _decode_json(opinion_body)
    person_payload = _decode_json(person_body)
    work_payload = _decode_json(work_body)
    soundtrack_payload = _decode_json(soundtrack_body)
    company_payload = _decode_json(company_body)

    assert opinion_status == 409
    assert opinion_payload == {
        "ok": False,
        "error": (
            "Crowd Opinion detail lands on the dedicated /album-opinions "
            "route family in later phases."
        ),
        "transport": "cache_only_detail",
        "route_family": "/album-opinions",
        "response_kind": "crowd_opinion_detail",
        "crowd_opinion": {
            "album_ref": "mono-1",
            "detail_kind": "crowd_opinion_modal",
            "blended_score_10": None,
            "source_count_used": None,
            "source_count_total": None,
            "sources": [],
            "freshness_state": "missing",
            "read_seam": {
                "source_kind": "external_album_crowd_opinion_snapshot",
                "visibility_scope": "viewer_scoped",
                "read_mode": "cache_first",
                "request_fetch_policy": "never",
                "background_refresh_policy": "background_only",
            },
            "modal_contract": {
                "open_action": "crowd_rating_activate",
                "source_rows_field": "sources",
                "source_link_field": "source_url",
            },
        },
    }
    assert person_status == 409
    assert person_payload == {
        "ok": False,
        "error": (
            "Person page reads land on the dedicated /people route family in later phases."
        ),
        "transport": "cache_only_page",
        "route_family": "/people",
        "response_kind": "person_page",
        "page_kind": "person",
        "person_ref": "hans-zimmer",
        "person_page": {
            "person_ref": "hans-zimmer",
            "page_modes": ["gallery", "info"],
            "default_page_mode": "gallery",
            "active_page_mode": "info",
            "family_display_mode": "chronological",
            "timeline_at": "2000-05-01",
            "role_focus": "source_media",
        },
    }
    assert work_status == 409
    assert work_payload == {
        "ok": False,
        "error": (
            "Work page reads land on the dedicated /works route family in later phases."
        ),
        "transport": "cache_only_page",
        "route_family": "/works",
        "response_kind": "work_page",
        "page_kind": "work",
        "work_ref": "work-123",
        "work_page": {
            "work_ref": "work-123",
            "freshness_state": "missing",
            "last_enriched_at": None,
            "queued_refresh_state": "not_queued",
            "source_attributions": [],
            "local_library_status": {
                "state": "unknown",
                "album_count": 0,
                "album_refs": [],
            },
            "read_seam": {
                "source_kind": "work_snapshot",
                "visibility_scope": "viewer_safe",
                "read_mode": "cache_first",
                "request_fetch_policy": "never",
                "background_refresh_policy": "enqueue_only",
            },
            "visit_refresh": {
                "trigger": "page_visit",
                "enqueue_mode": "enqueue_only",
                "job_kind": "visit_deepen",
                "entity_kind": "work",
                "blocking": "never",
            },
        },
    }
    assert soundtrack_status == 409
    assert soundtrack_payload == {
        "ok": False,
        "error": (
            "Soundtrack page reads land on the dedicated /soundtracks route family in later phases."
        ),
        "transport": "cache_only_page",
        "route_family": "/soundtracks",
        "response_kind": "soundtrack_page",
        "page_kind": "soundtrack",
        "soundtrack_ref": "soundtrack-456",
        "soundtrack_page": {
            "soundtrack_ref": "soundtrack-456",
            "page_modes": ["info", "gallery"],
            "default_page_mode": "info",
            "active_page_mode": "gallery",
            "gallery_bar": {
                "component_kind": "gallery_bar",
                "surface_family": "resource_page",
                "page_mode_query_parameter": "page_mode",
                "page_modes": ["info", "gallery"],
                "default_page_mode": "info",
                "active_page_mode": "gallery",
                "info_drawer_toggle": {
                    "control_kind": "drawer_toggle",
                    "drawer_slot": "resource_page_info",
                },
            },
            "info_drawer": {
                "component_kind": "info_drawer",
                "surface_family": "resource_page",
                "drawer_slot": "resource_page_info",
                "placement": "right",
                "default_state": "closed",
                "content_kind": "soundtrack_source_media_drawer",
            },
            "source_media": {
                "facts": [],
                "source_attributions": [],
            },
            "freshness_state": "missing",
            "last_enriched_at": None,
            "queued_refresh_state": "not_queued",
            "source_attributions": [],
            "local_library_status": {
                "state": "unknown",
                "album_count": 0,
                "album_refs": [],
            },
            "read_seam": {
                "source_kind": "soundtrack_snapshot",
                "visibility_scope": "viewer_safe",
                "read_mode": "cache_first",
                "request_fetch_policy": "never",
                "background_refresh_policy": "enqueue_only",
            },
            "visit_refresh": {
                "trigger": "page_visit",
                "enqueue_mode": "enqueue_only",
                "job_kind": "visit_deepen",
                "entity_kind": "soundtrack",
                "blocking": "never",
            },
        },
    }
    assert company_status == 409
    assert company_payload == {
        "ok": False,
        "error": (
            "Company page reads land on the dedicated /companies route family in later phases."
        ),
        "transport": "cache_only_page",
        "route_family": "/companies",
        "response_kind": "company_page",
        "page_kind": "company",
        "company_ref": "company-789",
        "company_page": {
            "company_ref": "company-789",
            "page_modes": ["info", "gallery"],
            "default_page_mode": "info",
            "active_page_mode": "info",
            "gallery_bar": {
                "component_kind": "gallery_bar",
                "surface_family": "resource_page",
                "page_mode_query_parameter": "page_mode",
                "page_modes": ["info", "gallery"],
                "default_page_mode": "info",
                "active_page_mode": "info",
                "info_drawer_toggle": {
                    "control_kind": "drawer_toggle",
                    "drawer_slot": "resource_page_info",
                },
            },
            "info_drawer": {
                "component_kind": "info_drawer",
                "surface_family": "resource_page",
                "drawer_slot": "resource_page_info",
                "placement": "right",
                "default_state": "closed",
                "content_kind": "company_soundtrack_drawer",
            },
            "soundtrack_browse": {
                "browse_kind": "exact_company_soundtracks",
                "scope_ref": "company-789",
                "scope_kind": "exact_company",
                "result_kind": "soundtrack_page",
                "rows": [],
                "row_fields": [
                    "source_title",
                    "release_year",
                    "media_type",
                    "primary_soundtrack_composer",
                    "local_library_status",
                    "local_soundtrack_album_refs",
                ],
            },
            "freshness_state": "missing",
            "last_enriched_at": None,
            "queued_refresh_state": "not_queued",
            "source_attributions": [],
            "local_library_status": {
                "state": "unknown",
                "album_count": 0,
                "album_refs": [],
            },
            "read_seam": {
                "source_kind": "company_soundtrack_snapshot",
                "visibility_scope": "viewer_safe",
                "read_mode": "cache_first",
                "request_fetch_policy": "never",
                "background_refresh_policy": "enqueue_only",
            },
            "visit_refresh": {
                "trigger": "page_visit",
                "enqueue_mode": "enqueue_only",
                "job_kind": "visit_deepen",
                "entity_kind": "company",
                "blocking": "never",
            },
        },
    }


@pytest.mark.parametrize(
    ("state_patch", "identity", "expected_total"),
    [
        ({}, {"ready": True, "catalog_album_count": 1000}, 1000),
        ({}, {"ready": True, "catalog_album_count": 0}, 0),
        ({}, {"ready": False}, 0),
        ({"scan_generation": 1, "scan_outcome": "completed"}, {"ready": True, "catalog_album_count": 1000}, 0),
        ({"albums": [{"key": "published"}]}, {"ready": True, "catalog_album_count": 0}, 1),
        ({"scan_in_progress": True}, {"ready": True, "catalog_album_count": 1000}, 0),
        ({"scan_in_progress": True, "scan_generation": 1,
          "active_scan_preview_state": {"scan_generation": 1, "publication_state": {}, "browse_snapshot": {
              "albums": [{"key": "preview"}], "file_cache": {}, "separate_release_keys": set(),
          }}}, {"ready": True, "catalog_album_count": 1000}, 1),
    ],
    ids=["deferred-postgres", "empty-catalog", "unavailable-identity", "completed-empty", "hydrated-publication", "active-scan", "active-preview"],
)
def test_asgi_status_deferred_postgres_uses_existing_scoped_catalog_total(
    app, asgi_app, monkeypatch, state_patch, identity, expected_total,
):
    from music_app.routes import api_read_asgi_routes as routes

    asgi_app.state.library_state = {
        **app.library_state, "albums": [], "file_cache": {},
        "scan_in_progress": False, "last_scan": 1609459200.0, **state_patch,
    }
    calls = []

    def read_identity(request):
        calls.append(request.app.state.config)
        return dict(identity)

    monkeypatch.setattr(routes, "_load_application_database_identity_status", read_identity)
    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/status")
    payload = _decode_json(body)
    assert status == 200
    assert payload["album_total"] == expected_total
    assert payload["database_identity"] == identity
    assert calls == [asgi_app.state.config]
    assert asgi_app.state.library_state["file_cache"] == {}


@pytest.mark.parametrize("query", ["gallery_page_size=2&q=artist", "gallery_page_size=2&artist=Artist", "gallery_page_size=2&unsupported=1"])
def test_gallery_page_rejects_nonroot_parameters(app, query):
    status, _, body = _run_asgi_request(_make_asgi_app(), "GET", "/view-data", query=dict(item.split("=", 1) for item in query.split("&")))
    assert status == 400
    assert _decode_json(body)["ok"] is False


def test_gallery_page_returns_restart_conflict(app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as routes
    def changed(*args, **kwargs):
        raise ValueError("Gallery changed; restart required.")
    monkeypatch.setattr(routes.PostgresLibraryBrowseRepository, "build_root_startup_preview_payload", changed)
    status, _, body = _run_asgi_request(_make_asgi_app(), "GET", "/view-data", query={"gallery_page_size": "2", "gallery_cursor": "old"})
    assert status == 409
    assert _decode_json(body)["restart_required"] is True


def test_gallery_page_returns_retryable_pending_for_deleted_stale_occurrence(app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as routes

    def pending(*args, **kwargs):
        raise routes.GalleryProjectionPending("Gallery is being prepared.")

    monkeypatch.setattr(routes.PostgresLibraryBrowseRepository, "build_root_startup_preview_payload", pending)
    status, headers, body = _run_asgi_request(
        _make_asgi_app(), "GET", "/view-data", query={"surface": "albums", "omit_sidebar": "1", "gallery_page_size": "50"},
    )
    assert status == 503
    assert _decode_json(body)["code"] == "gallery_projection_pending"
    assert headers["retry-after"] == "1"
    assert headers["cache-control"] == "no-store"


def test_cold_scan_gallery_pages_use_published_snapshot_with_bounded_continuations(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_read_asgi_routes as routes

    albums = [
        {"key": f"scan-{index}", "name": f"Album {index:02}", "year": 2000 + index,
         "preview_only": True, "track_count_preview": 3,
         "tracks": [] if index % 2 else [{"title": "Unloaded detail"}]}
        for index in range(5)
    ]
    snapshot = {"albums": albums, "file_cache": {}, "separate_release_keys": set()}
    state = {**app.library_state, "albums": [], "scan_in_progress": True, "scan_generation": 4,
             "active_scan_preview_state": {"scan_generation": 4,
                "publication_state": snapshot, "browse_snapshot": snapshot}}
    asgi_app.state.library_state = state
    overlays = []

    def transient_payload(**kwargs):
        assert kwargs["library_state"]["albums"] is albums
        return {"artist_groups": [{"artist": "Scan Artist", "albums": list(albums)}],
                "primary_artist_groups": [], "family_artist_groups": [],
                "artists_sidebar": [{"artist": "Scan Artist", "count": len(albums)}],
                "album_count": len(albums), "artist_count": 1,
                "gallery_scope": "all", "visible_library_categories": ["main_library"],
                "all_artists_active": True}

    def committed_payload(self, **kwargs):
        if state["scan_in_progress"]:
            raise AssertionError("Cold partial pages must not wait for committed Postgres")
        # The real committed selector must reject the transient cursor namespace.
        from music_app.services.library_browse_postgres import _root_gallery_page_selection
        rows = [{"artist_name": "Scan Artist", "album_key": a["key"],
                 "album_title": a["name"], "album_release_year": a["year"]} for a in albums]
        _root_gallery_page_selection(rows, [], {}, transient_payload(library_state=snapshot),
                                     kwargs["query_params"])
        raise AssertionError("A transient cursor must require a committed restart")

    monkeypatch.setattr(routes, "build_view_payload", transient_payload)
    monkeypatch.setattr(routes, "_apply_transient_scan_album_rating_overlays",
                        lambda request, selected: overlays.append([a["key"] for a in selected]))
    monkeypatch.setattr(routes.PostgresLibraryBrowseRepository,
                        "build_root_startup_preview_payload", committed_payload)

    def read(**query):
        status, _, body = _run_asgi_request(asgi_app, "GET", "/view-data",
                                            query={"gallery_page_size": "2", **query})
        return status, _decode_json(body)

    for invalid in ({"q": "search"}, {"artist": "Scan Artist"}, {"unsupported": "1"},
                    {"gallery_page_size": "0"}, {"gallery_page_size": "101"},
                    {"gallery_cursor": "invalid"}):
        status, invalid_payload = read(**invalid)
        assert status == 400 and invalid_payload["ok"] is False

    status, first = read()
    assert status == 200
    assert first["album_count"] == 5
    assert first["artists_sidebar"] == [{"artist": "Scan Artist", "count": 5}]
    assert first["payload_tier"] == "gallery_page"
    assert first["gallery_page"]["has_more"] is True
    assert [a["key"] for g in first["artist_groups"] for a in g["albums"]] == ["scan-0", "scan-1"]
    assert all("tracks" not in a for g in first["artist_groups"] for a in g["albums"])
    assert overlays == [["scan-0", "scan-1"]]
    cursor = first["gallery_page"]["next_cursor"]
    status, second = read(gallery_cursor=cursor, omit_sidebar="1")
    assert status == 200
    assert "artists_sidebar" not in second
    assert second["gallery_page"]["revision"] == first["gallery_page"]["revision"]
    assert [a["key"] for g in second["artist_groups"] for a in g["albums"]] == ["scan-2", "scan-3"]
    status, last = read(gallery_cursor=second["gallery_page"]["next_cursor"])
    assert status == 200
    assert last["gallery_page"]["has_more"] is False
    assert last["gallery_page"]["next_cursor"] is None
    assert [a["key"] for g in last["artist_groups"] for a in g["albums"]] == ["scan-4"]

    albums.append({"key": "scan-5", "name": "Album 05", "year": 2005, "preview_only": True})
    status, stale = read(gallery_cursor=cursor)
    assert status == 409 and stale["restart_required"] is True
    albums.pop()
    state["scan_generation"] = state["active_scan_preview_state"]["scan_generation"] = 5
    status, stale = read(gallery_cursor=cursor)
    assert status == 409 and stale["restart_required"] is True
    state["scan_in_progress"] = False
    status, stale = read(gallery_cursor=cursor)
    assert status == 409 and stale["restart_required"] is True
    assert len(snapshot["albums"]) == 5
    assert snapshot["albums"][0]["tracks"] == [{"title": "Unloaded detail"}]
    assert snapshot["albums"][1]["tracks"] == []
def test_status_payload_reports_each_scan_stage_elapsed_time(monkeypatch):
    from music_app.routes.api_read_asgi_routes import _build_status_payload_from_state
    from music_app.services import library_indexing

    monkeypatch.setattr(library_indexing.time, "monotonic", lambda: 25.0)
    payload = _build_status_payload_from_state({
        "scan_stage_timings": {
            "discover": {
                "started_monotonic": 10.0,
                "finished_monotonic": 14.0,
            },
            "metadata": {"started_monotonic": 15.0},
        },
    })

    assert payload["scan_stage_elapsed_seconds"] == {
        "discover": 4.0,
        "metadata": 10.0,
    }

def test_asgi_gallery_pending_projection_returns_retryable_response(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as routes

    class PendingRepository:
        def __init__(self, _config):
            pass

        def build_root_startup_preview_payload(self, **_kwargs):
            raise routes.GalleryProjectionPending("not ready")

    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", PendingRepository)
    status, headers, body = _run_asgi_request(
        asgi_app, "GET", "/view-data", query={"surface": "albums", "gallery_page_size": "50"})
    assert status == 503
    assert _decode_json(body)["code"] == "gallery_projection_pending"
    assert headers["retry-after"] == "1"
    assert headers["cache-control"] == "no-store"

@pytest.mark.parametrize("query", ['"artist:Name', '"-persons:Name', '-"persons:Name', '":loved', '"#loved', ':loved"', "-:loved'", ':loved\\', '-:loved\\'])
def test_album_search_guard_rejects_malformed_structured_tokens(query):
    from music_app.routes.api_read_asgi_routes import _query_requires_file_backed_search_semantics

    assert _query_requires_file_backed_search_semantics(query) is True


def _postgres_selection(seam_id, _config):
    return type("Selection", (), {"seam_id": seam_id, "effective_backend": "postgres"})()


def test_asgi_series_view_reads_the_postgres_series_payload(app, asgi_app, monkeypatch):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    calls = []

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config is app.config

        def build_series_payload(self, *, query_params=None):
            calls.append(query_params.get("series"))
            return {"selected_series": "all", "artist_groups": [], "album_count": 0}

    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)
    monkeypatch.setattr(asgi_read_routes, "select_runtime_persistence_adapter", _postgres_selection)

    status, _headers, body = _run_asgi_request(
        asgi_app, "GET", "/view-data", query={"series": "all", "surface": "albums"})
    assert status == 200
    assert _decode_json(body) == {"selected_series": "all", "artist_groups": [], "album_count": 0,
                                  "inventory_mutation_revision": 0}
    assert calls == ["all"]


def test_asgi_series_tree_lists_the_series_alone_and_never_a_gallery(app, asgi_app, monkeypatch):
    """The rail's Series button switches the tree; the gallery stays."""
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from music_app.services.private_route_boundary import private_action_for_route

    calls = []
    tree = [{"mbid": "520f6fcd-251d-46cd-83a9-0bc725d42333", "name": "Cendrel Projects", "count": 4,
             "kind": "series", "owner_kind": None}]

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config is app.config

        def build_series_tree(self, *, query_params=None):
            calls.append(query_params.getlist("category"))
            return {"series_sidebar": tree}

        def build_series_payload(self, **_kwargs):
            raise AssertionError("The tree never builds a gallery")

    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)
    monkeypatch.setattr(asgi_read_routes, "select_runtime_persistence_adapter", _postgres_selection)
    assert private_action_for_route("GET", "/series-tree") == "library.browse.read"

    status, headers, body = _run_asgi_request(asgi_app, "GET", "/series-tree", query={"category": "hoard"})
    assert (status, _decode_json(body)) == (200, {"series_sidebar": tree})
    assert headers["cache-control"] == "no-store"
    assert calls == [["hoard"]]
    status, _headers, _body = _run_asgi_request(asgi_app, "GET", "/series-tree", query={"series": "all"})
    assert status == 400
    monkeypatch.setattr(asgi_read_routes, "select_runtime_persistence_adapter",
                        lambda seam_id, _config: type("Selection", (), {"effective_backend": "file"})())
    assert _run_asgi_request(asgi_app, "GET", "/series-tree")[0] == 409


def test_asgi_series_view_refuses_search_or_artist_parameters_and_file_backed_libraries(
    app, asgi_app, monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class FailingRepository:
        def __init__(self, _config):
            raise AssertionError("A refused series request never reads the library")

    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FailingRepository)
    monkeypatch.setattr(asgi_read_routes, "select_runtime_persistence_adapter", _postgres_selection)
    for query in ({"series": "all", "q": "cendrel"}, {"series": "all", "artist": "X"},
                  {"series": "all", "surface": "playlists"}):
        status, _headers, _body = _run_asgi_request(asgi_app, "GET", "/view-data", query=query)
        assert status == 400
    monkeypatch.setattr(asgi_read_routes, "select_runtime_persistence_adapter",
                        lambda seam_id, _config: type("Selection", (), {"effective_backend": "file"})())
    status, _headers, _body = _run_asgi_request(asgi_app, "GET", "/view-data", query={"series": "all"})
    assert status == 409


def test_library_loose_tracks_applies_request_privacy_projection(monkeypatch):
    from starlette.datastructures import QueryParams

    from music_app.routes import api_read_asgi_routes as routes

    raw_payload = {"library_non_album_tracks": [{"path": r"C:\Music\private.flac"}]}
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(
            config={},
            library_state={"inventory_mutation_revision": 9},
        )),
        query_params=QueryParams(),
    )

    class FakeRepository:
        def __init__(self, _config):
            pass

        def build_library_loose_tracks_payload(self, *, query_params):
            assert not query_params
            return raw_payload

    monkeypatch.setattr(routes, "is_library_browse_postgres_available", lambda _config: True)
    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", FakeRepository)
    monkeypatch.setattr(
        routes,
        "_project_non_album_tracks_for_request",
        lambda projected_request, payload: {
            "projected": projected_request is request,
            "revision": payload["inventory_mutation_revision"],
        },
    )
    # The route's other actor projections (ordered covers, missing-album actions) are covered elsewhere.
    monkeypatch.setattr(routes, "project_ordered_covers_for_request", lambda _request, payload: payload)
    monkeypatch.setattr(routes, "_project_missing_album_actions_for_request", lambda _request, payload, **_kw: payload)

    response = routes.library_loose_tracks(request)

    assert json.loads(response.body) == {"projected": True, "revision": 9}


def test_non_owner_non_album_projection_omits_raw_paths_and_reuses_playback_references(
    monkeypatch,
):
    from music_app.routes import api_read_asgi_routes as routes

    raw_path = r"C:\Music\Artist\Loose\song.flac"
    display_path = r"Artist\Loose\song.flac"
    actor = SimpleNamespace(
        account_id=8,
        current_library_id=23,
        library_relationships=(
            SimpleNamespace(library_id=23, is_primary_owner=False),
        ),
    )
    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=actor),
        app=SimpleNamespace(
            state=SimpleNamespace(
                config={"database": "app"},
                auth_policy_config={"hmac": {"secret": "x" * 32, "key_version": 1}},
            )
        ),
    )
    payload = {
        "non_album_tracks": [{
            "path": raw_path,
            "track_ref": raw_path,
            "display_path": display_path,
            "title": "Song",
        }],
        "library_non_album_tracks": [{
            "path": raw_path,
            "track_ref": raw_path,
            "display_path": display_path,
            "title": "Song",
        }],
    }
    calls = []

    class FakePlaybackReferences:
        def __init__(self, config):
            assert config == {
                "database": "app",
                "hmac": {"secret": "x" * 32, "key_version": 1},
            }

        def issue_for_listing(self, issued_actor, paths):
            calls.append((issued_actor, paths))
            return "2026-11-12T12:00:00+00:00", {
                paths[0]: {"playbackRef": "opaque-playback-ref", "resumeToken": "opaque-resume-token"},
            }

    monkeypatch.setattr(routes, "PlaybackReferenceService", FakePlaybackReferences)
    preference_calls = []

    def fake_preference_lookup(config, **kwargs):
        preference_calls.append((config, kwargs))
        return {raw_path: {
            "rating": 4,
            "love_tier": "loved",
            "allowed_actions": {
                "client_surface_class": "private_web",
                "can_rate": True,
                "can_set_love_tier": True,
            },
        }}

    monkeypatch.setattr(
        routes,
        "build_track_preference_overlay_lookup",
        fake_preference_lookup,
        raising=False,
    )
    monkeypatch.setattr(
        routes,
        "allowed_actions_for_request",
        lambda _request, _actions: SimpleNamespace(as_payload=lambda: {
            "library.track_preferences.manage": True,
        }),
    )

    projected = routes._project_non_album_tracks_for_request(request, payload)

    assert calls == [(actor, [raw_path])]
    assert preference_calls == [(({
        "database": "app",
        "hmac": {"secret": "x" * 32, "key_version": 1},
    }), {
        "actor_id": "8",
        "account_id": 8,
        "library_id": 23,
        "track_refs": [raw_path],
    })]
    assert raw_path not in json.dumps(projected)
    assert display_path not in json.dumps(projected)
    for key in ("non_album_tracks", "library_non_album_tracks"):
        assert projected[key] == [{
            "title": "Song",
            "media_ref": "opaque-resume-token",
            "playback_ref": "opaque-playback-ref",
            "playback_ref_expires_at": "2026-11-12T12:00:00+00:00",
            "track_preference": {
                "rating": 4,
                "love_tier": "loved",
                "allowed_actions": {
                    "client_surface_class": "private_web",
                    "can_rate": True,
                    "can_set_love_tier": True,
                },
            },
        }]
    assert payload["non_album_tracks"][0]["path"] == raw_path


def test_current_library_owner_non_album_projection_retains_paths(monkeypatch):
    from music_app.routes import api_read_asgi_routes as routes

    actor = SimpleNamespace(
        account_id=7,
        current_library_id=23,
        library_relationships=(
            SimpleNamespace(library_id=23, is_primary_owner=True),
        ),
    )
    request = SimpleNamespace(state=SimpleNamespace(current_actor=actor))
    payload = {"non_album_tracks": [{
        "path": r"C:\Music\Artist\song.flac",
        "track_ref": r"C:\Music\Artist\song.flac",
        "display_path": r"Artist\song.flac",
    }]}

    monkeypatch.setattr(
        routes,
        "PlaybackReferenceService",
        lambda _config: pytest.fail("owner projection must not issue references"),
    )

    assert routes._project_non_album_tracks_for_request(request, payload) is payload


@pytest.mark.parametrize(
    ("path", "query", "builder_name"),
    [
        ("/home-data", None, "build_home_payload"),
        ("/album-details", {"album_key": "non-album::Synthetic Artist"}, "build_album_detail_payload"),
    ],
)
def test_asgi_runtime_payload_builds_keep_health_responsive(app, asgi_app, monkeypatch, path, query, builder_name):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from tests.py.asgi_testing import run_asgi_request_async

    entered = Event()
    release = Event()
    finished = Event()

    def blocked_builder(*_args, **_kwargs):
        _assert_off_event_loop()
        entered.set()
        try:
            release.wait(timeout=3)
            return {"kind": "home", "key": "non-album::Synthetic Artist"}
        finally:
            finished.set()

    asgi_app.state.library_state = {**app.library_state, "albums": [], "scan_in_progress": False}
    # The library is hydrated, so the route builds instead of answering 'still loading'.
    monkeypatch.setattr(asgi_read_routes, "_library_hydration_pending_for_asgi", lambda _request: None)
    monkeypatch.setattr(asgi_read_routes, builder_name, blocked_builder)
    monkeypatch.setattr(
        asgi_read_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: SimpleNamespace(seam_id=seam_id, effective_backend="memory"),
    )

    async def exercise():
        request_task = asyncio.create_task(run_asgi_request_async(asgi_app, "GET", path, query=query))
        try:
            assert await asyncio.to_thread(entered.wait, 3), "Payload build did not start"
            status, _headers, _body = await asyncio.wait_for(
                run_asgi_request_async(asgi_app, "GET", "/health"), timeout=1,
            )
            assert status == 200
            assert not finished.is_set(), "Health could not respond until the payload build finished"
        finally:
            release.set()
            response = await asyncio.wait_for(request_task, timeout=5)
        return response

    status, _headers, _body = asyncio.run(exercise())

    assert status == 200


def _problematic_detail_with_copies():
    return {
        "key": "artist::real album", "album_artist": "Artist", "album_id": 7,
        "problem_reasons": ["Duplicate track outside album folder", "Duplicate files"],
        "album_problem_rows": [{"reason": "Duplicate files", "row_key": "a"}],
        "tracks": [{"path": path} for path in (
            "D:/Music/Real Album/CD1/1.mp3", "D:/Music/Real Album/CD2/1.mp3",
            "D:/Music/Random songs/copied-song.mp3", "D:/Music/Orphan/copied-song.mp3")],
        "track_problem_rows": [
            {"path": "D:/Music/Random songs/copied-song.mp3", "reasons": ["Duplicate track outside album folder"]},
            {"path": "D:/Music/Orphan/copied-song.mp3", "reasons": ["Duplicate track outside album folder"]},
        ],
        "duplicate_sources": [{"tracks": [{"path": "D:/Music/Complete copy/CD1/1.mp3"},
                                          {"path": "D:/Music/Complete copy/CD2/1.mp3"}]}],
        "suggested_edits": [],
    }


@pytest.mark.parametrize("can_read_paths", [False, True])
def test_asgi_problematic_detail_names_folders_only_to_path_readers(app, asgi_app, monkeypatch, can_read_paths):
    """Owner (2026-11-25, round 12): an open entry shows one Paths list, every unique folder of the entry and
    its duplicates once each; the server sends no path to anyone without library.paths.read."""
    from pathlib import Path
    from types import SimpleNamespace

    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            pass

        def build_problematic_file_detail_payload(self, album_key):
            return _problematic_detail_with_copies()

    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)
    monkeypatch.setattr(asgi_read_routes, "_is_postgres_utility_projection_request", lambda _request: True)
    monkeypatch.setattr(asgi_read_routes, "allowed_actions_for_request",
                        lambda *args: SimpleNamespace(as_payload=lambda: {"library.paths.read": can_read_paths}))

    for route, query in (("/utilities/problematic-files/detail", {"album_key": "artist::real album"}),
                         ("/utilities/problematic-files/artist::real album", None)):
        status, _headers, body = _run_asgi_request(asgi_app, "GET", route, query=query)
        assert status == 200
        detail = _decode_json(body)
        if not can_read_paths:
            assert "album_folders" not in detail and "duplicate_folders" not in detail
            assert "Real Album" not in json.dumps(detail.get("duplicate_sources"))
            continue
        # Owner (round 12): one Paths list holds every unique folder of the entry and its duplicates, once.
        assert detail["album_folders"] == [str(Path(folder)) for folder in (
            "D:/Music/Complete copy", "D:/Music/Orphan", "D:/Music/Random songs", "D:/Music/Real Album")]
        assert "duplicate_folders" not in detail


_CUE_SHEET_PATH = "D:/Music/Owner/Untagged Rip/AlbumHaven-CUE-No-Album.cue"


@pytest.mark.parametrize(("can_read_paths", "can_open_location"), [(True, True), (True, False), (False, False)])
def test_asgi_problematic_cue_sheet_path_and_folder_reach_only_path_readers(
    app, asgi_app, monkeypatch, can_read_paths, can_open_location,
):
    """Owner, 2026-12-11: "you need to put path to the cue sheet, so user can open it. and obviously open folder,
    if the way user operates the app allows for that. for owners only"; "The path should be the path to the folder,
    not to the file". A CUE sheet entry of a list page or a search carries its folder to path readers only, never
    the sheet's own path, and the actions that say whether this client may open the folder; no other reader's
    response holds the folder."""
    from pathlib import PurePath
    from types import SimpleNamespace

    from music_app.routes import api_read_asgi_routes as asgi_read_routes

    def sheet():
        return {"key": "cue-sheet::0123456789abcdef01234567", "entity_kind": "cue_sheet",
                "name": "AlbumHaven-CUE-No-Album.cue", "album_artist": "", "track_count": 3, "track_paths": [],
                "display_path": _CUE_SHEET_PATH, "problem_reasons": ["CUE sheet without album"],
                "detail_loaded": False}

    class FakePostgresRepository:
        def __init__(self, _config):
            self.last_problematic_page_phase_ms = {}

        def build_problematic_files_page(self, *, limit, cursor="", reasons=(), musicbrainz_owner=False):
            return {"count": 1, "items": [sheet()], "complete": True}

        def build_problematic_files_search(self, query, *, limit, cursor="", reasons=(), musicbrainz_owner=False):
            return {"count": 1, "items": [sheet()], "complete": True}

    actions = {"library.paths.read": can_read_paths, "library.files.open_location": can_open_location}
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(asgi_read_routes, "PostgresLibraryBrowseRepository", FakePostgresRepository)
    monkeypatch.setattr(asgi_read_routes, "load_problematic_artist_items", lambda _request: [])
    monkeypatch.setattr(asgi_read_routes, "allowed_actions_for_request",
                        lambda *args: SimpleNamespace(as_payload=lambda: dict(actions)))
    monkeypatch.setattr("music_app.services.cover_reference_boundary.allowed_actions_for_request",
                        lambda *args, **kwargs: SimpleNamespace(as_payload=lambda: dict(actions)), raising=False)

    for query in ({"limit": "50"}, {"limit": "50", "q": "cue"}):
        status, _headers, body = _run_asgi_request(asgi_app, "GET", "/utilities/problematic-files", query=query)
        assert status == 200
        [item] = _decode_json(body)["items"]
        assert item["allowed_actions"]["library.files.open_location"] is can_open_location
        if not can_read_paths:
            assert "display_path" not in item and "open_directory_paths" not in item
            assert "Untagged Rip" not in body.decode("utf-8"), "no path or folder of the sheet leaves"
            continue
        assert "display_path" not in item and "AlbumHaven-CUE-No-Album.cue" not in json.dumps(
            {key: value for key, value in item.items() if key != "name"}), "the sheet's own path never leaves"
        assert item["open_directory_paths"] == [str(PurePath(_CUE_SHEET_PATH).parent)]


def test_problematic_detail_folders_name_no_duplicate_folder_without_a_duplicate_problem():
    from pathlib import Path

    from music_app.services.library_browse_postgres import problematic_detail_folders

    detail = {"problem_reasons": ["Missing year"], "track_problem_rows": [],
              "tracks": [{"path": "D:/Music/A/1.mp3"}, {"path": "D:/Music/B/1.mp3"}, {"path": "D:/Music/a/2.mp3"}]}
    assert problematic_detail_folders(detail) == {"album_folders": [str(Path("D:/Music/A")), str(Path("D:/Music/B"))]}
