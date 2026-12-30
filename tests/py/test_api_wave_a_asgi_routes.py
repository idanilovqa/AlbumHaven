from __future__ import annotations

import asyncio
import json
from pathlib import Path
from threading import Event, Timer
from types import SimpleNamespace

import pytest
from starlette.concurrency import run_in_threadpool
from tests.py.asgi_testing import decode_json as _decode_json
from tests.py.asgi_testing import create_test_asgi_app
from tests.py.asgi_testing import configure_test_bootstrap_actor
from tests.py.asgi_testing import collect_route_paths as _collect_route_paths
from tests.py.asgi_testing import run_asgi_request as _run_asgi_request
from tests.py.asgi_testing import run_asgi_request_async as _run_asgi_request_async
from tests.py.asgi_testing import runtime_app_from_asgi_app
from tests.py.asgi_testing import InMemoryTrackReferences
from tests.py.made_up_song_files import use_made_up_song_files

# Responses name each track file by its opaque reference (cover_reference_boundary).
track_reference = InMemoryTrackReferences.reference


def changed_files(payload):
    """Each changed file by its reference and fields (a track also carries its file name and format)."""
    return [{"path": item["path"], "fields": item["fields"]} for item in payload["changed_files"]]
from music_app.services.library_roots import normalize_library_root_settings
from tests.py.test_settings_measured_listen_ledger import ledger


@pytest.fixture(autouse=True)
def _made_up_song_files(monkeypatch):
    use_made_up_song_files(monkeypatch)


@pytest.fixture(autouse=True)
def _version_link_albums_from_published_state(request, monkeypatch):
    """POST /versions/mark reads its two albums by key from Postgres (H7); these route tests keep their
    albums in the test app's published state, so the stand-in answers the keyed read from there."""
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    def load_version_link_albums(_config, album_keys):
        library_state = request.getfixturevalue("asgi_app").state.library_state
        albums = {
            album.key: album for album in library_state.get("albums") or () if album.key in set(album_keys)
        }
        return albums, dict((library_state.get("relation_views") or {}).get("alias_to_canonical") or {})

    monkeypatch.setattr(asgi_routes, "load_version_link_albums", load_version_link_albums)


@pytest.fixture
def app(tmp_path, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    class FakeTagEditIntentRepository:
        def __init__(self, config):
            self.config = config

        received_statuses = {}
        # No catch-up is queued for a failed save in these route tests.
        prepared_intent_id = ""

        def intent_lease(self, request_id=""):
            return self

        def request_status(self, request_id):
            return self.received_statuses.get(request_id)

        def release(self):
            pass

        def prepare_intent(self, *, library_root_identity, changes):
            assert library_root_identity == "test-root"
            assert changes
            return "intent-test"

        def mark_files_verified(self, _intent_id):
            return None

        def complete(self, _intent_id, *, exception_updates=None, **_kwargs):
            if exception_updates:
                asgi_routes.set_track_exception_overrides(
                    self.config,
                    dict(exception_updates),
                )

        def complete_in_transaction(self, *_args, **_kwargs):
            return None

        def mark_terminal(self, *_args, **_kwargs):
            return None

        def mark_recovery_failed(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(
        asgi_routes,
        "PostgresTagEditIntentRepository",
        FakeTagEditIntentRepository,
    )
    monkeypatch.setattr(
        asgi_routes,
        "library_root_cache_identity",
        lambda _config: "test-root",
    )
    return runtime_app_from_asgi_app(create_test_asgi_app(tmp_path, monkeypatch))


def _make_asgi_app():
    from music_app import create_asgi_app

    asgi_app = create_asgi_app()
    configure_test_bootstrap_actor(asgi_app)
    return asgi_app


def test_authoritative_edit_tags_failure_preserves_retry_classification():
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services.save_tasks import create_save_task, update_save_task

    task_id = create_save_task("edit-tags")
    update_save_task(
        task_id,
        status="failed",
        error="postgres commit failed",
        failure_stage="persistence",
        edit_outcome="failed_rolled_back",
    )

    payload, status = routes._authoritative_edit_tags_response(
        {"ok": True, "save_task_id": task_id},
        total_ms=12.5,
    )

    assert status == 500
    assert payload["failure_stage"] == "persistence"
    assert payload["edit_outcome"] == "failed_rolled_back"


@pytest.mark.parametrize('scenario', ['foreign', 'stale', 'forged-values', 'revoked-proposal'])
def test_suggested_tag_apply_revalidates_scoped_target_and_physical_tags_before_io(app, asgi_app, monkeypatch, tmp_path, scenario):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import metadata
    from music_app.services.problem_suggestions import build_problem_suggestions

    source = tmp_path / 'proposal-track.flac'
    source.write_bytes(b'fixture metadata source')
    track_path = str(source)
    stat = source.stat()
    entry = {'path': track_path, 'mtime': stat.st_mtime, 'size': stat.st_size, 'artist': 'JosÃ©', 'album': 'Album', 'album_artist': 'Artist', 'title': 'Song', 'disc_number': 1, 'track_number': 1, 'year': 2008}
    proposal = next(item for item in build_problem_suggestions(track_path, entry) if item['field'] == 'artist')
    app.config['ALBUM_HAVEN_APP_DATABASE_URL'] = 'postgresql://album_haven_app@localhost/app'
    app.config['PERSISTENCE_BACKENDS'] = {'library_browse': 'postgres'}
    reads = []

    class Repository:
        def __init__(self, config):
            pass

        def build_problem_suggestion_entries_by_paths(self, paths):
            assert paths == {track_path}
            return {} if scenario == 'foreign' else {track_path: entry}

        def alias_to_canonical_for_names(self, _names):
            return {}

        def build_problematic_file_detail_payload(self, album_key):
            assert album_key == 'album-alpha'
            return {'key': album_key, 'suggested_edits': [] if scenario == 'revoked-proposal' else [proposal]}

    def read_physical(path, fields):
        reads.append(str(path))
        assert scenario != 'foreign', 'foreign target must not read physical media'
        return {**entry, 'artist': 'Changed externally' if scenario == 'stale' else entry['artist']}

    monkeypatch.setattr(routes, 'PostgresLibraryBrowseRepository', Repository)
    monkeypatch.setattr(metadata, 'read_editable_tag_values', read_physical)
    monkeypatch.setattr(routes, '_apply_repairs_worker', lambda *_args: pytest.fail('invalid proposal cannot write'))
    monkeypatch.setattr(routes, 'create_save_task', lambda *_args: pytest.fail('invalid proposal cannot queue save'))
    monkeypatch.setattr(routes, 'validate_structural_tag_edit_for_config', lambda **_kwargs: None)
    status, _, body = _run_asgi_request(asgi_app, 'POST', '/utilities/edit-tags', json_body={
        'confirmed': True, 'proposal_ids': [proposal['id']],
        'album': {'key': 'album-alpha', 'name': 'Album', 'album_artist': 'Artist', 'tracks': [{'path': track_path}]},
        'updates': {track_path: {'artist': 'Forged desired value' if scenario == 'forged-values' else 'José'}},
    })
    payload = _decode_json(body)
    assert status == 409
    assert payload['ok'] is False
    assert payload['proposal_status'] == 'stale'
    assert reads == ([] if scenario == 'foreign' else [track_path])



def test_suggested_tag_apply_hydrates_verified_proposal_without_mutating_shared_state(
    app, asgi_app, monkeypatch, tmp_path,
):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services import metadata
    from music_app.services.problem_suggestions import build_problem_suggestions

    source = tmp_path / "proposal-track.flac"
    source.write_bytes(b"fixture metadata source")
    track_path = str(source)
    sibling_path = str(tmp_path / "sibling.flac")
    stat = source.stat()
    entry = {
        "path": track_path, "mtime": stat.st_mtime, "size": stat.st_size,
        "artist": "Jos\u00c3\u00a9", "album": "Album", "album_artist": "Artist",
        "title": "Song", "disc_number": 1, "track_number": 1, "year": 2008,
    }
    proposal = next(item for item in build_problem_suggestions(track_path, entry)
                    if item["field"] == "artist")
    updates = {track_path: {"artist": "Jos\u00e9"}}
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    shared_state = asgi_app.state.library_state
    shared_cache = {"unrelated": {"title": "Unrelated track"}}
    shared_state["file_cache"] = shared_cache
    original_state = dict(shared_state)
    events = []

    class Repository:
        def __init__(self, _config):
            pass

        def build_problem_suggestion_entries_by_paths(self, paths):
            assert paths == {track_path}
            return {track_path: entry}

        def alias_to_canonical_for_names(self, _names):
            return {}

        def build_problematic_file_detail_payload(self, album_key):
            assert album_key == "album-alpha"
            events.append("eligibility")
            return {"suggested_edits": [proposal]}

        def build_album_payloads_by_track_paths(self, paths):
            assert paths == {track_path}
            events.append("albums")
            return [{"tracks": [{"path": track_path}, {"path": sibling_path}]}]

        def build_track_file_entries_by_paths(self, paths, *, as_scanned=False):
            assert paths == {track_path, sibling_path}
            events.append("entries")
            return {track_path: entry, sibling_path: {"path": sibling_path}}

    def read_physical(path, fields):
        assert str(path) == track_path
        assert "edition" in fields
        events.append("physical")
        return entry

    def inspect_validated_request(**kwargs):
        try:
            events.append("handler")
            request_state = kwargs["get_state"]()
            assert request_state is not shared_state
            verified = kwargs["validate_proposals"](request_state, kwargs["updates"])
            assert verified == updates
            assert request_state["file_cache"][sibling_path] == {"path": sibling_path}
            assert request_state["file_cache"][track_path] == entry
            assert request_state["file_cache"] is not shared_cache
            return {"ok": True, "changed_count": 0}
        finally:
            kwargs["structural_tag_edit_reservation"].release()

    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(metadata, "read_editable_tag_values", read_physical)
    monkeypatch.setattr(routes, "handle_edit_tags_request", inspect_validated_request)
    status, _, body = _run_asgi_request(asgi_app, "POST", "/utilities/edit-tags", json_body={
        "confirmed": True, "proposal_ids": [proposal["id"]],
        "album": {"key": "album-alpha", "name": "Album", "album_artist": "Artist",
                  "tracks": [{"path": track_path}]},
        "updates": updates,
    })
    assert status == 200
    assert _decode_json(body)["ok"] is True
    assert events == ["handler", "physical", "eligibility", "albums", "entries"]
    assert shared_state == original_state
    assert shared_state["file_cache"] is shared_cache
    assert shared_cache == {"unrelated": {"title": "Unrelated track"}}


def test_an_edit_tags_save_is_accepted_while_the_library_updates(app, asgi_app, monkeypatch, tmp_path):
    # A library update (scan) in progress never refuses a save: the save goes on to the handler as usual. A
    # save the page gets no answer for waits in the page's pending saves and is sent again.
    from music_app.routes import api_wave_a_asgi_routes as routes

    track_path = str(tmp_path / "song.flac")
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    asgi_app.state.library_state["scan_in_progress"] = True
    reached = []

    def handle(**kwargs):
        reached.append(kwargs["updates"])
        release = getattr(kwargs.get("structural_tag_edit_reservation"), "release", None)
        if callable(release):
            release()
        return {"ok": True, "changed_count": 1}

    class Repository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, _paths):
            return [{"key": "album-alpha", "tracks": [{"path": track_path}]}]

        def build_track_file_entries_by_paths(self, paths):
            return {path: {"path": path, "title": "Old Title", "album": "Album", "album_artist": "Artist"} for path in paths}

    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(routes, "handle_edit_tags_request", handle)
    monkeypatch.setattr(routes, "validate_structural_tag_edit_for_config", lambda *_args, **_kwargs: None)
    status, _, body = _run_asgi_request(asgi_app, "POST", "/utilities/edit-tags", json_body={
        "confirmed": True,
        "album": {"key": "album-alpha", "name": "Album", "album_artist": "Artist", "tracks": [{"path": track_path}]},
        "updates": {track_path: {"title": "New Title"}},
    })
    assert status == 200, _decode_json(body)
    assert _decode_json(body)["ok"] is True
    assert reached == [{track_path: {"title": "New Title"}}]
    assert asgi_app.state.library_state["scan_in_progress"] is True


def _complete_mocked_edit_tags_save_task(**kwargs):
    from music_app.services.save_tasks import update_save_task
    from music_app.services.exception_overrides import set_track_exception_overrides

    try:
        if kwargs.get("exception_updates"):
            set_track_exception_overrides(
                kwargs["config"],
                dict(kwargs["exception_updates"]),
            )
        update_save_task(
            kwargs["task_id"],
            status="completed",
        )
    finally:
        release = getattr(kwargs.get("structural_tag_edit_reservation"), "release", None)
        if callable(release):
            release()


def _album(**values):
    defaults = {
        "key": "album",
        "name": "Album",
        "album_artist": "Artist",
        "artists": ["Artist"],
        "cover_path": None,
        "year": "1999",
        "edition": "",
        "album_rating": 0,
        "total_duration_seconds": 0,
        "tracks": [],
        "is_compilation": False,
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


def test_asgi_wave_a_routes_register_natively(asgi_app):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    route_paths = _collect_route_paths(asgi_app)
    for route_path in (
        "/library-settings",
        "/utilities/rules",
        "/utilities/rules/version-exceptions/revert",
        "/utilities/rules/problem-ignores",
        "/utilities/rules/problem-ignores/revert",
        "/versions/ignore",
        "/versions/mark",
        "/versions/unmark",
        "/utilities/move-album",
        "/utilities/save-task/{task_id}",
        "/utilities/repair-album",
        "/utilities/edit-tags",
    ):
        assert route_path in route_paths
    assert not hasattr(asgi_routes, "state")
    assert not hasattr(asgi_routes, "hydrate_library_from_disk")


def test_asgi_library_settings_routes_preserve_read_and_validation_payloads(app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    def load_root_settings(config, *, library_id, media_host_library_id):
        assert config is asgi_app.state.config
        assert (library_id, media_host_library_id) == (1, 1)
        return {
            "main_library_roots": [{"path": str(app.config["MUSIC_DIR"])}],
            "new_arrivals_roots": [],
            "hoard_roots": [],
        }

    monkeypatch.setattr(asgi_routes, "load_library_root_settings", load_root_settings)
    asgi_app = _make_asgi_app()

    read_status, _read_headers, read_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/library-settings",
    )
    invalid_status, _invalid_headers, invalid_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/library-settings",
        json_body={"settings": []},
    )

    assert read_status == 200
    read_payload = _decode_json(read_body)
    assert read_payload["ok"] is True
    assert read_payload["settings"]["main_library_roots"][0]["path"] == str(app.config["MUSIC_DIR"])
    assert invalid_status == 400
    assert _decode_json(invalid_body) == {
        "ok": False,
        "error": "Library settings payload must be an object.",
    }


def test_asgi_library_settings_read_uses_asgi_config_without_flask_bridge(app, asgi_app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    def fail_flask_app(_request):
        raise AssertionError("GET /library-settings must not read through the Flask bridge")

    def fake_load_library_root_settings(config, *, library_id, media_host_library_id):
        assert config is asgi_app.state.config
        assert (library_id, media_host_library_id) == (1, 1)
        return {
            "main_library_roots": [{"path": str(app.config["MUSIC_DIR"])}],
            "new_arrivals_roots": [],
            "hoard_roots": [],
        }

    assert not hasattr(asgi_routes, "_flask_app")
    monkeypatch.setattr(asgi_routes, "load_library_root_settings", fake_load_library_root_settings)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/library-settings",
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload == {
        "ok": True,
        "allowed_actions": {
            "library.settings.manage": True,
            "library.filesystem.browse": True,
            "library.paths.read": True,
            "library.files.edit_tags": True,
        },
        "settings": {
            "main_library_roots": [{"path": str(app.config["MUSIC_DIR"])}],
            "new_arrivals_roots": [],
            "hoard_roots": [],
        },
        "held_roots": [],
    }


def test_asgi_library_settings_write_uses_asgi_state_without_bridge_context(app, asgi_app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("POST /library-settings must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("POST /library-settings must not read through _flask_app")

    class FatalFlaskBridge:
        def __getattr__(self, name):
            raise AssertionError(f"POST /library-settings must not read bridge app attribute {name}")

    calls: list[dict[str, object]] = []
    refresh_calls: list[dict[str, object]] = []
    watcher_root_calls: list[list[dict[str, object]]] = []

    def fake_start_background_refresh_for_state(library_state, config, logger, **kwargs):
        assert library_state is asgi_app.state.library_state
        assert config is asgi_app.state.config
        refresh_calls.append(
            {
                "library_state": library_state,
                "config": config,
                "logger": logger,
                "force": kwargs["force"],
                "scan_mode": kwargs["scan_mode"],
            }
        )
        library_state["scan_in_progress"] = True
        library_state["scan_mode"] = kwargs["scan_mode"]

    def fake_save_library_settings_and_start_refresh(config, settings_payload, **kwargs):
        assert config is asgi_app.state.config
        assert kwargs["library_state"] is asgi_app.state.library_state
        kwargs["replace_watch_roots"](
            [{"id": "main", "path": settings_payload["main_library_roots"][0]["path"]}]
        )
        kwargs["start_background_refresh"](force=True, scan_mode="library_settings_update")
        calls.append(
            {
                "config": config,
                "settings_payload": settings_payload,
                "library_state": kwargs["library_state"],
                "status": kwargs["build_status_payload"](),
            }
        )
        return {
            "settings": {
                "main_library_roots": settings_payload["main_library_roots"],
                "new_arrivals_roots": [],
                "hoard_roots": [],
            },
            "status": kwargs["build_status_payload"](),
            "refresh_started": True,
        }

    assert not hasattr(asgi_routes, "_flask_app")
    asgi_logger = SimpleNamespace(name="asgi-library-settings-logger")
    asgi_app.state.logger = asgi_logger
    asgi_app.state.replace_library_watch_roots = (
        lambda roots: watcher_root_calls.append(list(roots))
    )
    asgi_app.state.flask_app = FatalFlaskBridge()
    monkeypatch.setattr(
        asgi_routes,
        "start_background_refresh_for_state",
        fake_start_background_refresh_for_state,
    )
    monkeypatch.setattr(
        asgi_routes,
        "save_library_settings_and_start_refresh",
        fake_save_library_settings_and_start_refresh,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/library-settings",
        json_body={
            "settings": {
                "main_library_roots": [{"path": str(app.config["MUSIC_DIR"])}],
                "new_arrivals_roots": [],
                "hoard_roots": [],
            }
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["ok"] is True
    assert payload["settings"] == {
        "main_library_roots": [{"path": str(app.config["MUSIC_DIR"])}],
        "new_arrivals_roots": [],
        "hoard_roots": [],
    }
    assert payload["status"]["scan_in_progress"] is True
    assert payload["status"]["scan_mode"] == "library_settings_update"
    assert payload["refresh_started"] is True
    assert calls == [
        {
            "config": asgi_app.state.config,
            "settings_payload": {
                "main_library_roots": [{"path": str(app.config["MUSIC_DIR"])}],
                "new_arrivals_roots": [],
                "hoard_roots": [],
            },
            "library_state": asgi_app.state.library_state,
            "status": payload["status"],
        }
    ]
    assert refresh_calls == [
        {
            "library_state": asgi_app.state.library_state,
            "config": asgi_app.state.config,
            "logger": asgi_logger,
            "force": True,
            "scan_mode": "library_settings_update",
        }
    ]
    assert watcher_root_calls == [[
        {"id": "main", "path": str(app.config["MUSIC_DIR"])}
    ]]


def test_asgi_library_settings_post_persists_settings_and_starts_refresh(app, asgi_app, monkeypatch, ledger):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship

    # Exercise the scoped production repository with uniquely owned PostgreSQL
    # rows; the former fake only implemented the unscoped bootstrap interface.
    owner = ledger["own"]
    app.config.update(ledger["config"])
    app.config["PERSISTENCE_BACKENDS"] = {"library_roots": "postgres"}
    asgi_app.state.config = app.config
    actor = CurrentActor(
        state=ActorState.ACTIVE,
        account_id=owner["account_id"],
        session_id=1,
        username_display="fixture-library-owner",
        is_bootstrap_owner=True,
        current_library_id=owner["library_id"],
        library_relationships=(LibraryRelationship(owner["library_id"], "owner", True),),
    )

    class Resolver:
        def resolve(self, _raw_token):
            return actor

    asgi_app.state.current_actor_resolver = Resolver()
    asgi_app.state.media_host_library_id = owner["library_id"]
    root_path = str(Path(app.config["MUSIC_DIR"]).resolve())
    assert Path(root_path).is_dir()
    saved_settings = normalize_library_root_settings(
        {"main_library_roots": [{"id": "main-1", "path": root_path, "layout_mode": "artist"}]},
        fallback_main_root=Path(root_path),
    )
    refresh_calls: list[dict[str, object]] = []

    def fake_start_background_refresh_for_state(library_state, config, logger, **kwargs):
        refresh_calls.append(
            {
                "library_state": library_state,
                "config": config,
                "logger": logger,
                "force": kwargs["force"],
                "scan_mode": kwargs["scan_mode"],
            }
        )
        library_state["scan_in_progress"] = True
        library_state["scan_mode"] = kwargs["scan_mode"]

    monkeypatch.setattr(
        asgi_routes,
        "start_background_refresh_for_state",
        fake_start_background_refresh_for_state,
    )

    post_status, _post_headers, post_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/library-settings",
        json_body={
            "settings": {
                "main_library_roots": [
                    {
                        "id": "main-1",
                        "path": root_path,
                        "layout_mode": "artist",
                    }
                ],
            }
        },
    )
    get_status, _get_headers, get_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/library-settings",
    )

    post_payload = _decode_json(post_body)
    assert post_status == 200
    assert post_payload["ok"] is True
    assert post_payload["settings"] == saved_settings
    assert post_payload["refresh_started"] is True
    assert post_payload["status"]["scan_in_progress"] is True
    assert post_payload["status"]["scan_mode"] == "library_settings_update"
    # Case 65 (6.5): the save's scan looks up covers only for the albums it adds, never the whole library.
    assert not asgi_app.state.library_state.get("pending_cover_refresh_after_scan")
    assert refresh_calls == [
        {
            "library_state": asgi_app.state.library_state,
            "config": asgi_app.state.config,
            "logger": asgi_app.state.logger,
            "force": True,
            "scan_mode": "library_settings_update",
        }
    ]
    assert get_status == 200
    assert _decode_json(get_body) == {
        "ok": True,
        "allowed_actions": {
            "library.settings.manage": True,
            "library.filesystem.browse": True,
            "library.paths.read": True,
            "library.files.edit_tags": True,
        },
        "settings": saved_settings,
        "held_roots": [],
    }
    with ledger["connect"]() as connection:
        persisted = connection.execute(
            "select settings_payload from library.library_root_settings where library_id=%s",
            (owner["library_id"],),
        ).fetchone()
        roots = connection.execute(
            "select root_path, root_kind, is_active, metadata from library.library_roots where library_id=%s",
            (owner["library_id"],),
        ).fetchall()
        other_settings = connection.execute(
            "select settings_payload from library.library_root_settings where library_id=%s",
            (ledger["other"]["library_id"],),
        ).fetchall()
    assert persisted["settings_payload"] == {
        **saved_settings, "source": "library_root_settings_runtime",
    }
    assert len(roots) == 1
    assert roots[0]["root_path"] == root_path
    assert roots[0]["root_kind"] == "main_library"
    assert roots[0]["is_active"] is True
    assert roots[0]["metadata"]["root_id"] == "main-1"
    assert other_settings == []


def test_asgi_library_settings_save_keeps_the_corrections_mode_and_scans_only_for_changed_roots(
    app, asgi_app, monkeypatch, ledger,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship
    from music_app.services.library_roots import save_library_root_settings

    owner = ledger["own"]
    app.config.update(ledger["config"])
    app.config["PERSISTENCE_BACKENDS"] = {"library_roots": "postgres"}
    asgi_app.state.config = app.config
    actor = CurrentActor(
        state=ActorState.ACTIVE, account_id=owner["account_id"], session_id=1,
        username_display="fixture-library-owner", is_bootstrap_owner=True,
        current_library_id=owner["library_id"],
        library_relationships=(LibraryRelationship(owner["library_id"], "owner", True),),
    )
    asgi_app.state.current_actor_resolver = SimpleNamespace(resolve=lambda _token: actor)
    asgi_app.state.media_host_library_id = owner["library_id"]
    asgi_app.state.replace_library_watch_roots = lambda _roots: None
    root_path = str(Path(app.config["MUSIC_DIR"]).resolve())
    main_root = {"id": "main-1", "path": root_path, "layout_mode": "artist"}
    save_library_root_settings(
        app.config, {"main_library_roots": [main_root], "metadata_corrections": "write_tags", "rare_lossless_format": "mp3"},
        library_id=owner["library_id"], media_host_library_id=owner["library_id"],
    )
    refresh_calls = []
    monkeypatch.setattr(
        asgi_routes, "start_background_refresh_for_state",
        lambda _state, _config, _logger, **kwargs: refresh_calls.append(kwargs),
    )

    # A client that sends neither the corrections mode nor the rare lossless format (an older build, or a save of the
    # roots only).
    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/library-settings", json_body={"settings": {"main_library_roots": [main_root]}},
    )
    _get_status, _get_headers, get_body = _run_asgi_request(asgi_app, "GET", "/library-settings")

    payload = _decode_json(body)
    assert (status, payload["ok"]) == (200, True)
    assert (payload["settings"]["metadata_corrections"], payload["settings"]["rare_lossless_format"]) == ("write_tags", "mp3")
    assert _decode_json(get_body)["settings"]["metadata_corrections"] == "write_tags"
    assert _decode_json(get_body)["settings"]["rare_lossless_format"] == "mp3"
    with ledger["connect"]() as connection:
        persisted = connection.execute(
            "select settings_payload from library.library_root_settings where library_id=%s", (owner["library_id"],),
        ).fetchone()
    assert persisted["settings_payload"]["metadata_corrections"] == "write_tags"
    assert persisted["settings_payload"]["rare_lossless_format"] == "mp3"
    # The roots are the ones already scanned, so the save starts no scan.
    assert (payload["refresh_started"], payload["refresh_queued"]) == (False, False)
    assert refresh_calls == []

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/library-settings",
        json_body={"settings": {"main_library_roots": [main_root], "metadata_corrections": "display_only",
                                "rare_lossless_format": "flac"}},
    )
    payload = _decode_json(body)
    assert payload["settings"]["metadata_corrections"] == "display_only", "an explicit choice is still saved"
    assert payload["settings"]["rare_lossless_format"] == "flac", "an explicit choice is still saved"
    assert payload["refresh_started"] is False and refresh_calls == [], "a mode change reads no file again"


@pytest.mark.parametrize("concurrent_save", [False, True])
def test_library_settings_watcher_replacement_keeps_loop_responsive_and_saves_serialized(
    asgi_app, monkeypatch, concurrent_save,
):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services.library_settings import save_library_settings_and_start_refresh

    entered = Event()
    release = Event()
    saved = []
    replacements = []

    def save_roots(config, settings, *, library_id, media_host_library_id):
        assert config is asgi_app.state.config
        assert (library_id, media_host_library_id) == (1, 1)
        saved.append(settings["main_library_roots"][0]["id"])
        return settings

    def replace_roots(roots):
        replacements.append(roots[0]["id"])
        entered.set()
        assert release.wait(3.0), "test cleanup must release watcher replacement"

    def workflow(config, settings, **kwargs):
        return save_library_settings_and_start_refresh(
            config, settings, save_root_settings=save_roots,
            load_root_settings=lambda _config, **_scope: {},
            load_root_identity=lambda _config: ",".join(saved), **kwargs,
        )

    monkeypatch.setattr(routes, "queue_root_change_scan_for_state", lambda *_args: True, raising=False)

    def start_refresh(library_state, *_args, **_kwargs):
        library_state["scan_in_progress"] = True

    monkeypatch.setattr(routes, "save_library_settings_and_start_refresh", workflow)
    monkeypatch.setattr(routes, "start_background_refresh_for_state", start_refresh)
    asgi_app.state.replace_library_watch_roots = replace_roots
    # Only a deadlock guard; successful requests release this before it fires.
    timer = Timer(1.5, release.set)
    timer.start()

    async def exercise():
        tasks = []
        try:
            tasks.append(asyncio.create_task(_run_asgi_request_async(
                asgi_app, "POST", "/library-settings",
                json_body={"settings": {"main_library_roots": [{"id": "first", "path": "C:/First"}]}},
            )))
            assert await asyncio.to_thread(entered.wait, 1.0)
            assert not release.is_set(), "watcher replacement blocked the ASGI loop"
            if concurrent_save:
                tasks.append(asyncio.create_task(_run_asgi_request_async(
                    asgi_app, "POST", "/library-settings",
                    json_body={"settings": {"main_library_roots": [{"id": "second", "path": "C:/Second"}]}},
                )))
            heartbeat = await asyncio.wait_for(_run_asgi_request_async(
                asgi_app, "GET", "/utilities/save-task/missing-task",
            ), timeout=0.5)
            assert heartbeat[0] == 404
            assert not release.is_set()
            release.set()
            return await asyncio.gather(*tasks)
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)

    try:
        results = asyncio.run(exercise())
    finally:
        release.set()
        timer.cancel()
        timer.join(timeout=2.0)
        assert not timer.is_alive()

    # A save during the scan the first one started is saved too, never refused.
    expected = ["first", "second"] if concurrent_save else ["first"]
    assert [result[0] for result in results] == [200] * len(expected)
    assert saved == expected
    assert replacements == expected
    assert asgi_app.state.library_state["scan_in_progress"] is True


def test_asgi_library_settings_post_rejects_overlapping_roots(app, asgi_app, monkeypatch):
    from music_app.services import library_roots as library_roots_module

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_roots": "postgres"}
    nested_root = app.config["MUSIC_DIR"] / "Nested"
    nested_root.mkdir(parents=True, exist_ok=True)

    class FakeLibraryRootSettingsStore:
        def __init__(self, config):
            assert config is asgi_app.state.config
            self._config = config

        def save_settings(self, raw_payload):
            return normalize_library_root_settings(
                raw_payload,
                fallback_main_root=Path(self._config["MUSIC_DIR"]).resolve(strict=False),
            )

    class FakeLibraryRootsPsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("overlap validation must fail before connecting to Postgres")

    monkeypatch.setattr("music_app.services.library_roots_postgres.psycopg", FakeLibraryRootsPsycopg())
    monkeypatch.setattr(library_roots_module, "PostgresLibraryRootSettingsStore", FakeLibraryRootSettingsStore)
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services.library_settings import save_library_settings_and_start_refresh

    # Nothing is stored yet; the real save validates the roots.
    monkeypatch.setattr(routes, "save_library_settings_and_start_refresh", lambda config, settings, **kwargs: (
        save_library_settings_and_start_refresh(config, settings, load_root_settings=lambda _config, **_scope: {}, **kwargs)
    ))

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/library-settings",
        json_body={
            "settings": {
                "main_library_roots": [
                    {
                        "id": "main-1",
                        "path": str(app.config["MUSIC_DIR"]),
                        "layout_mode": "artist",
                    }
                ],
                "new_arrivals_roots": [
                    {
                        "id": "arrivals-1",
                        "path": str(nested_root),
                    }
                ],
            }
        },
    )

    payload = _decode_json(body)
    assert status == 400
    assert payload["ok"] is False
    assert "cannot overlap or nest" in payload["error"]


@pytest.mark.parametrize("roots_changed", [True, False])
def test_asgi_library_settings_write_during_a_scan_saves_and_queues_without_bridge_context(
    app, asgi_app, monkeypatch, roots_changed,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.library_settings import save_library_settings_and_start_refresh

    saved = []
    queued = []

    def workflow(config, settings, **kwargs):
        return save_library_settings_and_start_refresh(
            config, settings, **kwargs,
            save_root_settings=lambda _config, payload, **_scope: saved.append(payload) or payload,
            # The stored roots: the ones being saved, unless this save changes them.
            load_root_settings=lambda _config, **_scope: {} if roots_changed else dict(settings),
            load_root_identity=lambda _config: "roots-after",
        )

    monkeypatch.setattr(asgi_routes, "save_library_settings_and_start_refresh", workflow)
    monkeypatch.setattr(
        asgi_routes, "queue_root_change_scan_for_state",
        lambda _state, _config, _logger, identity: queued.append(identity) or True,
        raising=False,
    )
    asgi_app.state.replace_library_watch_roots = lambda _roots: None
    asgi_app.state.library_state["scan_in_progress"] = True
    assert not hasattr(asgi_routes, "_flask_app")

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/library-settings",
        json_body={
            "settings": {
                "main_library_roots": [{"path": str(app.config["MUSIC_DIR"])}],
                "new_arrivals_roots": [],
                "hoard_roots": [],
            }
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["ok"] is True
    assert (payload["refresh_started"], payload["refresh_queued"]) == (False, roots_changed)
    assert len(saved) == 1
    assert queued == (["roots-after"] if roots_changed else [])


def test_asgi_rules_routes_preserve_payloads_mutations_and_answer_mark_without_cold_start_hydration(app, asgi_app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import ignored_versions as ignored_versions_module
    from music_app.services import state as state_service

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_versions": "postgres",
        "library_browse": "postgres",
    }
    stale_ignored_path = Path(app.config["DATA_DIR"]) / "ignored_versions.json"
    stale_ignored_path.write_text(
        json.dumps({"ignored_version_keys": ["z-album"]}),
        encoding="utf-8",
    )
    ignored_versions = {"z-album"}

    hydrate_calls: list[dict[str, object]] = []

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeIgnoredVersionsAdapter:
        def __init__(self, _config):
            pass

        def load_ignored_version_keys(self):
            return set(ignored_versions)

        def save_ignored_version_keys(self, values):
            ignored_versions.clear()
            ignored_versions.update(str(value) for value in values)

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_utility_rules_payload(self):
            return {
                "ok": True,
                "rules": [{"key": "version-exceptions", "count": len(ignored_versions), "albums": []}],
                "ignored_version_keys": sorted(ignored_versions),
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    def fail_flask_global_lookup():
        raise AssertionError("ASGI rules routes must not read Flask global state")

    def fake_hydrate_library_state_for_config(
        library_state,
        _config,
        *,
        ensure_relations=True,
        validate_cache=True,
        logger_for_prewarm=None,
    ):
        hydrate_calls.append(
            {
                "ensure_relations": ensure_relations,
                "validate_cache": validate_cache,
                "logger_for_prewarm": logger_for_prewarm,
            }
        )
        library_state["albums"] = []
        library_state["relation_views"] = {}
        return True

    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(ignored_versions_module, "RuleStatePostgresAdapter", FakeIgnoredVersionsAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(state_service, "state", fail_flask_global_lookup, raising=False)
    assert not hasattr(state_service, "hydrate_library_from_disk")
    monkeypatch.setattr(state_service, "hydrate_library_state_for_config", fake_hydrate_library_state_for_config)
    queued_hydrations: list[tuple[object, tuple, dict]] = []
    monkeypatch.setattr(
        state_service,
        "_HYDRATE_EXECUTOR",
        type("RecordingExecutor", (), {"submit": lambda _self, *call, **kwargs: queued_hydrations.append((call, kwargs))})(),
    )
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    rules_status, _rules_headers, rules_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/rules",
    )
    ignore_status, _ignore_headers, ignore_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/versions/ignore",
        json_body={"album_key": "a-album"},
    )
    # A cold start: mark reads its albums by key from Postgres (H7), never waiting for hydration.
    mark_status, _mark_headers, mark_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/versions/mark",
        json_body={"album_key": "child", "parent_album_key": "parent"},
    )

    rules_payload = _decode_json(rules_body)
    assert rules_status == 200
    assert rules_payload["ok"] is True
    assert rules_payload["ignored_version_keys"] == ["z-album"]
    assert ignore_status == 200
    assert _decode_json(ignore_body) == {
        "ok": True,
        "ignored_version_keys": ["a-album", "z-album"],
    }
    assert queued_hydrations == []
    assert mark_status == 404
    assert _decode_json(mark_body) == {"ok": False, "error": "Album could not be found"}
    assert hydrate_calls == []
    assert json.loads(stale_ignored_path.read_text(encoding="utf-8")) == {
        "ignored_version_keys": ["z-album"]
    }


def test_asgi_ignore_album_version_uses_asgi_dependencies_without_flask_context(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.log_history import HistoryScope

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("POST /versions/ignore must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("POST /versions/ignore must not read through _flask_app")

    asgi_logger = object()
    asgi_library_state = {
        **app.library_state,
        "_utility_rules_payload_cache": {"stale": True},
        "_utility_rules_payload_cache_signature": ("stale",),
    }
    asgi_app.state.library_state = asgi_library_state
    asgi_app.state.logger = asgi_logger
    app.library_state["_utility_rules_payload_cache"] = {"bridge-cache": True}
    app.library_state["_utility_rules_payload_cache_signature"] = ("bridge-cache",)
    saved_ignored_versions: list[set[str]] = []
    log_calls: list[dict[str, object]] = []

    def fake_load_ignored_version_keys(config):
        assert config is asgi_app.state.config
        return {"album-existing"}

    def fake_save_ignored_version_keys(config, values):
        assert config is asgi_app.state.config
        saved_ignored_versions.append(set(values))

    def fake_log_app_event(config, logger, action, **kwargs):
        log_calls.append(
            {
                "config": config,
                "logger": logger,
                "action": action,
                "kwargs": dict(kwargs),
            }
        )

    assert not hasattr(asgi_routes, "_flask_app")
    monkeypatch.setattr(asgi_routes, "load_ignored_version_keys", fake_load_ignored_version_keys)
    monkeypatch.setattr(asgi_routes, "save_ignored_version_keys", fake_save_ignored_version_keys)
    monkeypatch.setattr(asgi_routes, "log_app_event", fake_log_app_event)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/versions/ignore",
        json_body={"album_key": " album-new "},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "ignored_version_keys": ["album-existing", "album-new"],
    }
    assert saved_ignored_versions == [{"album-existing", "album-new"}]
    assert "_utility_rules_payload_cache" not in asgi_library_state
    assert "_utility_rules_payload_cache_signature" not in asgi_library_state
    assert app.library_state["_utility_rules_payload_cache"] == {"bridge-cache": True}
    assert app.library_state["_utility_rules_payload_cache_signature"] == ("bridge-cache",)
    assert log_calls == [
        {
            "config": asgi_app.state.config,
            "logger": asgi_logger,
            "action": "Version exception created",
            "kwargs": {"level": "info", "album_key": "album-new",
                       "history_scope": HistoryScope(library_id=1, account_id=1, origin_kind="request")},
        }
    ]


def test_asgi_ignore_album_version_uses_selected_postgres_without_flask_context_or_json(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import ignored_versions as ignored_versions_module

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("selected Postgres POST /versions/ignore must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("selected Postgres POST /versions/ignore must not read through _flask_app")

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"ignored_versions": "postgres"}
    ignored_json_path = Path(app.config["DATA_DIR"]) / "ignored_versions.json"
    ignored_json_path.write_text(
        json.dumps({"ignored_version_keys": ["file-era-stale"]}),
        encoding="utf-8",
    )
    ignored_versions = {"postgres-existing"}

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeIgnoredVersionsAdapter:
        def __init__(self, config):
            assert config is asgi_app.state.config

        def load_ignored_version_keys(self):
            return set(ignored_versions)

        def save_ignored_version_keys(self, values):
            ignored_versions.clear()
            ignored_versions.update(str(value) for value in values)

    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr(ignored_versions_module, "RuleStatePostgresAdapter", FakeIgnoredVersionsAdapter)
    assert not hasattr(asgi_routes, "_flask_app")
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/versions/ignore",
        json_body={"album_key": "postgres-new"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "ignored_version_keys": ["postgres-existing", "postgres-new"],
    }
    assert ignored_versions == {"postgres-existing", "postgres-new"}
    assert json.loads(ignored_json_path.read_text(encoding="utf-8")) == {
        "ignored_version_keys": ["file-era-stale"]
    }


def test_asgi_mark_album_version_uses_asgi_state_aliases_and_logging_without_flask_context(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.log_history import HistoryScope
    from music_app.services import state as state_service

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("POST /versions/mark must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("POST /versions/mark must not read through _flask_app")

    def fail_flask_global_lookup():
        raise AssertionError("POST /versions/mark must not read Flask global state")

    asgi_logger = object()
    manual_links: dict[str, str] = {}
    saved_links: list[dict[str, str]] = []
    log_calls: list[dict[str, object]] = []
    asgi_app.state.logger = asgi_logger
    asgi_app.state.library_state = {
        **app.library_state,
        "albums": [
            _album(key="child", album_artist="Neal Morse", artists=["Neal Morse"]),
            _album(key="parent", album_artist="Neal Morse & Band", artists=["Neal Morse & Band"]),
        ],
        "relation_views": {
            "alias_to_canonical": {
                "Neal Morse": "Neal Morse",
                "Neal Morse & Band": "Neal Morse",
            }
        },
    }
    app.library_state["albums"] = [
        _album(key="bridge-child", album_artist="Different Artist", artists=["Different Artist"])
    ]
    app.library_state["relation_views"] = {"alias_to_canonical": {}}

    def fake_load_manual_version_links(config):
        assert config is asgi_app.state.config
        return dict(manual_links)

    def fake_save_manual_version_links(config, values):
        assert config is asgi_app.state.config
        manual_links.clear()
        manual_links.update({str(key): str(value) for key, value in values.items()})
        saved_links.append(dict(manual_links))

    def fake_log_app_event(config, logger, action, **kwargs):
        log_calls.append(
            {
                "config": config,
                "logger": logger,
                "action": action,
                "kwargs": dict(kwargs),
            }
        )

    assert not hasattr(asgi_routes, "_flask_app")
    monkeypatch.setattr(state_service, "state", fail_flask_global_lookup, raising=False)
    monkeypatch.setattr(asgi_routes, "load_manual_version_links", fake_load_manual_version_links)
    monkeypatch.setattr(asgi_routes, "save_manual_version_links", fake_save_manual_version_links)
    ignored_versions = {"child", "unrelated-album"}
    saved_ignored: list[list[str]] = []
    monkeypatch.setattr(asgi_routes, "load_ignored_version_keys", lambda config: set(ignored_versions))
    monkeypatch.setattr(asgi_routes, "save_ignored_version_keys", lambda config, keys: saved_ignored.append(sorted(keys)))
    monkeypatch.setattr(asgi_routes, "log_app_event", fake_log_app_event)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/versions/mark",
        json_body={"album_key": "child", "parent_album_key": "parent"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True, "manual_version_links": {"child": "parent"}, "ignored_version_keys": ["unrelated-album"],
    }
    # Owner (11-09): marking an album as a version removes its Separate release exception from Settings > Rules.
    assert saved_ignored == [["unrelated-album"]]
    assert saved_links == [{"child": "parent"}]
    assert log_calls == [
        {
            "config": asgi_app.state.config,
            "logger": asgi_logger,
            "action": "Manual version link created",
            "kwargs": {
                "history_scope": HistoryScope(library_id=1, account_id=1, origin_kind="request"),"level": "info", "album_key": "child", "parent_album_key": "parent"},
        }
    ]


def test_asgi_mark_album_version_answers_on_a_cold_start_without_hydrating_the_library(
    app, asgi_app, monkeypatch
):
    """H7 (audit 2026-12-09): before hydration, mark reads its two albums by key from Postgres (here the
    keyed read answers from the albums the stand-in holds) and never queues or runs a hydration."""
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import state as state_service

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("cold-start POST /versions/mark must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("cold-start POST /versions/mark must not read through _flask_app")

    def fail_flask_global_lookup():
        raise AssertionError("cold-start POST /versions/mark must not read Flask global state")

    hydrate_calls: list[dict[str, object]] = []
    manual_links: dict[str, str] = {}
    asgi_library_state = {
        **app.library_state,
        "albums": [],
        "relation_views": {},
        "scan_in_progress": False,
    }
    asgi_app.state.library_state = asgi_library_state
    app.library_state["albums"] = [
        _album(key="bridge-child", album_artist="Different Artist", artists=["Different Artist"])
    ]

    def fake_hydrate_library_state_for_config(library_state, config, **kwargs):
        hydrate_calls.append(
            {
                "library_state": library_state,
                "config": config,
                "kwargs": dict(kwargs),
            }
        )
        library_state["albums"] = [
            _album(key="child", album_artist="Neal Morse", artists=["Neal Morse"]),
            _album(key="parent", album_artist="Neal Morse & Band", artists=["Neal Morse & Band"]),
        ]
        library_state["relation_views"] = {
            "alias_to_canonical": {
                "Neal Morse": "Neal Morse",
                "Neal Morse & Band": "Neal Morse",
            }
        }
        return True

    def fake_load_manual_version_links(config):
        assert config is asgi_app.state.config
        return dict(manual_links)

    def fake_save_manual_version_links(config, values):
        assert config is asgi_app.state.config
        manual_links.clear()
        manual_links.update({str(key): str(value) for key, value in values.items()})

    assert not hasattr(asgi_routes, "_flask_app")
    monkeypatch.setattr(state_service, "state", fail_flask_global_lookup, raising=False)
    assert not hasattr(state_service, "hydrate_library_from_disk")
    monkeypatch.setattr(state_service, "hydrate_library_state_for_config", fake_hydrate_library_state_for_config)
    queued_hydrations: list[tuple[object, tuple, dict]] = []
    monkeypatch.setattr(
        state_service,
        "_HYDRATE_EXECUTOR",
        type("RecordingExecutor", (), {"submit": lambda _self, *call, **kwargs: queued_hydrations.append((call, kwargs))})(),
    )
    monkeypatch.setattr(asgi_routes, "load_manual_version_links", fake_load_manual_version_links)
    monkeypatch.setattr(asgi_routes, "save_manual_version_links", fake_save_manual_version_links)
    ignored_versions = {"child", "unrelated-album"}
    saved_ignored: list[list[str]] = []
    monkeypatch.setattr(asgi_routes, "load_ignored_version_keys", lambda config: set(ignored_versions))
    monkeypatch.setattr(asgi_routes, "save_ignored_version_keys", lambda config, keys: saved_ignored.append(sorted(keys)))
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    # The Postgres inventory holds both albums; the in-memory library is still empty.
    persisted = {"library_state": {}}
    fake_hydrate_library_state_for_config(persisted["library_state"], asgi_app.state.config)
    hydrate_calls.clear()
    monkeypatch.setattr(asgi_routes, "load_version_link_albums", lambda _config, keys: (
        {album.key: album for album in persisted["library_state"]["albums"] if album.key in set(keys)},
        persisted["library_state"]["relation_views"]["alias_to_canonical"],
    ))

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/versions/mark",
        json_body={"album_key": "child", "parent_album_key": "parent"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True, "manual_version_links": {"child": "parent"}, "ignored_version_keys": ["unrelated-album"],
    }
    # Owner (11-09): marking an album as a version removes its Separate release exception from Settings > Rules.
    assert saved_ignored == [["unrelated-album"]]
    assert hydrate_calls == [] and queued_hydrations == []
    assert asgi_library_state["albums"] == []
    assert manual_links == {"child": "parent"}


def test_asgi_unmark_album_version_uses_asgi_config_and_logging_without_flask_context(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.log_history import HistoryScope

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("POST /versions/unmark must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("POST /versions/unmark must not read through _flask_app")

    asgi_logger = object()
    manual_links = {"child": "parent", "sibling": "parent"}
    saved_links: list[dict[str, str]] = []
    log_calls: list[dict[str, object]] = []
    asgi_app.state.logger = asgi_logger

    def fake_load_manual_version_links(config):
        assert config is asgi_app.state.config
        return dict(manual_links)

    def fake_save_manual_version_links(config, values):
        assert config is asgi_app.state.config
        manual_links.clear()
        manual_links.update({str(key): str(value) for key, value in values.items()})
        saved_links.append(dict(manual_links))

    def fake_log_app_event(config, logger, action, **kwargs):
        log_calls.append(
            {
                "config": config,
                "logger": logger,
                "action": action,
                "kwargs": dict(kwargs),
            }
        )

    assert not hasattr(asgi_routes, "_flask_app")
    monkeypatch.setattr(asgi_routes, "load_manual_version_links", fake_load_manual_version_links)
    monkeypatch.setattr(asgi_routes, "save_manual_version_links", fake_save_manual_version_links)
    monkeypatch.setattr(asgi_routes, "log_app_event", fake_log_app_event)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/versions/unmark",
        json_body={"album_key": " child "},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "manual_version_links": {"sibling": "parent"},
    }
    assert saved_links == [{"sibling": "parent"}]
    assert log_calls == [
        {
            "config": asgi_app.state.config,
            "logger": asgi_logger,
            "action": "Manual version link removed",
            "kwargs": {
                "history_scope": HistoryScope(library_id=1, account_id=1, origin_kind="request"),"level": "info", "album_key": "child"},
        }
    ]


def test_asgi_mark_album_version_uses_selected_postgres_manual_versions_without_json(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import manual_versions as manual_versions_module

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("selected Postgres POST /versions/mark must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("selected Postgres POST /versions/mark must not read through _flask_app")

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"manual_versions": "postgres"}
    manual_versions_json_path = Path(app.config["DATA_DIR"]) / "manual_versions.json"
    manual_versions_json_path.write_text(
        json.dumps({"manual_version_links": {"file-era-child": "file-era-parent"}}),
        encoding="utf-8",
    )
    manual_links = {"postgres-existing": "postgres-parent"}
    asgi_app.state.library_state = {
        **app.library_state,
        "albums": [
            _album(key="child", album_artist="Neal Morse", artists=["Neal Morse"]),
            _album(key="parent", album_artist="Neal Morse & Band", artists=["Neal Morse & Band"]),
        ],
        "relation_views": {
            "alias_to_canonical": {
                "Neal Morse": "Neal Morse",
                "Neal Morse & Band": "Neal Morse",
            }
        },
    }

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeManualVersionsAdapter:
        def __init__(self, config):
            assert config is asgi_app.state.config

        def load_manual_version_links(self):
            return dict(manual_links)

        def save_manual_version_links(self, values):
            manual_links.clear()
            manual_links.update({str(key): str(value) for key, value in values.items()})

    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr(manual_versions_module, "RuleStatePostgresAdapter", FakeManualVersionsAdapter)
    assert not hasattr(asgi_routes, "_flask_app")
    ignored_versions = {"child", "unrelated-album"}
    saved_ignored: list[list[str]] = []
    monkeypatch.setattr(asgi_routes, "load_ignored_version_keys", lambda config: set(ignored_versions))
    monkeypatch.setattr(asgi_routes, "save_ignored_version_keys", lambda config, keys: saved_ignored.append(sorted(keys)))
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/versions/mark",
        json_body={"album_key": "child", "parent_album_key": "parent"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "manual_version_links": {
            "child": "parent",
            "postgres-existing": "postgres-parent",
        },
        "ignored_version_keys": ["unrelated-album"],
    }
    assert saved_ignored == [["unrelated-album"]]
    assert manual_links == {"child": "parent", "postgres-existing": "postgres-parent"}
    assert json.loads(manual_versions_json_path.read_text(encoding="utf-8")) == {
        "manual_version_links": {"file-era-child": "file-era-parent"}
    }


def test_asgi_unmark_album_version_uses_selected_postgres_manual_versions_without_json(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import manual_versions as manual_versions_module

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"manual_versions": "postgres"}
    manual_versions_json_path = Path(app.config["DATA_DIR"]) / "manual_versions.json"
    manual_versions_json_path.write_text(
        json.dumps({"manual_version_links": {"file-era-child": "file-era-parent"}}),
        encoding="utf-8",
    )
    manual_links = {"child": "parent", "sibling": "parent"}

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeManualVersionsAdapter:
        def __init__(self, config):
            assert config is asgi_app.state.config

        def load_manual_version_links(self):
            return dict(manual_links)

        def save_manual_version_links(self, values):
            manual_links.clear()
            manual_links.update({str(key): str(value) for key, value in values.items()})

    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr(manual_versions_module, "RuleStatePostgresAdapter", FakeManualVersionsAdapter)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/versions/unmark",
        json_body={"album_key": "child"},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "manual_version_links": {"sibling": "parent"},
    }
    assert manual_links == {"sibling": "parent"}
    assert json.loads(manual_versions_json_path.read_text(encoding="utf-8")) == {
        "manual_version_links": {"file-era-child": "file-era-parent"}
    }


def test_asgi_utility_rules_legacy_get_uses_explicit_asgi_dependencies_without_flask_context(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("legacy GET /utilities/rules must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("legacy GET /utilities/rules must not read through _flask_app")

    class LegacySelection:
        effective_backend = "legacy"

    calls: list[dict[str, object]] = []
    asgi_logger = object()
    asgi_library_state = {
        **app.library_state,
        "albums": [{"key": "explicit-state-album"}],
        "file_cache": {
            "C:/Music/Artist/Album/01 - Track.flac": {
                "album": "Album",
                "album_artist": "Artist",
            }
        },
        "relation_views": {"alias_to_canonical": {"Alias": "Canonical"}},
    }
    asgi_app.state.library_state = asgi_library_state
    asgi_app.state.logger = asgi_logger

    def fake_cached_rules_payload(**kwargs):
        calls.append(dict(kwargs))
        assert kwargs["library_state"] is asgi_library_state
        assert kwargs["config"] is asgi_app.state.config
        assert kwargs["logger"] is asgi_logger
        return {
            "ok": True,
            "rules": [{"key": "version-exceptions", "count": 0, "albums": []}],
            "ignored_version_keys": [],
        }

    assert not hasattr(asgi_routes, "_flask_app")
    monkeypatch.setattr(
        asgi_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: LegacySelection(),
    )
    monkeypatch.setattr(asgi_routes, "build_cached_utility_rules_payload", fake_cached_rules_payload)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/rules",
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["rules"][0]["key"] == "version-exceptions"
    assert payload["ignored_version_keys"] == []
    assert len(calls) == 1


def test_asgi_utility_rules_legacy_get_returns_version_and_problem_ignore_payloads(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    class LegacySelection:
        effective_backend = "legacy"

    ignored_row_key = str((Path(app.config["MUSIC_DIR"]) / "Artist" / "Album" / "song.mp3").resolve()) + "::year"
    ignored_path = ignored_row_key.split("::", 1)[0]
    asgi_app.state.library_state = {
        **app.library_state,
        "albums": [_album(key="album-1", name="Test Album", album_artist="Artist One")],
        "file_cache": {
            ignored_path: {
                "path": ignored_path,
                "album": "Problem Album",
                "album_artist": "Problem Artist",
                "artist": "Problem Artist",
                "year": "",
            },
        },
        "relation_views": {},
    }

    monkeypatch.setattr(
        asgi_routes,
        "select_runtime_persistence_adapter",
        lambda _seam_id, _config: LegacySelection(),
    )
    monkeypatch.setattr(asgi_routes, "load_ignored_version_keys", lambda _config: {"album-1"})
    monkeypatch.setattr(asgi_routes, "load_ignored_repair_keys", lambda _config: {ignored_row_key})

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/rules",
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["ignored_version_keys"] == ["album-1"]
    version_rule, problem_rule = payload["rules"]
    assert version_rule["key"] == "version-exceptions"
    assert version_rule["count"] == 1
    assert version_rule["albums"][0]["key"] == "album-1"
    assert problem_rule["key"] == "problem-ignores"
    assert problem_rule["count"] == 1
    assert problem_rule["items"][0]["row_key"] == f"{track_reference(ignored_path)}::year"
    assert problem_rule["items"][0]["problem_reason"] == "Missing year"


def test_asgi_utility_rules_uses_postgres_projection_without_flask_context(app, asgi_app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("Postgres utility rules path must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("Postgres utility rules path must not read through the Flask bridge")

    def fail_cached_rules_payload():
        raise AssertionError("Postgres utility rules path must not use the cached JSON-backed rules payload")

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_utility_rules_payload(self):
            return {
                "ok": True,
                "rules": [{"key": "version-exceptions", "count": 1, "albums": []}],
                "ignored_version_keys": ["album-1"],
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", type("FakePsycopg", (), {"connect": lambda self: None})())
    assert not hasattr(asgi_routes, "_flask_app")
    monkeypatch.setattr(asgi_routes, "build_cached_utility_rules_payload", fail_cached_rules_payload)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/rules",
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["ignored_version_keys"] == ["album-1"]
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"


def test_asgi_revert_version_exception_legacy_response_uses_asgi_dependencies_without_flask_context(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("POST /utilities/rules/version-exceptions/revert must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("POST /utilities/rules/version-exceptions/revert must not read through _flask_app")

    class LegacySelection:
        effective_backend = "legacy"

    asgi_logger = object()
    asgi_library_state = {
        **app.library_state,
        "albums": [{"key": "explicit-version-state"}],
        "file_cache": {},
        "relation_views": {},
        "_utility_rules_payload_cache": {"stale": True},
        "_utility_rules_payload_cache_signature": ("stale",),
    }
    asgi_app.state.library_state = asgi_library_state
    asgi_app.state.logger = asgi_logger
    app.library_state["_utility_rules_payload_cache"] = {"bridge-cache": True}
    saved_ignored_versions: list[set[str]] = []
    cached_calls: list[dict[str, object]] = []

    def fake_select_runtime_persistence_adapter(seam_id, config):
        assert seam_id in {"library_browse", "ignored_versions"}
        assert config is asgi_app.state.config
        return LegacySelection()

    def fake_load_ignored_version_keys(config):
        assert config is asgi_app.state.config
        return {"album-old", "album-remove"}

    def fake_save_ignored_version_keys(config, values):
        assert config is asgi_app.state.config
        saved_ignored_versions.append(set(values))

    def fake_cached_rules_payload(**kwargs):
        cached_calls.append(dict(kwargs))
        assert kwargs["library_state"] is asgi_library_state
        assert kwargs["config"] is asgi_app.state.config
        assert kwargs["logger"] is asgi_logger
        assert "_utility_rules_payload_cache" not in asgi_library_state
        assert "_utility_rules_payload_cache_signature" not in asgi_library_state
        return {
            "ok": True,
            "rules": [{"key": "version-exceptions", "count": 1, "albums": []}],
            "ignored_version_keys": sorted(saved_ignored_versions[-1]),
        }

    assert not hasattr(asgi_routes, "_flask_app")
    monkeypatch.setattr(
        asgi_routes,
        "select_runtime_persistence_adapter",
        fake_select_runtime_persistence_adapter,
    )
    monkeypatch.setattr(asgi_routes, "load_ignored_version_keys", fake_load_ignored_version_keys)
    monkeypatch.setattr(asgi_routes, "save_ignored_version_keys", fake_save_ignored_version_keys)
    monkeypatch.setattr(asgi_routes, "build_cached_utility_rules_payload", fake_cached_rules_payload)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/rules/version-exceptions/revert",
        json_body={"album_key": "album-remove"},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["ignored_version_keys"] == ["album-old"]
    assert saved_ignored_versions == [{"album-old"}]
    assert len(cached_calls) == 1
    assert app.library_state["_utility_rules_payload_cache"] == {"bridge-cache": True}


def test_asgi_create_problem_ignores_returns_full_compact_ack_without_broad_projection(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    album_key = "neal morse::?"
    row_key = f"{album_key}::problem-album::undecoded-characters"
    canonical_item = {
        "row_key": row_key,
        "scope": "album",
        "path": "",
        "filename": "",
        "field": "problem-album",
        "album": "?",
        "artist": "Neal Morse",
        "year": "2005",
        "problem_reason": "Undecoded characters",
        "album_group_key": "Neal Morse :: ?",
    }
    calls: list[dict[str, object]] = []

    class FakeRepository:
        def __init__(self, config):
            assert config is asgi_app.state.config

        def resolve_problem_exclusion_items(self, items):
            resolved_owners = {
                (item.row_key, item.album_key, item.path)
                for item in items
            }
            assert resolved_owners == {(row_key, album_key, "")}
            calls.append({"resolved": resolved_owners})
            return [{**canonical_item, "album_key": album_key, "legacy_row_keys": []}]

        def build_utility_rules_payload(self):
            raise AssertionError("compact create must not build the broad Rules projection")

        def build_problematic_files_payload(self):
            raise AssertionError("compact create must not build Problematic Files")

    def fake_create(config, payload, *, resolve_items):
        assert config is asgi_app.state.config
        calls.append({"payload": dict(payload)})
        parsed_item = SimpleNamespace(
            row_key=row_key,
            scope="album",
            album_key=album_key,
            path="",
        )
        assert resolve_items((parsed_item,))[0]["row_key"] == row_key
        return SimpleNamespace(
            applied_items=[canonical_item],
            removed_legacy_row_keys=[],
            status="applied",
        )

    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakeRepository)
    monkeypatch.setattr(asgi_routes, "create_problem_exclusions", fake_create, raising=False)
    monkeypatch.setattr(
        asgi_routes,
        "build_cached_utility_rules_payload",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("compact create must not build cached Rules")
        ),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/rules/problem-ignores",
        json_body={
            "items": [{
                "row_key": row_key,
                "scope": "album",
                "album_key": album_key,
            }],
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload == {
        "ok": True,
        "applied_items": [canonical_item],
        "removed_legacy_row_keys": [],
        "status": "applied",
    }
    assert "rules" not in payload
    assert "updated_albums" not in payload
    assert "updated_problematic_album" not in payload
    assert calls == [
        {"payload": {
            "items": [{
                "row_key": row_key,
                "scope": "album",
                "album_key": album_key,
            }],
        }},
        {"resolved": {(row_key, album_key, "")}},
    ]


def test_asgi_create_problem_ignores_passes_mixed_album_and_file_batch_to_one_mutation(
    asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    album_row_key = "neal morse::?::problem-album::undecoded-characters"
    path = "C:/Music/Neal Morse/?/01 - The Temple.mp3"
    file_row_key = f"{path}::problem-file::missing-year"
    items = [
        {"row_key": album_row_key, "scope": "album", "album_key": "neal morse::?"},
        {"row_key": file_row_key, "scope": "file", "path": path},
    ]
    calls: list[list[dict[str, object]]] = []

    def fake_create(_config, payload, *, resolve_items):
        del resolve_items
        calls.append(list(payload["items"]))
        return SimpleNamespace(applied_items=[], removed_legacy_row_keys=[], status="pending")

    monkeypatch.setattr(asgi_routes, "create_problem_exclusions", fake_create, raising=False)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/rules/problem-ignores",
        json_body={"items": items},
    )

    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "applied_items": [],
        "removed_legacy_row_keys": [],
        "status": "pending",
    }
    assert calls == [items]


@pytest.mark.parametrize(
    "extra_field,extra_value",
    (
        ("album", {"name": "?"}),
        ("selected_rows", []),
        ("changes", {}),
        ("confirmed", True),
        ("separate_release_keys", []),
    ),
)
def test_asgi_create_problem_ignores_rejects_tag_edit_payload(
    asgi_app, monkeypatch, extra_field, extra_value
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    row_key = "album::problem-album::missing-year"

    def fake_create(_config, payload, *, resolve_items):
        del resolve_items
        assert extra_field in payload
        raise ValueError("Problem exclusions do not accept tag-edit fields")

    monkeypatch.setattr(asgi_routes, "create_problem_exclusions", fake_create, raising=False)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/rules/problem-ignores",
        json_body={
            "items": [{
                "row_key": row_key,
                "scope": "album",
                "album_key": "album",
            }],
            extra_field: extra_value,
        },
    )

    assert status == 400
    assert _decode_json(body) == {
        "ok": False,
        "error": "Problem exclusions do not accept tag-edit fields",
    }


@pytest.mark.parametrize(
    "error",
    (
        "Problem exclusion scope does not match its identity",
        "Problem exclusion row is unknown or stale",
    ),
)
def test_asgi_create_problem_ignores_returns_400_for_invalid_or_stale_identity(
    asgi_app, monkeypatch, error
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    def fake_create(_config, _payload, *, resolve_items):
        del resolve_items
        raise ValueError(error)

    monkeypatch.setattr(asgi_routes, "create_problem_exclusions", fake_create, raising=False)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/rules/problem-ignores",
        json_body={
            "items": [{
                "row_key": "album::problem-album::missing-year",
                "scope": "album",
                "album_key": "album",
            }],
        },
    )

    assert status == 400
    assert _decode_json(body) == {"ok": False, "error": error}


def test_asgi_revert_problem_ignore_uses_targeted_delete_and_compact_ack(
    asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    row_key = "neal morse::?::problem-album::undecoded-characters"
    calls: list[tuple[object, object]] = []

    def fake_revert(config, raw_row_key):
        calls.append((config, raw_row_key))
        return row_key, "applied"

    monkeypatch.setattr(asgi_routes, "revert_problem_exclusion", fake_revert, raising=False)
    monkeypatch.setattr(
        asgi_routes,
        "build_cached_utility_rules_payload",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("compact revert must not build cached Rules")
        ),
    )
    monkeypatch.setattr(
        asgi_routes,
        "PostgresLibraryBrowseRepository",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("compact revert must not build a broad projection")
        ),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/rules/problem-ignores/revert",
        json_body={"row_key": row_key},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload == {"ok": True, "reverted_row_key": row_key, "status": "applied"}
    assert "rules" not in payload
    assert "updated_albums" not in payload
    assert "updated_problematic_album" not in payload
    assert calls == [(asgi_app.state.config, row_key)]


def test_asgi_revert_version_exception_uses_selected_postgres_utility_rules_projection(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import ignored_versions as ignored_versions_module

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_versions": "postgres",
        "library_browse": "postgres",
    }
    ignored_json_path = Path(app.config["DATA_DIR"]) / "ignored_versions.json"
    ignored_json_path.write_text(
        json.dumps({"ignored_version_keys": ["file-era-stale"]}),
        encoding="utf-8",
    )

    class FakeRuleStatePsycopg:
        def connect(self):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeIgnoredVersionsAdapter:
        def __init__(self, _config):
            pass

        def load_ignored_version_keys(self):
            return {"postgres-existing", "postgres-remove"}

        def save_ignored_version_keys(self, values):
            saved_ignored_versions.append(set(values))

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_utility_rules_payload(self):
            return {
                "ok": True,
                "rules": [{"key": "version-exceptions", "count": 1, "albums": []}],
                "ignored_version_keys": ["postgres-existing"],
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    def fail_cached_rules_payload(*_args, **_kwargs):
        raise AssertionError("revert response must not use the cached JSON-backed rules payload")

    saved_ignored_versions: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(ignored_versions_module, "RuleStatePostgresAdapter", FakeIgnoredVersionsAdapter)
    monkeypatch.setattr(asgi_routes, "build_cached_utility_rules_payload", fail_cached_rules_payload)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/rules/version-exceptions/revert",
        json_body={"album_key": "postgres-remove"},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["ignored_version_keys"] == ["postgres-existing"]
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["persistence_backend"] == "postgres"
    assert payload["persistence_seam"] == "library_browse"
    assert saved_ignored_versions == [{"postgres-existing"}]
    assert json.loads(ignored_json_path.read_text(encoding="utf-8")) == {
        "ignored_version_keys": ["file-era-stale"]
    }


def test_asgi_revert_version_exception_uses_selected_postgres_when_mutation_seam_defaults_to_postgres(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import ignored_versions as ignored_versions_module

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_versions": "postgres",
        "library_browse": "postgres",
    }
    ignored_json_path = Path(app.config["DATA_DIR"]) / "ignored_versions.json"
    ignored_json_path.write_text(
        json.dumps({"ignored_version_keys": ["file-era-stale"]}),
        encoding="utf-8",
    )
    ignored_versions = {"postgres-existing", "postgres-remove"}

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeIgnoredVersionsAdapter:
        def __init__(self, _config):
            pass

        def load_ignored_version_keys(self):
            return set(ignored_versions)

        def save_ignored_version_keys(self, values):
            ignored_versions.clear()
            ignored_versions.update(str(value) for value in values)

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_utility_rules_payload(self):
            return {
                "ok": True,
                "rules": [{"key": "version-exceptions", "count": 1, "albums": []}],
                "ignored_version_keys": sorted(ignored_versions),
                "persistence_backend": "postgres",
                "persistence_seam": "library_browse",
                "view_data_source": "postgres_library_browse",
            }

    def fail_cached_rules_payload(*_args, **_kwargs):
        raise AssertionError("selected Postgres revert responses must not use cached JSON-backed rules payload")

    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(ignored_versions_module, "RuleStatePostgresAdapter", FakeIgnoredVersionsAdapter)
    monkeypatch.setattr(asgi_routes, "build_cached_utility_rules_payload", fail_cached_rules_payload)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/rules/version-exceptions/revert",
        json_body={"album_key": "postgres-remove"},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["ignored_version_keys"] == ["postgres-existing"]
    assert payload["view_data_source"] == "postgres_library_browse"
    assert payload["persistence_backend"] == "postgres"
    assert json.loads(ignored_json_path.read_text(encoding="utf-8")) == {
        "ignored_version_keys": ["file-era-stale"]
    }


def test_asgi_revert_problem_ignore_uses_selected_postgres_targeted_delete(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import ignored_repairs as ignored_repairs_module

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_repairs": "postgres",
        "library_browse": "postgres",
    }
    ignored_json_path = Path(app.config["DATA_DIR"]) / "ignored_repairs.json"
    ignored_json_path.write_text(
        json.dumps({"ignored_row_keys": ["file-era-stale::year"]}),
        encoding="utf-8",
    )

    class FakeRuleStatePsycopg:
        def connect(self):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeIgnoredRepairsAdapter:
        def __init__(self, _config):
            pass

        def delete_ignored_repair_keys(self, values):
            saved_ignored_repairs.append(set(values))
            return "applied"

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            assert config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://album_haven_app@localhost/app"

        def build_utility_rules_payload(self):
            raise AssertionError("compact revert must not build the Rules projection")

    def fail_cached_rules_payload(*_args, **_kwargs):
        raise AssertionError("revert response must not use the cached JSON-backed rules payload")

    saved_ignored_repairs: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(ignored_repairs_module, "RuleStatePostgresAdapter", FakeIgnoredRepairsAdapter)
    monkeypatch.setattr(asgi_routes, "build_cached_utility_rules_payload", fail_cached_rules_payload)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/rules/problem-ignores/revert",
        json_body={"row_key": "postgres-remove::year"},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload == {
        "ok": True,
        "reverted_row_key": "postgres-remove::year",
        "status": "applied",
    }
    assert saved_ignored_repairs == [{"postgres-remove::year"}]
    assert json.loads(ignored_json_path.read_text(encoding="utf-8")) == {
        "ignored_row_keys": ["file-era-stale::year"]
    }


def test_asgi_revert_problem_ignore_uses_targeted_postgres_when_mutation_seam_defaults_to_postgres(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import ignored_repairs as ignored_repairs_module

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_repairs": "postgres",
        "library_browse": "postgres",
    }
    ignored_json_path = Path(app.config["DATA_DIR"]) / "ignored_repairs.json"
    ignored_json_path.write_text(
        json.dumps({"ignored_row_keys": ["file-era-stale::year"]}),
        encoding="utf-8",
    )
    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeIgnoredRepairsAdapter:
        def __init__(self, _config):
            pass

        def delete_ignored_repair_keys(self, values):
            deleted_ignored_repairs.append(set(values))
            return "applied"

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_utility_rules_payload(self):
            raise AssertionError("compact revert must not build the Rules projection")

    def fail_cached_rules_payload(*_args, **_kwargs):
        raise AssertionError("selected Postgres revert responses must not use cached JSON-backed rules payload")

    deleted_ignored_repairs: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(ignored_repairs_module, "RuleStatePostgresAdapter", FakeIgnoredRepairsAdapter)
    monkeypatch.setattr(asgi_routes, "build_cached_utility_rules_payload", fail_cached_rules_payload)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/rules/problem-ignores/revert",
        json_body={"row_key": "postgres-remove::year"},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload == {
        "ok": True,
        "reverted_row_key": "postgres-remove::year",
        "status": "applied",
    }
    assert deleted_ignored_repairs == [{"postgres-remove::year"}]
    assert json.loads(ignored_json_path.read_text(encoding="utf-8")) == {
        "ignored_row_keys": ["file-era-stale::year"]
    }


def test_asgi_repair_album_rejects_ignore_only_payload_instead_of_building_projections(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import ignored_repairs as ignored_repairs_module

    track_path = "C:/Music/Artist/Album/01 - Track.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_repairs": "postgres",
        "library_browse": "postgres",
    }
    ignored_json_path = Path(app.config["DATA_DIR"]) / "ignored_repairs.json"
    ignored_json_path.write_text(
        json.dumps({"ignored_row_keys": ["file-era-stale::year"]}),
        encoding="utf-8",
    )

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeIgnoredRepairsAdapter:
        def __init__(self, _config):
            pass

        def load_ignored_repair_keys(self):
            return {"postgres-existing::album"}

        def save_ignored_repair_keys(self, values):
            saved_ignored_repairs.append(set(values))

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            repo_configs.append(config)

        def build_problematic_album_payload_by_track_paths(self, track_paths):
            seen_problematic_paths.append(set(track_paths))
            return {"key": "updated-problematic-album", "source": "postgres"}

        def build_album_payloads_by_track_paths(self, track_paths):
            seen_album_paths.append(set(track_paths))
            return [{"key": "updated-album", "source": "postgres"}]

    def fail_legacy_problematic(_track_paths):
        raise AssertionError("selected Postgres repair response must not use legacy problematic matcher")

    def fail_legacy_albums(_track_paths, *, library_state):
        assert library_state is asgi_app.state.library_state
        raise AssertionError("selected Postgres repair response must not use legacy album matcher")

    saved_ignored_repairs: list[set[str]] = []
    repo_configs: list[dict[str, object]] = []
    seen_problematic_paths: list[set[str]] = []
    seen_album_paths: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(ignored_repairs_module, "RuleStatePostgresAdapter", FakeIgnoredRepairsAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_find_problematic_album_by_track_paths", fail_legacy_problematic)
    monkeypatch.setattr(asgi_routes, "_find_albums_by_track_paths", fail_legacy_albums)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/repair-album",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "selected_rows": [],
            "ignored_row_keys": [f"{track_path}::year"],
        },
    )

    payload = _decode_json(body)
    assert status == 400
    assert payload["ok"] is False
    assert "exclusion" in str(payload.get("error") or "").casefold()
    assert saved_ignored_repairs == []
    assert seen_problematic_paths == []
    assert seen_album_paths == []
    assert repo_configs == []
    assert json.loads(ignored_json_path.read_text(encoding="utf-8")) == {
        "ignored_row_keys": ["file-era-stale::year"]
    }


def test_asgi_repair_album_separate_only_uses_selected_postgres_embedded_payloads_when_split_is_available(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import separate_releases as separate_releases_module

    track_path = "C:/Music/Artist/Album/02 - Track.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "library_browse": "postgres",
        "separate_releases": "postgres",
    }
    separate_json_path = Path(app.config["DATA_DIR"]) / "separate_releases.json"
    separate_json_path.write_text(
        json.dumps({"separate_release_keys": ["file-era-stale"]}),
        encoding="utf-8",
    )

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeSeparateReleasesAdapter:
        def __init__(self, _config):
            pass

        def load_separate_release_keys(self):
            return {"postgres-existing"}

        def save_separate_release_keys(self, values):
            saved_separate_releases.append(set(values))

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            repo_configs.append(config)

        def build_problematic_album_payload_by_track_paths(self, track_paths):
            seen_problematic_paths.append(set(track_paths))
            return {"key": "updated-problematic-album", "source": "postgres"}

        def build_album_payloads_by_track_paths(self, track_paths):
            seen_album_paths.append(set(track_paths))
            return [{"key": "updated-album", "source": "postgres"}]

    def fail_legacy_problematic(_track_paths):
        raise AssertionError("selected Postgres separate-only repair response must not use legacy problematic matcher")

    def fail_legacy_albums(_track_paths, *, library_state):
        assert library_state is asgi_app.state.library_state
        raise AssertionError("selected Postgres separate-only repair response must not use legacy album matcher")

    saved_separate_releases: list[set[str]] = []
    repo_configs: list[dict[str, object]] = []
    seen_problematic_paths: list[set[str]] = []
    seen_album_paths: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr(separate_releases_module, "RuleStatePostgresAdapter", FakeSeparateReleasesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_find_problematic_album_by_track_paths", fail_legacy_problematic)
    monkeypatch.setattr(asgi_routes, "_find_albums_by_track_paths", fail_legacy_albums)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/repair-album",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "selected_rows": [],
            "separate_release_keys": ["postgres-release"],
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["changed_files"] == []
    assert payload["skipped_files"] == []
    assert payload["changed_count"] == 0
    assert payload["updated_problematic_album"] == {
        "key": "updated-problematic-album",
        "source": "postgres",
    }
    assert payload["updated_albums"] == [{"key": "updated-album", "source": "postgres"}]
    assert payload["requires_view_refresh"] is True
    assert saved_separate_releases == [{"postgres-existing", "postgres-release"}]
    assert seen_problematic_paths == [{track_path}]
    assert seen_album_paths == [{track_path}]
    assert len(repo_configs) == 1
    assert json.loads(separate_json_path.read_text(encoding="utf-8")) == {
        "separate_release_keys": ["file-era-stale"]
    }


def test_asgi_repair_album_rejects_mixed_ignored_and_separate_payload(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import ignored_repairs as ignored_repairs_module
    from music_app.services import separate_releases as separate_releases_module

    track_path = "C:/Music/Artist/Album/02 - Mixed.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_repairs": "postgres",
        "library_browse": "postgres",
        "separate_releases": "postgres",
    }

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeIgnoredRepairsAdapter:
        def __init__(self, _config):
            pass

        def load_ignored_repair_keys(self):
            return set()

        def save_ignored_repair_keys(self, values):
            saved_ignored_repairs.append(set(values))

    class FakeSeparateReleasesAdapter:
        def __init__(self, _config):
            pass

        def load_separate_release_keys(self):
            return set()

        def save_separate_release_keys(self, values):
            saved_separate_releases.append(set(values))

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            repo_created.append(True)

        def build_problematic_album_payload_by_track_paths(self, track_paths):
            seen_problematic_paths.append(set(track_paths))
            return {"key": "updated-problematic-album", "source": "postgres"}

        def build_album_payloads_by_track_paths(self, track_paths):
            seen_album_paths.append(set(track_paths))
            return [{"key": "updated-album", "source": "postgres"}]

    def fail_legacy_problematic(_track_paths):
        raise AssertionError("fully selected mixed repair response must not use legacy problematic matcher")

    def fail_legacy_albums(_track_paths, *, library_state):
        assert library_state is asgi_app.state.library_state
        raise AssertionError("fully selected mixed repair response must not use legacy album matcher")

    saved_ignored_repairs: list[set[str]] = []
    saved_separate_releases: list[set[str]] = []
    repo_created: list[bool] = []
    seen_problematic_paths: list[set[str]] = []
    seen_album_paths: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr(ignored_repairs_module, "RuleStatePostgresAdapter", FakeIgnoredRepairsAdapter)
    monkeypatch.setattr(separate_releases_module, "RuleStatePostgresAdapter", FakeSeparateReleasesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_find_problematic_album_by_track_paths", fail_legacy_problematic)
    monkeypatch.setattr(asgi_routes, "_find_albums_by_track_paths", fail_legacy_albums)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/repair-album",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "selected_rows": [],
            "ignored_row_keys": [f"{track_path}::year"],
            "separate_release_keys": ["postgres-release"],
        },
    )

    payload = _decode_json(body)
    assert status == 400
    assert payload["ok"] is False
    assert "exclusion" in str(payload.get("error") or "").casefold()
    assert saved_ignored_repairs == []
    assert saved_separate_releases == []
    assert seen_problematic_paths == []
    assert seen_album_paths == []
    assert repo_created == []


def test_asgi_repair_album_rejects_mixed_ignored_and_separate_with_selected_postgres_seams(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import ignored_repairs as ignored_repairs_module
    from music_app.services import separate_releases as separate_releases_module

    track_path = "C:/Music/Artist/Album/02 - Mixed Selected Seams.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_repairs": "postgres",
        "library_browse": "postgres",
        "separate_releases": "postgres",
    }
    separate_json_path = Path(app.config["DATA_DIR"]) / "separate_releases.json"
    separate_json_path.write_text(
        json.dumps({"separate_release_keys": ["file-existing-release"]}),
        encoding="utf-8",
    )

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeIgnoredRepairsAdapter:
        def __init__(self, _config):
            pass

        def load_ignored_repair_keys(self):
            return {"postgres-existing::year"}

        def save_ignored_repair_keys(self, values):
            saved_ignored_repairs.append(set(values))

    class FakeSeparateReleasesAdapter:
        def __init__(self, _config):
            pass

        def load_separate_release_keys(self):
            return {"postgres-existing-release"}

        def save_separate_release_keys(self, values):
            saved_separate_releases.append(set(values))

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            repo_created.append(True)

        def build_problematic_album_payload_by_track_paths(self, track_paths):
            seen_problematic_paths.append(set(track_paths))
            return {"key": "postgres-problematic-album", "source": "postgres"}

        def build_album_payloads_by_track_paths(self, track_paths):
            seen_album_paths.append(set(track_paths))
            return [{"key": "postgres-album", "source": "postgres"}]

    def fail_legacy_problematic(_track_paths):
        raise AssertionError("selected Postgres mixed repair response must not use legacy problematic matcher")

    def fail_legacy_albums(_track_paths, *, library_state):
        assert library_state is asgi_app.state.library_state
        raise AssertionError("selected Postgres mixed repair response must not use legacy album matcher")

    saved_ignored_repairs: list[set[str]] = []
    saved_separate_releases: list[set[str]] = []
    repo_created: list[bool] = []
    seen_problematic_paths: list[set[str]] = []
    seen_album_paths: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr(ignored_repairs_module, "RuleStatePostgresAdapter", FakeIgnoredRepairsAdapter)
    monkeypatch.setattr(separate_releases_module, "RuleStatePostgresAdapter", FakeSeparateReleasesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_find_problematic_album_by_track_paths", fail_legacy_problematic)
    monkeypatch.setattr(asgi_routes, "_find_albums_by_track_paths", fail_legacy_albums)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/repair-album",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "selected_rows": [],
            "ignored_row_keys": [f"{track_path}::year"],
            "separate_release_keys": ["postgres-new-release"],
        },
    )

    payload = _decode_json(body)
    assert status == 400
    assert payload["ok"] is False
    assert "exclusion" in str(payload.get("error") or "").casefold()
    assert saved_ignored_repairs == []
    assert saved_separate_releases == []
    assert seen_problematic_paths == []
    assert seen_album_paths == []
    assert repo_created == []
    assert json.loads(separate_json_path.read_text(encoding="utf-8")) == {
        "separate_release_keys": ["file-existing-release"]
    }


def test_asgi_repair_album_rejects_ignored_payload_when_mutation_seam_is_selected(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import ignored_repairs as ignored_repairs_module

    track_path = "C:/Music/Artist/Album/03 - Track.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_repairs": "postgres",
        "library_browse": "postgres",
    }
    ignored_json_path = Path(app.config["DATA_DIR"]) / "ignored_repairs.json"
    ignored_json_path.write_text(
        json.dumps({"ignored_row_keys": ["file-existing::album"]}),
        encoding="utf-8",
    )

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeIgnoredRepairsAdapter:
        def __init__(self, _config):
            pass

        def load_ignored_repair_keys(self):
            return {"postgres-existing::album"}

        def save_ignored_repair_keys(self, values):
            saved_ignored_repairs.append(set(values))

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            repo_created.append(True)

        def build_problematic_album_payload_by_track_paths(self, track_paths):
            seen_problematic_paths.append(set(track_paths))
            return {"key": "postgres-problematic-album", "source": "postgres"}

        def build_album_payloads_by_track_paths(self, track_paths):
            seen_album_paths.append(set(track_paths))
            return [{"key": "postgres-album", "source": "postgres"}]

    def fail_legacy_problematic(_track_paths):
        raise AssertionError("selected Postgres repair response must not use legacy problematic matcher")

    def fail_legacy_albums(_track_paths, *, library_state):
        assert library_state is asgi_app.state.library_state
        raise AssertionError("selected Postgres repair response must not use legacy album matcher")

    saved_ignored_repairs: list[set[str]] = []
    repo_created: list[bool] = []
    seen_problematic_paths: list[set[str]] = []
    seen_album_paths: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr(ignored_repairs_module, "RuleStatePostgresAdapter", FakeIgnoredRepairsAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_find_problematic_album_by_track_paths", fail_legacy_problematic)
    monkeypatch.setattr(asgi_routes, "_find_albums_by_track_paths", fail_legacy_albums)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/repair-album",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "selected_rows": [],
            "ignored_row_keys": [f"{track_path}::year"],
        },
    )

    payload = _decode_json(body)
    assert status == 400
    assert payload["ok"] is False
    assert "exclusion" in str(payload.get("error") or "").casefold()
    assert saved_ignored_repairs == []
    assert seen_problematic_paths == []
    assert seen_album_paths == []
    assert repo_created == []
    assert json.loads(ignored_json_path.read_text(encoding="utf-8")) == {
        "ignored_row_keys": ["file-existing::album"]
    }


def _keyed_repair_repository(track_path, keyed_reads):
    """Design slice 3: a selected-row repair reads the repaired files' entries and their aliases by key, never the
    runtime mirror (empty once a worker runs the scan), and builds no album fragments."""

    class KeyedPostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, paths, *, as_scanned=False):
            keyed_reads.append(("files", set(paths)))
            return {track_path: {"path": track_path, "title": "Mojibake Title", "album": "Album",
                                 "album_artist": "Artist"}}

        def alias_to_canonical_for_names(self, names):
            keyed_reads.append(("aliases", set(names)))
            return {}

        def __getattr__(self, name):
            raise AssertionError(f"selected-row repairs read by key only, not {name}")

    return KeyedPostgresBrowseRepository


def test_asgi_repair_album_selected_rows_require_refresh_without_legacy_fragments_with_postgres_browse(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    track_path = "C:/Music/Artist/Album/04 - Selected Repair.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_repairs": "postgres",
        "library_browse": "postgres",
        "separate_releases": "postgres",
    }
    app.library_state["file_cache"] = {}  # empty: the scan runs in the worker
    app.library_state["relation_views"] = {}
    app.library_state["separate_release_keys"] = set()
    keyed_reads: list[tuple[str, set[str]]] = []

    applied_repairs: list[tuple[str, dict[str, str]]] = []
    ignored_saves: list[set[str]] = []
    separate_saves: list[set[str]] = []
    queued_tasks: list[dict[str, object]] = []

    def fake_build_text_repairs(entry):
        assert entry["path"] == track_path
        return {"title": "Fixed Title"}

    def fake_apply_repairs_worker(path, repairs):
        applied_repairs.append((path, dict(repairs)))
        return path, True, ["title"]

    def fake_update_cache_entry_after_repairs(path, entry, repairs):
        updated = dict(entry)
        updated.update(repairs)
        updated["path"] = str(path)
        return updated

    def fail_legacy_album_builder(*_args, **_kwargs):
        raise AssertionError(
            "selected Postgres media-write repair responses must not use legacy file-cache album fragments"
        )

    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", _keyed_repair_repository(track_path, keyed_reads),
                        raising=False)
    monkeypatch.setattr(asgi_routes, "build_text_repairs_for_entry", fake_build_text_repairs)
    monkeypatch.setattr(asgi_routes, "_build_artist_alias_repairs_for_entry", lambda _entry, _aliases: {})
    monkeypatch.setattr(asgi_routes, "_build_disc_marker_repairs_for_entry", lambda _entry: {})
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", fake_apply_repairs_worker)
    monkeypatch.setattr(asgi_routes, "_update_cache_entry_after_repairs", fake_update_cache_entry_after_repairs)
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", fail_legacy_album_builder)
    monkeypatch.setattr(asgi_routes, "load_ignored_repair_keys", lambda _config: {"existing::year"})
    monkeypatch.setattr(asgi_routes, "save_ignored_repair_keys", lambda _config, values: ignored_saves.append(set(values)))
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: {"existing-release"})
    monkeypatch.setattr(asgi_routes, "save_separate_release_keys", lambda _config, values: separate_saves.append(set(values)))
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda task_type: f"task-{task_type}")
    monkeypatch.setattr(
        asgi_routes,
        "_bridge_queue_finalize_save_task",
        lambda **kwargs: queued_tasks.append(dict(kwargs)),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/repair-album",
        json_body={
            "confirmed": True,
            "album": {"name": "Album", "album_artist": "Artist", "tracks": [{"path": track_path}]},
            "selected_rows": [f"{track_path}::title"],
            "separate_release_keys": ["selected-row-release"],
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert changed_files(payload) == [{"path": track_reference(track_path), "fields": ["title"]}]
    assert payload["updated_album"] is None
    assert payload["updated_albums"] == []
    assert payload["updated_problematic_album"] is None
    assert payload["requires_view_refresh"] is True
    assert payload["save_task_id"] == "task-repair-tags"
    assert applied_repairs == [(track_path, {"title": "Fixed Title"})]
    assert ignored_saves == []
    assert separate_saves == [{"existing-release", "selected-row-release"}]
    assert queued_tasks and queued_tasks[0]["updated_file_cache"][track_path]["title"] == "Fixed Title"
    assert keyed_reads == [("files", {track_path}), ("aliases", {"Artist"})]
    assert app.library_state["separate_release_keys"] == {"existing-release", "selected-row-release"}


def test_asgi_repair_album_selected_postgres_save_task_completion_requires_refresh_without_legacy_fragments(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.save_tasks import update_save_task

    track_path = "C:/Music/Artist/Album/04 - Selected Repair Save Task.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "ignored_repairs": "postgres",
        "library_browse": "postgres",
        "separate_releases": "postgres",
    }
    app.library_state["file_cache"] = {}  # empty: the scan runs in the worker
    app.library_state["relation_views"] = {}
    app.library_state["separate_release_keys"] = set()
    keyed_reads: list[tuple[str, set[str]]] = []

    def fake_build_text_repairs(entry):
        assert entry["path"] == track_path
        return {"title": "Fixed Title"}

    def fake_apply_repairs_worker(path, repairs):
        return path, True, ["title"]

    def fake_update_cache_entry_after_repairs(path, entry, repairs):
        updated = dict(entry)
        updated.update(repairs)
        updated["path"] = str(path)
        return updated

    def fake_find_albums_by_track_paths(_paths, *, library_state):
        assert library_state is asgi_app.state.library_state
        return [{"key": "legacy-save-task"}]

    def immediate_queue_finalize_save_task(**kwargs):
        track_paths = set(kwargs["requested_track_paths"])
        update_save_task(
            kwargs["task_id"],
            status="completed",
            updated_albums=kwargs["find_albums_by_track_paths"](track_paths),
            updated_problematic_album=kwargs["find_problematic_album_by_track_paths"](track_paths),
            requires_view_refresh=bool(
                set(kwargs["changed_field_names"]) & set(kwargs["structural_edit_fields"])
            ),
        )

    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", _keyed_repair_repository(track_path, keyed_reads),
                        raising=False)
    monkeypatch.setattr(asgi_routes, "build_text_repairs_for_entry", fake_build_text_repairs)
    monkeypatch.setattr(asgi_routes, "_build_artist_alias_repairs_for_entry", lambda _entry, _aliases: {})
    monkeypatch.setattr(asgi_routes, "_build_disc_marker_repairs_for_entry", lambda _entry: {})
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", fake_apply_repairs_worker)
    monkeypatch.setattr(asgi_routes, "_update_cache_entry_after_repairs", fake_update_cache_entry_after_repairs)
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(asgi_routes, "_find_albums_by_track_paths", fake_find_albums_by_track_paths)
    monkeypatch.setattr(
        asgi_routes,
        "_find_problematic_album_by_track_paths",
        lambda _paths: {"key": "legacy-problematic-save-task"},
    )
    monkeypatch.setattr(asgi_routes, "load_ignored_repair_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "save_ignored_repair_keys", lambda _config, _values: None)
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "save_separate_release_keys", lambda _config, _values: None)
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda _task_type: "task-repair-tags-postgres-media")
    monkeypatch.setattr(asgi_routes, "queue_finalize_save_task", immediate_queue_finalize_save_task)

    edit_status, _edit_headers, edit_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/repair-album",
        json_body={
            "confirmed": True,
            "album": {"name": "Album", "album_artist": "Artist", "tracks": [{"path": track_path}]},
            "selected_rows": [f"{track_path}::title"],
        },
    )
    save_status, _save_headers, save_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/save-task/task-repair-tags-postgres-media",
    )

    edit_payload = _decode_json(edit_body)
    save_payload = _decode_json(save_body)
    assert edit_status == 200
    assert edit_payload["save_task_id"] == "task-repair-tags-postgres-media"
    assert edit_payload["updated_albums"] == []
    assert edit_payload["requires_view_refresh"] is True
    assert save_status == 200
    assert save_payload["ok"] is True
    assert save_payload["updated_albums"] == []
    assert save_payload["updated_problematic_album"] is None
    assert save_payload["requires_view_refresh"] is True
    assert keyed_reads == [("files", {track_path}), ("aliases", {"Artist"})]


def test_asgi_edit_tags_exception_only_uses_selected_postgres_album_fragments(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import exception_overrides as exception_overrides_module

    track_path = "C:/Music/Artist/Album/01 - Exception Only.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "exception_overrides": "postgres",
        "library_browse": "postgres",
    }
    app.library_state["file_cache"] = {
        track_path: {
            "path": track_path,
            "title": "Exception Only",
            "album": "",  # Owner rule (2026-11-29): only a track without an Album tag takes an exception alone.
            "album_artist": "Artist",
            "exception_type": "",
        }
    }
    stale_overrides_path = Path(app.config["DATA_DIR"]) / "exception_overrides.json"
    stale_overrides_path.write_text(
        json.dumps({"items": {"C:/file-only.flac": "Interview"}}),
        encoding="utf-8",
    )

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeExceptionOverridesAdapter:
        def __init__(self, _config):
            pass

        def load_exception_overrides(self):
            return {"C:/postgres-existing.flac": "Single"}

        def upsert_exception_overrides(self, values):
            saved_overrides.append(dict(values))

    class FakePostgresBrowseRepository:
        def __init__(self, config):
            repo_configs.append(config)

        def build_track_file_entries_by_paths(self, track_paths):
            return {
                track_path: {
                    "path": track_path,
                    "title": "Exception Only",
                    "album": "",  # Owner rule (2026-11-29): only a track without an Album tag takes an exception alone.
                    "album_artist": "Artist",
                    "exception_type": "",
                }
            }

        def build_album_payloads_by_track_paths(self, track_paths):
            seen_album_paths.append(set(track_paths))
            return [{"key": "postgres-updated-album", "source": "postgres"}]

    def fail_media_worker(*_args, **_kwargs):
        raise AssertionError("exception-only edits should not write media tags")

    def fail_legacy_album_builder(*_args, **_kwargs):
        raise AssertionError("selected Postgres exception-only edit-tags must not use legacy album fragments")

    saved_overrides: list[dict[str, str]] = []
    repo_configs: list[dict[str, object]] = []
    seen_album_paths: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(exception_overrides_module, "RuleStatePostgresAdapter", FakeExceptionOverridesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", fail_media_worker)
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", fail_legacy_album_builder)
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda task_type: f"task-{task_type}")
    monkeypatch.setattr(asgi_routes, "_bridge_queue_finalize_save_task", _complete_mocked_edit_tags_save_task)

    # An exception edit is validated against ordered cover selections first; that check reads the database.
    validated: list[set[str]] = []
    monkeypatch.setattr(
        asgi_routes, "validate_structural_tag_edit_for_config",
        lambda _config, **options: validated.append(set(options["changed_paths"])),
    )
    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"name": "Album", "album_artist": "Artist", "tracks": [{"path": track_path}]},
            "updates": {track_path: {"exception_type": "Non-album rarity"}},
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert validated == [{track_path}]
    assert payload["ok"] is True
    assert changed_files(payload) == [{"path": track_reference(track_path), "fields": ["exception_type"]}]
    assert payload["updated_album"] == {"key": "postgres-updated-album", "source": "postgres"}
    assert payload["updated_albums"] == [{"key": "postgres-updated-album", "source": "postgres"}]
    assert payload["requires_view_refresh"] is True
    assert saved_overrides == [
        {
            track_path: "Non-album rarity",
        }
    ]
    assert seen_album_paths == [{track_path}]
    assert len(repo_configs) == 2
    assert json.loads(stale_overrides_path.read_text(encoding="utf-8")) == {
        "items": {"C:/file-only.flac": "Interview"}
    }


def test_asgi_edit_tags_exception_only_uses_selected_postgres_inventory_when_runtime_cache_is_empty(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import exception_overrides as exception_overrides_module

    track_path = "C:/Music/Artist/Album/01 - Persisted Inventory.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "exception_overrides": "postgres",
        "library_browse": "postgres",
    }
    app.library_state["file_cache"] = {}

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeExceptionOverridesAdapter:
        def __init__(self, _config):
            pass

        def load_exception_overrides(self):
            return {}

        def upsert_exception_overrides(self, values):
            saved_overrides.append(dict(values))

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            selected_inventory_paths.append(set(track_paths))
            return {
                track_path: {
                    "path": track_path,
                    "title": "Persisted Inventory",
                    "album": "",  # Owner rule (2026-11-29): only a track without an Album tag takes an exception alone.
                    "album_artist": "Artist",
                    "exception_type": "",
                }
            }

        def build_album_payloads_by_track_paths(self, track_paths):
            selected_inventory_paths.append(set(track_paths))
            return [
                {
                    "key": "artist-album",
                    "tracks": [
                        {
                            "path": track_path,
                            "title": "Persisted Inventory",
                            "album": "",  # Owner rule (2026-11-29): only a track without an Album tag takes an exception alone.
                            "album_artist": "Artist",
                        }
                    ],
                    "source": "postgres",
                }
            ]

    saved_overrides: list[dict[str, str]] = []
    selected_inventory_paths: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(exception_overrides_module, "RuleStatePostgresAdapter", FakeExceptionOverridesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(
        asgi_routes,
        "_apply_repairs_worker",
        lambda *_args, **_kwargs: pytest.fail("exception-only edits should not write media tags"),
    )
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda task_type: f"task-{task_type}")
    monkeypatch.setattr(asgi_routes, "_bridge_queue_finalize_save_task", _complete_mocked_edit_tags_save_task)

    # An exception edit is validated against ordered cover selections first; that check reads the database.
    validated: list[set[str]] = []
    monkeypatch.setattr(
        asgi_routes, "validate_structural_tag_edit_for_config",
        lambda _config, **options: validated.append(set(options["changed_paths"])),
    )
    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "updates": {track_path: {"exception_type": "Non-album rarity"}},
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert validated == [{track_path}]
    assert payload["ok"] is True
    assert payload["changed_count"] == 1
    assert changed_files(payload) == [{"path": track_reference(track_path), "fields": ["exception_type"]}]
    assert payload["skipped_files"] == []
    assert payload["requires_view_refresh"] is True
    assert payload["save_task_id"] == "task-edit-tags"
    assert saved_overrides == [{track_path: "Non-album rarity"}]
    assert selected_inventory_paths
    assert all(paths == {track_path} for paths in selected_inventory_paths)
    assert app.library_state["file_cache"] == {}


def test_asgi_edit_tags_exception_only_uses_selected_postgres_fragments_when_exception_seam_is_selected(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import exception_overrides as exception_overrides_module

    track_path = "C:/Music/Artist/Album/02 - Selected Exception Seam.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "exception_overrides": "postgres",
        "library_browse": "postgres",
    }
    app.library_state["file_cache"] = {
        track_path: {
            "path": track_path,
            "title": "File Exception Seam",
            "album": "",  # Owner rule (2026-11-29): only a track without an Album tag takes an exception alone.
            "album_artist": "Artist",
            "exception_type": "",
        }
    }
    stale_overrides_path = Path(app.config["DATA_DIR"]) / "exception_overrides.json"
    stale_overrides_path.write_text(json.dumps({"items": {}}), encoding="utf-8")

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeExceptionOverridesAdapter:
        def __init__(self, _config):
            pass

        def load_exception_overrides(self):
            return {}

        def upsert_exception_overrides(self, values):
            saved_overrides.append(dict(values))

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            repo_created.append(True)

        def build_track_file_entries_by_paths(self, track_paths):
            return {
                track_path: {
                    "path": track_path,
                    "title": "File Exception Seam",
                    "album": "",  # Owner rule (2026-11-29): only a track without an Album tag takes an exception alone.
                    "album_artist": "Artist",
                    "exception_type": "",
                }
            }

        def build_album_payloads_by_track_paths(self, track_paths):
            seen_album_paths.append(set(track_paths))
            return [{"key": "postgres-updated-album", "source": "postgres"}]

    def fail_legacy_album_builder(*_args, **_kwargs):
        raise AssertionError("selected Postgres exception edit-tags must not use legacy file-cache fragments")

    saved_overrides: list[dict[str, str]] = []
    repo_created: list[bool] = []
    seen_album_paths: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(exception_overrides_module, "RuleStatePostgresAdapter", FakeExceptionOverridesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("exception-only edits should not write media tags")))
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", fail_legacy_album_builder)
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda task_type: f"task-{task_type}")
    monkeypatch.setattr(asgi_routes, "_bridge_queue_finalize_save_task", _complete_mocked_edit_tags_save_task)

    # An exception edit is validated against ordered cover selections first; that check reads the database.
    validated: list[set[str]] = []
    monkeypatch.setattr(
        asgi_routes, "validate_structural_tag_edit_for_config",
        lambda _config, **options: validated.append(set(options["changed_paths"])),
    )
    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "updates": {track_path: {"exception_type": "Single-only track"}},
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert validated == [{track_path}]
    assert payload["updated_albums"] == [{"key": "postgres-updated-album", "source": "postgres"}]
    assert saved_overrides == [{track_path: "Single-only track"}]
    assert seen_album_paths == [{track_path}]
    assert repo_created == [True, True]
    assert json.loads(stale_overrides_path.read_text(encoding="utf-8")) == {
        "items": {}
    }


def test_asgi_edit_tags_mixed_media_write_requires_refresh_without_legacy_fragments(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import exception_overrides as exception_overrides_module

    track_path = "C:/Music/Artist/Album/03 - Mixed Edit.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "exception_overrides": "postgres",
        "library_browse": "postgres",
    }
    app.library_state["file_cache"] = {
        track_path: {
            "path": track_path,
            "title": "Old Title",
            "album": "",  # Owner rule (2026-11-29): only a track without an Album tag takes an exception alone.
            "album_artist": "Artist",
            "exception_type": "",
        }
    }

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeExceptionOverridesAdapter:
        def __init__(self, _config):
            pass

        def load_exception_overrides(self):
            return {}

        def upsert_exception_overrides(self, values):
            saved_overrides.append(dict(values))

    class InventoryOnlyPostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, paths):
            assert set(paths) == {track_path}
            return [{"tracks": [{"path": track_path}]}]

        def build_track_file_entries_by_paths(self, paths):
            assert set(paths) == {track_path}
            return {track_path: dict(app.library_state["file_cache"][track_path])}

    def fake_media_worker(path, repairs):
        media_jobs.append((path, dict(repairs)))
        return path, True, ["title"]

    def fake_update_cache_entry_after_repairs(path, entry, repairs):
        updated = dict(entry)
        updated.update(repairs)
        updated["path"] = str(path)
        return updated

    def fail_legacy_album_builder(*_args, **_kwargs):
        raise AssertionError(
            "selected Postgres media-write edit-tags responses must not use legacy file-cache album fragments"
        )

    saved_overrides: list[dict[str, str]] = []
    media_jobs: list[tuple[str, dict[str, str]]] = []
    queued_tasks: list[dict[str, object]] = []

    def capture_completed_save_task(**kwargs):
        from music_app.services.save_tasks import update_save_task

        queued_tasks.append(dict(kwargs))
        if kwargs.get("exception_updates"):
            asgi_routes.set_track_exception_overrides(
                kwargs["config"],
                dict(kwargs["exception_updates"]),
            )
        update_save_task(kwargs["task_id"], status="completed")
        kwargs["structural_tag_edit_reservation"].release()

    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(exception_overrides_module, "RuleStatePostgresAdapter", FakeExceptionOverridesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", InventoryOnlyPostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", fake_media_worker)
    monkeypatch.setattr(asgi_routes, "_update_cache_entry_after_repairs", fake_update_cache_entry_after_repairs)
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", fail_legacy_album_builder)
    # The structural validation reads the database; this route test owns the route, not that read.
    validated: list[set[str]] = []
    monkeypatch.setattr(
        asgi_routes, "validate_structural_tag_edit_for_config",
        lambda _config, **options: validated.append(set(options["changed_paths"])),
    )
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda task_type: f"task-{task_type}")
    monkeypatch.setattr(
        asgi_routes,
        "_bridge_queue_finalize_save_task",
        capture_completed_save_task,
    )
    # A structural edit finalizes through the selected Postgres queue, not the bridge.
    monkeypatch.setattr(
        asgi_routes,
        "_asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder",
        lambda _request: capture_completed_save_task,
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "updates": {
                track_path: {
                    "exception_type": "Non-album rarity",
                    "title": "New Title",
                }
            },
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["updated_album"] is None
    assert payload["updated_albums"] == []
    assert payload["requires_view_refresh"] is True
    assert payload["save_task_id"] == "task-edit-tags"
    assert media_jobs == [(track_path, {"title": "New Title"})]
    assert saved_overrides == [{track_path: "Non-album rarity"}]
    assert queued_tasks
    # The structural finalizer reads the inventory, so it is handed no legacy album finder at all.
    assert "find_albums_by_track_paths" not in queued_tasks[0]
    assert "find_problematic_album_by_track_paths" not in queued_tasks[0]
    assert "title" in queued_tasks[0]["changed_field_names"]
    assert validated == [{track_path}]


def test_asgi_edit_tags_selected_postgres_targeted_inventory_save_task_completion_requires_refresh_without_legacy_fragments(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.save_tasks import update_save_task

    track_path = "C:/Music/Artist/Album/03 - Media Save Task.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    app.library_state["file_cache"] = {
        track_path: {
            "path": track_path,
            "title": "Old Title",
            "album": "Album",
            "album_artist": "Artist",
            "exception_type": "",
        }
    }

    class InventoryOnlyPostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, paths):
            assert set(paths) == {track_path}
            return [{"tracks": [{"path": track_path}]}]

        def build_track_file_entries_by_paths(self, paths):
            assert set(paths) == {track_path}
            return {track_path: dict(app.library_state["file_cache"][track_path])}

    media_jobs = []

    def fake_media_worker(path, repairs):
        media_jobs.append((path, dict(repairs)))
        return path, True, list(repairs)

    def fake_update_cache_entry_after_repairs(path, entry, repairs):
        updated = dict(entry)
        updated.update(repairs)
        updated["path"] = str(path)
        return updated

    def fake_find_albums_by_track_paths(_paths, *, library_state):
        assert library_state is asgi_app.state.library_state
        return [{"key": "legacy-save-task"}]

    def immediate_queue_finalize_save_task(**kwargs):
        try:
            update_save_task(
                kwargs["task_id"],
                status="completed",
                updated_albums=[],
                updated_problematic_album=None,
                requires_view_refresh=True,
            )
        finally:
            kwargs["structural_tag_edit_reservation"].release()

    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", InventoryOnlyPostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", fake_media_worker)
    monkeypatch.setattr(asgi_routes, "_update_cache_entry_after_repairs", fake_update_cache_entry_after_repairs)
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", lambda *_args, **_kwargs: [])
    # The structural validation reads the database; this route test owns the route, not that read.
    validated: list[set[str]] = []
    monkeypatch.setattr(
        asgi_routes, "validate_structural_tag_edit_for_config",
        lambda _config, **options: validated.append(set(options["changed_paths"])),
    )
    monkeypatch.setattr(asgi_routes, "_find_albums_by_track_paths", fake_find_albums_by_track_paths)
    monkeypatch.setattr(
        asgi_routes,
        "_find_problematic_album_by_track_paths",
        lambda _paths: {"key": "legacy-problematic-save-task"},
    )
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda _task_type: "task-edit-tags-postgres-media")
    monkeypatch.setattr(asgi_routes, "queue_finalize_save_task", immediate_queue_finalize_save_task)
    monkeypatch.setattr(
        asgi_routes,
        "_asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder",
        lambda _request: immediate_queue_finalize_save_task,
    )

    edit_status, _edit_headers, edit_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "updates": {
                track_path: {
                    "title": "New Title",
                    "disc_number": "2",
                    "total_discs": "2",
                    "disc_subtitle": "Bonus",
                }
            },
        },
    )
    save_status, _save_headers, save_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/save-task/task-edit-tags-postgres-media",
    )

    edit_payload = _decode_json(edit_body)
    save_payload = _decode_json(save_body)
    assert edit_status == 200
    assert edit_payload["save_task_id"] == "task-edit-tags-postgres-media"
    assert edit_payload["updated_albums"] == []
    assert edit_payload["requires_view_refresh"] is True
    assert media_jobs == [
        (
            track_path,
            {
                "title": "New Title",
                "disc_number": "2",
                "total_discs": "2",
                "disc_subtitle": "Bonus",
            },
        )
    ]
    assert save_status == 200
    assert save_payload["ok"] is True
    assert save_payload["updated_albums"] == []
    assert save_payload["updated_problematic_album"] is None
    assert save_payload["requires_view_refresh"] is True
    assert validated == [{track_path}]


def test_asgi_edit_tags_unsupported_fields_do_not_qualify_for_postgres_fragments(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import exception_overrides as exception_overrides_module

    track_path = "C:/Music/Artist/Album/03b - Unsupported Field.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "exception_overrides": "postgres",
        "library_browse": "postgres",
    }
    app.library_state["file_cache"] = {
        track_path: {
            "path": track_path,
            "title": "Unsupported Field",
            "album": "",  # Owner rule (2026-11-29): only a track without an Album tag takes an exception alone.
            "album_artist": "Artist",
            "exception_type": "",
        }
    }

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeExceptionOverridesAdapter:
        def __init__(self, _config):
            pass

        def load_exception_overrides(self):
            return {}

        def upsert_exception_overrides(self, values):
            saved_overrides.append(dict(values))

    class FailingPostgresBrowseRepository:
        def __init__(self, _config):
            raise AssertionError("unsupported edit-tags fields must not instantiate Postgres projection")

    def fake_legacy_album_builder(*_args, **_kwargs):
        legacy_calls.append(True)
        return [{"key": "legacy-unsupported-field-album", "source": "file_cache"}]

    saved_overrides: list[dict[str, str]] = []
    legacy_calls: list[bool] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(exception_overrides_module, "RuleStatePostgresAdapter", FakeExceptionOverridesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FailingPostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("unsupported-field exception edit should not write media tags")))
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", fake_legacy_album_builder)
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda task_type: f"task-{task_type}")
    monkeypatch.setattr(asgi_routes, "_bridge_queue_finalize_save_task", _complete_mocked_edit_tags_save_task)

    # An exception edit is validated against ordered cover selections first; that check reads the database.
    validated: list[set[str]] = []
    monkeypatch.setattr(
        asgi_routes, "validate_structural_tag_edit_for_config",
        lambda _config, **options: validated.append(set(options["changed_paths"])),
    )
    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "updates": {
                track_path: {
                    "exception_type": "Non-album rarity",
                    "unsupported_noop": "ignored",
                }
            },
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert validated == [{track_path}]
    assert payload["updated_albums"] == [{"key": "legacy-unsupported-field-album", "source": "file_cache"}]
    assert saved_overrides == [{track_path: "Non-album rarity"}]
    assert legacy_calls == [True]


def test_asgi_edit_tags_whitespace_or_cased_exception_field_names_use_legacy_fragments(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import exception_overrides as exception_overrides_module

    first_track_path = "C:/Music/Artist/Album/03c - Padded Exception Field.flac"
    second_track_path = "C:/Music/Artist/Album/03d - Cased Exception Field.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "exception_overrides": "postgres",
        "library_browse": "postgres",
    }
    app.library_state["file_cache"] = {
        first_track_path: {
            "path": first_track_path,
            "title": "Padded Exception Field",
            "album": "Album",
            "album_artist": "Artist",
            "exception_type": "",
        },
        second_track_path: {
            "path": second_track_path,
            "title": "Cased Exception Field",
            "album": "Album",
            "album_artist": "Artist",
            "exception_type": "",
        },
    }

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeExceptionOverridesAdapter:
        def __init__(self, _config):
            pass

        def load_exception_overrides(self):
            return {}

        def upsert_exception_overrides(self, values):
            saved_overrides.append(dict(values))

    class FailingPostgresBrowseRepository:
        def __init__(self, _config):
            raise AssertionError("non-exact exception_type fields must not instantiate Postgres projection")

    def fake_legacy_album_builder(*_args, **_kwargs):
        legacy_calls.append(True)
        return [{"key": "legacy-non-exact-exception-field-album", "source": "file_cache"}]

    saved_overrides: list[dict[str, str]] = []
    legacy_calls: list[bool] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(exception_overrides_module, "RuleStatePostgresAdapter", FakeExceptionOverridesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FailingPostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("non-exact exception_type fields should not write media tags")))
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", fake_legacy_album_builder)
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda task_type: f"task-{task_type}")
    monkeypatch.setattr(asgi_routes, "_bridge_queue_finalize_save_task", _complete_mocked_edit_tags_save_task)

    cases = [
        (first_track_path, {" exception_type ": "Non-album rarity"}),
        (second_track_path, {"Exception_Type": "Non-album rarity"}),
    ]
    for track_path, updates in cases:
        status, _headers, body = _run_asgi_request(
            asgi_app,
            "POST",
            "/utilities/edit-tags",
            json_body={
                "confirmed": True,
                "album": {"tracks": [{"path": track_path}]},
                "updates": {track_path: updates},
            },
        )

        payload = _decode_json(body)
        assert status == 200
        assert payload["changed_files"] == []
        assert payload["updated_albums"] == [
            {"key": "legacy-non-exact-exception-field-album", "source": "file_cache"}
        ]

    assert saved_overrides == []
    assert legacy_calls == [True, True]


def test_asgi_edit_tags_noop_exception_only_update_uses_legacy_fragments(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import exception_overrides as exception_overrides_module

    track_path = "C:/Music/Artist/Album/03e - Noop Exception Field.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "exception_overrides": "postgres",
        "library_browse": "postgres",
    }
    app.library_state["file_cache"] = {
        track_path: {
            "path": track_path,
            "title": "Noop Exception Field",
            "album": "Album",
            "album_artist": "Artist",
            "exception_type": "Non-album rarity",
        }
    }

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeExceptionOverridesAdapter:
        def __init__(self, _config):
            pass

        def load_exception_overrides(self):
            return {track_path: "Non-album rarity"}

        def upsert_exception_overrides(self, values):
            saved_overrides.append(dict(values))

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {
                track_path: {
                    "path": track_path,
                    "title": "Noop Exception Field",
                    "album": "Album",
                    "album_artist": "Artist",
                    "exception_type": "Non-album rarity",
                }
            }

        def build_album_payloads_by_track_paths(self, track_paths):
            return [{"key": "postgres-noop-exception-field-album", "source": "postgres"}]

    saved_overrides: list[dict[str, str]] = []
    queued_tasks: list[dict[str, object]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(exception_overrides_module, "RuleStatePostgresAdapter", FakeExceptionOverridesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("no-op exception-only edits should not write media tags")))
    monkeypatch.setattr(
        asgi_routes,
        "_build_affected_album_dicts",
        lambda *_args, **_kwargs: pytest.fail(
            "Postgres exception-only no-ops must not use file-cache album fragments"
        ),
    )
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda task_type: f"task-{task_type}")
    monkeypatch.setattr(asgi_routes, "_bridge_queue_finalize_save_task", lambda **kwargs: queued_tasks.append(dict(kwargs)))

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "updates": {track_path: {"exception_type": " non album rarity "}},
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["changed_files"] == []
    assert payload["updated_albums"] == [
        {"key": "postgres-noop-exception-field-album", "source": "postgres"}
    ]
    assert payload["save_task_id"] == ""
    assert saved_overrides == []
    assert queued_tasks == []


def test_asgi_edit_tags_exception_only_save_task_uses_selected_postgres_album_finder(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import exception_overrides as exception_overrides_module
    from music_app.services.save_tasks import update_save_task

    track_path = "C:/Music/Artist/Album/04 - Save Task.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "exception_overrides": "postgres",
        "library_browse": "postgres",
    }
    app.library_state["file_cache"] = {
        track_path: {
            "path": track_path,
            "title": "Save Task",
            "album": "",  # Owner rule (2026-11-29): only a track without an Album tag takes an exception alone.
            "album_artist": "Artist",
            "exception_type": "",
        }
    }

    class FakeRuleStatePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real rule-state database connection")

    class FakeLibraryBrowsePsycopg:
        def connect(self, *_args, **_kwargs):
            raise AssertionError("route tests should not open a real library-browse database connection")

    class FakeExceptionOverridesAdapter:
        def __init__(self, _config):
            pass

        def load_exception_overrides(self):
            return {}

        def upsert_exception_overrides(self, values):
            saved_overrides.append(dict(values))

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            repo_created.append(True)

        def build_track_file_entries_by_paths(self, track_paths):
            return {
                track_path: {
                    "path": track_path,
                    "title": "Save Task",
                    "album": "",  # Owner rule (2026-11-29): only a track without an Album tag takes an exception alone.
                    "album_artist": "Artist",
                    "exception_type": "",
                }
            }

        def build_album_payloads_by_track_paths(self, track_paths):
            seen_album_paths.append(set(track_paths))
            return [{"key": "postgres-save-task-album", "source": "postgres"}]

    def fail_legacy_album_builder(*_args, **_kwargs):
        raise AssertionError("selected Postgres exception-only edit-tags must not use legacy album fragments")

    def fail_legacy_save_task_finder(_track_paths, *, library_state):
        assert library_state is asgi_app.state.library_state
        raise AssertionError("save-task updated_albums must use the selected Postgres album finder")

    def immediate_queue_finalize_save_task(**kwargs):
        assert kwargs["scoped_postgres_exception_only"] is True
        assert (
            kwargs["find_problematic_album_by_track_paths"]
            is asgi_routes._empty_problematic_album_by_track_paths
        )
        finder = kwargs["find_albums_by_track_paths"]
        kwargs["complete_scoped_persistence"]()
        update_save_task(
            kwargs["task_id"],
            status="completed",
            updated_albums=finder(set(kwargs["requested_track_paths"])),
            updated_problematic_album=None,
            requires_view_refresh=True,
        )

    saved_overrides: list[dict[str, str]] = []
    repo_created: list[bool] = []
    seen_album_paths: list[set[str]] = []
    monkeypatch.setattr("music_app.services.rule_state_postgres.psycopg", FakeRuleStatePsycopg())
    monkeypatch.setattr("music_app.services.library_browse_postgres.psycopg", FakeLibraryBrowsePsycopg())
    monkeypatch.setattr(exception_overrides_module, "RuleStatePostgresAdapter", FakeExceptionOverridesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("exception-only edits should not write media tags")))
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", fail_legacy_album_builder)
    monkeypatch.setattr(asgi_routes, "_find_albums_by_track_paths", fail_legacy_save_task_finder)
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda _kind: "task-edit-tags-postgres")
    monkeypatch.setattr(asgi_routes, "queue_finalize_save_task", immediate_queue_finalize_save_task)

    # An exception edit is validated against ordered cover selections first; that check reads the database.
    validated: list[set[str]] = []
    monkeypatch.setattr(
        asgi_routes, "validate_structural_tag_edit_for_config",
        lambda _config, **options: validated.append(set(options["changed_paths"])),
    )
    edit_status, _edit_headers, edit_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "updates": {track_path: {"exception_type": "Non-album rarity"}},
        },
    )
    save_status, _save_headers, save_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/save-task/task-edit-tags-postgres",
    )

    edit_payload = _decode_json(edit_body)
    save_payload = _decode_json(save_body)
    assert edit_status == 200
    assert validated == [{track_path}]
    assert edit_payload["save_task_id"] == "task-edit-tags-postgres"
    assert save_status == 200
    assert save_payload["ok"] is True
    assert save_payload["updated_albums"] == [{"key": "postgres-save-task-album", "source": "postgres"}]
    assert saved_overrides == [{track_path: "Non-album rarity"}]
    assert seen_album_paths == [{track_path}, {track_path}]
    assert repo_created == [True, True, True]


def test_problematic_files_origin_keeps_targeted_problem_refresh(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    captured: dict[str, object] = {}
    monkeypatch.setattr(
        asgi_routes,
        "_is_selected_postgres_targeted_structural_edit_request",
        lambda *_args: False,
    )
    monkeypatch.setattr(
        asgi_routes,
        "_is_selected_postgres_library_browse_request",
        lambda *_args: False,
    )
    monkeypatch.setattr(
        asgi_routes,
        "_is_postgres_edit_tags_exception_only_response_request",
        lambda *_args: True,
    )
    monkeypatch.setattr(
        asgi_routes,
        "_postgres_album_finder_for_track_paths",
        lambda _request: lambda _paths: [],
    )
    monkeypatch.setattr(
        asgi_routes,
        "_bridge_queue_finalize_save_task",
        lambda **kwargs: captured.update(kwargs),
    )

    callback = asgi_routes._edit_tags_queue_finalize_save_task_builder(
        SimpleNamespace(),
        {"problematic_files_origin": True},
    )
    callback(task_id="problematic-origin")

    assert "find_problematic_album_by_track_paths" not in captured


def test_problematic_files_origin_media_write_answers_with_its_album_entry(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    track_paths = {"C:/Music/Artist/Album/01 - One.flac", "C:/Music/Artist/Album/02 - Two.flac"}
    read_paths: list[set[str]] = []
    entries = {"saved": {"key": "artist::album::year::1999", "problem_reasons": ["Missing cover"]}}

    class KeyedRepository:
        def __init__(self, config):
            assert config == {"database": "isolated"}

        def build_problematic_album_payload_by_track_paths(self, paths):
            read_paths.append(set(paths))
            if entries["saved"] is RuntimeError:
                raise RuntimeError("read failed")
            return entries["saved"]

    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", KeyedRepository)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(config={"database": "isolated"}, logger=None)))
    origin = {"problematic_files_origin": True, "updates": {path: {"year": "1999"} for path in track_paths}}
    completed = asgi_routes._selected_postgres_media_write_response(
        {"ok": True, "save_task_id": "task", "save_task_status": "completed", "updated_problematic_album": None},
    )

    def answer(payload, value):
        return asyncio.run(asgi_routes._with_problematic_files_origin_album(request, payload, value))

    # The entry is read by the album's files once the save completed, never by a whole-list read.
    assert answer(origin, completed)["updated_problematic_album"] == entries["saved"]
    assert read_paths == [track_paths]
    entries["saved"] = None
    assert answer(origin, completed)["updated_problematic_album"] is None, "no problem left"
    assert answer(origin, completed)["requires_view_refresh"] is True

    # Saves started elsewhere, and saves still finishing, read nothing.
    read_paths.clear()
    assert answer({**origin, "problematic_files_origin": False}, completed) == completed
    finishing = ({"ok": True, "save_task_id": "task", "save_task_status": "finishing"}, 202)
    assert answer(origin, finishing) == finishing
    assert read_paths == []

    # A failed read leaves the entry unknown; the save itself stands.
    entries["saved"] = RuntimeError
    failed = answer(origin, completed)
    assert failed["ok"] is True
    assert "updated_problematic_album" not in failed

    # One track leaving the album (its Album cleared): the entry is the album its other files still make up.
    entries["saved"] = {"key": "artist::album::year::1999", "problem_reasons": ["Incomplete track order"]}
    read_paths.clear()
    leaving, staying = sorted(track_paths)
    one_left = {**origin, "album": {"track_paths": sorted(track_paths)}, "updates": {leaving: {"album": ""}}}
    assert answer(one_left, completed)["updated_problematic_album"] == entries["saved"]
    # Every file edited: the entry follows the edited files.
    every_file = {**origin, "album": {"track_paths": sorted(track_paths)}}
    answer(every_file, completed)
    assert read_paths == [{staying}, track_paths]


def test_completed_save_without_a_fold_decision_answers_with_its_committed_folds(monkeypatch):
    """Owner (2026-11-29, "Fold immediately"): FTC-TAGS-039's saved copy folds at once on completion."""
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.edit_tag_timings import persistence_stage

    track_paths = ["C:/Music/Artist/Copy/01.mp3", "C:/Music/Artist/Copy/02.mp3"]
    fold = {"album_key": "artist::copy", "track_paths": track_paths, "folds_into_key": "artist::twin",
            "folds_into": ["C:/Music/Artist/Twin/01.mp3"]}
    reads: list[list[str]] = []
    answers = {"value": {"ok": True, "inventory_mutation_revision": 4, "albums": [fold]}}

    def decide(config, updates):
        assert config == {"database": "isolated"}
        reads.append(sorted(updates))
        with persistence_stage("connection"):
            pass
        if answers["value"] is RuntimeError:
            raise RuntimeError("read failed")
        return answers["value"]

    monkeypatch.setattr(asgi_routes, "decide_committed_folds", decide)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(config={"database": "isolated"}, logger=None)))
    asked = {"updates": {path: {"album": "Twin Copy"} for path in track_paths}}
    completed = {"ok": True, "save_task_id": "task", "save_task_status": "completed"}

    steps: dict[str, float] = {}

    def answer(payload, value):
        steps.clear()
        return asyncio.run(asgi_routes._with_committed_folds(request, payload, value, steps))

    # The folds are read by the save's own files, once it completed.
    assert answer(asked, completed)["folds"] == {"albums": [fold]}
    assert reads == [sorted(track_paths)]
    # With the read's own steps, for the log line.
    assert list(steps) == ["connection"]

    # A save still finishing reads nothing.
    reads.clear()
    finishing = ({"ok": True, "save_task_id": "task", "save_task_status": "finishing"}, 202)
    assert answer(asked, finishing) == finishing
    assert reads == [] and steps == {}

    # No fold, or a failed read, leaves the answer as it was; the save itself stands.
    answers["value"] = {"ok": True, "albums": []}
    assert answer(asked, completed) == completed
    answers["value"] = RuntimeError
    assert answer(asked, completed) == completed
    assert list(steps) == ["connection"]


def test_the_steps_after_a_save_task_are_timed_in_the_answer_and_in_one_log_line():
    """The save task logs its line when it completes; what the request still does then must not hide."""
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.edit_tag_timings import EditTagTimingRecorder
    from music_app.services.save_tasks import create_save_task, update_save_task

    task_id = create_save_task("edit-tags")
    recorder = EditTagTimingRecorder(task_id)
    recorder.record("postgres_commit", 4.25)
    update_save_task(task_id, status="completed", _timing_recorder=recorder)
    lines: list[str] = []
    logger = SimpleNamespace(info=lambda message, *values: lines.append(message % values))
    completed = {"ok": True, "save_task_id": task_id, "save_task_status": "completed"}

    answer = asgi_routes._with_response_step_timings(
        completed, {"problematic_origin_album": 1.5, "committed_folds": 2.0}, total_ms=30.0, logger=logger,
        fold_steps_ms={"connection": 0.25, "planning": 1.5})

    assert answer["phase_timings_ms"] == {
        "postgres_commit": 4.25, "problematic_origin_album": 1.5, "committed_folds": 2.0}
    assert lines == ["Edit Tags save response timings request_ms=30.00"
                     " phases={'problematic_origin_album': 1.5, 'committed_folds': 2.0}"
                     " committed_folds={'connection': 0.25, 'planning': 1.5}"]

    # A refused or unfinished save has no such steps.
    refused = ({"ok": False, "error": "no"}, 409)
    assert asgi_routes._with_response_step_timings(
        refused, {}, total_ms=1.0, logger=logger, fold_steps_ms={}) is refused
    assert len(lines) == 1


def test_postgres_exception_edit_state_hydrates_requested_paths_without_replacing_full_runtime_cache(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    selected_path = "C:/Music/Artist/Album/05 - Selected.flac"
    unrelated_path = "C:/Music/Other/Album/01 - Unrelated.flac"
    app.library_state["file_cache"] = {
        selected_path: {
            "path": selected_path,
            "album": "Album",
            "exception_type": "",
        },
        unrelated_path: {
            "path": unrelated_path,
            "album": "Other Album",
            "exception_type": "Interview",
        },
    }

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            hydrated_paths.append(set(track_paths))
            return {
                selected_path: {
                    "path": selected_path,
                    "album": "Album",
                    "exception_type": "Non-album rarity",
                }
            }

        def build_album_payloads_by_track_paths(self, track_paths):
            return [
                {
                    "key": "artist-album",
                    "tracks": [
                        {
                            "path": selected_path,
                            "album": "Album",
                            "exception_type": "Non-album rarity",
                        }
                    ],
                }
            ]

    hydrated_paths: list[set[str]] = []
    monkeypatch.setattr(
        asgi_routes,
        "PostgresLibraryBrowseRepository",
        FakePostgresBrowseRepository,
    )

    state = asgi_routes._postgres_exception_only_edit_state(
        SimpleNamespace(app=asgi_app, state=SimpleNamespace()),
        {"updates": {selected_path: {"exception_type": ""}}},
    )

    assert hydrated_paths == [{selected_path}]
    assert state["file_cache"][selected_path]["exception_type"] == "Non-album rarity"
    assert state["file_cache"][unrelated_path]["exception_type"] == "Interview"


def test_asgi_edit_tags_clears_persisted_override_when_runtime_cache_is_stale(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import exception_overrides as exception_overrides_module

    track_path = "C:/Music/Artist/Album/06 - Persisted Override.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {
        "exception_overrides": "postgres",
        "library_browse": "postgres",
    }
    app.library_state["file_cache"] = {
        track_path: {
            "path": track_path,
            "album": "Album",
            "album_artist": "Artist",
            "exception_type": "",
        }
    }

    class FakeExceptionOverridesAdapter:
        def __init__(self, _config):
            pass

        def load_exception_overrides(self):
            return {track_path: "Non-album rarity"}

        def upsert_exception_overrides(self, values):
            saved_overrides.append(dict(values))

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            hydrated_paths.append(set(track_paths))
            return {
                track_path: {
                    "path": track_path,
                    "album": "Album",
                    "album_artist": "Artist",
                    "exception_type": "Non-album rarity",
                }
            }

        def build_album_payloads_by_track_paths(self, track_paths):
            return [{"key": "artist-album", "tracks": [{"path": track_path, "album": "Album", "exception_type": "Non-album rarity"}]}]

    saved_overrides: list[dict[str, str]] = []
    hydrated_paths: list[set[str]] = []
    monkeypatch.setattr(exception_overrides_module, "RuleStatePostgresAdapter", FakeExceptionOverridesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", lambda *_args, **_kwargs: pytest.fail("exception-only edits must not write media tags"))
    monkeypatch.setattr(asgi_routes, "_build_affected_album_dicts", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda _kind: "task-clear-override")
    monkeypatch.setattr(asgi_routes, "_bridge_queue_finalize_save_task", _complete_mocked_edit_tags_save_task)

    # An exception edit is validated against ordered cover selections first; that check reads the database.
    validated: list[set[str]] = []
    monkeypatch.setattr(
        asgi_routes, "validate_structural_tag_edit_for_config",
        lambda _config, **options: validated.append(set(options["changed_paths"])),
    )
    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "updates": {track_path: {"exception_type": ""}},
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert validated == [{track_path}]
    assert changed_files(payload) == [{"path": track_reference(track_path), "fields": ["exception_type"]}]
    assert hydrated_paths and all(paths == {track_path} for paths in hydrated_paths)
    assert saved_overrides == [{track_path: ""}]


def test_asgi_edit_tags_rejects_mixed_resolved_and_missing_postgres_paths_without_partial_write(
    app, asgi_app, monkeypatch
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import exception_overrides as exception_overrides_module

    resolved_path = "C:/Music/Artist/Album/07 - Resolved.flac"
    missing_path = "C:/Music/Artist/Album/08 - Missing.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"exception_overrides": "postgres", "library_browse": "postgres"}
    app.library_state["file_cache"] = {}

    class FakeExceptionOverridesAdapter:
        def __init__(self, _config):
            pass

        def load_exception_overrides(self):
            return {}

        def upsert_exception_overrides(self, values):
            saved_overrides.append(dict(values))

    class FakePostgresBrowseRepository:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, _track_paths, *, missing=False):
            if missing:
                # The library never held the missing path: no row marked missing either (2026-12-08).
                missing_reads.append(set(_track_paths))
                return {}
            return {
                resolved_path: {
                    "path": resolved_path,
                    "album": "Album",
                    "exception_type": "",
                }
            }

        def build_album_payloads_by_track_paths(self, _track_paths):
            return [{"key": "artist-album", "tracks": [{"path": resolved_path, "album": "Album", "exception_type": ""}]}]

        def wait_for_inventory_publication(self, *, timeout_seconds):
            waits.append(timeout_seconds)
            return True

    waits: list[float] = []
    missing_reads: list[set[str]] = []
    saved_overrides: list[dict[str, str]] = []
    monkeypatch.setattr(exception_overrides_module, "RuleStatePostgresAdapter", FakeExceptionOverridesAdapter)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", FakePostgresBrowseRepository)
    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", lambda *_args, **_kwargs: pytest.fail("exception-only edits must not write media tags"))
    monkeypatch.setattr(asgi_routes, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "create_save_task", lambda _kind: "task-mixed-resolution")
    monkeypatch.setattr(asgi_routes, "_bridge_queue_finalize_save_task", _complete_mocked_edit_tags_save_task)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": resolved_path}, {"path": missing_path, "title": "Missing Track"}]},
            "updates": {
                resolved_path: {"exception_type": "Non-album rarity"},
                missing_path: {"exception_type": "Non-album rarity"},
            },
        },
    )

    payload = _decode_json(body)
    # Edits always save (6.5, 11-23, row B4): one wait for an in-flight publication, then the missing
    # track is named by its title, never by its local path.
    assert status == 409
    assert payload["ok"] is False
    assert len(waits) == 1
    assert missing_reads == [{missing_path}], "Only the unresolved request path is looked up among missing rows."
    assert "Missing Track" in payload["error"]
    assert missing_path not in payload["error"]
    assert saved_overrides == []


def test_asgi_repair_album_route_uses_explicit_asgi_dependencies_without_flask_context(app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("POST /utilities/repair-album must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("POST /utilities/repair-album must not read through _flask_app")

    called = {}
    sentinel_logger = SimpleNamespace(name="asgi-repair-logger")

    def fake_handle_repair_album_request(**kwargs):
        called.update(kwargs)
        assert kwargs["config"] is asgi_app.state.config
        assert kwargs["logger"] is sentinel_logger
        assert kwargs["get_state"]() is asgi_app.state.library_state
        return {"ok": True, "changed_files": [], "changed_count": 0}

    monkeypatch.setattr(asgi_routes, "handle_repair_album_request", fake_handle_repair_album_request)
    monkeypatch.setattr(
        asgi_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: SimpleNamespace(seam_id=seam_id, effective_backend="file"),
    )
    assert not hasattr(asgi_routes, "_flask_app")

    asgi_app = _make_asgi_app()
    asgi_app.state.logger = sentinel_logger
    asgi_app.state.library_state = {**app.library_state, "albums": [], "file_cache": {}}

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/repair-album",
        json_body={
            "confirmed": True,
            "album": {"name": "Album", "album_artist": "Artist", "tracks": [{"path": "track-1.flac"}]},
            "selected_rows": [],
        },
    )

    assert status == 200
    assert _decode_json(body) == {"ok": True, "changed_files": [], "changed_count": 0}
    assert called["requested_track_paths"] == {"track-1.flac"}
    assert called["queue_finalize_save_task"] is not asgi_routes._bridge_queue_finalize_save_task


def test_asgi_repair_album_keeps_suggestion_identity_unchanged(app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    suggestion_key = "C:/Music/Artist/Album/01 - Track.flac::title"
    captured_payloads: list[dict[str, object]] = []

    def fake_handle_repair_album_request(**kwargs):
        captured_payloads.append(dict(kwargs["payload"]))
        return {"ok": True, "changed_files": [], "changed_count": 0}

    monkeypatch.setattr(asgi_routes, "handle_repair_album_request", fake_handle_repair_album_request)
    monkeypatch.setattr(
        asgi_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: SimpleNamespace(seam_id=seam_id, effective_backend="file"),
    )

    asgi_app = _make_asgi_app()
    asgi_app.state.library_state = {**app.library_state, "albums": [], "file_cache": {}}

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/repair-album",
        json_body={
            "confirmed": True,
            "album": {
                "name": "Album",
                "album_artist": "Artist",
                "tracks": [{"path": "C:/Music/Artist/Album/01 - Track.flac"}],
            },
            "selected_rows": [suggestion_key],
        },
    )
    assert status == 200
    assert _decode_json(body)["ok"] is True

    assert captured_payloads[0]["selected_rows"] == [suggestion_key]
    assert "ignored_rows" not in captured_payloads[0]


def test_asgi_edit_tags_route_uses_explicit_asgi_dependencies_without_flask_context(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    class FailingAppContext:
        def __enter__(self):
            raise AssertionError("POST /utilities/edit-tags must not enter Flask app_context")

        def __exit__(self, exc_type, exc, traceback):
            return False

    def fail_flask_app(_request):
        raise AssertionError("POST /utilities/edit-tags must not read through _flask_app")

    called = {}
    sentinel_logger = SimpleNamespace(name="asgi-edit-logger")

    def fake_handle_edit_tags_request(**kwargs):
        called.update(kwargs)
        assert kwargs["config"] is asgi_app.state.config
        assert kwargs["logger"] is sentinel_logger
        assert kwargs["get_state"]() is asgi_app.state.library_state
        kwargs["structural_tag_edit_reservation"].release()
        return {"ok": True, "changed_files": [], "changed_count": 0}

    monkeypatch.setattr(asgi_routes, "handle_edit_tags_request", fake_handle_edit_tags_request)
    monkeypatch.setattr(
        asgi_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: SimpleNamespace(seam_id=seam_id, effective_backend="file"),
    )
    assert not hasattr(asgi_routes, "_flask_app")

    asgi_app = _make_asgi_app()
    asgi_app.state.logger = sentinel_logger
    asgi_app.state.library_state = {"albums": [], "file_cache": {}}

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"name": "Album", "album_artist": "Artist", "tracks": [{"path": "track-1.flac"}]},
            "updates": {"track-1.flac": {"title": "New Title"}},
        },
    )

    assert status == 200
    assert _decode_json(body) == {"ok": True, "changed_files": [], "changed_count": 0}
    assert called["requested_track_paths"] == {"track-1.flac"}
    assert called["queue_finalize_save_task"] is not asgi_routes._bridge_queue_finalize_save_task


@pytest.mark.parametrize(
    ("task_status", "task_error", "expected_error"),
    [
        ("pending", "", "authoritative persistence did not complete"),
        ("failed", "postgres commit failed", "postgres commit failed"),
    ],
)
def test_asgi_edit_tags_never_acknowledges_an_uncommitted_save_task(
    asgi_app,
    monkeypatch,
    task_status,
    task_error,
    expected_error,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.save_tasks import create_save_task, update_save_task

    task_log_entry = {
        "id": f"terminal-{task_status}-tag-edit-log",
        "action": "Tag edit failed",
        "error": task_error or expected_error,
    }

    def fake_handle_edit_tags_request(**kwargs):
        task_id = create_save_task("edit-tags")
        update_save_task(
            task_id,
            status=task_status,
            error=task_error,
            log_entry=task_log_entry,
        )
        kwargs["structural_tag_edit_reservation"].release()
        return {
            "ok": True,
            "changed_files": [{"path": "track-1.flac", "fields": ["title"]}],
            "changed_count": 1,
            "save_task_id": task_id,
        }

    monkeypatch.setattr(asgi_routes, "handle_edit_tags_request", fake_handle_edit_tags_request)
    monkeypatch.setattr(
        asgi_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: SimpleNamespace(
            seam_id=seam_id,
            effective_backend="file",
        ),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": "track-1.flac"}]},
            "updates": {"track-1.flac": {"title": "New Title"}},
        },
    )

    payload = _decode_json(body)
    assert status == 500
    assert payload["ok"] is False
    assert expected_error in payload["error"]
    assert payload["save_task_status"] == task_status
    assert payload["log_entry"] == task_log_entry


def test_asgi_edit_tags_completed_warning_returns_committed_values_and_destination(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.edit_tag_timings import EditTagTimingRecorder
    from music_app.services.save_tasks import create_save_task, update_save_task

    committed_values = {
        "track-1.flac": {"title": "First"},
        "track-2.flac": {"title": "Second"},
        "track-3.flac": {"title": "Third"},
    }

    def fake_handle_edit_tags_request(**kwargs):
        assert kwargs["reservation_wait_ms"] >= 0
        # The route times what precedes the pipeline, so a slow save can never hide outside every phase.
        assert set(kwargs["request_phases_ms"]) == {"history_scope", "payload_read", "request_preparation"}
        assert all(elapsed_ms >= 0 for elapsed_ms in kwargs["request_phases_ms"].values())
        task_id = create_save_task("edit-tags")
        timing_recorder = EditTagTimingRecorder(task_id)
        timing_recorder.record("postgres_commit", 4.25)
        timing_recorder.observe_pool_lease(
            "released",
            {
                "workload": "default",
                "wait_ms": 1.0,
                "held_ms": 4.25,
                "pool_size": 4,
                "pool_available": 3,
                "requests_waiting": 0,
            },
        )
        update_save_task(
            task_id,
            status="completed",
            committed_values=committed_values,
            timings={"postgres_ms": 4.25},
            **timing_recorder.snapshot(),
            _timing_recorder=timing_recorder,
            updated_albums=[],
            updated_problematic_album=None,
            requires_view_refresh=False,
            warnings=["Canonical album reconciliation failed after persistence committed"],
            reconciliation_pending=True,
            destination_album_id=42,
            destination_album_key="album:telepathic-minds",
            destination_artist="Overhead",
            orphaned_source_artists=["Ovderhead"],
            inventory_mutation_revision=13,
        )
        kwargs["structural_tag_edit_reservation"].release()
        return {
            "ok": True,
            "changed_files": [
                {"path": path, "fields": ["title"]}
                for path in committed_values
            ],
            "changed_count": 3,
            "save_task_id": task_id,
        }

    monkeypatch.setattr(asgi_routes, "handle_edit_tags_request", fake_handle_edit_tags_request)
    monkeypatch.setattr(
        asgi_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: SimpleNamespace(
            seam_id=seam_id,
            effective_backend="file",
        ),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {
                "tracks": [{"path": path} for path in committed_values]
            },
            "updates": {
                path: dict(fields) for path, fields in committed_values.items()
            },
        },
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["save_task_status"] == "completed"
    assert payload["committed_values"] == committed_values
    assert payload["timings"]["postgres_ms"] == 4.25
    assert payload["timings"]["total_ms"] >= 0
    assert payload["operation_id"] == payload["save_task_id"]
    assert payload["phase_timings_ms"]["postgres_commit"] == 4.25
    assert payload["phase_timings_ms"]["response_construction"] >= 0
    assert payload["pool_lease_timings_ms"]["default"]["held_ms"] == 4.25
    assert payload["pool_lease_counts"]["default"]["released"] == 1
    assert payload["warnings"] == [
        "Canonical album reconciliation failed after persistence committed"
    ]
    assert payload["reconciliation_pending"] is True
    assert payload["destination_album_id"] == 42
    assert payload["destination_album_key"] == "album:telepathic-minds"
    assert payload["destination_artist"] == "Overhead"
    assert payload["orphaned_source_artists"] == ["Ovderhead"]
    assert payload["inventory_mutation_revision"] == 13


def test_asgi_edit_tags_disconnect_after_commit_recovers_completed_task(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services.save_tasks import create_save_task, update_save_task

    captured: dict[str, str] = {}

    def fake_handle_edit_tags_request(**kwargs):
        task_id = create_save_task("edit-tags")
        captured["task_id"] = task_id
        update_save_task(
            task_id,
            status="completed",
            operation_id=task_id,
            warnings=["Response delivery unavailable after persistence committed"],
            reconciliation_pending=True,
            destination_album_id=42,
            destination_album_key="album:telepathic-minds",
            destination_artist="Overhead",
        )
        kwargs["structural_tag_edit_reservation"].release()
        return {"ok": True, "save_task_id": task_id}

    monkeypatch.setattr(asgi_routes, "handle_edit_tags_request", fake_handle_edit_tags_request)
    monkeypatch.setattr(
        asgi_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: SimpleNamespace(
            seam_id=seam_id,
            effective_backend="file",
        ),
    )
    monkeypatch.setattr(
        asgi_routes,
        "_authoritative_edit_tags_response",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("response disconnected")
        ),
    )

    with pytest.raises(RuntimeError, match="response disconnected"):
        _run_asgi_request(
            asgi_app,
            "POST",
            "/utilities/edit-tags",
            json_body={
                "confirmed": True,
                "album": {"tracks": [{"path": "track-1.flac"}]},
                "updates": {"track-1.flac": {"title": "Changed"}},
            },
        )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        f"/utilities/save-task/{captured['task_id']}",
    )
    payload = _decode_json(body)
    assert status == 200
    assert payload["status"] == "completed"
    assert payload["operation_id"] == captured["task_id"]
    assert payload["destination_album_id"] == 42
    assert payload["destination_album_key"] == "album:telepathic-minds"
    assert payload["destination_artist"] == "Overhead"


def test_selected_postgres_media_compensation_is_path_scoped_and_restores_exception(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import edit_workflows
    from music_app.services.held_tags import HeldTags

    first_path = "C:/Music/Artist/Album/01 First.flac"
    second_path = "C:/Music/Artist/Album/02 Second.flac"
    put_back: list[tuple[str, dict[str, list[str]]]] = []
    restored_exceptions: list[dict[str, str]] = []
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        edit_workflows, "put_back_tags_worker", lambda path, held: put_back.append((path, held.tags)),
    )
    monkeypatch.setattr(
        asgi_routes,
        "set_track_exception_overrides",
        lambda _config, values: restored_exceptions.append(dict(values)),
    )
    monkeypatch.setattr(
        asgi_routes,
        "_selected_postgres_media_write_queue_finalize_save_task",
        lambda **kwargs: captured.update(kwargs),
    )

    callback = (
        asgi_routes._asgi_selected_postgres_media_write_queue_finalize_save_task_builder(
            SimpleNamespace(app=asgi_app, state=SimpleNamespace())
        )
    )
    callback(config=asgi_app.state.config, held_tags={
        first_path: HeldTags({"title": ["First"]}, {"title": "Renamed First"}),
        second_path: HeldTags({"genre": ["Rock", "Folk"]}, {"genre": "Metal"}),
    })
    captured["compensate_save_task"](
        changed_paths={first_path, second_path},
        previous_file_entries={
            first_path: {
                "title": "First",
                "genre": "Folk",
                "exception_type": "Non-album rarity",
            },
            second_path: {
                "title": "Second",
                "genre": "Rock",
                "exception_type": "",
            },
        },
        updated_file_entries={
            first_path: {
                "title": "Renamed First",
                "genre": "Folk",
                "exception_type": "",
            },
            second_path: {
                "title": "Second",
                "genre": "Metal",
                "exception_type": "",
            },
        },
        changed_field_names={"title", "genre", "exception_type"},
    )

    assert "held_tags" not in captured
    assert put_back == [
        (first_path, {"title": ["First"]}),
        (second_path, {"genre": ["Rock", "Folk"]}),
    ]
    assert restored_exceptions == [
        {first_path: "Non-album rarity"}
    ]


def test_selected_postgres_album_edit_skips_unrelated_relation_projection_rebuild(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    captured: dict[str, object] = {}

    def fake_persist(_config, *, rebuild_relation_projection, **_options):
        captured["rebuild_relation_projection"] = rebuild_relation_projection
        return {}

    def run_finalizer(**kwargs):
        captured["relation_projection_edit_fields"] = kwargs.get(
            "relation_projection_edit_fields"
        )
        kwargs["persist_structural_tag_edit"](
            changed_paths={"track.mp3"},
            previous_file_entries={"track.mp3": {"album": ""}},
            updated_file_entries={"track.mp3": {"album": "Folkstone"}},
            changed_field_names={"album"},
        )

    monkeypatch.setattr(
        asgi_routes,
        "persist_structural_tag_edit_for_config",
        fake_persist,
    )
    monkeypatch.setattr(
        asgi_routes,
        "queue_finalize_structural_tag_edit_save_task",
        run_finalizer,
    )

    callback = (
        asgi_routes._asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder(
            SimpleNamespace(app=asgi_app, state=SimpleNamespace())
        )
    )
    callback(config=asgi_app.state.config)

    assert captured == {
        "rebuild_relation_projection": False,
        "relation_projection_edit_fields": {"album_artist", "artist"},
    }


def test_selected_postgres_structural_edit_wires_deferred_relation_rebuild(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    scheduled: list[tuple[dict[str, object], str]] = []

    monkeypatch.setattr(
        asgi_routes,
        "schedule_relation_projection_rebuild",
        lambda config, *, reason, logger=None: scheduled.append((config, reason)),
        raising=False,
    )

    def run_finalizer(**kwargs):
        kwargs["schedule_relation_projection_rebuild"](
            "structural_tag_edit_requires_full_projection"
        )

    monkeypatch.setattr(
        asgi_routes,
        "queue_finalize_structural_tag_edit_save_task",
        run_finalizer,
    )

    callback = (
        asgi_routes._asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder(
            SimpleNamespace(app=asgi_app, state=SimpleNamespace())
        )
    )
    callback(config=asgi_app.state.config)

    assert scheduled == [
        (
            asgi_app.state.config,
            "structural_tag_edit_requires_full_projection",
        )
    ]


def test_asgi_bridge_finalize_default_problematic_matcher_uses_explicit_dependencies(app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    observed: dict[str, object] = {}
    sentinel_logger = SimpleNamespace(name="asgi-save-task-logger")
    library_state = {"albums": [], "file_cache": {"track-1.flac": {"path": "track-1.flac"}}}

    def fake_find_problematic_album_by_track_paths(track_paths, **kwargs):
        observed["track_paths"] = set(track_paths)
        observed.update(kwargs)
        return {"key": "problematic-from-explicit-deps"}

    def fake_queue_finalize_save_task(**kwargs):
        observed["matched_problematic_album"] = kwargs["find_problematic_album_by_track_paths"]({"track-1.flac"})

    monkeypatch.setattr(
        asgi_routes,
        "_find_problematic_album_by_track_paths",
        fake_find_problematic_album_by_track_paths,
    )
    monkeypatch.setattr(asgi_routes, "queue_finalize_save_task", fake_queue_finalize_save_task)

    asgi_routes._bridge_queue_finalize_save_task(
        task_id="task-1",
        config=app.config,
        logger=sentinel_logger,
        get_state=lambda: library_state,
        requested_track_paths={"track-1.flac"},
        changed_field_names={"title"},
    )

    assert observed["matched_problematic_album"] == {"key": "problematic-from-explicit-deps"}
    assert observed["track_paths"] == {"track-1.flac"}
    assert observed["config"] is app.config
    assert observed["library_state"] is library_state
    assert observed["logger"] is sentinel_logger


@pytest.mark.parametrize("unrelated_exception", ["", "Interview", "Non-album rarity"])
def test_asgi_bridge_clear_exception_restores_postgres_album_membership(
    app,
    monkeypatch,
    unrelated_exception,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    track_path = "C:/Music/Artist/Album/01 Restore.flac"
    persisted: list[dict[str, object]] = []

    monkeypatch.setattr(
        asgi_routes,
        "persist_structural_tag_edit_for_config",
        lambda config, **options: persisted.append(
            {"config": config, **options}
        ),
    )
    monkeypatch.setattr(
        asgi_routes,
        "queue_finalize_save_task",
        lambda **kwargs: kwargs["complete_scoped_persistence"](),
    )

    asgi_routes._bridge_queue_finalize_save_task(
        task_id="task-clear-exception-membership",
        config=app.config,
        logger=SimpleNamespace(name="asgi-save-task-logger"),
        get_state=lambda: {"albums": [], "file_cache": {}},
        previous_file_cache={
            track_path: {
                "path": track_path,
                "album": "Album",
                "exception_type": "Non-album rarity",
            }
        },
        updated_file_cache={
            "unrelated.flac": {"album": "Other", "exception_type": unrelated_exception},
            track_path: {
                "path": track_path,
                "album": "Album",
                "exception_type": "",
            }
        },
        changed_paths={track_path},
        requested_track_paths={track_path},
        changed_field_names={"exception_type"},
        scoped_postgres_exception_only=True,
    )

    assert len(persisted) == 1
    assert persisted[0]["config"] is app.config
    assert persisted[0]["changed_paths"] == {track_path}
    assert persisted[0]["previous_file_entries"][track_path][
        "exception_type"
    ] == "Non-album rarity"
    assert persisted[0]["updated_file_entries"][track_path][
        "exception_type"
    ] == ""
    assert persisted[0]["changed_field_names"] == {"exception_type"}
    assert callable(persisted[0]["before_commit"])
    assert persisted[0]["rebuild_relation_projection"] is False


def test_asgi_bridge_artist_edit_schedules_the_targeted_save_with_its_request_baseline(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    scheduled: list[dict[str, object]] = []
    relation_projection_edit_fields: list[set[str]] = []

    def fake_schedule(
        config,
        changed_entries,
        *,
        baseline_file_cache,
    ):
        scheduled.append(
            {
                "config": config,
                "changed_entries": dict(changed_entries),
                "baseline_file_cache": dict(baseline_file_cache),
            }
        )
        return None

    def run_finalizer(**kwargs):
        relation_projection_edit_fields.append(
            set(kwargs["relation_projection_edit_fields"])
        )
        kwargs["schedule_cache_updates_save"](
            {"track-1.flac": {"path": "track-1.flac", "album_artist": "New Artist"}},
            {"track-1.flac": {"path": "track-1.flac", "album_artist": "Old Artist"}},
        )

    monkeypatch.setattr(
        asgi_routes,
        "schedule_cache_updates_save_for_config",
        fake_schedule,
    )
    monkeypatch.setattr(asgi_routes, "queue_finalize_save_task", run_finalizer)

    asgi_routes._bridge_queue_finalize_save_task(
        task_id="task-relation-rebuild",
        config=app.config,
        logger=SimpleNamespace(name="asgi-save-task-logger"),
        get_state=lambda: {"albums": [], "file_cache": {}},
        requested_track_paths={"track-1.flac"},
        changed_field_names={"album_artist"},
    )

    assert scheduled == [
        {
            "config": app.config,
            "changed_entries": {
                "track-1.flac": {
                    "path": "track-1.flac",
                    "album_artist": "New Artist",
                }
            },
            "baseline_file_cache": {
                "track-1.flac": {
                    "path": "track-1.flac",
                    "album_artist": "Old Artist",
                }
            },
        }
    ]
    assert relation_projection_edit_fields == [set(asgi_routes._RELATION_PROJECTION_EDIT_FIELDS)]


def test_asgi_edit_routes_preserve_task_and_validation_payloads(app):
    asgi_app = _make_asgi_app()

    save_task_status, _save_task_headers, save_task_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/save-task/missing-task",
    )
    repair_status, _repair_headers, repair_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/repair-album",
        json_body={"confirmed": False, "album": {"tracks": []}, "selected_rows": []},
    )
    edit_status, _edit_headers, edit_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={"confirmed": True, "album": {"tracks": []}, "updates": {}},
    )
    edit_unconfirmed_status, _edit_unconfirmed_headers, edit_unconfirmed_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={"confirmed": False, "album": {"tracks": []}, "updates": {"track-1.mp3": {"title": "Song"}}},
    )

    assert save_task_status == 404
    assert _decode_json(save_task_body) == {"ok": False, "error": "Save task not found"}
    assert repair_status == 400
    assert _decode_json(repair_body) == {"ok": False, "error": "Repair was not confirmed"}
    assert edit_status == 400
    assert _decode_json(edit_body) == {"ok": False, "error": "No tag edits were provided"}
    assert edit_unconfirmed_status == 400
    assert _decode_json(edit_unconfirmed_body) == {"ok": False, "error": "Tag edit was not confirmed"}


def test_asgi_edit_tags_returns_error_payload_on_write_failure(app, asgi_app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    track_path = str((app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve())
    app.library_state["file_cache"] = {
        track_path: {
            "path": track_path,
            "title": "Song",
            "album": "Test Album",
            "album_artist": "Test Artist",
        }
    }
    app.library_state["separate_release_keys"] = set()

    def fail_worker(raw_path, repairs):
        raise RuntimeError("boom")

    monkeypatch.setattr(asgi_routes, "_apply_repairs_worker", fail_worker)
    monkeypatch.setattr(
        asgi_routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, config: SimpleNamespace(seam_id=seam_id, effective_backend="file"),
    )
    monkeypatch.setattr(asgi_routes, "append_log_history", lambda *args, **kwargs: None)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"path": track_path}]},
            "updates": {track_path: {"title": "New Song"}},
        },
    )

    assert status == 500
    payload = _decode_json(body)
    expected_error = f"Failed to edit tags for {track_path}: boom"
    assert payload["ok"] is False
    assert payload["error"] == expected_error
    assert payload["log_entry"]["action"] == "Tag edit failed"
    assert payload["log_entry"]["file_count"] == 1
    assert payload["log_entry"]["files"] == [track_reference(track_path)]
    assert payload["log_entry"]["error"] == expected_error


def test_waiting_structural_edit_does_not_block_unrelated_async_request(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import save_tasks as save_tasks_module

    track_path = "C:/Music/Artist/Old Album/song.mp3"
    album_key = "artist::old album"
    resource_keys = save_tasks_module.structural_tag_edit_resource_keys(
        album_key,
        {track_path},
        {"artist::new album"},
    )
    blocker = save_tasks_module.acquire_structural_tag_edit_reservation(
        resource_keys
    )
    class Repository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, paths):
            assert paths == {track_path}
            return [{"tracks": [{"path": track_path}]}]

        def build_track_file_entries_by_paths(self, paths):
            assert paths == {track_path}
            return {track_path: {"path": track_path}}

    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", Repository)

    blocker_released = Event()
    waiting_handler_entered = Event()

    def release_blocker():
        blocker.release()
        blocker_released.set()

    def fake_handle_edit_tags_request(**kwargs):
        waiting_handler_entered.set()
        kwargs["structural_tag_edit_reservation"].release()
        return {"ok": True, "changed_files": [], "changed_count": 0}

    monkeypatch.setattr(
        asgi_routes,
        "_is_selected_postgres_library_browse_request",
        lambda _request: True,
    )
    monkeypatch.setattr(
        asgi_routes,
        "_is_postgres_edit_tags_exception_only_response_request",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        asgi_routes,
        "handle_edit_tags_request",
        fake_handle_edit_tags_request,
    )

    timer = Timer(2.0, release_blocker)
    timer.daemon = True
    timer.start()

    async def exercise_routes():
        edit_request = asyncio.create_task(
            _run_asgi_request_async(
                asgi_app,
                "POST",
                "/utilities/edit-tags",
                json_body={
                    "confirmed": True,
                    "album": {
                        "key": album_key,
                        "name": "Old Album",
                        "album_artist": "Artist",
                        "tracks": [{"path": track_path}],
                    },
                    "updates": {track_path: {"album": "New Album"}},
                },
            )
        )
        for _attempt in range(100):
            if save_tasks_module._media_writes()._waiting:
                break
            await asyncio.sleep(0.01)
        assert save_tasks_module._media_writes()._waiting
        assert waiting_handler_entered.is_set() is False
        unrelated_request = asyncio.create_task(
            _run_asgi_request_async(
                asgi_app,
                "GET",
                "/utilities/save-task/missing-task",
            )
        )
        unrelated_result = await asyncio.wait_for(unrelated_request, timeout=1.0)
        assert blocker_released.is_set() is False
        release_blocker()
        edit_result = await edit_request
        assert waiting_handler_entered.is_set()
        return unrelated_result, edit_result

    try:
        unrelated_result, edit_result = asyncio.run(exercise_routes())
    finally:
        timer.cancel()
        if not blocker_released.is_set():
            release_blocker()

    assert unrelated_result[0] == 404
    assert edit_result[0] == 200


def test_non_album_media_edit_reserves_source_album_and_track_path(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import save_tasks as save_tasks_module

    track_path = "C:/Music/Artist/Album/song.mp3"
    expected_keys = save_tasks_module.structural_tag_edit_resource_keys(
        "artist::album",
        {track_path},
    )
    acquired: list[set[str]] = []
    releases: list[str] = []

    class Lease:
        def release(self):
            releases.append("released")

    async def acquire(resource_keys, *, caller):
        assert caller == "tag_edit"
        acquired.append(set(resource_keys))
        return Lease()

    def handle(**kwargs):
        assert kwargs["structural_tag_edit_reservation"] is not None
        kwargs["structural_tag_edit_reservation"].release()
        return {"ok": True, "changed_files": [], "changed_count": 0}

    monkeypatch.setattr(
        asgi_routes,
        "acquire_structural_tag_edit_reservation_async",
        acquire,
    )
    monkeypatch.setattr(
        asgi_routes,
        "_is_selected_postgres_library_browse_request",
        lambda _request: False,
    )
    monkeypatch.setattr(
        asgi_routes,
        "_is_postgres_edit_tags_exception_only_response_request",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(asgi_routes, "handle_edit_tags_request", handle)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {
                "key": "artist::album",
                "name": "Album",
                "album_artist": "Artist",
                "tracks": [{"path": track_path}],
            },
            "updates": {track_path: {"title": "New Title"}},
        },
    )

    assert status == 200
    assert _decode_json(body)["ok"] is True
    assert acquired == [expected_keys]
    assert releases == ["released"]


@pytest.mark.parametrize("missing_tracks", [False, True])
def test_postgres_media_edit_reads_the_tags_it_compares_only_once_it_holds_its_albums(
    asgi_app,
    monkeypatch,
    missing_tracks,
):
    # Owner report (2026-11-24): a save sent while another save of the same tracks was still
    # running compared against the tags read before that save finished, called the change
    # already saved, and answered success without writing it.
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    track_path = "C:/Music/Artist/Album/song.mp3"
    events: list[str] = []

    class Lease:
        def release(self):
            events.append("released")

    async def acquire(_resource_keys, **_options):
        events.append("reserved")
        return Lease()

    def load_edit_state(_request, _payload, _moved_out=None):
        events.append("read tags")
        if missing_tracks:
            raise asgi_routes.EditTagsTracksNotInLibrary("song")
        return {"file_cache": {track_path: {"path": track_path, "album_artist": "Artist"}}}

    def handle(**kwargs):
        events.append("compared")
        assert kwargs["get_state"]()["file_cache"][track_path]["album_artist"] == "Artist"
        kwargs["structural_tag_edit_reservation"].release()
        return {"ok": True, "changed_files": [], "changed_count": 0}

    monkeypatch.setattr(asgi_routes, "acquire_structural_tag_edit_reservation_async", acquire)
    monkeypatch.setattr(asgi_routes, "_is_selected_postgres_library_browse_request", lambda _request: True)
    monkeypatch.setattr(asgi_routes, "_postgres_exception_only_edit_state", load_edit_state)
    monkeypatch.setattr(asgi_routes, "handle_edit_tags_request", handle)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {
                "key": "artist::album",
                "name": "Album",
                "album_artist": "Artist",
                "tracks": [{"path": track_path}],
            },
            "updates": {track_path: {"album_artist": "Artist 2"}},
        },
    )

    if missing_tracks:
        assert status == 409
        assert _decode_json(body)["code"] == "tracks_not_in_library"
        assert events == ["reserved", "read tags", "released"]
    else:
        assert status == 200
        assert events == ["reserved", "read tags", "compared", "released"]


def test_media_edit_reservation_includes_destination_album_identity_changes():
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    from music_app.services import save_tasks as save_tasks_module

    track_path = "C:/Music/Artist/Album/song.mp3"
    album = {
        "key": "artist::album",
        "name": "Album",
        "album_artist": "Artist",
        "year": "2000",
        "edition": "",
    }
    updates = {
        track_path: {
            "album": "Renamed",
            "album_artist": "New Artist",
            "year": "2026",
            "edition": "Deluxe",
        }
    }
    destination_key = asgi_routes._album_key(
        "New Artist",
        "Renamed",
        "Deluxe",
        "2026",
    )

    keys = asgi_routes._edit_tags_reservation_resource_keys(
        album,
        updates,
    )

    assert keys == save_tasks_module.structural_tag_edit_resource_keys(
        "artist::album",
        {track_path},
        {destination_key},
    )


def test_media_edit_reservation_releases_when_thread_handoff_never_starts(
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    releases: list[str] = []
    lease = SimpleNamespace(release=lambda: releases.append("released"))

    async def fail_before_start(_callback):
        raise RuntimeError("thread handoff unavailable")

    monkeypatch.setattr(
        asgi_routes,
        "run_in_threadpool",
        fail_before_start,
    )

    with pytest.raises(RuntimeError, match="thread handoff unavailable"):
        asyncio.run(
            asgi_routes._run_edit_tags_handler_with_reservation(
                {},
                lease,
            )
        )

    assert releases == ["released"]


def test_many_waiting_media_edits_do_not_starve_disjoint_edit(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    release_shared = asyncio.Event()
    shared_waiters = 0
    shared_track = "C:/Music/Artist/Shared/song.mp3"
    disjoint_track = "C:/Music/Other/Disjoint/song.mp3"

    class Lease:
        def release(self):
            return None

    async def acquire(resource_keys, **_options):
        nonlocal shared_waiters
        if any("shared" in key.casefold() for key in resource_keys):
            shared_waiters += 1
            await release_shared.wait()
        return Lease()

    def handle(**kwargs):
        kwargs["structural_tag_edit_reservation"].release()
        return {"ok": True, "changed_files": [], "changed_count": 0}

    monkeypatch.setattr(
        asgi_routes,
        "acquire_structural_tag_edit_reservation_async",
        acquire,
    )
    monkeypatch.setattr(
        asgi_routes,
        "_is_selected_postgres_library_browse_request",
        lambda _request: False,
    )
    monkeypatch.setattr(
        asgi_routes,
        "_is_postgres_edit_tags_exception_only_response_request",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(asgi_routes, "handle_edit_tags_request", handle)

    def edit_payload(album_key, album_name, artist, track_path):
        return {
            "confirmed": True,
            "album": {
                "key": album_key,
                "name": album_name,
                "album_artist": artist,
                "tracks": [{"path": track_path}],
            },
            "updates": {track_path: {"title": "New Title"}},
        }

    async def scenario():
        waiting_requests = [
            asyncio.create_task(
                _run_asgi_request_async(
                    asgi_app,
                    "POST",
                    "/utilities/edit-tags",
                    json_body=edit_payload(
                        "artist::shared",
                        "Shared",
                        "Artist",
                        shared_track,
                    ),
                )
            )
            for _index in range(48)
        ]
        for _attempt in range(100):
            if shared_waiters == 48:
                break
            await asyncio.sleep(0.01)
        assert shared_waiters == 48

        disjoint_result = await asyncio.wait_for(
            _run_asgi_request_async(
                asgi_app,
                "POST",
                "/utilities/edit-tags",
                json_body=edit_payload(
                    "other::disjoint",
                    "Disjoint",
                    "Other",
                    disjoint_track,
                ),
            ),
            timeout=1.0,
        )
        assert release_shared.is_set() is False
        release_shared.set()
        waiting_results = await asyncio.gather(*waiting_requests)
        return disjoint_result, waiting_results

    disjoint_result, waiting_results = asyncio.run(scenario())

    assert disjoint_result[0] == 200
    assert all(result[0] == 200 for result in waiting_results)


def test_same_track_non_album_media_writes_serialize(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    track_path = "C:/Music/Artist/Album/song.mp3"
    first_entered = Event()
    second_entered = Event()
    release_first = Event()
    calls = 0

    def handle(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            first_entered.set()
            release_first.wait(timeout=2.0)
        else:
            second_entered.set()
        kwargs["structural_tag_edit_reservation"].release()
        return {"ok": True, "changed_files": [], "changed_count": 0}

    monkeypatch.setattr(
        asgi_routes,
        "_is_selected_postgres_library_browse_request",
        lambda _request: False,
    )
    monkeypatch.setattr(
        asgi_routes,
        "_is_postgres_edit_tags_exception_only_response_request",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(asgi_routes, "handle_edit_tags_request", handle)
    payload = {
        "confirmed": True,
        "album": {
            "key": "artist::album",
            "name": "Album",
            "album_artist": "Artist",
            "tracks": [{"path": track_path}],
        },
        "updates": {track_path: {"title": "New Title"}},
    }

    async def scenario():
        first = asyncio.create_task(
            _run_asgi_request_async(
                asgi_app,
                "POST",
                "/utilities/edit-tags",
                json_body=payload,
            )
        )
        assert await asyncio.to_thread(first_entered.wait, 1.0)
        second = asyncio.create_task(
            _run_asgi_request_async(
                asgi_app,
                "POST",
                "/utilities/edit-tags",
                json_body=payload,
            )
        )
        assert await asyncio.to_thread(second_entered.wait, 0.2) is False
        release_first.set()
        first_result, second_result = await asyncio.gather(first, second)
        return first_result, second_result

    try:
        first_result, second_result = asyncio.run(scenario())
    finally:
        release_first.set()

    assert first_result[0] == 200
    assert second_result[0] == 200
    assert second_entered.is_set()


def test_disjoint_non_album_media_writes_overlap(
    asgi_app,
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes

    entered: list[str] = []
    both_entered = Event()
    release_handlers = Event()

    def handle(**kwargs):
        track_path = next(iter(kwargs["updates"]))
        entered.append(track_path)
        if len(entered) == 2:
            both_entered.set()
        release_handlers.wait(timeout=2.0)
        kwargs["structural_tag_edit_reservation"].release()
        return {"ok": True, "changed_files": [], "changed_count": 0}

    monkeypatch.setattr(
        asgi_routes,
        "_is_selected_postgres_library_browse_request",
        lambda _request: False,
    )
    monkeypatch.setattr(
        asgi_routes,
        "_is_postgres_edit_tags_exception_only_response_request",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(asgi_routes, "handle_edit_tags_request", handle)

    def payload(album_key, album_name, artist, track_path):
        return {
            "confirmed": True,
            "album": {
                "key": album_key,
                "name": album_name,
                "album_artist": artist,
                "tracks": [{"path": track_path}],
            },
            "updates": {track_path: {"title": "New Title"}},
        }

    async def scenario():
        first = asyncio.create_task(
            _run_asgi_request_async(
                asgi_app,
                "POST",
                "/utilities/edit-tags",
                json_body=payload(
                    "artist::first",
                    "First",
                    "Artist",
                    "C:/Music/Artist/First/song.mp3",
                ),
            )
        )
        second = asyncio.create_task(
            _run_asgi_request_async(
                asgi_app,
                "POST",
                "/utilities/edit-tags",
                json_body=payload(
                    "other::second",
                    "Second",
                    "Other",
                    "C:/Music/Other/Second/song.mp3",
                ),
            )
        )
        assert await asyncio.to_thread(both_entered.wait, 1.0)
        release_handlers.set()
        return await asyncio.gather(first, second)

    try:
        results = asyncio.run(scenario())
    finally:
        release_handlers.set()

    assert len(entered) == 2
    assert all(result[0] == 200 for result in results)


def test_postgres_media_edit_hydrates_selected_inventory_when_runtime_cache_is_empty(app, asgi_app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes

    track_path = "C:/Music/Artist/Album/selected.flac"
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://unused@localhost/test"
    app.library_state["file_cache"] = {}
    app.library_state["albums"] = []
    selected_entry = {"path": track_path, "title": "Original", "album": "Album"}

    class Repository:
        def __init__(self, config):
            pass

        def build_track_file_entries_by_paths(self, paths):
            assert set(paths) == {track_path}
            return {track_path: dict(selected_entry)}

        def build_album_payloads_by_track_paths(self, paths):
            return [{"key": "artist-album", "tracks": [dict(selected_entry)]}]

    def handle(**options):
        try:
            assert options["get_state"]()["file_cache"][track_path] == selected_entry
            return {"ok": True}
        finally:
            options["structural_tag_edit_reservation"].release()

    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(routes, "handle_edit_tags_request", handle)
    monkeypatch.setattr(routes, "_edit_tags_queue_finalize_save_task_builder", lambda *args: lambda **kwargs: None)
    status, _, body = _run_asgi_request(asgi_app, "POST", "/utilities/edit-tags", json_body={
        "confirmed": True,
        "album": {"tracks": [{"path": track_path}]},
        "updates": {track_path: {"title": "Changed"}},
    })
    assert status == 200, body
    assert app.library_state["file_cache"] == {}


@pytest.mark.parametrize("selected_cached", [False, True])
def test_postgres_blank_album_edit_hydrates_siblings_for_inferred_membership(app, asgi_app, monkeypatch, selected_cached):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services.non_album_view_payloads import infer_blank_album_membership

    entries = {
        f"C:/Music/Artist/Album/{number:02d} - Song.mp3": {
            "path": f"C:/Music/Artist/Album/{number:02d} - Song.mp3",
            "title": f"Song {number}", "album": "Album", "artist": "Artist",
            "album_artist": "Artist", "track_number": number,
        }
        for number in range(1, 19)
    }
    selected_path = list(entries)[1]
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://unused@localhost/test"
    original_cache = {selected_path: dict(entries[selected_path])} if selected_cached else {}
    app.library_state["file_cache"] = original_cache

    class Repository:
        def __init__(self, config):
            pass

        def build_album_payloads_by_track_paths(self, paths):
            assert set(paths) == {selected_path}
            return [{"tracks": list(entries.values())}]

        def build_track_file_entries_by_paths(self, paths):
            return {path: dict(entries[path]) for path in paths}

    observed_entries = {}

    def handle(**options):
        try:
            observed_entries.update(options["get_state"]()["file_cache"])
            return {"ok": True}
        finally:
            options["structural_tag_edit_reservation"].release()

    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(routes, "handle_edit_tags_request", handle)
    monkeypatch.setattr(routes, "_edit_tags_queue_finalize_save_task_builder", lambda *args: lambda **kwargs: None)
    status, _, body = _run_asgi_request(asgi_app, "POST", "/utilities/edit-tags", json_body={
        "confirmed": True, "album": {"tracks": [{"path": selected_path}]},
        "updates": {selected_path: {"album": ""}},
    })
    assert status == 200, body
    assert len(observed_entries) == 18
    cleared = {**observed_entries[selected_path], "album": ""}
    assert infer_blank_album_membership(cleared, observed_entries.values()) == "Album"
    assert app.library_state["file_cache"] == original_cache


def test_edit_tag_reservation_releases_intent_and_structural_owners_even_on_failure():
    from music_app.routes import api_wave_a_asgi_routes as asgi_routes
    releases = []
    resource_keys = frozenset({"album:ovderhead::telepathic minds"})
    def fail_release():
        releases.append("intent")
        raise RuntimeError("session lost")
    reservation = asgi_routes._EditTagsReservation(
        SimpleNamespace(release=fail_release),
        SimpleNamespace(
            resource_keys=resource_keys,
            release=lambda: releases.append("structural"),
        ),
    )
    assert reservation.resource_keys == resource_keys
    with pytest.raises(RuntimeError, match="session lost"):
        reservation.release()
    reservation.release()
    assert releases == ["intent", "structural"]


# An album shown from details loaded before a move still lists the moved file. A save from it
# must not write that file: the server checks each edited file against the album's current
# members, grouped as the gallery groups them.
def _membership_repository(albums):
    class Repository:
        def __init__(self, config):
            pass

        def build_album_payloads_by_track_paths(self, paths):
            return [album for album in albums
                    if {track["path"] for track in album["tracks"]} & set(paths)]

    return Repository


def _moved_file_save(app, monkeypatch, tmp_path):
    """A stale album lists 01 (still its own) and 02 (moved to another album)."""
    from music_app.routes import api_wave_a_asgi_routes as routes

    stays, moved = tmp_path / "01 - Stays.mp3", tmp_path / "02 - Moved.mp3"
    for path in (stays, moved):
        path.write_bytes(b"original tags")
    source = {"key": "artist::source", "album_id": 55, "tracks": [{"path": str(stays)}]}
    destination = {"key": "artist::source 2", "album_id": 56, "tracks": [{"path": str(moved)}]}
    repository = _membership_repository([source, destination])
    repository.build_track_file_entries_by_paths = lambda _self, paths: {
        path: {"path": path, "album": "Source"} for path in paths}
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    app.config["PERSISTENCE_BACKENDS"] = {"library_browse": "postgres"}
    monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", repository)
    stale = {**source, "name": "Source", "tracks": [{"path": str(stays)}, {"path": str(moved)}]}
    return routes, stays, moved, stale


def test_tag_save_writes_files_still_in_the_album_and_skips_one_that_moved(app, asgi_app, monkeypatch, tmp_path):
    # The files that can be written are written; one that moved never blocks the rest.
    routes, stays, moved, stale = _moved_file_save(app, monkeypatch, tmp_path)
    handled = []

    def handle(**options):
        handled.append(options)
        options["structural_tag_edit_reservation"].release()
        return {"ok": True, "changed_files": [{"path": str(stays), "fields": ["album"]}], "changed_count": 1}

    monkeypatch.setattr(routes, "handle_edit_tags_request", handle)
    status, _, body = _run_asgi_request(asgi_app, "POST", "/utilities/edit-tags", json_body={
        "confirmed": True, "album": stale,
        "updates": {str(stays): {"album": "Renamed"}, str(moved): {"album": "Renamed"}},
    })

    payload = _decode_json(body)
    assert status == 200 and payload["ok"] is True
    assert payload["moved_files"] == ["02 - Moved.mp3"]
    assert [list(options["updates"]) for options in handled] == [[str(stays)]]
    assert [track["path"] for track in handled[0]["album"]["tracks"]] == [str(stays)]
    assert str(moved) not in handled[0]["requested_track_paths"]
    assert moved.read_bytes() == b"original tags"


def test_a_save_asked_for_whole_changes_nothing_once_one_of_its_files_moved(app, asgi_app, monkeypatch, tmp_path):
    from starlette.requests import Request

    routes, stays, moved, stale = _moved_file_save(app, monkeypatch, tmp_path)
    monkeypatch.setattr(routes, "handle_edit_tags_request", lambda **_options: pytest.fail("nothing to write"))
    request = Request({"type": "http", "app": asgi_app, "method": "POST", "path": "/utilities/edit-tags",
                       "headers": [], "query_string": b""})
    payload, status = asyncio.run(routes.run_edit_tags_payload(request, {
        "confirmed": True, "album": stale,
        "updates": {str(stays): {"title": "Night Tide"}, str(moved): {"title": "Copper Bay"}},
    }, history_scope=None, all_or_nothing=True))

    assert status == 409 and payload["error_code"] == "tag_edit_files_moved"
    assert payload["moved_files"] == ["02 - Moved.mp3"]
    assert stays.read_bytes() == moved.read_bytes() == b"original tags"


def test_tag_save_whose_every_file_moved_changes_nothing(app, asgi_app, monkeypatch, tmp_path):
    routes, _stays, moved, stale = _moved_file_save(app, monkeypatch, tmp_path)
    monkeypatch.setattr(routes, "handle_edit_tags_request", lambda **_options: pytest.fail("nothing to write"))

    status, _, body = _run_asgi_request(asgi_app, "POST", "/utilities/edit-tags", json_body={
        "confirmed": True, "album": stale, "updates": {str(moved): {"album": "Renamed"}},
    })

    payload = _decode_json(body)
    assert status == 409
    assert payload["ok"] is False and payload["error_code"] == "tag_edit_files_moved"
    assert payload["moved_files"] == ["02 - Moved.mp3"]
    assert "02 - Moved.mp3" in payload["error"] and str(tmp_path) not in payload["error"]
    assert moved.read_bytes() == b"original tags"


def test_tag_save_membership_check_keeps_combined_optimistic_and_unknown_albums():
    from music_app.routes import api_wave_a_asgi_routes as routes

    combined = {"key": "artist::album", "album_id": 7,
                "tracks": [{"path": "C:/a/01.mp3"}, {"path": "C:/b/02.mp3"}]}
    other = {"key": "artist::other", "album_id": 9, "tracks": [{"path": "C:/c/03.mp3"}]}
    repository = _membership_repository([combined, other])(None)

    def check(album, paths):
        current = repository.build_album_payloads_by_track_paths(
            set(paths) | {track["path"] for track in album.get("tracks", [])})
        return routes._edit_tags_files_outside_album(album, set(paths), current)

    # One gallery album made of two stored rows: both files are its own.
    assert check({"key": "artist::album", "album_id": 7}, ["C:/a/01.mp3", "C:/b/02.mp3"]) == []
    # An optimistic album carries its source's id under its own key: the key decides.
    assert check({"key": "artist::other", "album_id": 7}, ["C:/c/03.mp3"]) == []
    # Matched by id alone when the key is unknown.
    assert check({"album_id": 9}, ["C:/c/03.mp3"]) == []
    assert check({"album_id": 9, "tracks": [{"path": "C:/c/03.mp3"}, {"path": "C:/a/01.mp3"}]},
                 ["C:/a/01.mp3"]) == ["C:/a/01.mp3"]
    # Two current albums answering to the opened key both count as the opened album.
    twin = {"key": "artist::album", "album_id": 8, "tracks": [{"path": "C:/d/04.mp3"}]}
    twins = _membership_repository([combined, twin, other])(None)
    assert routes._edit_tags_files_outside_album(
        {"key": "artist::album", "album_id": 7}, {"C:/d/04.mp3"},
        twins.build_album_payloads_by_track_paths({"C:/d/04.mp3", "C:/a/01.mp3"})) == []
    # No identity, or an album that no longer exists: left to the save's own checks.
    assert check({}, ["C:/a/01.mp3"]) == []
    assert check({"key": "artist::gone", "album_id": 99}, ["C:/a/01.mp3"]) == []


def test_collection_tag_edit_resolves_opaque_track_refs_before_existing_workflow(
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as routes

    actor = SimpleNamespace(account_id=8, current_library_id=23)
    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=actor),
        app=SimpleNamespace(state=SimpleNamespace(
            config={"database": "app"},
            auth_policy_config={"hmac": {"secret": "x" * 32, "key_version": 1}},
        )),
    )
    album = {
        "tag_editor_collection": True,
        "tracks": [{"media_ref": "opaque-resume-token", "title": "Song"}],
    }
    updates = {"opaque-resume-token": {"custom_collection_name": "Night"}}
    calls = []

    class FakePlaybackReferences:
        def __init__(self, config):
            calls.append(("config", config))

        def resolve_resume_library_paths(self, resolved_actor, refs):
            calls.append(("resolve", resolved_actor, refs))
            return {"opaque-resume-token": r"C:\Music\Artist\Loose\song.flac"}

    monkeypatch.setattr(
        routes,
        "PlaybackReferenceService",
        FakePlaybackReferences,
        raising=False,
    )

    resolved_album, resolved_updates = routes._resolve_collection_tag_edit_refs(
        request, album, updates,
    )

    assert calls == [
        ("config", {
            "database": "app",
            "hmac": {"secret": "x" * 32, "key_version": 1},
        }),
        ("resolve", actor, ["opaque-resume-token"]),
    ]
    assert resolved_album == {
        "tag_editor_collection": True,
        "tracks": [{
            "path": r"C:\Music\Artist\Loose\song.flac",
            "title": "Song",
        }],
    }
    assert resolved_updates == {
        r"C:\Music\Artist\Loose\song.flac": {"custom_collection_name": "Night"},
    }


def test_collection_tag_edit_resolves_more_than_one_reference_batch(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes

    refs = [f"opaque-{index}" for index in range(101)]
    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=SimpleNamespace()),
        app=SimpleNamespace(state=SimpleNamespace(config={}, auth_policy_config={})),
    )
    album = {
        "tag_editor_collection": True,
        "tracks": [{"media_ref": ref} for ref in refs],
    }
    batches = []

    class FakePlaybackReferences:
        def __init__(self, _config):
            pass

        def resolve_resume_library_paths(self, _actor, batch):
            assert len(batch) <= 100
            batches.append(list(batch))
            return {ref: f"path-{ref}" for ref in batch}

    monkeypatch.setattr(routes, "PlaybackReferenceService", FakePlaybackReferences)

    resolved_album, _updates = routes._resolve_collection_tag_edit_refs(
        request, album, {refs[-1]: {"custom_collection_name": "Night"}},
    )

    assert [len(batch) for batch in batches] == [100, 1]
    assert resolved_album["tracks"][-1]["path"] == "path-opaque-100"


def test_collection_tag_edit_rejects_raw_update_identity_when_album_uses_opaque_refs(
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as routes

    actor = SimpleNamespace(account_id=8, current_library_id=23)
    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=actor),
        app=SimpleNamespace(state=SimpleNamespace(config={}, auth_policy_config={})),
    )

    class FakePlaybackReferences:
        def __init__(self, _config):
            pass

        def resolve_resume_library_paths(self, _actor, refs):
            return {refs[0]: r"C:\Music\Artist\Loose\song.flac"}

    monkeypatch.setattr(routes, "PlaybackReferenceService", FakePlaybackReferences)

    with pytest.raises(routes.PlaybackContractError) as exc_info:
        routes._resolve_collection_tag_edit_refs(
            request,
            {
                "tag_editor_collection": True,
                "tracks": [{"media_ref": "opaque-resume-token", "title": "Song"}],
            },
            {r"C:\Music\forged.flac": {"custom_collection_name": "Night"}},
        )

    assert exc_info.value.status_code == 403


def test_collection_tag_edit_rejects_mixed_raw_album_identity(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes

    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=SimpleNamespace()),
        app=SimpleNamespace(state=SimpleNamespace(config={}, auth_policy_config={})),
    )
    monkeypatch.setattr(
        routes,
        "PlaybackReferenceService",
        lambda _config: pytest.fail("mixed identities must fail before resolution"),
    )

    with pytest.raises(routes.PlaybackContractError) as exc_info:
        routes._resolve_collection_tag_edit_refs(
            request,
            {
                "tracks": [
                    {"media_ref": "opaque-resume-token", "path": "opaque-resume-token"},
                    {"path": r"C:\Music\forged.flac"},
                ],
            },
            {"opaque-resume-token": {"title": "Corrected"}},
        )

    assert exc_info.value.status_code == 403


def test_edit_tags_payload_helper_returns_plain_error_contract_for_opaque_ref_failure(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes

    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=SimpleNamespace()),
        app=SimpleNamespace(state=SimpleNamespace(config={}, auth_policy_config={})),
    )
    monkeypatch.setattr(
        routes,
        "_resolve_collection_tag_edit_refs",
        lambda *_args: (_ for _ in ()).throw(routes.PlaybackContractError(403)),
    )

    result = asyncio.run(routes.run_edit_tags_payload(
        request,
        {"confirmed": True, "album": {"tracks": [{"media_ref": "opaque"}]}, "updates": {"opaque": {"title": "Fixed"}}},
        history_scope=None,
    ))

    assert result == ({"ok": False, "error": "Invalid or unavailable playback request."}, 403)


def test_collection_tag_edit_resolves_media_ref_when_client_omits_collection_marker(
    monkeypatch,
):
    from music_app.routes import api_wave_a_asgi_routes as routes

    actor = SimpleNamespace(account_id=8, current_library_id=23)
    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=actor),
        app=SimpleNamespace(state=SimpleNamespace(config={}, auth_policy_config={})),
    )

    class FakePlaybackReferences:
        def __init__(self, _config):
            pass

        def resolve_resume_library_paths(self, _actor, refs):
            return {refs[0]: r"C:\Music\Artist\Loose\song.flac"}

    monkeypatch.setattr(routes, "PlaybackReferenceService", FakePlaybackReferences)

    resolved_album, resolved_updates = routes._resolve_collection_tag_edit_refs(
        request,
        {"tracks": [{"media_ref": "opaque-resume-token", "title": "Song"}]},
        {"opaque-resume-token": {"custom_collection_name": "Night"}},
    )

    assert resolved_album["tracks"] == [{
        "path": r"C:\Music\Artist\Loose\song.flac",
        "title": "Song",
    }]
    assert resolved_updates == {
        r"C:\Music\Artist\Loose\song.flac": {"custom_collection_name": "Night"},
    }


def test_collection_tag_edit_member_result_uses_opaque_refs_and_omits_album_paths():
    from music_app.routes import api_wave_a_asgi_routes as routes

    assert hasattr(routes, "_project_collection_tag_edit_result")
    raw_path = r"C:\Music\Artist\Loose\song.flac"
    projected = routes._project_collection_tag_edit_result(
        {
            "ok": True,
            "changed_files": [raw_path],
            "committed_values": {raw_path: {"custom_collection_name": "Night"}},
            "skipped_files": [raw_path],
            "updated_album": {
                "cover_path": r"C:\Music\Artist\cover.jpg",
                "tracks": [{"path": raw_path, "display_path": r"Artist\Loose\song.flac"}],
            },
            "updated_albums": [{"tracks": [{"path": raw_path}]}],
            "updated_problematic_album": {"tracks": [{"path": raw_path}]},
            "changed_count": 1,
            "requires_view_refresh": True,
        },
        {raw_path: "opaque-resume-token"},
    )

    assert projected == {
        "ok": True,
        "changed_files": ["opaque-resume-token"],
        "committed_values": {
            "opaque-resume-token": {"custom_collection_name": "Night"},
        },
        "skipped_files": ["opaque-resume-token"],
        "changed_count": 1,
        "requires_view_refresh": True,
    }
    assert raw_path not in repr(projected)


def test_collection_tag_edit_member_error_replaces_resolved_path():
    from music_app.routes import api_wave_a_asgi_routes as routes

    assert hasattr(routes, "_project_collection_tag_edit_result")
    raw_path = r"C:\Music\Artist\Loose\song.flac"
    projected = routes._project_collection_tag_edit_result(
        ({"ok": False, "error": f"Unable to edit {raw_path}."}, 400),
        {raw_path: "opaque-resume-token"},
    )

    assert projected == (
        {"ok": False, "error": "Unable to edit opaque-resume-token."},
        400,
    )
    assert raw_path not in repr(projected)


def test_member_save_task_poll_is_scoped_and_path_free(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes

    assert hasattr(routes, "_save_task_result_for_request")
    raw_path = r"C:\Music\Artist\Loose\song.flac"
    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=SimpleNamespace(
            account_id=8,
            current_library_id=23,
        )),
    )
    monkeypatch.setattr(
        routes,
        "save_task_result",
        lambda task_id: {
            "id": task_id,
            "status": "completed",
            "changed_files": [raw_path],
            "committed_values": {raw_path: {"title": "Corrected"}},
            "updated_album": {"tracks": [{"path": raw_path}]},
        },
    )
    monkeypatch.setattr(
        routes,
        "save_task_projection_context",
        lambda _task_id: {
            "account_id": 8,
            "library_id": 23,
            "path_refs": {raw_path: "opaque-resume-token"},
        },
        raising=False,
    )

    projected = routes._save_task_result_for_request(request, "task-1")

    assert projected == {
        "id": "task-1",
        "status": "completed",
        "changed_files": ["opaque-resume-token"],
        "committed_values": {"opaque-resume-token": {"title": "Corrected"}},
    }
    assert raw_path not in repr(projected)


def test_member_save_task_poll_rejects_another_actor(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes

    assert hasattr(routes, "_save_task_result_for_request")
    request = SimpleNamespace(
        state=SimpleNamespace(current_actor=SimpleNamespace(
            account_id=9,
            current_library_id=23,
        )),
    )
    monkeypatch.setattr(routes, "save_task_result", lambda _task_id: {"status": "pending"})
    monkeypatch.setattr(
        routes,
        "save_task_projection_context",
        lambda _task_id: {
            "account_id": 8,
            "library_id": 23,
            "path_refs": {r"C:\Music\song.flac": "opaque-resume-token"},
        },
        raising=False,
    )

    with pytest.raises(routes.PlaybackContractError) as exc_info:
        routes._save_task_result_for_request(request, "task-1")

    assert exc_info.value.status_code == 403


def test_save_task_route_wraps_playback_contract_error_as_json_response(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes

    monkeypatch.setattr(
        routes,
        "_save_task_result_for_request",
        lambda *_args: (_ for _ in ()).throw(routes.PlaybackContractError(403)),
    )

    response = asyncio.run(routes.utilities_save_task(SimpleNamespace(), "task-1"))

    assert response.status_code == 403
    assert json.loads(response.body) == {"ok": False, "error": "Invalid or unavailable playback request."}


def test_opaque_edit_task_route_binds_scoped_path_free_poll(asgi_app, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services.save_tasks import (
        create_save_task,
        save_task_projection_context,
        update_save_task,
    )

    raw_path = r"C:\Music\Artist\Loose\song.flac"
    media_ref = "opaque-resume-token"

    class FakePlaybackReferences:
        def __init__(self, _config):
            pass

        def resolve_resume_library_paths(self, _actor, refs):
            assert refs == [media_ref]
            return {media_ref: raw_path}

    def fake_handle_edit_tags_request(**kwargs):
        assert kwargs["album"]["tracks"][0]["path"] == raw_path
        assert kwargs["updates"] == {raw_path: {"title": "Corrected"}}
        task_id = create_save_task("edit-tags")
        update_save_task(
            task_id,
            status="completed",
            changed_files=[raw_path],
            committed_values={raw_path: {"title": "Corrected"}},
            updated_album={"tracks": [{"path": raw_path}]},
        )
        kwargs["structural_tag_edit_reservation"].release()
        return {"ok": True, "save_task_id": task_id}

    monkeypatch.setattr(routes, "PlaybackReferenceService", FakePlaybackReferences)
    monkeypatch.setattr(routes, "handle_edit_tags_request", fake_handle_edit_tags_request)
    monkeypatch.setattr(
        routes,
        "select_runtime_persistence_adapter",
        lambda seam_id, _config: SimpleNamespace(
            seam_id=seam_id,
            effective_backend="file",
        ),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/edit-tags",
        json_body={
            "confirmed": True,
            "album": {"tracks": [{"media_ref": media_ref, "title": "Song"}]},
            "updates": {media_ref: {"title": "Corrected"}},
        },
    )
    immediate = _decode_json(body)

    assert status == 200
    assert raw_path not in repr(immediate)
    task_id = immediate["save_task_id"]
    assert save_task_projection_context(task_id) == {
        "account_id": 1,
        "library_id": 1,
        "path_refs": {raw_path: media_ref},
    }

    poll_status, _poll_headers, poll_body = _run_asgi_request(
        asgi_app,
        "GET",
        f"/utilities/save-task/{task_id}",
    )
    poll = _decode_json(poll_body)

    assert poll_status == 200
    assert poll["changed_files"] == [media_ref]
    assert poll["committed_values"] == {media_ref: {"title": "Corrected"}}
    assert "updated_album" not in poll
    assert raw_path not in repr(poll)


_RESENT_SAVE_ID = "8b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a6b"


class _SaveJournal:
    """Intent journal stand-in that knows which page saves the server received."""

    statuses = {_RESENT_SAVE_ID: "completed"}

    def __init__(self, _config):
        pass

    batches = []

    def request_status(self, request_id):
        return self.statuses.get(request_id)

    def request_statuses(self, request_ids):
        self.batches.append(list(request_ids))
        return {request_id: self.statuses.get(request_id) for request_id in request_ids}

    def intent_lease(self, request_id=""):
        raise AssertionError("a save the server already received must not start again")


def test_a_resent_save_the_server_already_received_is_refused_before_any_work(monkeypatch):
    """Owner (2026-11-17): a save with no answer is sent again with the same id; it must never apply twice."""
    from music_app.routes import api_wave_a_asgi_routes as routes

    asgi_app = _make_asgi_app()
    monkeypatch.setattr(routes, "PostgresTagEditIntentRepository", _SaveJournal)
    monkeypatch.setattr(routes, "handle_edit_tags_request",
                        lambda **_kwargs: pytest.fail("the edit pipeline must not run for a resent save"))
    status, _, body = _run_asgi_request(asgi_app, "POST", "/utilities/edit-tags", json_body={
        "confirmed": True, "client_request_id": _RESENT_SAVE_ID,
        "album": {"key": "album-alpha", "name": "Album", "album_artist": "Artist",
                  "tracks": [{"path": "C:/Music/Artist/Album/01.mp3"}]},
        "updates": {"C:/Music/Artist/Album/01.mp3": {"title": "New"}},
    })
    assert status == 409
    assert _decode_json(body) == {"ok": False, "code": "duplicate_request", "intent_status": "completed",
                                  "error": "This save was already received."}


def _resent_save(path, saved_at_ms):
    return {
        # An id the journal never received.
        "confirmed": True, "client_request_id": "5d0c1a2b-3c4d-4e5f-9a0b-1c2d3e4f5a6b", "resend": True,
        "client_saved_at": saved_at_ms,
        "album": {"key": "album-alpha", "name": "Album", "album_artist": "Artist", "tracks": [{"path": str(path)}]},
        "updates": {str(path): {"title": "Older title"}},
    }


def test_a_late_resend_never_overwrites_files_changed_after_the_page_made_it(monkeypatch, tmp_path):
    """A save the server never received is sent again later; a newer save of the same files may have landed
    meanwhile, and the older values must not be written over it."""
    import os
    import time
    from music_app.routes import api_wave_a_asgi_routes as routes

    track = tmp_path / "Artist" / "Album" / "01.mp3"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"generated-test-track")
    asgi_app = _make_asgi_app()
    asgi_app.state.config["_library_root_paths_snapshot"] = (tmp_path.resolve(),)
    monkeypatch.setattr(routes, "PostgresTagEditIntentRepository", _SaveJournal)
    monkeypatch.setattr(routes, "handle_edit_tags_request",
                        lambda **_kwargs: pytest.fail("an older save must not be written over a newer change"))
    saved_at_ms = (time.time() - 600) * 1000  # the page made it ten minutes ago; the file changed since

    status, _, body = _run_asgi_request(asgi_app, "POST", "/utilities/edit-tags", json_body=_resent_save(track, saved_at_ms))

    assert status == 409
    assert _decode_json(body) == {"ok": False, "code": "superseded",
                                  "error": "These files changed after this edit was made, so it was not saved over them."}
    assert track.read_bytes() == b"generated-test-track"

    # Unchanged since the page made it (allowing for a page clock a minute ahead): the resend goes ahead.
    os.utime(track, (saved_at_ms / 1000 - 61, saved_at_ms / 1000 - 61))
    assert routes._resend_is_superseded(asgi_app.state.config, {str(track): {}}, saved_at_ms) is False
    # A resend that cannot say when it was made could be older than anything.
    assert routes._resend_is_superseded(asgi_app.state.config, {str(track): {}}, None) is True


def test_one_status_request_answers_every_waiting_save(monkeypatch):
    """6.5 (11-22): a retry pass asks about all its waiting saves in one request, read in one call."""
    from music_app.routes import api_wave_a_asgi_routes as routes

    unknown = "0b1f6a52-3c4d-4e5f-9a0b-1c2d3e4f5a6b"
    asgi_app = _make_asgi_app()
    monkeypatch.setattr(routes, "PostgresTagEditIntentRepository", _SaveJournal)
    monkeypatch.setattr(_SaveJournal, "batches", [])
    status, _, body = _run_asgi_request(asgi_app, "POST", "/utilities/edit-tags/requests/status", json_body={
        "ids": [_RESENT_SAVE_ID, unknown.upper(), "not-a-save-id"],
    })
    assert status == 200
    assert _decode_json(body) == {
        "ok": True,
        "requests": {
            _RESENT_SAVE_ID: {"found": True, "status": "completed"},
            unknown.upper(): {"found": False, "status": None},
        },
        "invalid": ["not-a-save-id"],
    }
    assert _SaveJournal.batches == [[_RESENT_SAVE_ID, unknown]]


@pytest.mark.parametrize("body", [{}, {"ids": "x"}, {"ids": [str(index) for index in range(501)]}])
def test_status_request_refuses_a_missing_or_oversized_id_list(monkeypatch, body):
    from music_app.routes import api_wave_a_asgi_routes as routes

    asgi_app = _make_asgi_app()
    monkeypatch.setattr(routes, "PostgresTagEditIntentRepository", _SaveJournal)
    monkeypatch.setattr(_SaveJournal, "batches", [])
    status, _, _body = _run_asgi_request(asgi_app, "POST", "/utilities/edit-tags/requests/status", json_body=body)
    assert status == 400
    assert _SaveJournal.batches == []


@pytest.mark.parametrize("unsaved", [[], ["C:/Music/Artist/Album/02.mp3"]], ids=["whole", "partial"])
@pytest.mark.parametrize("path", ["bridge", "structural"])
def test_every_finalize_path_drops_a_partial_saves_unsaved_files_when_it_finishes_the_record(
    monkeypatch, path, unsaved,
):
    """EDIT-TAGS-PARTIAL-SAVE (owner, 2026-12-08): the step that finishes the record (in the save's commit, on
    its own, or after a put-back or a failed put-back) drops the unsaved files, so the record never lists them
    even when the save's own narrowing write failed. A save that kept every file passes nothing."""
    from types import SimpleNamespace

    from music_app.routes import api_wave_a_asgi_routes as routes

    calls = []

    class Journal:
        def __init__(self, _config):
            pass

        def complete_in_transaction(self, connection, intent_id, **kwargs):
            calls.append(("commit", intent_id, kwargs))

        def complete(self, intent_id, **kwargs):
            calls.append(("complete", intent_id, kwargs))

        def mark_terminal(self, intent_id, **kwargs):
            calls.append(("terminal", intent_id, kwargs))

        def mark_recovery_failed(self, intent_id, error, **kwargs):
            calls.append(("failed", intent_id, kwargs))

    captured = {}
    monkeypatch.setattr(routes, "PostgresTagEditIntentRepository", Journal)
    monkeypatch.setattr(routes, "queue_finalize_save_task", lambda **kwargs: captured.update(kwargs))
    monkeypatch.setattr(routes, "queue_finalize_structural_tag_edit_save_task",
                        lambda **kwargs: captured.update(kwargs))
    options = {"config": {"DATA_DIR": "unused"}, "logger": None, "tag_edit_intent_id": "intent-1",
               "exception_updates": {"C:/Music/Artist/Album/01.mp3": ""},
               **({"tag_edit_unsaved_paths": unsaved} if unsaved else {})}
    if path == "bridge":
        routes._bridge_queue_finalize_save_task(get_state=lambda: None, **options)
    else:
        request = SimpleNamespace(state=SimpleNamespace(history_scope=None))
        routes._asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder(request)(**options)

    assert "tag_edit_unsaved_paths" not in captured
    captured["before_persistence_commit"](object())
    captured["record_scoped_persistence_failure"](True, RuntimeError("put back"))
    captured["record_scoped_persistence_failure"](False, RuntimeError("not put back"))
    if path == "bridge":
        captured["complete_scoped_persistence"]()
    narrowing = {"unsaved_paths": unsaved} if unsaved else {}
    assert [(step, intent_id, {key: kwargs[key] for key in ("unsaved_paths",) if key in kwargs})
            for step, intent_id, kwargs in calls] == [
        ("commit", "intent-1", narrowing), ("terminal", "intent-1", narrowing), ("failed", "intent-1", narrowing),
        *([("complete", "intent-1", narrowing)] if path == "bridge" else []),
    ]
