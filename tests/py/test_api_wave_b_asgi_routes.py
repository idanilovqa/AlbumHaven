from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import time
from uuid import uuid4

import pytest


def test_missing_statistics_migration_does_not_hide_integrations(monkeypatch):
    from psycopg.errors import UndefinedColumn
    from music_app.routes import api_wave_b_asgi_routes as routes
    from music_app.services import listen_history

    def unavailable(*args, **kwargs):
        raise UndefinedColumn('measured_listened_seconds')

    monkeypatch.setattr(listen_history, 'build_measured_playback_statistics', unavailable)
    monkeypatch.setattr(routes, 'build_listen_history_status_counts', lambda *args, **kwargs: {
        'listen_history_count': 7, 'pending_scrobble_count': 2,
    })
    result = routes._enrich_lastfm_status({}, {'key': 'lastfm', 'connected': True}, account_id='owner', library_id='library')
    assert result['connected'] is True
    assert result['listen_history_count'] == 7
    assert result['playback_statistics'] is None

from tests.py.asgi_testing import create_test_asgi_app
from tests.py.asgi_testing import configure_test_bootstrap_actor
from tests.py.asgi_testing import decode_json as _decode_json
from tests.py.asgi_testing import collect_route_paths as _collect_route_paths
from tests.py.asgi_testing import run_asgi_request as _run_asgi_request
from tests.py.asgi_testing import runtime_app_from_asgi_app
from tests.py.asgi_testing import InMemoryTrackReferences
from tests.py.test_settings_measured_listen_ledger import ledger, listen_time, measured, rows as measured_rows


@pytest.mark.parametrize('statistics', [None, {'full_plays': 7, 'partial_plays': 2}])
def test_integrations_endpoint_reuses_scoped_statistics(monkeypatch, statistics):
    import asyncio
    from music_app.routes import api_wave_b_asgi_routes as routes
    from music_app.services import listen_history

    async def scope(request):
        return SimpleNamespace(account_id='owner', library_id='library')

    def unexpected(*args, **kwargs):
        raise AssertionError('Endpoint must not query statistics a second time')

    monkeypatch.setattr(routes, '_app_config', lambda request: {})
    monkeypatch.setattr(routes, 'history_scope_for_request', scope)
    monkeypatch.setattr(listen_history, 'build_measured_playback_statistics', unexpected)
    monkeypatch.setattr(routes, '_build_integrations_payload', lambda *args, **kwargs: {
        'ok': True, 'integrations': [{'key': 'lastfm', 'playback_statistics': statistics},
                                    {'key': 'foobar'}, {'key': 'local-playlist-import'}]})
    response = asyncio.run(routes.utilities_integrations(None))
    payload = json.loads(response.body)
    assert response.status_code == 200
    assert len(payload['integrations']) == 3
    assert payload['playback_statistics'] == statistics


@pytest.fixture
def app(tmp_path, monkeypatch):
    return runtime_app_from_asgi_app(create_test_asgi_app(tmp_path, monkeypatch))


def _track_ref(app, filename: str = "01 Track.flac") -> str:
    return str((Path(app.config["MUSIC_DIR"]) / "Artist One" / "Album One" / filename).resolve())


# An older tab's unmeasured listen heard past Last.fm's threshold: half of a 200 s track.
HEARD_UNMEASURED_LISTEN = {"duration_seconds": 200, "total_listened_seconds": 100, "max_contiguous_seconds": 100}


def _make_asgi_app():
    from music_app import create_asgi_app

    asgi_app = create_asgi_app()
    configure_test_bootstrap_actor(asgi_app)
    return asgi_app


class _NoFlaskBridge:
    def __getattr__(self, name: str):
        raise AssertionError(f"ASGI Wave B route used Flask bridge attribute {name}")


@pytest.fixture
def empty_scoped_lastfm_history(monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes
    from music_app.services import listen_history

    def counts(config, *, account_id, library_id):
        assert (account_id, library_id) == (1, 1)
        return {"listen_history_count": 0, "pending_scrobble_count": 0}

    def statistics(config, *, account_id, library_id):
        assert (account_id, library_id) == (1, 1)
        return {"full_plays": 0, "partial_plays": 0, "total_listening_seconds": 0.0}

    monkeypatch.setattr(routes, "build_listen_history_status_counts", counts)
    monkeypatch.setattr(listen_history, "build_measured_playback_statistics", statistics)


@pytest.fixture
def scoped_history_runtime(app, monkeypatch, ledger):
    """Use independently owned real PostgreSQL rows for route/history contracts."""
    from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship
    from music_app.services.log_history import HistoryScope

    owner = ledger["own"]
    app.config.update(ledger["config"])
    actor = CurrentActor(
        state=ActorState.ACTIVE,
        account_id=owner["account_id"],
        session_id=1,
        username_display="fixture-listener",
        is_bootstrap_owner=True,
        current_library_id=owner["library_id"],
        library_relationships=(LibraryRelationship(owner["library_id"], "owner", True),),
    )

    class Resolver:
        def resolve(self, _raw_token):
            return actor

    make_app = _make_asgi_app

    def make_scoped_app():
        asgi_app = make_app()
        asgi_app.state.config = app.config
        asgi_app.state.current_actor_resolver = Resolver()
        asgi_app.state.media_host_library_id = owner["library_id"]
        return asgi_app

    monkeypatch.setattr(sys.modules[__name__], "_make_asgi_app", make_scoped_app)
    return HistoryScope(
        library_id=owner["library_id"], account_id=owner["account_id"], origin_kind="request",
    )


@pytest.fixture
def playback_claim(app, scoped_history_runtime, ledger):
    from music_app.services.playback_claims_postgres import PostgresPlaybackClaims
    from music_app.services.playback_references import PlaybackReferenceService

    owner = ledger["own"]
    root_path = str(Path(owner["path"]).parent)
    with ledger["connect"]() as connection:
        connection.execute(
            "insert into library.library_memberships (library_id, account_id, membership_role) "
            "values (%s, %s, 'owner')", (owner["library_id"], owner["account_id"]),
        )
        root = connection.execute(
            "insert into library.library_roots (library_id, root_path) values (%s, %s) returning id",
            (owner["library_id"], root_path),
        ).fetchone()
        connection.execute("update library.local_track_files set library_root_id = %s where track_id = %s",
                           (root["id"], owner["track_id"]))
    app.config["MUSIC_DIR"] = root_path
    asgi_app = _make_asgi_app()
    actor = asgi_app.state.current_actor_resolver.resolve(None)
    config = {**app.config, **asgi_app.state.auth_policy_config}
    reference = PlaybackReferenceService(config).issue_batch(actor, [
        {"clientKey": "history-track", "path": owner["path"]},
    ])["tracks"][0]["playbackRef"]
    client_id = str(uuid4())
    service = PostgresPlaybackClaims(config)
    claim = service.acquire(actor, client_id=client_id, client_surface="private_web", track={
        "playbackRef": reference, "title": "Song", "artist": "Artist", "album": "Album", "artworkUrl": None,
    })
    try:
        yield {"clientId": client_id, "claimToken": claim["claimToken"]}
    finally:
        service.release(actor, client_id=client_id, claim_token=claim["claimToken"])


@pytest.fixture
def connected_lastfm_session(app, scoped_history_runtime):
    from music_app.services.lastfm import get_saved_lastfm_session, save_lastfm_settings

    save_lastfm_settings(app.config, {
        "username": "owned-fixture-listener", "session_key": "owned-fixture-session",
        "connected_at": "2026-09-18T12:00:00+00:00",
    }, account_id=scoped_history_runtime.account_id)
    return get_saved_lastfm_session(app.config, account_id=scoped_history_runtime.account_id)


@pytest.fixture
def local_log_history_items(app, scoped_history_runtime):
    from music_app.services.log_history import load_log_history

    return lambda: load_log_history(app.config, scope=scoped_history_runtime)


@pytest.fixture()
def track_preferences_postgres_runtime(app, monkeypatch):
    from music_app.services.track_preferences import normalize_track_preferences_store

    class FakePostgresTrackPreferencesStore:
        payload = {"version": 1, "actors": {}}

        def __init__(self, config):
            self.config = config

        def load_store(self):
            return deepcopy(type(self).payload)

        def load_track_preferences(self, track_refs, **_scope):
            store = self.load_store()
            actor_payload = (
                (store.get("actors") or {}).get("local")
                if isinstance(store.get("actors"), dict)
                else None
            )
            track_preferences = (
                actor_payload.get("track_preferences")
                if isinstance(actor_payload, dict) and isinstance(actor_payload.get("track_preferences"), dict)
                else {}
            )
            return {
                track_ref: deepcopy(track_preferences.get(track_ref, {}))
                for track_ref in track_refs
                if track_ref in track_preferences
            }

        def save_track_preference(self, track_ref, overlay, **_scope):
            store = self.load_store()
            actors = store.setdefault("actors", {})
            actor = actors.setdefault("local", {"track_preferences": {}})
            preferences = actor.setdefault("track_preferences", {})
            if overlay.get("rating") is None and overlay.get("love_tier") == "off":
                preferences.pop(track_ref, None)
            else:
                preferences[track_ref] = dict(overlay)
            self.save_store(store)

        def save_store(self, raw_payload):
            type(self).payload = normalize_track_preferences_store(raw_payload)
            return deepcopy(type(self).payload)

    FakePostgresTrackPreferencesStore.payload = {"version": 1, "actors": {}}
    app.config.update(
        ALBUM_HAVEN_APP_DATABASE_URL="postgresql://album_haven_app@localhost/app",
        PERSISTENCE_BACKENDS={
            **dict(app.config.get("PERSISTENCE_BACKENDS") or {}),
            "track_preferences": "postgres",
        },
    )
    monkeypatch.setattr("music_app.services.track_preferences_postgres.psycopg", object())
    monkeypatch.setattr(
        "music_app.services.track_preferences.PostgresTrackPreferencesStore",
        FakePostgresTrackPreferencesStore,
    )
    monkeypatch.setattr("music_app.services.track_stats.load_listen_history", lambda config: [])
    return FakePostgresTrackPreferencesStore


def _post_track_preference(
    asgi_app,
    app,
    *,
    track_ref: str = "",
    media_ref: str = "",
    track_preference: dict[str, object],
    query: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    asgi_app.state.flask_app = _NoFlaskBridge()
    return _run_asgi_request(
        asgi_app,
        "POST",
        "/track-preferences",
        query=query,
        headers=headers,
        json_body={
            **({"track_ref": track_ref} if track_ref else {"media_ref": media_ref}),
            "track_preference": track_preference,
        },
    )


def _multipart_body(
    *,
    field_name: str,
    filename: str,
    content: bytes,
    boundary: str = "album-haven-boundary",
) -> tuple[bytes, str]:
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
        "Content-Type: application/octet-stream\r\n"
        "\r\n"
    ).encode("utf-8")
    body += content
    body += f"\r\n--{boundary}--\r\n".encode("utf-8")
    return body, f"multipart/form-data; boundary={boundary}"


def test_asgi_wave_b_routes_register_natively(asgi_app):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    route_source = Path(asgi_routes.__file__).read_text(encoding="utf-8")
    route_paths = _collect_route_paths(asgi_app)
    assert not hasattr(asgi_routes, "_flask_app")
    assert "api_playback_routes" not in route_source
    for route_path in (
        "/utilities/integrations",
        "/utilities/integrations/foobar/help",
        "/utilities/integrations/foobar/assets/{asset_key}",
        "/utilities/integrations/foobar/source/locate",
        "/utilities/integrations/foobar/source/missing",
        "/utilities/integrations/foobar/source/upload",
        "/utilities/imports/local-playlists/analyze",
        "/utilities/imports/local-playlists/import",
        "/utilities/integrations/lastfm",
        "/utilities/integrations/lastfm/scrobbles",
        "/utilities/integrations/lastfm/scrobbles/submit",
        "/utilities/integrations/lastfm/history-import",
        "/playback/session/now-playing",
        "/playback/session/scrobble",
        "/playback/session/complete",
        "/loops/create",
        "/loops/pitch-preview",
        "/loops/delete",
        "/loops/reorder",
        "/playlists",
        "/playlists/{playlist_ref}",
        "/playlists/{playlist_ref}/items",
        "/playlists/{playlist_ref}/items/{playlist_item_ref}",
        "/playlists/{playlist_ref}/items/reorder",
        "/playlists/{playlist_ref}/cover",
        "/playlists/{playlist_ref}/access-grants",
        "/playlists/{playlist_ref}/access-grants/{grant_ref}",
        "/playlists/derived-popular-tracks",
        "/playlists/{playlist_ref}/regenerate-derived-items",
        "/playlists/{playlist_ref}/default-sort",
        "/playlists/{playlist_ref}/playback-settings",
        "/track-preferences",
    ):
        assert route_path in route_paths


def test_asgi_integrations_and_foobar_asset_routes_preserve_payload_and_file_headers(app, monkeypatch, empty_scoped_lastfm_history):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    monkeypatch.setattr(
        asgi_routes,
        "build_lastfm_status",
        lambda _config, **_scope: {
            "key": "lastfm",
            "title": "Last.fm",
            "api_configured": False,
            "connected": False,
            "username": "",
            "connected_at": "",
            "user_timezone": "",
        },
    )
    monkeypatch.setattr(
        asgi_routes,
        "build_listen_history_status_counts",
        lambda _config, **_scope: {"listen_history_count": 0, "pending_scrobble_count": 0},
    )
    def reject_unscoped_projection(*_args, **_kwargs):
        raise AssertionError("An authenticated projection must not read global sync state")

    monkeypatch.setattr(asgi_routes, "build_lastfm_integration_status", reject_unscoped_projection)
    asgi_app = _make_asgi_app()

    integrations_status, _integrations_headers, integrations_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/integrations",
    )
    help_status, _help_headers, help_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/integrations/foobar/help",
    )
    asset_status, asset_headers, asset_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/integrations/foobar/assets/how-to-modal-copy",
    )
    download_status, download_headers, _download_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/integrations/foobar/assets/how-to-modal-copy",
        query={"download": "1"},
    )
    conditional_status, conditional_headers, conditional_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/integrations/foobar/assets/how-to-modal-copy",
        headers={"if-none-match": asset_headers["etag"]},
    )
    missing_status, _missing_headers, missing_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/integrations/foobar/assets/not-a-real-asset",
    )

    integrations_payload = _decode_json(integrations_body)
    local_import = next(item for item in integrations_payload["integrations"] if item["key"] == "local_playlist_import")
    foobar = next(item for item in integrations_payload["integrations"] if item["key"] == "foobar")
    lastfm = next(item for item in integrations_payload["integrations"] if item["key"] == "lastfm")
    assert integrations_status == 200
    assert isinstance(lastfm["listen_history_count"], int)
    assert lastfm["listen_history_count"] >= 0
    assert isinstance(lastfm["pending_scrobble_count"], int)
    assert lastfm["pending_scrobble_count"] >= 0
    assert lastfm["playback_statistics"] == {
        "full_plays": 0, "partial_plays": 0, "total_listening_seconds": 0.0,
    }
    assert integrations_payload["playback_statistics"] == lastfm["playback_statistics"]
    assert "last_retry_summary" not in lastfm
    assert "sync_problem_count" not in lastfm
    assert foobar["help_route"] == "/utilities/integrations/foobar/help"
    assert local_import["analyze_route"] == "/utilities/imports/local-playlists/analyze"
    assert help_status == 200
    assert _decode_json(help_body)["reference_asset_count"] == 7
    assert asset_status == 200
    assert asset_headers["content-type"].split(";")[0] in {"text/markdown", "text/plain"}
    assert asset_headers["cache-control"] == "public, max-age=300"
    assert "inline" in asset_headers["content-disposition"].lower()
    assert b"# Foobar2000 Setup Help" in asset_body
    assert download_status == 200
    assert "attachment" in download_headers["content-disposition"].lower()
    assert conditional_status == 304
    assert conditional_headers["cache-control"] == "public, max-age=300"
    assert conditional_body == b""
    assert missing_status == 404
    assert _decode_json(missing_body) == {"ok": False, "error": "Unknown Foobar reference asset."}


def test_lastfm_scrobble_summary_is_scoped_and_provider_total_is_best_effort(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes
    from music_app.services import lastfm_retry
    from music_app.services.lastfm import LastfmError

    monkeypatch.setattr(lastfm_retry, "_SUBMISSIONS", {})

    counts = []
    monkeypatch.setattr(routes, "build_listen_history_status_counts", lambda config, *, account_id, library_id: (
        counts.append((account_id, library_id)) or
        {"listen_history_count": 42, "pending_scrobble_count": 3, "too_old_scrobble_count": 2}
    ))
    statistics = {"full_plays": 40, "partial_plays": 5, "total_listening_seconds": 9000.0}
    monkeypatch.setattr(routes, "_playback_statistics", lambda config, *, account_id, library_id: (
        counts.append(("statistics", account_id, library_id)) or statistics
    ))
    monkeypatch.setattr(routes, "get_saved_lastfm_session", lambda config, *, account_id: SimpleNamespace(username="listener"))
    monkeypatch.setattr(
        routes, "get_lastfm_total_scrobbles",
        lambda config, *, session: (_ for _ in ()).throw(LastfmError("provider unavailable", retryable=True)),
    )
    monkeypatch.setattr(routes, "_LASTFM_TOTAL_CACHE", {})
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app, "GET", "/utilities/integrations/lastfm/scrobbles",
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True, "scrobbled": 42, "pending": 3, "too_old": 2,
        "lastfm_total": None, "lastfm_total_current": False, "playback_statistics": statistics, "can_submit": True,
        "submission": {"state": "idle", "error": ""},
    }
    status, _headers, body = _run_asgi_request(
        asgi_app, "GET", "/utilities/integrations/lastfm/scrobbles", query={"refresh_total": "1"},
    )
    assert status == 200
    assert _decode_json(body)["lastfm_total"] is None
    assert counts == [(1, 1), ("statistics", 1, 1), (1, 1), ("statistics", 1, 1)]

    # A progress read during a background submission leaves out the Last.fm total.
    monkeypatch.setattr(routes, "get_saved_lastfm_session", lambda *_args, **_kwargs: pytest.fail("no provider total"))
    status, _headers, body = _run_asgi_request(
        asgi_app, "GET", "/utilities/integrations/lastfm/scrobbles", query={"progress": "1"},
    )
    assert status == 200
    assert _decode_json(body) == {
        "ok": True, "scrobbled": 42, "pending": 3, "too_old": 2, "playback_statistics": statistics,
        "can_submit": True, "submission": {"state": "idle", "error": ""},
    }


def test_lastfm_history_import_starts_for_the_signed_in_account_and_reports_its_state(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes

    started = []
    states = iter([
        {"phase": "not_started", "plays_stored": 0, "plays_expected": 0, "error": ""},
        {"phase": "reading", "plays_stored": 0, "plays_expected": 0, "error": ""},
    ])
    monkeypatch.setattr(routes, "lastfm_api_enabled", lambda config: True)
    monkeypatch.setattr(routes, "get_saved_lastfm_session",
                        lambda config, *, account_id: SimpleNamespace(username="listener"))
    monkeypatch.setattr(routes, "history_import_status", lambda _config, account_id: next(states))
    monkeypatch.setattr(routes, "request_history_import",
                        lambda _config, *scope, rematch: started.append((*scope, rematch)))
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(asgi_app, "GET", "/utilities/integrations/lastfm/history-import")
    assert (status, _decode_json(body)) == (200, {
        "ok": True, "phase": "not_started", "plays_stored": 0, "plays_expected": 0, "error": "", "can_import": True,
    })

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/integrations/lastfm/history-import", json_body={"rematch": True},
    )

    assert (status, _decode_json(body)["phase"]) == (200, "reading")
    assert started == [(1, 1, "listener", True)]


def test_foobar_source_routes_act_for_the_signed_in_account_and_report_its_state(app, monkeypatch):
    from music_app.services import foobar_import

    calls = []
    monkeypatch.setattr(foobar_import, "source_status", lambda _config, account_id: {"phase": "preview"})
    monkeypatch.setattr(foobar_import, "choose_source", lambda _config, *chosen, **files: calls.append(("choose", *chosen, files)))
    monkeypatch.setattr(foobar_import, "change_source",
                        lambda _config, account_id, **fields: calls.append(("change", account_id, fields)) or True)
    monkeypatch.setattr(foobar_import, "remove_source", lambda _config, account_id: calls.append(("remove", account_id)))
    monkeypatch.setattr(foobar_import, "disconnect_source",
                        lambda _config, account_id: calls.append(("disconnect", account_id)))
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    source = "/utilities/integrations/foobar/source"

    status, _headers, body = _run_asgi_request(asgi_app, "GET", source)
    assert (status, _decode_json(body)) == (
        200, {"ok": True, "phase": "preview", "can_manage": True})

    for path, payload in (
        (source, {"database": "D:/foobar/metadb.sqlite", "zone": "Europe/Riga", "uploads": ["stats.xml"]}),
        (f"{source}/import", {}),
        (f"{source}/sync", {"sync_enabled": True, "write_back_enabled": True}),
        (f"{source}/sync", {"sync_enabled": False, "write_back_enabled": True}),
        (f"{source}/remove", {}),
        (f"{source}/remove", {"connection_only": True}),
    ):
        status, _headers, body = _run_asgi_request(asgi_app, "POST", path, json_body=payload)
        assert (status, _decode_json(body)["phase"]) == (200, "preview")

    choose, accept, sync_on, sync_off, remove, disconnect = calls
    # Removing the connection alone never removes the imported history.
    assert disconnect == ("disconnect", 1)
    assert choose == ("choose", 1, 1, "Europe/Riga", {
        "database": "D:/foobar/metadb.sqlite", "statistics": "", "uploads": ["stats.xml"]})
    assert accept[:2] == ("change", 1) and list(accept[2]) == ["imported_at"]
    # Backward sync starts from the moment it is switched on, and goes off with sync.
    assert sync_on[2]["sync_enabled"] is True and sync_on[2]["write_back_enabled"] is True
    assert sync_on[2]["write_back_since"].tzinfo is not None
    assert sync_off[2] == {"sync_enabled": False, "write_back_enabled": False}
    assert remove == ("remove", 1)


def test_foobar_source_routes_say_why_a_source_or_a_switch_is_refused(app, monkeypatch):
    from music_app.services import foobar_import

    def refuse(*_arguments, **_files):
        raise foobar_import.FoobarSourceError("This folder has no foobar2000 database.")

    monkeypatch.setattr(foobar_import, "choose_source", refuse)
    monkeypatch.setattr(foobar_import, "change_source", lambda _config, account_id, **fields: False)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    source = "/utilities/integrations/foobar/source"

    status, _headers, body = _run_asgi_request(asgi_app, "POST", source, json_body={"location": "x", "zone": "UTC"})
    assert (status, _decode_json(body)) == (400, {"ok": False, "error": "This folder has no foobar2000 database."})
    for path, payload in ((f"{source}/import", {}), (f"{source}/sync", {"sync_enabled": True}), (f"{source}/sync", {})):
        status, _headers, body = _run_asgi_request(asgi_app, "POST", path, json_body=payload)
        assert (status, _decode_json(body)["ok"]) == (409, False)


def test_foobar_files_are_located_sent_in_parts_and_missing_songs_are_listed(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes
    from music_app.services import foobar_files, foobar_import

    parts, may_browse = [], [True]
    songs = [{"title": "Harbour", "detail": "Northern Lights", "plays": 3, "rating": None}]
    monkeypatch.setattr(routes, "can_browse_server_folders", lambda _request: may_browse[0])
    monkeypatch.setattr(foobar_import, "locate_file", lambda _config, *file: f"D:/foobar/{file[1]}")
    monkeypatch.setattr(foobar_import, "save_upload", lambda _config, *part: parts.append(part))
    monkeypatch.setattr(foobar_import, "missing_songs", lambda _config, account_id: songs)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    source = "/utilities/integrations/foobar/source"
    chosen = {"name": "metadb.sqlite", "size": 9, "samples": ["AA=="]}

    _status, _headers, body = _run_asgi_request(asgi_app, "POST", f"{source}/locate", json_body=chosen)
    assert _decode_json(body) == {"ok": True, "location": "D:/foobar/metadb.sqlite"}
    # Someone who may not see the server's folders is not told where a file is.
    may_browse[0] = False
    _status, _headers, body = _run_asgi_request(asgi_app, "POST", f"{source}/locate", json_body=chosen)
    assert _decode_json(body) == {"ok": True, "location": ""}

    status, _headers, _body = _run_asgi_request(
        asgi_app, "PUT", f"{source}/upload", query={"name": "a.xml", "offset": 8}, body=b"part")
    assert status == 200 and parts == [(1, "a.xml", 8, b"part")]
    monkeypatch.setattr(foobar_files, "UPLOAD_PART_BYTES", 3)
    status, _headers, _body = _run_asgi_request(
        asgi_app, "PUT", f"{source}/upload", query={"name": "a.xml", "offset": 8}, body=b"part")
    assert status == 413 and len(parts) == 1

    status, _headers, body = _run_asgi_request(asgi_app, "GET", f"{source}/missing")
    assert (status, _decode_json(body)) == (200, {"ok": True, "songs": songs})


def test_lastfm_history_import_needs_a_connected_account(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes

    monkeypatch.setattr(routes, "lastfm_api_enabled", lambda config: True)
    monkeypatch.setattr(routes, "get_saved_lastfm_session", lambda config, *, account_id: None)
    monkeypatch.setattr(routes, "request_history_import", lambda *_args, **_kwargs: pytest.fail("nothing starts"))
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/integrations/lastfm/history-import", json_body={},
    )

    assert (status, _decode_json(body)) == (409, {"ok": False, "error": "Last.fm account is not connected."})


def test_lastfm_scrobble_submit_queues_the_background_pass_for_the_exact_scope(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes

    queued = []
    monkeypatch.setattr(routes, "lastfm_api_enabled", lambda config: True)
    monkeypatch.setattr(routes, "get_saved_lastfm_session", lambda config, *, account_id: SimpleNamespace(username="listener"))
    monkeypatch.setattr(routes, "get_lastfm_total_scrobbles", lambda *_args, **_kwargs: pytest.fail("Submit calls no Last.fm"))
    monkeypatch.setattr(routes, "build_listen_history_status_counts", lambda config, *, account_id, library_id: {
        "listen_history_count": 44, "pending_scrobble_count": 2,
    })
    monkeypatch.setattr(routes, "request_lastfm_submission", lambda scope, *, config: queued.append(scope) or "queued")
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/integrations/lastfm/scrobbles/submit", json_body={},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True, "scrobbled": 44, "pending": 2,
        "pending_before": 2, "attempted": 0, "succeeded": 0, "failed": 0, "pending_after": 2,
        "queued": 2, "submission": {"state": "queued", "error": ""},
    }
    assert [(scope.account_id, scope.library_id, scope.origin_kind) for scope in queued] == [(1, 1, "request")]


@pytest.mark.parametrize(
    ("api_enabled", "connected", "expected_status", "expected_error"),
    [
        (False, False, 503, "Last.fm API credentials are not configured on the server."),
        (True, False, 409, "Last.fm account is not connected."),
    ],
)
def test_lastfm_scrobble_submit_precondition_failure_uses_truthful_scoped_counts(
    app, monkeypatch, api_enabled, connected, expected_status, expected_error,
):
    from music_app.routes import api_wave_b_asgi_routes as routes

    events = []
    monkeypatch.setattr(routes, "lastfm_api_enabled", lambda _config: api_enabled)
    monkeypatch.setattr(
        routes, "get_saved_lastfm_session",
        lambda _config, *, account_id: SimpleNamespace(username="listener") if connected else None,
    )
    monkeypatch.setattr(
        routes,
        "build_listen_history_status_counts",
        lambda _config, *, account_id, library_id: {
            "listen_history_count": 17,
            "pending_scrobble_count": 3,
        },
    )
    monkeypatch.setattr(routes, "log_app_event", lambda *args, **kwargs: events.append(kwargs))
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/integrations/lastfm/scrobbles/submit", json_body={},
    )

    assert status == expected_status
    assert _decode_json(body) == {
        "ok": False,
        "error": expected_error,
        "pending_before": 3,
        "attempted": 0,
        "succeeded": 0,
        "failed": 0,
        "pending_after": 3,
    }
    assert events[-1]["pending_before"] == 3
    assert events[-1]["pending_after"] == 3


def test_lastfm_scrobble_submit_handles_scoped_count_read_failure_without_private_detail(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes

    events = []
    monkeypatch.setattr(
        routes,
        "build_listen_history_status_counts",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("private database detail")),
    )
    monkeypatch.setattr(
        routes,
        "get_saved_lastfm_session",
        lambda *_args, **_kwargs: pytest.fail("session read must not follow a failed count read"),
    )
    monkeypatch.setattr(routes, "log_app_event", lambda *args, **kwargs: events.append(kwargs))
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/integrations/lastfm/scrobbles/submit", json_body={},
    )

    payload = _decode_json(body)
    assert status == 500
    assert payload == {
        "ok": False,
        "error": "Album Haven could not submit pending scrobbles to Last.fm.",
        "pending_before": 0,
        "attempted": 0,
        "succeeded": 0,
        "failed": 0,
        "pending_after": 0,
    }
    assert {key: events[-1][key] for key in (
        "failure_stage", "pending_before", "attempted", "succeeded", "failed", "pending_after",
    )} == {
        "failure_stage": "pending_count_read",
        "pending_before": 0,
        "attempted": 0,
        "succeeded": 0,
        "failed": 0,
        "pending_after": 0,
    }
    assert events[-1]["history_scope"].account_id == 1
    assert events[-1]["history_scope"].library_id == 1
    assert "private database detail" not in json.dumps(payload)
    assert "private database detail" not in str(events)


def test_lastfm_scrobble_submit_handles_session_read_failure_without_private_detail(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes

    events = []
    monkeypatch.setattr(routes, "lastfm_api_enabled", lambda _config: True)
    monkeypatch.setattr(
        routes,
        "build_listen_history_status_counts",
        lambda *_args, **_kwargs: {"listen_history_count": 17, "pending_scrobble_count": 3},
    )
    monkeypatch.setattr(
        routes,
        "get_saved_lastfm_session",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("private session detail")),
    )
    monkeypatch.setattr(
        routes,
        "request_lastfm_submission",
        lambda *_args, **_kwargs: pytest.fail("Submit must not queue after a failed session read"),
    )
    monkeypatch.setattr(routes, "log_app_event", lambda *args, **kwargs: events.append(kwargs))
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/integrations/lastfm/scrobbles/submit", json_body={},
    )

    payload = _decode_json(body)
    assert status == 500
    assert payload == {
        "ok": False,
        "error": "Album Haven could not submit pending scrobbles to Last.fm.",
        "pending_before": 3,
        "attempted": 0,
        "succeeded": 0,
        "failed": 0,
        "pending_after": 3,
    }
    assert {key: events[-1][key] for key in (
        "failure_stage", "pending_before", "attempted", "succeeded", "failed", "pending_after",
    )} == {
        "failure_stage": "account_session_read",
        "pending_before": 3,
        "attempted": 0,
        "succeeded": 0,
        "failed": 0,
        "pending_after": 3,
    }
    assert events[-1]["history_scope"].account_id == 1
    assert events[-1]["history_scope"].library_id == 1
    assert "private session detail" not in json.dumps(payload)
    assert "private session detail" not in str(events)


def test_lastfm_scrobble_submit_denied_actor_has_no_retry_or_log_side_effect(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes
    from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship

    side_effects = []
    actor = CurrentActor(
        state=ActorState.ACTIVE,
        account_id=7,
        session_id=11,
        username_display="denied-listener",
        current_library_id=9,
        library_relationships=(LibraryRelationship(9, "member", False),),
    )

    class Resolver:
        def resolve(self, _raw_token):
            return actor

    monkeypatch.setattr(
        routes,
        "request_lastfm_submission",
        lambda *_args, **_kwargs: side_effects.append("retry"),
    )
    monkeypatch.setattr(routes, "log_app_event", lambda *_args, **_kwargs: side_effects.append("log"))
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    asgi_app.state.current_actor_resolver = Resolver()
    asgi_app.state.media_host_library_id = 9

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/integrations/lastfm/scrobbles/submit", json_body={},
    )

    assert status == 403
    assert _decode_json(body) == {"detail": "Action not permitted."}
    assert side_effects == []


@pytest.fixture
def queued_scrobble_route(app, monkeypatch):
    """The real Last.fm routes over a ledger of pending scrobbles, counting SQL,
    Last.fm calls, and wake-ups of the retry worker."""
    import threading
    import xml.etree.ElementTree as ET

    from music_app.routes import api_wave_b_asgi_routes as routes
    from music_app.services import lastfm, lastfm_postgres, lastfm_retry, listen_history, listen_history_postgres
    from tests.py.bounded_interactions import OperationCounts
    from tests.py.lastfm_scrobble_ledger import ScrobbleLedger

    postgres = lambda _seam, _config: SimpleNamespace(effective_backend="postgres")
    monkeypatch.setattr(listen_history, "select_runtime_persistence_adapter", postgres)
    monkeypatch.setattr(lastfm, "select_runtime_persistence_adapter", postgres)
    monkeypatch.setattr(lastfm_postgres, "Jsonb", None)
    monkeypatch.setattr(routes, "lastfm_api_enabled", lambda _config: True)
    monkeypatch.setitem(app.config, "ALBUM_HAVEN_APP_DATABASE_URL", "postgresql://isolated.invalid/lastfm-routes")
    # The history import's resume is one read by key outside this ledger; its Postgres test covers it.
    monkeypatch.setattr(routes, "resume_after_connecting", lambda _config, _account_id: None)
    monkeypatch.setattr(lastfm_retry, "_REQUESTS", {})
    monkeypatch.setattr(lastfm_retry, "_SUBMISSIONS", {})
    provider_methods = []

    class CountedWake(threading.Event):
        def set(self):
            current["counts"].worker_wakes += 1
            super().set()

    def post_lastfm(_config, method, _params):
        current["counts"].provider_calls += 1
        provider_methods.append(method)
        return ET.fromstring("<lfm status=\"ok\"><session><name>listener</name><key>fixture-session</key></session></lfm>")

    monkeypatch.setattr(lastfm, "_post_lastfm", post_lastfm)
    current: dict[str, object] = {}
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    def install(pending: int):
        counts = current["counts"] = OperationCounts()
        scrobbles = ScrobbleLedger(counts)
        scrobbles.sessions[1] = "fixture-session"
        for number in range(pending):
            scrobbles.add({"id": f"listen-{number}", "artist": "Artist", "title": f"Song {number}",
                           "started_at_unix": 1_700_000_000 + number, "scrobble_eligible": True,
                           "scrobbled": False, "measurement_version": "rendered-pcm-v1"},
                          account_id=1, library_id=1)
        monkeypatch.setattr(listen_history_postgres, "_connect", scrobbles.connect)
        monkeypatch.setattr(lastfm_postgres, "_connect", scrobbles.connect)
        monkeypatch.setattr(lastfm_retry, "_WORKER_WAKE_EVENT", CountedWake())
        provider_methods.clear()
        return asgi_app, counts, provider_methods

    return install


def test_lastfm_scrobble_submit_route_contract_queues_the_pass_with_constant_work_at_5000_pending(
    queued_scrobble_route,
):
    from music_app.services import lastfm_retry
    from tests.py.bounded_interactions import measure_scale_pair
    from tests.py.test_library_route_bounded_contracts import _registered

    def run(pending: int):
        asgi_app, counts, provider_methods = queued_scrobble_route(pending)
        status, _headers, body = _run_asgi_request(
            asgi_app, "POST", "/utilities/integrations/lastfm/scrobbles/submit", json_body={},
        )
        assert status == 200
        payload = _decode_json(body)
        assert (payload["pending"], payload["queued"], payload["attempted"]) == (pending, pending, 0)
        assert payload["submission"] == {"state": "queued", "error": ""}
        assert provider_methods == []
        assert lastfm_retry._REQUESTS[1].bypass_backoff is True
        counts.serialize(payload, rows=1)
        return counts

    small, production = measure_scale_pair(
        run=run, **_registered("py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_scrobbles_submit"),
    )
    assert small.sql_statements == production.sql_statements == 2
    assert small.worker_wakes == production.worker_wakes == 1


def test_lastfm_settings_route_contract_connects_and_queues_the_retry_with_constant_work_at_5000_pending(
    queued_scrobble_route,
):
    from music_app.services import lastfm_retry
    from tests.py.bounded_interactions import measure_scale_pair
    from tests.py.test_library_route_bounded_contracts import _registered

    def run(pending: int):
        asgi_app, counts, provider_methods = queued_scrobble_route(pending)
        status, _headers, body = _run_asgi_request(
            asgi_app, "POST", "/utilities/integrations/lastfm",
            json_body={"username": "listener", "password": "fixture-only", "timezone": "UTC"},
        )
        assert status == 200
        payload = _decode_json(body)
        assert payload["integration"]["pending_scrobble_count"] == pending
        assert provider_methods == ["auth.getMobileSession"], "connecting sends no scrobble"
        assert lastfm_retry._REQUESTS[1].reauthenticated is True
        counts.serialize(payload, rows=1)
        return counts

    small, production = measure_scale_pair(
        run=run, **_registered("py:routes/api_wave_b_asgi_routes.py#utilities_lastfm_settings"),
    )
    assert small.sql_statements == production.sql_statements == 7
    assert small.worker_wakes == production.worker_wakes == 1


def test_asgi_integrations_lastfm_enrichment_uses_route_sources(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes
    from music_app.services import listen_history

    threadpool_calls = []
    history_count_calls = []
    statistics_calls = []
    statistics = {"full_plays": 12, "partial_plays": 3, "total_listening_seconds": 1800.0}

    from starlette.concurrency import run_in_threadpool

    async def fake_run_in_threadpool(function, *args, **kwargs):
        threadpool_calls.append((function, args, kwargs))
        # Still off the event loop: the payload's first mimetypes lookup reads the registry.
        return await run_in_threadpool(function, *args, **kwargs)

    def fail_if_retried(*_args, **_kwargs):
        raise AssertionError("GET /utilities/integrations must not retry pending scrobbles")

    def status(config, *, account_id):
        assert config is app.config
        assert account_id == 1
        return {
            "key": "lastfm", "title": "Last.fm", "api_configured": True,
            "connected": True, "username": "demo-user",
        }

    def counts(config, *, account_id, library_id):
        history_count_calls.append((config, account_id, library_id))
        return {"listen_history_count": 42, "pending_scrobble_count": 7}

    def measured_statistics(config, *, account_id, library_id):
        statistics_calls.append((config, account_id, library_id))
        return dict(statistics)

    def reject_unscoped_projection(*_args, **_kwargs):
        raise AssertionError("Scoped Last.fm status must not read global sync summaries")

    monkeypatch.setattr(asgi_routes, "run_in_threadpool", fake_run_in_threadpool)
    monkeypatch.setattr(asgi_routes, "request_lastfm_submission", fail_if_retried)
    monkeypatch.setattr(asgi_routes, "request_lastfm_reconnect_retry", fail_if_retried)
    monkeypatch.setattr(asgi_routes, "build_lastfm_status", status)
    monkeypatch.setattr(asgi_routes, "build_listen_history_status_counts", counts)
    monkeypatch.setattr(listen_history, "build_measured_playback_statistics", measured_statistics)
    monkeypatch.setattr(asgi_routes, "build_lastfm_integration_status", reject_unscoped_projection)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    response_status, _headers, body = _run_asgi_request(asgi_app, "GET", "/utilities/integrations")

    payload = _decode_json(body)
    lastfm = next(item for item in payload["integrations"] if item["key"] == "lastfm")
    assert response_status == 200
    assert threadpool_calls == [
        (asgi_routes._build_integrations_payload, (app.config,), {"account_id": 1, "library_id": 1}),
    ]
    assert history_count_calls == [(app.config, 1, 1)]
    assert statistics_calls == [(app.config, 1, 1)]
    assert payload["playback_statistics"] == statistics
    assert lastfm == {
        "key": "lastfm", "title": "Last.fm", "api_configured": True,
        "connected": True, "username": "demo-user",
        "listen_history_count": 42, "pending_scrobble_count": 7,
        "playback_statistics": statistics,
    }

def test_asgi_local_playlist_import_preserves_missing_file_execute_and_supported_upload_contracts(app):
    upload_body, content_type = _multipart_body(
        field_name="playlist_file",
        filename="road-trip.m3u",
        content=b"#EXTM3U\n",
    )
    asgi_app = _make_asgi_app()

    missing_status, _missing_headers, missing_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/imports/local-playlists/analyze",
    )
    upload_status, _upload_headers, upload_response_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/imports/local-playlists/analyze",
        headers={"content-type": content_type},
        body=upload_body,
    )
    execute_status, _execute_headers, execute_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/imports/local-playlists/import",
        json_body={"playlist_ref": "road-trip"},
    )

    assert missing_status == 400
    assert _decode_json(missing_body) == {
        "ok": False,
        "error": "Select a local playlist file before running analysis.",
    }
    assert upload_status == 200
    upload_payload = _decode_json(upload_response_body)
    assert upload_payload["ok"] is True
    assert upload_payload["analysis"]["source"]["filename"] == "road-trip.m3u"
    assert upload_payload["analysis"]["source"]["size_bytes"] == 8
    assert execute_status == 409
    assert _decode_json(execute_body) == {
        "ok": False,
        "error": "Local playlist import execution lands in later phases after parser and persistence work.",
    }


def test_asgi_local_playlist_import_rejects_oversized_upload_before_multipart_parse(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    parse_calls: list[object] = []
    monkeypatch.setattr(
        asgi_routes,
        "_parse_multipart_file",
        lambda *args, **kwargs: parse_calls.append(args) or None,
    )
    asgi_app = _make_asgi_app()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/imports/local-playlists/analyze",
        headers={
            "content-type": "multipart/form-data; boundary=album-haven-boundary",
            "content-length": str(asgi_routes.MAX_LOCAL_PLAYLIST_ANALYZE_BYTES + 1),
        },
    )
    reserved_status, _reserved_headers, reserved_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/playlists",
        headers={
            "content-type": "multipart/form-data; boundary=album-haven-boundary",
            "content-length": str(asgi_routes.MAX_LOCAL_PLAYLIST_ANALYZE_BYTES + 1),
        },
    )

    assert status == 413
    assert _decode_json(body) == {
        "ok": False,
        "error": "Selected playlist file is too large for Phase 3 analysis. Limit: 2 MiB.",
    }
    assert reserved_status == 409
    assert _decode_json(reserved_body) == {
        "ok": False,
        "error": "Playlist mutations land on the dedicated /playlists route family in later phases.",
    }
    assert parse_calls == []


def test_asgi_local_playlist_import_rejects_unsupported_extensions(app):
    upload_body, content_type = _multipart_body(
        field_name="playlist_file",
        filename="notes.txt",
        content=b"not a playlist",
    )
    asgi_app = _make_asgi_app()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/imports/local-playlists/analyze",
        headers={"content-type": content_type},
        body=upload_body,
    )

    assert status == 400
    assert _decode_json(body) == {
        "ok": False,
        "error": "Unsupported playlist file. Supported extensions: .fpl, .m3u, .m3u8, .pls.",
    }


def test_asgi_lastfm_and_playback_routes_preserve_validation_side_effects(
    app,
    monkeypatch,
    local_log_history_items,
    connected_lastfm_session,
    playback_claim,
):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes
    from music_app.services.lastfm import LastfmError

    now_playing_calls: list[dict[str, object]] = []

    monkeypatch.setattr(asgi_routes, "lastfm_api_enabled", lambda config: False)
    def now_playing(config, payload, *, session):
        assert config is app.config
        assert session == connected_lastfm_session
        now_playing_calls.append(payload)

    monkeypatch.setattr(asgi_routes, "update_now_playing", now_playing)

    def fail_scrobble(config, payload, *, session):
        assert config is app.config
        assert session == connected_lastfm_session
        raise LastfmError("Scrobble failed")

    monkeypatch.setattr(asgi_routes, "scrobble_track", fail_scrobble)

    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    credentials_status, _credentials_headers, credentials_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/integrations/lastfm",
        json_body={"username": "demo-user", "password": "demo-pass"},
    )
    invalid_status, _invalid_headers, invalid_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/playback/session/now-playing",
        headers={"content-type": "application/json"},
        body=b'"oops"',
    )
    now_playing_status, _now_playing_headers, now_playing_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/playback/session/now-playing",
        json_body={**playback_claim, "artist": "Artist", "title": "Song", "trackNumber": "07"},
    )
    scrobble_status, _scrobble_headers, scrobble_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/playback/session/scrobble",
        json_body={**playback_claim, **HEARD_UNMEASURED_LISTEN, "artist": "Artist", "title": "Song", "album": "Album"},
    )

    assert credentials_status == 503
    assert _decode_json(credentials_body) == {
        "ok": False,
        "error": "Last.fm API credentials are not configured on the server.",
    }
    assert invalid_status == 400
    assert _decode_json(invalid_body) == {"ok": False, "error": "Invalid payload"}
    assert now_playing_status == 200
    assert _decode_json(now_playing_body) == {"ok": True}
    assert now_playing_calls == [
        {
            "artist": "Artist",
            "track": "Song",
            "album": "",
            "album_artist": "",
            "duration": 0,
            "track_number": "07",
            "timestamp": 0,
            "request_origin": {
                "client_kind": "private_web",
                "origin_type": "browser_tab",
                "origin_id": "",
            },
        }
    ]
    assert scrobble_status == 400
    assert _decode_json(scrobble_body) == {"ok": False, "error": "Scrobble failed"}
    assert local_log_history_items()[0]["action"] == "Last.fm scrobble failed"


def test_asgi_lastfm_settings_disconnects_saved_session(app, monkeypatch, empty_scoped_lastfm_history):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    clear_calls = []

    def clear(config, *, account_id):
        clear_calls.append((config, account_id))

    def status(config, *, account_id):
        assert config is app.config
        assert account_id == 1
        return {"key": "lastfm", "connected": False, "user_timezone": "America/Denver"}

    forgotten: list[object] = []
    monkeypatch.setattr(asgi_routes, "clear_lastfm_settings", clear)
    monkeypatch.setattr(asgi_routes, "forget_love_changes", lambda config, account_id: forgotten.append(account_id))
    monkeypatch.setattr(asgi_routes, "build_lastfm_status", status)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    response_status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/integrations/lastfm", json_body={"disconnect": True},
    )

    assert response_status == 200
    assert _decode_json(body) == {
        "ok": True,
        "integration": {
            "key": "lastfm", "connected": False, "user_timezone": "America/Denver",
            "listen_history_count": 0, "pending_scrobble_count": 0,
            "playback_statistics": {"full_plays": 0, "partial_plays": 0, "total_listening_seconds": 0.0},
        },
    }
    assert clear_calls == [(app.config, 1)]
    # Love changes still waiting are not sent to whichever account is connected next.
    assert forgotten == [1]


def test_asgi_lastfm_settings_authenticates_and_saves_session(app, monkeypatch, empty_scoped_lastfm_history):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    auth_calls: list[dict[str, object]] = []
    retry_calls: list[object] = []
    monkeypatch.setattr(asgi_routes, "lastfm_api_enabled", lambda config: True)
    resumed: list[object] = []
    monkeypatch.setattr(asgi_routes, "resume_after_connecting", lambda config, account_id: resumed.append(account_id))
    monkeypatch.setattr(
        asgi_routes,
        "request_lastfm_reconnect_retry",
        lambda account_id, *, config: retry_calls.append(account_id) or "queued",
    )
    def fake_authenticate(config, username, password, connected_at, user_timezone, *, account_id):
        auth_calls.append(
            {
                "config": config,
                "username": username,
                "account_id": account_id,
                "password": password,
                "connected_at": connected_at,
                "user_timezone": user_timezone,
            }
        )
        return {
            "key": "lastfm",
            "title": "Last.fm",
            "api_configured": True,
            "connected": True,
            "username": username,
            "connected_at": connected_at,
            "user_timezone": user_timezone,
        }

    monkeypatch.setattr(asgi_routes, "authenticate_lastfm", fake_authenticate)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/integrations/lastfm",
        json_body={
            "username": "demo-user",
            "password": "demo-pass",
            "timezone": "America/Denver",
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["ok"] is True
    assert payload["integration"]["connected"] is True
    assert payload["integration"]["username"] == "demo-user"
    assert payload["integration"]["user_timezone"] == "America/Denver"
    assert auth_calls[0]["password"] == "demo-pass"
    assert auth_calls[0]["user_timezone"] == "America/Denver"
    assert auth_calls[0]["account_id"] == 1
    assert auth_calls[0]["config"] is app.config
    assert retry_calls == [1], "connecting queues one background retry for the account"
    # An account that imported its history before is refreshed again.
    assert resumed == [1]


def test_asgi_lastfm_settings_records_safe_history_when_provider_rejects_connection(
    app,
    monkeypatch,
    local_log_history_items,
):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes
    from music_app.services.lastfm import LastfmError

    monkeypatch.setattr(asgi_routes, "lastfm_api_enabled", lambda _config: True)

    def reject_connection(*_args, **_kwargs):
        raise LastfmError(
            "Invalid username or password (Last.fm error 4)",
            code=4,
            error_kind="invalid_credentials",
        )

    monkeypatch.setattr(asgi_routes, "authenticate_lastfm", reject_connection)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/integrations/lastfm",
        json_body={
            "username": "fixture_listener",
            "password": "fixture-password",
            "timezone": "America/Denver",
        },
    )

    assert status == 400
    assert _decode_json(body) == {
        "ok": False,
        "error": "Invalid username or password (Last.fm error 4)",
    }
    history_items = local_log_history_items()
    assert len(history_items) == 1
    history_entry = history_items[0]
    assert history_entry["action"] == "Last.fm connection failed"
    assert history_entry["integration"] == "Last.fm"
    assert history_entry["status"] == "failed"
    assert history_entry["failure_stage"] == "provider_authentication"
    assert history_entry["error"] == "Invalid username or password."
    assert history_entry["error_kind"] == "invalid_credentials"
    assert history_entry["error_code"] == 4
    assert history_entry["retryable"] is False
    serialized_entry = json.dumps(history_entry, ensure_ascii=False)
    for forbidden_value in (
        "fixture_listener",
        "fixture-password",
        "album-haven-e2e-api-key",
        "album-haven-e2e-api-secret",
        "album-haven-e2e-session-key",
        "api_sig",
        "<lfm",
    ):
        assert forbidden_value not in serialized_entry


def test_asgi_lastfm_settings_records_safe_history_before_reraising_unexpected_connection_error(
    app,
    monkeypatch,
    local_log_history_items,
):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    monkeypatch.setattr(asgi_routes, "lastfm_api_enabled", lambda _config: True)

    def fail_session_persistence(*_args, **_kwargs):
        raise RuntimeError("database failure containing fixture-password and fixture_listener")

    monkeypatch.setattr(asgi_routes, "authenticate_lastfm", fail_session_persistence)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    with pytest.raises(RuntimeError, match="database failure"):
        _run_asgi_request(
            asgi_app,
            "POST",
            "/utilities/integrations/lastfm",
            json_body={
                "username": "fixture_listener",
                "password": "fixture-password",
            },
        )

    history_items = local_log_history_items()
    assert len(history_items) == 1
    history_entry = history_items[0]
    assert history_entry["action"] == "Last.fm connection failed"
    assert history_entry["integration"] == "Last.fm"
    assert history_entry["status"] == "failed"
    assert history_entry["failure_stage"] == "provider_or_session_persistence"
    assert history_entry["error"] == "Album Haven could not complete the Last.fm connection."
    assert history_entry["error_kind"] == "RuntimeError"
    serialized_entry = json.dumps(history_entry, ensure_ascii=False)
    assert "fixture_listener" not in serialized_entry
    assert "fixture-password" not in serialized_entry


def test_asgi_lastfm_settings_preserves_original_error_when_history_and_diagnostic_logging_fail(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    username = "fixture_listener"
    password = "fixture-password"
    provider_api_key = "fixture-provider-api-key"
    provider_api_secret = "fixture-provider-api-secret"
    provider_session_key = "fixture-provider-session-key"
    original_error = RuntimeError(f"database failure containing {username} and {password}")
    history_calls = []
    diagnostic_calls = []

    app.config.update(
        LASTFM_API_KEY=provider_api_key,
        LASTFM_API_SECRET=provider_api_secret,
        LASTFM_SESSION_KEY=provider_session_key,
    )
    monkeypatch.setattr(asgi_routes, "lastfm_api_enabled", lambda _config: True)

    def fail_connection(*_args, **_kwargs):
        raise original_error

    def fail_history_write(*args, **kwargs):
        history_calls.append((args, kwargs))
        raise RuntimeError("history write failed")

    def fail_diagnostic_write(*args, **kwargs):
        diagnostic_calls.append((args, kwargs))
        raise RuntimeError("diagnostic write failed")

    monkeypatch.setattr(asgi_routes, "authenticate_lastfm", fail_connection)
    monkeypatch.setattr(asgi_routes, "log_app_event", fail_history_write)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = SimpleNamespace(exception=fail_diagnostic_write)
    asgi_app.state.library_state = app.library_state

    with pytest.raises(RuntimeError) as exc_info:
        _run_asgi_request(
            asgi_app,
            "POST",
            "/utilities/integrations/lastfm",
            json_body={"username": username, "password": password},
        )

    assert exc_info.value is original_error
    assert len(history_calls) == 1
    assert len(diagnostic_calls) == 1
    history_args, history_kwargs = history_calls[0]
    safe_event_arguments = json.dumps(
        {"action": history_args[2:], "fields": history_kwargs},
        ensure_ascii=False,
        default=str,
    )
    for secret in (
        username,
        password,
        provider_api_key,
        provider_api_secret,
        provider_session_key,
    ):
        assert secret not in safe_event_arguments


def test_asgi_lastfm_settings_saves_and_validates_timezone(app, monkeypatch, empty_scoped_lastfm_history):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes
    from music_app.services.lastfm import LastfmError

    def fake_save_lastfm_user_timezone(_config, timezone_name, *, account_id):
        assert _config is app.config
        assert account_id == 1
        if timezone_name == "Mars/Olympus_Mons":
            raise LastfmError("Unsupported timezone: Mars/Olympus_Mons")
        return {
            "key": "lastfm",
            "connected": False,
            "user_timezone": timezone_name,
        }

    monkeypatch.setattr(
        asgi_routes,
        "save_lastfm_user_timezone",
        fake_save_lastfm_user_timezone,
    )
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    save_status, _save_headers, save_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/integrations/lastfm",
        json_body={
            "timezone": "America/New_York",
            "save_timezone_only": True,
        },
    )
    invalid_status, _invalid_headers, invalid_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/integrations/lastfm",
        json_body={
            "timezone": "Mars/Olympus_Mons",
            "save_timezone_only": True,
        },
    )

    assert save_status == 200
    assert _decode_json(save_body)["integration"]["user_timezone"] == "America/New_York"
    assert invalid_status == 400
    assert _decode_json(invalid_body) == {
        "ok": False,
        "error": "Unsupported timezone: Mars/Olympus_Mons",
    }


def test_asgi_lastfm_settings_requires_username_and_password(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    monkeypatch.setattr(asgi_routes, "lastfm_api_enabled", lambda config: True)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/integrations/lastfm",
        json_body={
            "username": "demo-user",
            "password": "",
        },
    )

    assert status == 400
    assert _decode_json(body) == {
        "ok": False,
        "error": "Last.fm username and password are required.",
    }


@pytest.mark.parametrize(
    "path",
    [
        "/utilities/integrations/lastfm",
        "/playback/session/scrobble",
        "/playback/session/complete",
    ],
)
@pytest.mark.parametrize(
    ("headers", "body"),
    [
        ({"content-type": "application/json"}, b"{"),
        ({"content-type": "application/vnd.album-haven.playback+json; charset=utf-8"}, b"{"),
        ({"content-type": "application/json"}, b'"not-an-object"'),
    ],
)
def test_asgi_lastfm_playback_mutations_reject_invalid_json_payloads(app, path, headers, body):
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _response_headers, response_body = _run_asgi_request(
        asgi_app,
        "POST",
        path,
        headers=headers,
        body=body,
    )

    assert status == 400
    assert _decode_json(response_body) == {"ok": False, "error": "Invalid payload"}


def test_asgi_playback_session_scrobble_logs_success_history_entry(
    app,
    monkeypatch,
    local_log_history_items,
    connected_lastfm_session,
    playback_claim,
):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    calls: list[dict[str, object]] = []
    def scrobble(config, payload, *, session):
        assert config is app.config
        assert session == connected_lastfm_session
        calls.append(payload)

    monkeypatch.setattr(asgi_routes, "scrobble_track", scrobble)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/playback/session/scrobble",
        json_body={
            **playback_claim,
            **HEARD_UNMEASURED_LISTEN,
            "artist": "Artist",
            "title": "Song",
            "album": "Album",
            "track_number": "4",
            "timestamp": 12345,
        },
    )

    assert status == 200
    assert _decode_json(body) == {"ok": True}
    assert len(calls) == 1
    history_entry = local_log_history_items()[0]
    assert history_entry["action"] == "Last.fm scrobble succeeded"
    assert history_entry["artist"] == "Artist"
    assert history_entry["album"] == "Album"
    assert history_entry["title"] == "Song"
    assert history_entry["track_number"] == "4"


@pytest.mark.parametrize("listen", [
    {"duration_seconds": 30, "total_listened_seconds": 30, "max_contiguous_seconds": 30},
    {"duration_seconds": 8, "total_listened_seconds": 8, "max_contiguous_seconds": 8},
    {"duration_seconds": 60, "total_listened_seconds": 1, "max_contiguous_seconds": 1},
    {"duration_seconds": 600, "total_listened_seconds": 239.9, "max_contiguous_seconds": 200},
    {"duration_seconds": 0, "total_listened_seconds": 100, "max_contiguous_seconds": 100},
    {},
], ids=["thirty-seconds-in-full", "eight-seconds-in-full", "below-half", "below-four-minutes",
        "unknown-duration", "no-listened-seconds"])
def test_asgi_unmeasured_scrobble_below_the_lastfm_threshold_is_ignored_unsent(
    app, monkeypatch, local_log_history_items, connected_lastfm_session, playback_claim, listen,
):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    calls = []
    monkeypatch.setattr(asgi_routes, "scrobble_track", lambda *args, **kwargs: calls.append(args))
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/playback/session/scrobble",
        json_body={**playback_claim, **listen, "artist": "Artist", "title": "Song", "timestamp": 12345},
    )

    assert status == 200
    assert _decode_json(body) == {"ok": True, "scrobbled": False, "ignored": True}
    assert calls == []
    assert local_log_history_items() == []


def test_asgi_playback_session_scrobble_reports_disconnected_no_send(
    app,
    monkeypatch,
    local_log_history_items,
    playback_claim,
):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes
    from music_app.services.lastfm import LastfmSubmissionOutcome

    def scrobble(config, payload, *, session):
        assert config is app.config
        assert session is None
        return LastfmSubmissionOutcome(
            sent=False, outcome="not_connected", message="Last.fm account is not connected.",
        )

    monkeypatch.setattr(asgi_routes, "scrobble_track", scrobble)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/playback/session/scrobble",
        json_body={**playback_claim, **HEARD_UNMEASURED_LISTEN, "artist": "Artist", "title": "Song", "timestamp": 12345},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": False,
        "sent": False,
        "scrobbled": False,
        "outcome": "not_connected",
        "accepted": 0,
        "ignored": 0,
        "ignored_code": None,
        "message": "Last.fm account is not connected.",
    }
    assert local_log_history_items()[0]["action"] == "Last.fm scrobble not submitted"


def test_asgi_playback_session_complete_persists_listen_history(
    app, monkeypatch, ledger, connected_lastfm_session, playback_claim,
):
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    calls = []

    def scrobble(config, payload, *, session):
        assert config is app.config
        assert session == connected_lastfm_session
        calls.append(payload)

    monkeypatch.setattr(asgi_routes, "scrobble_track", scrobble)
    owner = ledger["own"]
    request_origin = {
        "client_kind": "private_web", "origin_type": "browser_tab", "origin_id": "tab-123",
    }
    completion = measured(
        owner, library_track_id=str(owner["track_id"]), title="Song", album="Album",
        album_artist="Artist", duration_seconds=240, measured_listened_seconds=180,
        max_measured_contiguous_seconds=180, total_listened_seconds=180,
        max_contiguous_seconds=180, ended_at=listen_time(180),
        finalized=True, skipped=True, completion_reason="track-change",
        scrobble_eligible=True, track_number="1", request_origin=request_origin,
        segments=[{"start_seconds": 0, "end_seconds": 180}],
    )
    completion.update(playback_claim)
    asgi_app = _make_asgi_app()
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/playback/session/complete", json_body=completion,
    )
    duplicate_status, _headers, duplicate_body = _run_asgi_request(
        asgi_app, "POST", "/playback/session/complete", json_body=completion,
    )

    assert status == duplicate_status == 200
    payload = _decode_json(body)
    assert payload["ok"] is True
    assert payload["scrobbled"] is True
    assert _decode_json(duplicate_body)["entry"]["id"] == payload["entry"]["id"]
    assert "path" not in payload["entry"]
    assert "track_ref" not in payload["entry"]
    assert len(calls) == 1
    stored = measured_rows(ledger)
    assert len(stored) == 1
    assert stored[0]["track_id"] == owner["track_id"]
    assert stored[0]["finalized"] is True
    assert float(stored[0]["measured_listened_seconds"]) == 180.0
    entry = stored[0]["metadata"]["source_payload"]
    assert entry["title"] == "Song"
    assert entry["total_listened_seconds"] == 180.0
    assert entry["scrobbled"] is True
    assert entry["user_timezone"] == "UTC"
    assert entry["request_origin"] == request_origin
    assert calls[0]["request_origin"] == request_origin
    assert measured_rows(ledger, ledger["other"]) == []


def test_asgi_loop_mutations_preserve_validation_and_create_side_effects(app, monkeypatch):
    _authorize_loop_fixture(monkeypatch)
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes
    from music_app.services.saved_loops_postgres import SavedLoopsPostgresAdapter
    monkeypatch.setattr(SavedLoopsPostgresAdapter, "resolve_scoped_source", lambda self, **scope: (11, None))
    monkeypatch.setattr(SavedLoopsPostgresAdapter, "get_scoped_track_cover", lambda self, **scope: "")
    monkeypatch.setattr(asgi_routes, "probe_loop_source_duration", lambda path: 100)

    source_path = Path(app.config["MUSIC_DIR"]) / "Artist" / "Song.mp3"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(b"source-audio")
    output_path = Path(app.config["DATA_DIR"]) / "loops" / "new-loop.mp3"
    output_path.parent.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(asgi_routes.uuid, "uuid4", lambda: SimpleNamespace(hex="loop-new"))

    def fake_create_loop_file(config, resolved_source_path, start_seconds, end_seconds, loop_id, **scope):
        assert resolved_source_path == source_path.resolve()
        assert start_seconds == 1.5
        assert end_seconds == 4.5
        assert loop_id == "loop-new"
        output_path.write_bytes(b"loop-audio")
        return output_path

    monkeypatch.setattr(asgi_routes, "create_loop_file", fake_create_loop_file)
    monkeypatch.setattr(
        asgi_routes,
        "resolve_configured_media_path",
        lambda config, raw_path: source_path.resolve() if raw_path == str(source_path) else None,
    )
    persisted_loops = []
    monkeypatch.setattr(asgi_routes, "add_loop", lambda config, item, **scope: persisted_loops.insert(0, item) or item)
    monkeypatch.setattr(asgi_routes, "load_loops", lambda config, **scope: list(persisted_loops))

    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    asgi_app.state.flask_app = _NoFlaskBridge()
    asgi_app.state.library_state["file_cache"] = {
        str(source_path.resolve()): {
            "artist": "Track Artist",
            "title": "Track Title",
            "album": "Track Album",
        },
    }
    create_status, _create_headers, create_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/loops/create",
        json_body={
            "name": "Chorus Loop",
            "source_path": str(source_path),
            "start_seconds": 1.5,
            "end_seconds": 4.5,
        },
    )
    pitch_status, _pitch_headers, pitch_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/loops/pitch-preview",
        json_body={"loop_id": "loop-new", "semitones": "bad"},
    )
    reorder_status, _reorder_headers, reorder_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/loops/reorder",
        json_body={"ordered_ids": "loop-new"},
    )

    assert create_status == 200
    create_payload = _decode_json(create_body)
    assert create_payload["ok"] is True
    assert create_payload["loop"]["id"] == "loop-new"
    assert create_payload["loop"]["artist"] == "Track Artist"
    assert pitch_status == 400
    assert _decode_json(pitch_body) == {"ok": False, "error": "Invalid pitch value"}
    assert reorder_status == 400
    assert _decode_json(reorder_body) == {"ok": False, "error": "ordered_ids must be a list"}


def test_asgi_loop_pitch_preview_uses_owned_stored_legacy_artifact(
    app,
    monkeypatch,
):
    _authorize_loop_fixture(monkeypatch)
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    canonical_loop = Path(app.config["DATA_DIR"]) / "loops" / "legacy-loop.mp3"
    canonical_loop.parent.mkdir(parents=True, exist_ok=True)
    canonical_loop.write_bytes(b"current-loop")
    legacy_loop = (
        Path(app.config["DATA_DIR"]).parent
        / "legacy-data"
        / "loops"
        / "legacy-loop.mp3"
    )
    legacy_loop.parent.mkdir(parents=True, exist_ok=True)
    legacy_loop.write_bytes(b"legacy-loop")
    monkeypatch.setattr(
        "music_app.services.loops.load_loops",
        lambda _config, **scope: [{"id": "legacy-loop", "path": str(canonical_loop)}],
    )

    monkeypatch.setattr("music_app.services.loops.SavedLoopsPostgresAdapter.is_unique_scoped_artifact", lambda self, **scope: True)

    captured_sources = []

    def fake_create_pitch_preview_file(config, loop_id, source_path, semitones, **scope):
        captured_sources.append(source_path)
        assert loop_id == "legacy-loop"
        assert semitones == 2
        return (
            "legacy-loop_pplus2",
            Path(config["DATA_DIR"]) / "loop_previews" / "legacy-loop_pplus2.mp3",
        )

    monkeypatch.setattr(asgi_routes, "create_pitch_preview_file", fake_create_pitch_preview_file)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    asgi_app.state.flask_app = _NoFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/loops/pitch-preview",
        json_body={"loop_id": "legacy-loop", "semitones": 2},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "preview_id": "legacy-loop_pplus2",
        "media_url": "/loops/pitch-preview/legacy-loop_pplus2",
        "semitones": 2,
    }
    assert captured_sources == [canonical_loop.resolve()]


def test_asgi_create_loop_from_saved_parent_uses_parent_metadata_and_media_path(app, monkeypatch):
    _authorize_loop_fixture(monkeypatch)
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes
    from music_app.services.saved_loops_postgres import SavedLoopsPostgresAdapter
    monkeypatch.setattr(SavedLoopsPostgresAdapter, "resolve_scoped_source", lambda self, **scope: (11, None))
    monkeypatch.setattr(SavedLoopsPostgresAdapter, "get_scoped_track_cover", lambda self, **scope: "")
    monkeypatch.setattr(asgi_routes, "probe_loop_source_duration", lambda path: 100)

    parent_source_path = Path(app.config["DATA_DIR"]) / "loops" / "parent-loop.mp3"
    parent_source_path.parent.mkdir(parents=True, exist_ok=True)
    parent_source_path.write_bytes(b"parent-loop-audio")
    output_path = Path(app.config["DATA_DIR"]) / "loops" / "child-loop.mp3"
    parent_loop = {
        "id": "parent-loop",
        "start_seconds": 60, "end_seconds": 80,
        "artist": "Parent Artist",
        "title": "Parent Title",
        "album": "Parent Album",
        "cover_path": "C:/covers/parent.jpg",
    }

    monkeypatch.setattr(asgi_routes.uuid, "uuid4", lambda: SimpleNamespace(hex="child-loop"))
    monkeypatch.setattr(
        asgi_routes,
        "get_loop",
        lambda config, loop_id, **scope: parent_loop if loop_id == "parent-loop" else None,
    )
    monkeypatch.setattr(
        asgi_routes,
        "resolve_loop_media_path",
        lambda config, loop_id, **scope: parent_source_path if loop_id == "parent-loop" else None,
    )

    def fail_track_source_resolution(config, raw_path):
        raise AssertionError(f"saved-parent loop creation resolved track source path {raw_path}")

    def fake_create_loop_file(config, resolved_source_path, start_seconds, end_seconds, loop_id, **scope):
        assert resolved_source_path == parent_source_path
        assert start_seconds == 2.0
        assert end_seconds == 5.0
        assert loop_id == "child-loop"
        output_path.write_bytes(b"child-loop-audio")
        return output_path

    persisted_loops = []
    monkeypatch.setattr(asgi_routes, "resolve_configured_media_path", fail_track_source_resolution)
    monkeypatch.setattr(asgi_routes, "create_loop_file", fake_create_loop_file)
    monkeypatch.setattr(asgi_routes, "add_loop", lambda config, item, **scope: persisted_loops.insert(0, item) or item)
    monkeypatch.setattr(asgi_routes, "load_loops", lambda config, **scope: list(persisted_loops))

    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    asgi_app.state.flask_app = _NoFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/loops/create",
        json_body={
            "name": "Child Loop",
            "source_loop_id": "parent-loop",
            "source_path": "ignored-track-source.mp3",
            "start_seconds": 2,
            "end_seconds": 5,
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["ok"] is True
    assert payload["loop"]["id"] == "child-loop"
    assert payload["loop"]["artist"] == "Parent Artist"
    assert payload["loop"]["title"] == "Parent Title"
    assert payload["loop"]["album"] == "Parent Album"
    assert payload["loop"]["cover_url"] == "/cover?loop_id=child-loop"
    assert persisted_loops[0]["cover_path"] == "C:/covers/parent.jpg"
    assert payload["loop"]["parent_loop_id"] == "parent-loop"
    assert (payload["loop"]["original_start_seconds"], payload["loop"]["original_end_seconds"]) == (62, 65)
    assert payload["loops"][0]["parent_loop_id"] == "parent-loop"


def test_asgi_delete_loop_returns_404_when_loop_dependency_reports_missing(app, monkeypatch):
    _authorize_loop_fixture(monkeypatch)
    from music_app.routes import api_wave_b_asgi_routes as asgi_routes

    monkeypatch.setattr(asgi_routes, "delete_loop", lambda config, loop_id, **scope: (False, []))

    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    asgi_app.state.flask_app = _NoFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/loops/delete",
        json_body={"loop_id": "missing-loop"},
    )

    assert status == 404
    assert _decode_json(body) == {"ok": False, "error": "Loop was not found"}


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("POST", "/playlists", {"title": "Late Night Queue"}),
        ("DELETE", "/playlists/playlist-1", None),
        ("POST", "/playlists/playlist-1/items", {"track_ref": "track-1"}),
        ("DELETE", "/playlists/playlist-1/items/item-1", None),
        ("PUT", "/playlists/playlist-1/cover", {"cover_asset_ref": "cover-1"}),
        ("POST", "/playlists/playlist-1/access-grants", {"viewer_ref": "user-2", "role": "editor"}),
        ("PATCH", "/playlists/playlist-1/access-grants/grant-1", {"role": "viewer"}),
        ("DELETE", "/playlists/playlist-1/access-grants/grant-1", None),
        ("POST", "/playlists/derived-popular-tracks", {"source_kind": "album_top", "songs_per_album": 3}),
        ("POST", "/playlists/playlist-1/regenerate-derived-items", {"songs_per_album": 4}),
        ("POST", "/playlists/playlist-1/default-sort", {"sort_key": "popularity", "sort_direction": "desc"}),
        (
            "POST",
            "/playlists/playlist-1/playback-settings",
            {"playback_mode": "shuffle", "listen_to_suggestions_after_playlist": True},
        ),
    ],
)
def test_asgi_playlist_reserved_mutation_gaps_preserve_409_contracts(
    app,
    method: str,
    path: str,
    json_body: Mapping[str, object] | None,
):
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    asgi_app.state.flask_app = _NoFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        method,
        path,
        json_body=json_body,
    )

    assert status == 409
    assert _decode_json(body) == {
        "ok": False,
        "error": "Playlist mutations land on the dedicated /playlists route family in later phases.",
    }


def test_asgi_track_preferences_write_persists_in_selected_postgres_store_without_json(
    app,
    track_preferences_postgres_runtime,
):
    track_ref = _track_ref(app)
    asgi_app = _make_asgi_app()

    status, _headers, body = _post_track_preference(
        asgi_app,
        app,
        track_ref=track_ref,
        track_preference={"rating": 5, "love_tier": "Obsessed"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "actor_id": "1",
        "track_ref": InMemoryTrackReferences.reference(track_ref),
        "track_preference": {
            "rating": 5,
            "love_tier": "obsessed",
            "allowed_actions": {
                "client_surface_class": "private_web",
                "can_rate": True,
                "can_set_love_tier": True,
            },
        },
    }
    assert track_preferences_postgres_runtime.payload == {
        "version": 1,
        "actors": {
            "local": {
                "track_preferences": {
                    track_ref: {
                        "rating": 5,
                        "love_tier": "obsessed",
                    },
                },
            },
        },
    }
    assert not (Path(app.config["DATA_DIR"]) / "track_preferences.json").exists()


def test_track_preference_media_ref_resolves_inside_authorized_server_boundary(monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes

    actor = SimpleNamespace(account_id=8, current_library_id=23)
    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=actor),
        app=SimpleNamespace(state=SimpleNamespace(
            config={"database": "app"},
            auth_policy_config={"hmac": {"secret": "x" * 32, "key_version": 1}},
        )),
    )
    calls = []

    class FakePlaybackReferences:
        def __init__(self, config):
            calls.append(("config", config))

        def resolve_resume_library_paths(self, resolved_actor, refs):
            calls.append(("resolve", resolved_actor, refs))
            return {"opaque-media-ref": r"C:\Music\Artist\Loose\song.flac"}

    monkeypatch.setattr(routes, "PlaybackReferenceService", FakePlaybackReferences, raising=False)

    assert routes._resolve_track_preference_ref(
        request, {"media_ref": "opaque-media-ref"},
    ) == r"C:\Music\Artist\Loose\song.flac"
    assert calls == [
        ("config", {
            "database": "app",
            "hmac": {"secret": "x" * 32, "key_version": 1},
        }),
        ("resolve", actor, ["opaque-media-ref"]),
    ]


def test_track_preference_raw_ref_requires_current_library_owner_even_with_path_grant(monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes

    actor = SimpleNamespace(
        current_library_id=23,
        library_relationships=(SimpleNamespace(library_id=23, is_primary_owner=False),),
    )
    request = SimpleNamespace(state=SimpleNamespace(current_actor=actor))
    monkeypatch.setattr(
        routes,
        "allowed_actions_for_request",
        lambda *_args, **_kwargs: SimpleNamespace(as_payload=lambda: {"library.paths.read": True}),
    )

    with pytest.raises(routes.PlaybackContractError) as exc_info:
        routes._resolve_track_preference_ref(request, {"track_ref": r"C:\Music\private.flac"})

    assert exc_info.value.status_code == 403


def test_asgi_track_preference_media_ref_response_does_not_return_resolved_path(app, monkeypatch):
    from music_app.routes import api_wave_b_asgi_routes as routes

    raw_path = r"C:\Music\Artist\Loose\song.flac"
    asgi_app = _make_asgi_app()

    class FakePlaybackReferences:
        def __init__(self, _config):
            pass

        def resolve_resume_library_paths(self, _actor, refs):
            return {refs[0]: raw_path}

    monkeypatch.setattr(routes, "PlaybackReferenceService", FakePlaybackReferences)
    monkeypatch.setattr(
        routes,
        "save_track_preference",
        lambda *_args, **_kwargs: {
            "actor_id": "1",
            "track_ref": raw_path,
            "track_preference": {
                "rating": 5,
                "love_tier": "off",
                "allowed_actions": {"can_rate": True, "can_set_love_tier": True},
            },
        },
    )

    status, _headers, body = _post_track_preference(
        asgi_app,
        app,
        media_ref="opaque-media-ref",
        track_preference={"rating": 5},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["media_ref"] == "opaque-media-ref"
    assert "track_ref" not in payload
    assert raw_path not in body.decode("utf-8")


def test_asgi_track_preferences_write_ignores_stale_json_when_postgres_selected(
    app,
    track_preferences_postgres_runtime,
):
    track_ref = _track_ref(app)
    stale_path = Path(app.config["DATA_DIR"]) / "track_preferences.json"
    stale_path.write_text(
        (
            '{"version": 1, "actors": {"local": {"track_preferences": '
            '{"C:/Music/stale.flac": {"rating": 1, "love_tier": "obsessed"}}}}}'
        ),
        encoding="utf-8",
    )
    asgi_app = _make_asgi_app()

    status, _headers, body = _post_track_preference(
        asgi_app,
        app,
        track_ref=track_ref,
        track_preference={"rating": 5, "love_tier": "Obsessed"},
    )

    assert status == 200
    assert _decode_json(body)["track_ref"] == InMemoryTrackReferences.reference(track_ref)
    assert track_preferences_postgres_runtime.payload["actors"]["local"]["track_preferences"] == {
        track_ref: {"rating": 5, "love_tier": "obsessed"}
    }
    assert stale_path.exists()


def test_asgi_track_preferences_write_rehydrates_album_detail_track_rows(
    app,
    monkeypatch,
    track_preferences_postgres_runtime,
):
    from music_app.routes import api_read_asgi_routes as asgi_read_routes
    from music_app.services.album_details import build_album_detail_payload

    track_ref = _track_ref(app)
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
            year=None,
            release_date=None,
            edition="",
            album_rating=None,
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
                    year=None,
                    release_date=None,
                    edition="",
                    album_rating=None,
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
                ),
            ],
            is_compilation=False,
            library_root_id=None,
            library_root_category=None,
            root_provenance=None,
        ),
    ]
    app.library_state["file_cache"] = {}
    app.library_state["scan_in_progress"] = False

    class FakePostgresLibraryBrowseRepository:
        def __init__(self, config):
            assert config is app.config
            self.config = config

        def build_album_detail_payload(self, album_key, *, client_surface_class=None):
            return build_album_detail_payload(
                album_key,
                client_surface_class=client_surface_class,
                config=self.config,
                library_state=app.library_state,
            )

    monkeypatch.setattr(
        asgi_read_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresLibraryBrowseRepository,
    )
    # Cover identity repair would wait out the pool timeout on the unreachable placeholder database.
    monkeypatch.setattr(asgi_read_routes, "_repair_album_detail_cover_identity", lambda *_args: None)
    asgi_app = _make_asgi_app()

    save_status, _save_headers, _save_body = _post_track_preference(
        asgi_app,
        app,
        track_ref=track_ref,
        track_preference={"rating": 4, "love_tier": "Loved"},
    )
    detail_status, _detail_headers, detail_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/album-details",
        query={"album_key": "album-1"},
    )

    assert save_status == 200
    assert detail_status == 200
    track_row = _decode_json(detail_body)["album"]["track_rows"][0]
    assert track_row["track_preference"] == {
        "rating": 4,
        "love_tier": "loved",
        "allowed_actions": {
            "client_surface_class": "private_web",
            "can_rate": True,
            "can_set_love_tier": True,
        },
    }
    assert track_row["can_edit_preferences"] is True


@pytest.mark.parametrize(
    ("track_preference", "expected_error"),
    [
        (
            {"love_tier": "Obssesed"},
            "Track preference love_tier must be off, loved, or obsessed.",
        ),
        (
            {"rating": "five", "love_tier": "Loved"},
            "Track preference rating must be null or an integer between 1 and 5.",
        ),
    ],
)
def test_asgi_track_preferences_write_preserves_validation_errors(
    app,
    track_preferences_postgres_runtime,
    track_preference,
    expected_error,
):
    asgi_app = _make_asgi_app()

    status, _headers, body = _post_track_preference(
        asgi_app,
        app,
        track_ref=_track_ref(app),
        track_preference=track_preference,
    )

    assert status == 400
    assert _decode_json(body) == {"ok": False, "error": expected_error}


def test_asgi_track_preferences_write_explicit_clear_removes_store_entry(
    app,
    track_preferences_postgres_runtime,
):
    track_ref = _track_ref(app)
    asgi_app = _make_asgi_app()

    save_status, _save_headers, _save_body = _post_track_preference(
        asgi_app,
        app,
        track_ref=track_ref,
        track_preference={"rating": 5, "love_tier": "Obsessed"},
    )
    clear_status, _clear_headers, clear_body = _post_track_preference(
        asgi_app,
        app,
        track_ref=track_ref,
        track_preference={"rating": None, "love_tier": "off"},
    )

    assert save_status == 200
    assert clear_status == 200
    payload = _decode_json(clear_body)
    assert payload["track_preference"]["rating"] is None
    assert payload["track_preference"]["love_tier"] == "off"
    assert track_preferences_postgres_runtime.payload["actors"]["local"]["track_preferences"] == {}
    assert not (Path(app.config["DATA_DIR"]) / "track_preferences.json").exists()


def test_asgi_track_preferences_write_partial_updates_preserve_saved_fields(
    app,
    track_preferences_postgres_runtime,
):
    track_ref = _track_ref(app)
    asgi_app = _make_asgi_app()

    save_status, _save_headers, _save_body = _post_track_preference(
        asgi_app,
        app,
        track_ref=track_ref,
        track_preference={"rating": 5, "love_tier": "Loved"},
    )
    rating_status, _rating_headers, rating_body = _post_track_preference(
        asgi_app,
        app,
        track_ref=track_ref,
        track_preference={"rating": 2},
    )
    love_status, _love_headers, love_body = _post_track_preference(
        asgi_app,
        app,
        track_ref=track_ref,
        track_preference={"love_tier": "Obsessed"},
    )

    assert save_status == 200
    assert rating_status == 200
    rating_payload = _decode_json(rating_body)
    assert rating_payload["track_preference"]["rating"] == 2
    assert rating_payload["track_preference"]["love_tier"] == "loved"
    assert love_status == 200
    love_payload = _decode_json(love_body)
    assert love_payload["track_preference"]["rating"] == 2
    assert love_payload["track_preference"]["love_tier"] == "obsessed"
    assert track_preferences_postgres_runtime.payload["actors"]["local"]["track_preferences"][track_ref] == {
        "rating": 2,
        "love_tier": "obsessed",
    }
    assert not (Path(app.config["DATA_DIR"]) / "track_preferences.json").exists()


def test_asgi_track_preferences_write_projects_client_surface_from_query_and_header(
    app,
    track_preferences_postgres_runtime,
):
    track_ref = _track_ref(app)
    asgi_app = _make_asgi_app()

    query_status, _query_headers, query_body = _post_track_preference(
        asgi_app,
        app,
        track_ref=track_ref,
        track_preference={"rating": 4, "love_tier": "Loved"},
        query={"client_surface": "TV"},
    )
    header_status, _header_headers, header_body = _post_track_preference(
        asgi_app,
        app,
        track_ref=track_ref,
        track_preference={"rating": 5},
        headers={"X-Album-Haven-Client-Surface-Class": "mobile"},
    )

    assert query_status == 200
    query_payload = _decode_json(query_body)
    assert query_payload["track_preference"]["allowed_actions"]["client_surface_class"] == "tv"
    assert header_status == 200
    header_payload = _decode_json(header_body)
    assert header_payload["track_preference"]["allowed_actions"]["client_surface_class"] == "mobile"


def test_asgi_playlist_reserved_mutations_and_track_preferences_preserve_contracts(
    app,
    track_preferences_postgres_runtime,
):
    track_ref = _track_ref(app)
    upload_body, content_type = _multipart_body(
        field_name="playlist_file",
        filename="road-trip.m3u",
        content=b"#EXTM3U\n",
    )
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    asgi_app.state.flask_app = _NoFlaskBridge()

    create_status, _create_headers, create_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/playlists",
        headers={"content-type": content_type},
        body=upload_body,
    )
    update_status, _update_headers, update_body = _run_asgi_request(
        asgi_app,
        "PATCH",
        "/playlists/playlist-1",
        json_body={"title": "Later Night Queue"},
    )
    item_reorder_status, _item_reorder_headers, item_reorder_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/playlists/playlist-1/items/reorder",
        json_body={"ordered_item_refs": ["item-2", "item-1"]},
    )
    cover_delete_status, _cover_delete_headers, cover_delete_body = _run_asgi_request(
        asgi_app,
        "DELETE",
        "/playlists/playlist-1/cover",
    )
    preference_status, _preference_headers, preference_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/track-preferences",
        query={"client_surface": "TV"},
        json_body={
            "track_ref": track_ref,
            "track_preference": {
                "rating": 4,
                "love_tier": "Loved",
            },
        },
    )
    header_preference_status, _header_preference_headers, header_preference_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/track-preferences",
        headers={"X-Album-Haven-Client-Surface-Class": "mobile"},
        json_body={
            "track_ref": track_ref,
            "track_preference": {
                "rating": 5,
            },
        },
    )

    assert create_status == 409
    assert _decode_json(create_body) == {
        "ok": False,
        "error": (
            "Supported local playlist files must use the separate local-playlist import flow "
            "instead of the ordinary /playlists create route."
        ),
        "import_route": "/utilities/imports/local-playlists/import",
        "analyze_route": "/utilities/imports/local-playlists/analyze",
        "supported_extensions": [".fpl", ".m3u", ".m3u8", ".pls"],
    }
    assert update_status == 409
    assert _decode_json(update_body) == {
        "ok": False,
        "error": "Playlist mutations land on the dedicated /playlists route family in later phases.",
    }
    assert item_reorder_status == 409
    assert _decode_json(item_reorder_body) == {
        "ok": False,
        "error": "Playlist mutations land on the dedicated /playlists route family in later phases.",
    }
    assert cover_delete_status == 409
    assert _decode_json(cover_delete_body) == {
        "ok": False,
        "error": "Playlist mutations land on the dedicated /playlists route family in later phases.",
    }
    assert preference_status == 200
    preference_payload = _decode_json(preference_body)
    assert preference_payload["ok"] is True
    assert preference_payload["track_preference"]["love_tier"] == "loved"
    assert preference_payload["track_preference"]["allowed_actions"]["client_surface_class"] == "tv"
    assert header_preference_status == 200
    header_preference_payload = _decode_json(header_preference_body)
    assert header_preference_payload["ok"] is True
    assert header_preference_payload["track_preference"]["rating"] == 5
    assert header_preference_payload["track_preference"]["allowed_actions"]["client_surface_class"] == "mobile"

def _authorize_loop_fixture(monkeypatch):
    from music_app.services import current_actor_asgi
    from types import SimpleNamespace
    actor = SimpleNamespace(account_id=7, current_library_id=9, is_authenticated=True,
        library_relationships=(SimpleNamespace(library_id=9, membership_role="owner", is_primary_owner=True),))
    async def resolve_actor(_request): return actor
    monkeypatch.setattr(current_actor_asgi, "current_actor_from_request", resolve_actor)


def test_lastfm_total_answers_from_memory_and_only_a_refresh_contacts_lastfm(monkeypatch):
    """Settings > Integrations waited ~2.3 s on the live Last.fm total every time."""
    from music_app.routes import api_wave_b_asgi_routes as routes

    calls = []

    def total(_config, *, session):
        calls.append(session)
        if len(calls) > 1:
            raise routes.LastfmError("offline")
        return 1234

    monkeypatch.setattr(routes, "get_lastfm_total_scrobbles", total)
    routes._LASTFM_TOTAL_CACHE.pop(987, None)
    read = lambda refresh, scrobbled=5: routes._lastfm_total_scrobbles(
        {}, account_id=987, session="s", refresh=refresh, scrobbled=scrobbled,
    )
    try:
        # Opening the page never waits on Last.fm: nothing remembered yet, not current.
        assert read(False) == (None, False)
        assert calls == []
        assert read(True) == (1234, True)
        assert read(True) == (1234, True)
        assert read(False) == (1234, True)
        assert len(calls) == 1
        # A scrobble recorded since the total was read makes it stale at once.
        assert read(False, scrobbled=6) == (1234, False)
        assert len(calls) == 1
        # An expired total is still shown at once; a failed refresh keeps it. Read one window before now: a
        # just-booted runner's monotonic clock can be younger than the window, so 0.0 is no expired time.
        routes._LASTFM_TOTAL_CACHE[987] = (time.monotonic() - routes._LASTFM_TOTAL_TTL_SECONDS - 1, 5, 1234)
        assert read(False) == (1234, False)
        assert len(calls) == 1
        assert read(True) == (1234, False)
        assert len(calls) == 2
    finally:
        routes._LASTFM_TOTAL_CACHE.pop(987, None)


def test_lastfm_submission_progress_reports_what_the_optimistic_page_confirms_or_rolls_back(app, monkeypatch):
    """Owner (2026-11-21): the page shows Submit's expected result at once. Each progress
    read must report the worker's state and the store's saved counts, so the page confirms
    them when the run ends and rolls back with the readable error when it fails."""
    from music_app.routes import api_wave_b_asgi_routes as routes
    from music_app.services import lastfm_retry

    submissions = {}
    monkeypatch.setattr(lastfm_retry, "_SUBMISSIONS", submissions)
    saved = {"listen_history_count": 17, "pending_scrobble_count": 120, "too_old_scrobble_count": 0}
    monkeypatch.setattr(routes, "build_listen_history_status_counts", lambda config, *, account_id, library_id: dict(saved))
    monkeypatch.setattr(routes, "get_saved_lastfm_session", lambda *_args, **_kwargs: pytest.fail("progress reads never ask Last.fm"))
    # Main's summary carries playback statistics; this route test has no database for them.
    monkeypatch.setattr(routes, "_playback_statistics", lambda config, *, account_id, library_id: None)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state

    def progress():
        status, _headers, body = _run_asgi_request(
            asgi_app, "GET", "/utilities/integrations/lastfm/scrobbles", query={"progress": "1"},
        )
        assert status == 200
        return _decode_json(body)

    submissions[1] = {"state": "running", "error": ""}
    assert progress() == {"ok": True, "scrobbled": 17, "pending": 120, "too_old": 0, "playback_statistics": None,
                          "can_submit": True,
                          "submission": {"state": "running", "error": ""}}

    # Confirmed: the run ended and the counts are what the worker saved.
    saved.update(listen_history_count=137, pending_scrobble_count=0)
    submissions[1] = {"state": "idle", "error": ""}
    assert progress()["submission"] == {"state": "idle", "error": ""}
    assert (progress()["scrobbled"], progress()["pending"]) == (137, 0)

    # Failed: the readable error, with the store's unchanged counts to roll back to.
    saved.update(listen_history_count=17, pending_scrobble_count=120)
    submissions[1] = {"state": "failed", "error": "Some pending scrobbles could not be submitted to Last.fm."}
    failed = progress()
    assert failed["submission"] == {"state": "failed", "error": "Some pending scrobbles could not be submitted to Last.fm."}
    assert (failed["scrobbled"], failed["pending"]) == (17, 120)


def _post_album_rating(app, monkeypatch, body, *, saved=True):
    from music_app.routes import api_wave_b_asgi_routes as routes

    writes = []

    class FakeRatings:
        def __init__(self, config):
            assert config is app.config

        def save_album_rating(self, album_key, rating, *, account_id, library_id):
            writes.append((album_key, rating, account_id, library_id))
            return saved

    monkeypatch.setattr(routes, "PostgresAlbumRatingsService", FakeRatings)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    status, _headers, response = _run_asgi_request(asgi_app, "POST", "/album-ratings", json_body=body)
    return status, _decode_json(response), writes


@pytest.mark.parametrize("rating", [1, 10, None])
def test_album_rating_write_saves_the_current_members_choice(app, monkeypatch, rating):
    status, payload, writes = _post_album_rating(app, monkeypatch, {"album_key": "album::one", "rating": rating})

    assert (status, payload) == (200, {"ok": True, "album_key": "album::one", "rating": rating})
    assert writes == [("album::one", rating, 1, 1)]


@pytest.mark.parametrize("body", [
    {"rating": 5}, {"album_key": " ", "rating": 5}, {"album_key": "album::one"},
    {"album_key": "album::one", "rating": 0}, {"album_key": "album::one", "rating": 11},
    {"album_key": "album::one", "rating": "5"}, {"album_key": "album::one", "rating": True},
])
def test_album_rating_write_rejects_an_unusable_choice(app, monkeypatch, body):
    status, payload, writes = _post_album_rating(app, monkeypatch, body)

    assert status == 400
    assert payload["ok"] is False
    assert writes == []


def test_album_rating_write_names_an_album_that_left_the_library(app, monkeypatch):
    status, payload, _writes = _post_album_rating(
        app, monkeypatch, {"album_key": "album::gone", "rating": 5}, saved=False,
    )

    assert status == 404
    assert payload["error"] == "This album is no longer in the library."


@pytest.mark.parametrize("query, stored, status, expected", [
    ({"track_ref": "song.flac"}, {"song.flac": {"rating": 4, "love_tier": "loved"}}, 200, {"rating": 4, "love_tier": "loved"}),
    ({"track_ref": "song.flac"}, {}, 200, None),
    ({}, {}, 400, None),
])
def test_track_preference_read_answers_one_song_for_the_signed_in_person(app, monkeypatch, query, stored, status, expected):
    from music_app.routes import api_wave_b_asgi_routes as routes

    reads = []

    def lookup(config, *, actor_id, account_id, library_id, track_refs):
        reads.append((actor_id, account_id, library_id, track_refs))
        return stored

    monkeypatch.setattr(routes, "build_track_preference_overlay_lookup", lookup)
    asgi_app = _make_asgi_app()
    asgi_app.state.config = app.config
    asgi_app.state.logger = app.logger
    asgi_app.state.library_state = app.library_state
    answered, _headers, response = _run_asgi_request(asgi_app, "GET", "/track-preferences", query=query)

    payload = _decode_json(response)
    assert answered == status
    if status == 200:
        assert payload["track_preference"] == (expected or routes.default_track_preference_overlay())
        assert reads == [("1", 1, 1, ["song.flac"])]
    else:
        assert payload["ok"] is False
        assert reads == []
