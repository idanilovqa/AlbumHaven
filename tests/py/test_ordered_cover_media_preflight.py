"""An album saved through the ordered selection is never changed by a single-cover writer.

The automatic cover writer and recovery commit through the cover run's shared connection
(`persist_cover_selection_in_shared_transaction`). Its SQL refuses an ordered album before the
commit guard runs, and the guard is what writes cover.jpg, so the refusal comes before any media
write. These cases drive the real persistence boundary over a recording connection. The route
cases use isolated repository and media doubles.
"""
import asyncio
import hashlib
from contextlib import contextmanager
import json
import logging
import threading
from threading import RLock
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from music_app.routes import api_wave_d_asgi_routes as routes
from music_app.services import cache
from music_app.services import cover_refresh_execution as refresh
from music_app.services import scan_cache_persistence as persistence
from music_app.services import user_cover_choice
from music_app.services import user_cover_save
from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from music_app.services.cover_mutation import CoverMutationEffect
from tests.e2e.support.isolatedLibraryApp import ProviderFixtureService, _ProviderFixtureServer
from tests.py.cover_unit_safety import cover_unit_transports  # noqa: F401


DATABASE_CONFIG = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused.invalid/ordered_preflight"}


def forbidden(*args, **kwargs):
    pytest.fail("Ordered selection reached a media or task mutation before preflight")


class SharedCoverConnection:
    """Answers the single-cover writer as Postgres does for an album holding `selected_covers`."""

    def __init__(self, *, ordered=True, inventory_revision=0):
        self.ordered = ordered
        self.inventory_revision = inventory_revision
        self.operations = []
        self.commits = 0
        self.rollbacks = 0
        self.row = None

    def execute(self, sql, params=None):
        self.operations.append((sql, params))
        if "as bootstrap_context_ready" in sql:
            self.row = {"bootstrap_context_ready": 1}
        elif sql == user_cover_choice._CLAIM_FILE_SQL:
            self.row = {"accepted_order": 1, "newer": False}
        elif sql == persistence._load_inventory_mutation_revision_sql():
            self.row = {"inventory_mutation_revision": self.inventory_revision}
        elif params is not None and "selected_cover_path" in params:
            count = len(params["track_paths"])
            self.row = {"input_path_count": count, "resolved_path_count": count, "selected_album_count": 1,
                        "album_track_file_count": count,
                        "album_rows_updated": 0 if self.ordered else 1,
                        "track_file_rows_updated": 0 if self.ordered else count,
                        "blocked_by_ordered_selection": self.ordered,
                        "blocked_by_user_selection": False, "blocked_by_expected_cover_state": False}
        else:
            self.row = None
        return self

    def fetchone(self):
        return self.row

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    # As psycopg, when a writer opens it as its own connection: an error rolls the transaction back.
    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_exc):
        if exc_type is not None:
            self.rollback()
        return False

    def wrote_selection(self):
        return any(params and "selected_cover_path" in params for _sql, params in self.operations)


@contextmanager
def shared_cover_connection(monkeypatch, connection):
    """The cover run's shared connection, as `shared_scan_cache_connection` provides it."""
    monkeypatch.setattr(cache, "_record_cover_change", lambda config, track_paths: None)
    shared = persistence._SharedConnection(DATABASE_CONFIG["ALBUM_HAVEN_APP_DATABASE_URL"], lambda: connection)
    token = persistence._SHARED_CONNECTION.set(shared)
    try:
        yield connection
    finally:
        persistence._SHARED_CONNECTION.reset(token)


def guard(monkeypatch, module, calls, *, reject=True):
    def check(*, _record=True, **kwargs):
        if _record:
            calls.append(kwargs)
        if reject:
            raise OrderedCoverSelectionConflict("Reload the full cover selection.")
        return {"album_id": 72, "cover_path": None, "metadata": {}}
    def mutate(config, **kwargs):
        check_args = {"track_paths": kwargs["track_paths"]}
        if kwargs.get("allow_ordered_selection"):
            check_args["deleting_source_path"] = kwargs["affected_paths"][0]
        # Keep the original preflight call log; revalidation is a separate
        # boundary operation with the same rejection policy.
        scope = check(_record=not calls, **check_args)
        effect = kwargs["mutate"](scope)
        assert isinstance(effect, CoverMutationEffect)
        if effect.selection is not None:
            config.get("_TEST_PERSIST", lambda paths: None)(kwargs["track_paths"])
        kwargs["commit_guard"](lambda: None, effect)
        if effect.complete:
            effect.complete()
        return {"value": effect.value, "selection": effect.selection}
    monkeypatch.setattr(module, "run_cover_mutation_for_config", mutate, raising=False)
    adapter = SimpleNamespace(assert_legacy_cover_mutation_allowed=check)
    monkeypatch.setattr(module, "select_scan_cache_adapter", lambda config: adapter, raising=False)


@pytest.fixture
def route_context(monkeypatch, tmp_path, cover_unit_transports):
    root = tmp_path / "version-child"
    root.mkdir()
    source = root / "secondary.jpg"
    source.write_bytes(b"unchanged secondary")
    paths = {str(root / "track.flac")}
    album = {"artist": "Fixture", "album": "Child version", "key": "child", "album_id": 72}
    payload = {"album": album, "source_path": str(source), "data_url": "data:image/png;base64,AAAA",
               "task_id": "task", "candidate_id": "candidate", "snapshot_generation": "generation"}
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "", "IMAGE_EXTENSIONS": {".jpg"},
              "MUSICBRAINZ_USER_AGENT": "IsolatedTests/1.0"}
    state = {"file_cache": {path: {"album_id": 72} for path in paths}}
    async def json_payload(request):
        return payload
    async def context(*args, **kwargs):
        return album, SimpleNamespace(album_root=root, track_paths=paths)
    async def history(*args, **kwargs):
        return None
    monkeypatch.setattr(routes, "_json_payload", json_payload)
    monkeypatch.setattr(routes, "_resolve_album_payload_context", context)
    monkeypatch.setattr(routes, "history_scope_for_request", history)
    monkeypatch.setattr(routes, "_app_config", lambda request: config)
    monkeypatch.setattr(routes, "_app_logger", lambda request: None)
    monkeypatch.setattr(routes, "_library_state", lambda request: state)
    monkeypatch.setattr(routes, "validate_local_cover_source", lambda *args, **kwargs: source)
    monkeypatch.setattr(routes, "ranked_local_cover_candidates", lambda *args, **kwargs: [])
    app = SimpleNamespace(state=SimpleNamespace())
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": [], "app": app})
    return SimpleNamespace(root=root, source=source, paths=paths, payload=payload, request=request, state=state, config=config)


@pytest.fixture
def paste_context(monkeypatch, route_context):
    """A pasted save against Postgres (doubles here); its ordered-selection check runs in the save's transaction."""
    route_context.config["ALBUM_HAVEN_APP_DATABASE_URL"] = DATABASE_CONFIG["ALBUM_HAVEN_APP_DATABASE_URL"]
    route_context.payload["task_id"] = ""
    route_context.cover = route_context.root / "cover.jpg"
    route_context.cover.write_bytes(b"previous cover")
    monkeypatch.setattr(routes, "prepare_pasted_cover_bytes", lambda data_url: b"prepared")
    monkeypatch.setattr(user_cover_save, "decode_image_bytes", lambda data: None)
    monkeypatch.setattr(routes, "mark_cover_lookup_notifications_action_taken_for_track_paths", lambda *args, **kwargs: [])
    # No separate preflight read: only a saved selection of at most one cover gives way first (owner,
    # 2026-12-05); a stack, as here, does not, and the writer refuses it in the save's transaction.
    route_context.demoted = []
    monkeypatch.setattr(routes, "select_scan_cache_adapter", lambda _config: SimpleNamespace(
        assert_legacy_cover_mutation_allowed=forbidden,
        demote_single_ordered_cover_selection=lambda *, track_paths: route_context.demoted.append(track_paths) or False,
    ))
    return route_context


def test_automatic_writer_refuses_ordered_album_before_media_write(monkeypatch, tmp_path):
    connection = SharedCoverConnection()
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"ordered primary")
    paths = {str(tmp_path / "track.flac")}
    monkeypatch.setattr(refresh, "begin_external_cover_write_promotion", forbidden)
    def write():
        forbidden()
    write.provisional_cover_revision = "new"
    callback = refresh._build_automatic_cover_write_guard(config=DATABASE_CONFIG, folder=tmp_path, track_paths=paths)
    with shared_cover_connection(monkeypatch, connection), pytest.raises(OrderedCoverSelectionConflict):
        callback(write, cover_selection_origin="automatic")
    assert connection.wrote_selection()
    assert connection.commits == 0 and connection.rollbacks == 1
    assert cover.read_bytes() == b"ordered primary"


def test_recovery_refuses_ordered_album_before_commit_and_preserves_runtime(monkeypatch, tmp_path):
    connection = SharedCoverConnection()
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"synthetic cover")
    path = str(tmp_path / "track.flac")
    entry = {"album_id": 72, "cover_path": None, "cover_selection_origin": "automatic"}
    state = {"file_cache": {path: entry.copy()}}
    with shared_cover_connection(monkeypatch, connection), pytest.raises(OrderedCoverSelectionConflict):
        refresh._recover_existing_cover_selection(
            config=DATABASE_CONFIG, job={"folder": str(tmp_path), "track_paths": [path]}, cover_path=cover,
            file_cache=state["file_cache"], get_state=lambda: state, library_state=state,
            cache_lock=RLock(), scan_generation=None, cover_generation=None,
        )
    assert connection.commits == 0 and connection.rollbacks == 1
    assert state["file_cache"][path] == entry
    assert cover.read_bytes() == b"synthetic cover"


def test_refresh_job_conflict_cannot_fallback_to_another_cover(monkeypatch, tmp_path):
    def provider(**kwargs):
        raise OrderedCoverSelectionConflict("Reload full selection.")
    monkeypatch.setattr(refresh.cover_refresh_provider, "ensure_best_cover_for_folder", provider)
    monkeypatch.setattr(refresh, "find_cover_image", forbidden)
    monkeypatch.setattr(refresh.cover_refresh_provider, "validated_selected_cover_path", forbidden)
    cover, downloaded, detail = refresh.execute_cover_job(
        job={"folder": tmp_path, "artist": "Fixture", "album": "Version", "selected_cover_path": str(tmp_path / "front.jpg")},
        image_extensions={".jpg"}, user_agent="IsolatedTests/1.0", cover_cache=None,
        force_search=False, allow_apple_web_fallback=False,
        allow_apple_web_fallback_when_has_cover=False, negative_cache_ttl_seconds=None,
    )
    assert cover is None
    assert downloaded is False
    assert detail["reason"] == "ordered_cover_selection_conflict"
    assert detail["selection_conflict"] is True


def test_refresh_job_for_ordered_album_writes_no_media_and_offers_no_fallback(monkeypatch, tmp_path):
    connection = SharedCoverConnection()
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"ordered primary")
    paths = {str(tmp_path / "track.flac")}
    monkeypatch.setattr(refresh, "begin_external_cover_write_promotion", forbidden)
    monkeypatch.setattr(refresh, "find_cover_image", forbidden)
    monkeypatch.setattr(refresh.cover_refresh_provider, "validated_selected_cover_path", forbidden)
    def provider(**kwargs):
        # The provider found a better image and hands its write to the guarded writer.
        def write():
            forbidden()
        write.provisional_cover_revision = "new"
        return kwargs["automatic_write_guard"](write, cover_selection_origin="automatic")
    monkeypatch.setattr(refresh.cover_refresh_provider, "ensure_best_cover_for_folder", provider)
    with shared_cover_connection(monkeypatch, connection):
        result, downloaded, detail = refresh.execute_cover_job(
            config=DATABASE_CONFIG, job={"folder": tmp_path, "album_id": 72, "artist": "Fixture", "album": "Version",
                                         "track_paths": paths, "cover_selection_origin": "automatic"},
            image_extensions={".jpg"}, user_agent="IsolatedTests/1.0", cover_cache=None,
            force_search=True, allow_apple_web_fallback=False,
            allow_apple_web_fallback_when_has_cover=False, negative_cache_ttl_seconds=None,
        )
    assert result is None
    assert downloaded is False
    assert detail["reason"] == "ordered_cover_selection_conflict"
    assert detail["selection_conflict"] is True
    assert connection.commits == 0
    assert cover.read_bytes() == b"ordered primary"


def test_unrelated_local_delete_retains_existing_route_behavior(monkeypatch, route_context):
    calls, deleted = [], []
    guard(monkeypatch, routes, calls, reject=False)
    def delete(**kwargs):
        deleted.append(kwargs["source_path"])
        kwargs["source_path"].unlink()
        return CoverMutationEffect()
    async def gallery(*args, **kwargs):
        return {"local_covers": []}
    monkeypatch.setattr(routes, "delete_local_cover_effect", delete)
    monkeypatch.setattr(routes, "_serialize_cover_gallery_from_asgi", gallery)
    route_context.config["_TEST_PERSIST"] = forbidden
    response = asyncio.run(routes.utilities_cover_lookup_local_delete(route_context.request))
    assert response.status_code == 200
    assert json.loads(response.body)["ok"] is True
    assert deleted == [route_context.source]
    assert not route_context.source.exists()
    assert calls == [{"track_paths": route_context.paths, "deleting_source_path": route_context.source}]


def test_a_local_delete_refused_by_the_file_system_logs_its_error_number_and_never_its_path(
    monkeypatch, route_context, caplog,
):
    """FTC-COVERS-037 (run 50514957569): the delete's 503 named no cause. A cover still open elsewhere refuses its
    unlink on Windows (sharing violation, winerror 32); the log names the error, never the cover's path."""
    guard(monkeypatch, routes, [], reject=False)
    def delete(**kwargs):
        error = OSError(13, "The process cannot access the file", str(kwargs["source_path"]))
        error.winerror = 32
        raise error
    monkeypatch.setattr(routes, "delete_local_cover_effect", delete)
    route_context.config["_TEST_PERSIST"] = forbidden
    with caplog.at_level(logging.WARNING, logger=routes.LOGGER.name):
        response = asyncio.run(routes.utilities_cover_lookup_local_delete(route_context.request))
    assert response.status_code == 503
    assert json.loads(response.body)["error"] == "Album cover selection is unavailable. Try again."
    [record] = [record for record in caplog.records if "Local cover delete" in record.getMessage()]
    assert json.loads(record.getMessage().split(": ", 1)[1]) == {"error": "PermissionError", "errno": 13, "winerror": 32}
    assert str(route_context.source) not in caplog.text and route_context.source.name not in caplog.text
    assert route_context.source.exists()


def test_paste_for_ordered_album_is_refused_in_the_save_transaction_before_cover_jpg_is_written(monkeypatch, paste_context):
    connection = SharedCoverConnection()
    monkeypatch.setattr(cache, "_record_cover_change", lambda config, track_paths: None)
    monkeypatch.setattr(persistence, "_connect", lambda database_url: connection)
    monkeypatch.setattr(user_cover_save, "begin_prepared_remote_cover_promotion", forbidden)
    monkeypatch.setattr(routes, "apply_cover_path_for_tracks", forbidden)
    response = asyncio.run(routes.utilities_cover_lookup_pasted_image_save(paste_context.request))
    assert response.status_code == 409
    assert json.loads(response.body)["code"] == "ordered_cover_selection_conflict"
    assert connection.wrote_selection()
    assert connection.commits == 0 and connection.rollbacks >= 1
    assert paste_context.cover.read_bytes() == b"previous cover"


def recording_persist(phases, *, fail=None):
    """The writer's contract: its checks, then the commit guard, which writes cover.jpg and commits."""
    def persist(paths, path, *, commit_guard, cover_revision, local_cover_dimensions, **kwargs):
        assert cover_revision == hashlib.sha256(b"prepared").hexdigest()
        assert local_cover_dimensions == (None, None)
        phases.append("persist")
        if fail is not None:
            raise fail
        def commit():
            phases.append("commit")
            if commit_failure:
                raise commit_failure[0]
        commit_guard(commit)
    commit_failure = []
    persist.commit_failure = commit_failure
    return persist


def test_paste_writes_cover_jpg_inside_the_transaction_then_applies(monkeypatch, paste_context):
    phases = []
    def write(root, prepared, local_match=None):
        assert prepared == b"prepared" and phases == ["persist"]
        phases.append("write")
        (root / "cover.jpg").write_bytes(b"new fixture image")
        return SimpleNamespace(cover_path=root / "cover.jpg", reserve_artifact=None, selection_lock=None, matched_existing=False)
    def apply(paths, path, **kwargs):
        assert paths == paste_context.paths
        phases.append("apply")
        return [], None
    monkeypatch.setattr(routes, "persist_cover_selection_for_tracks", recording_persist(phases))
    monkeypatch.setattr(user_cover_save, "begin_prepared_remote_cover_promotion", write)
    monkeypatch.setattr(user_cover_save, "complete_local_image_promotion", lambda promotion: phases.append("complete"))
    monkeypatch.setattr(routes, "apply_cover_path_for_tracks", apply)
    response = asyncio.run(routes.utilities_cover_lookup_pasted_image_save(paste_context.request))
    assert response.status_code == 200
    assert phases == ["persist", "write", "commit", "complete", "apply"]
    assert paste_context.cover.read_bytes() == b"new fixture image"


@pytest.mark.parametrize("kind,status,expected_error,persisted", [
    ("database", 500, "Pasted cover art could not be saved. Try again.", "absent"),
    ("filesystem", 500, "Pasted cover art could not be saved. Try again.", "absent"),
    ("commit", 500, "Pasted cover art could not be saved. Try again.", "absent"),
    ("late-validation", 500, "Pasted cover art could not be saved. Try again.", "absent"),
    ("conflict", 409, "Reload this album and use the full cover selection to change its artwork.", "absent"),
    ("finalization", 500, "Cover selection was persisted, but finalization failed. Reload the app.", True),
])
def test_paste_late_errors_preserve_safe_status_without_private_diagnostics(
    monkeypatch, paste_context, kind, status, expected_error, persisted,
):
    phases, rolled_back = [], []
    failure = {
        "database": RuntimeError("private-diagnostic: SQL update failed for postgresql://private-account@private-host/private-db"),
        "late-validation": ValueError("private-diagnostic: internal path /private/music/private-album is invalid"),
        "conflict": OrderedCoverSelectionConflict("private-diagnostic: album /private/music/private-album is ordered"),
    }.get(kind)
    persist = recording_persist(phases, fail=failure)
    if kind == "commit":
        persist.commit_failure.append(RuntimeError("private-diagnostic: commit lost on private-host"))
    def write(root, prepared, local_match=None):
        phases.append("write")
        if kind == "filesystem":
            raise OSError("private-diagnostic: permission denied /private/music/private-album/cover.jpg")
        (root / "cover.jpg").write_bytes(b"pasted")
        return SimpleNamespace(cover_path=root / "cover.jpg", reserve_artifact=None, selection_lock=None, matched_existing=False)
    def rollback(promotion):
        rolled_back.append(promotion)
        paste_context.cover.write_bytes(b"previous cover")
    def apply(paths, path, **kwargs):
        phases.append("apply")
        raise RuntimeError("private-diagnostic: runtime state for /private/music/private-album")
    monkeypatch.setattr(routes, "persist_cover_selection_for_tracks", persist)
    monkeypatch.setattr(user_cover_save, "begin_prepared_remote_cover_promotion", write)
    monkeypatch.setattr(user_cover_save, "rollback_local_image_promotion", rollback)
    monkeypatch.setattr(user_cover_save, "complete_local_image_promotion", lambda promotion: None)
    monkeypatch.setattr(routes, "apply_cover_path_for_tracks", apply)
    response = asyncio.run(routes.utilities_cover_lookup_pasted_image_save(paste_context.request))
    assert response.status_code == status
    expected = {"ok": False, "error": expected_error}
    if kind == "conflict":
        expected["code"] = "ordered_cover_selection_conflict"
    if persisted != "absent":
        expected["persisted"] = persisted
    assert json.loads(response.body) == expected
    assert phases == {
        "filesystem": ["persist", "write"],
        "commit": ["persist", "write", "commit"],
        "finalization": ["persist", "write", "commit", "apply"],
    }.get(kind, ["persist"])
    # Refused before the write, nothing is written; a failed commit puts the previous cover.jpg back.
    assert len(rolled_back) == (1 if kind == "commit" else 0)
    assert paste_context.cover.read_bytes() == (b"pasted" if kind == "finalization" else b"previous cover")
    assert b"private-" not in response.body and b"postgresql://" not in response.body
    assert paste_context.source.read_bytes() == b"unchanged secondary"


def test_e2e_failed_paste_release_fails_the_write_and_answers_the_saves_own_error(monkeypatch, paste_context):
    """FTC-COVERS-028: the E2E fixture's failed release fails cover.jpg's write inside the real save, which rolls
    back and answers its own JSON error; it never escapes the route as an unhandled server error."""
    phases = []
    def write(root, prepared, local_match=None):
        phases.append("write")
        (root / "cover.jpg").write_bytes(b"pasted")
        return SimpleNamespace(cover_path=root / "cover.jpg", reserve_artifact=None, selection_lock=None, matched_existing=False)
    monkeypatch.setattr(routes, "persist_cover_selection_for_tracks", recording_persist(phases))
    monkeypatch.setattr(user_cover_save, "begin_prepared_remote_cover_promotion", write)
    monkeypatch.setattr(routes, "apply_cover_path_for_tracks", lambda *args, **kwargs: ([], None))
    monkeypatch.setattr(routes, "_save_pasted_cover", routes._save_pasted_cover)
    gates = SimpleNamespace(pasted_cover_save_gate=threading.Event(), pasted_cover_save_fails=threading.Event())
    gates.wait_for_pasted_cover_save = _ProviderFixtureServer.wait_for_pasted_cover_save.__get__(gates)
    service = object.__new__(ProviderFixtureService)
    service._server = gates
    service.gate_pasted_cover_saves()
    gates.pasted_cover_save_fails.set()  # fail-pasted-cover-save
    gates.pasted_cover_save_gate.set()
    response = asyncio.run(routes.utilities_cover_lookup_pasted_image_save(paste_context.request))
    assert response.status_code == 500
    assert json.loads(response.body) == {"ok": False, "error": "Pasted cover art could not be saved. Try again."}
    assert phases == ["persist"] and paste_context.cover.read_bytes() == b"previous cover"
    # The failure is consumed: the next release writes for real.
    response = asyncio.run(routes.utilities_cover_lookup_pasted_image_save(paste_context.request))
    assert response.status_code == 200
    assert phases[-2:] == ["write", "commit"] and paste_context.cover.read_bytes() == b"pasted"


def test_paste_preparation_validation_keeps_actionable_message_before_persistence(monkeypatch, paste_context):
    def invalid(data_url):
        raise ValueError("Clipboard image must use a supported image format.")
    monkeypatch.setattr(routes, "prepare_pasted_cover_bytes", invalid)
    monkeypatch.setattr(routes, "persist_cover_selection_for_tracks", forbidden)
    response = asyncio.run(routes.utilities_cover_lookup_pasted_image_save(paste_context.request))
    assert response.status_code == 400
    assert json.loads(response.body) == {
        "ok": False, "error": "Clipboard image must use a supported image format.",
    }


class DemoteConnection:
    """Answers the album lookup and the guarded demotion as Postgres does."""

    def __init__(self, metadata, *, updated=True):
        self.metadata = metadata
        self.updated = updated
        self.operations = []
        self.commits = 0
        self.row = None

    def execute(self, sql, params=None):
        self.operations.append((sql, params))
        if sql == persistence._load_legacy_cover_mutation_scope_sql(lock=True):
            self.row = {"album_id": 72, "library_id": 1, "cover_path": "/music/a/cover.jpg", "metadata": self.metadata}
        elif sql == persistence._demote_single_ordered_cover_selection_sql():
            self.row = {"id": 72} if self.updated else None
        else:
            self.row = None
        return self

    def fetchone(self):
        return self.row

    def commit(self):
        self.commits += 1

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def demoted(self):
        return [params for sql, params in self.operations
                if sql == persistence._demote_single_ordered_cover_selection_sql()]


def _ordered_metadata(count):
    return {
        "selected_covers": [
            {"selection_id": f"slot-{index}", "kind": "local", "path": f"/music/a/art-{index}.jpg"}
            for index in range(count)
        ],
        "selected_covers_revision": 4,
    }


@pytest.mark.parametrize("count", [0, 1])
def test_a_saved_selection_of_at_most_one_cover_gives_way_to_a_single_cover_save(count):
    # Owner 2026-12-05: one cover saves as on main. Its single-cover fields already show that cover, so
    # only the ordered list goes, under the album's row lock and its saved revision.
    connection = DemoteConnection(_ordered_metadata(count))
    adapter = persistence.PostgresScanCacheAdapter(DATABASE_CONFIG, connect=lambda _url: connection)

    assert adapter.demote_single_ordered_cover_selection(track_paths={"/music/a/01.mp3"}) is True
    assert connection.demoted() == [{"album_id": 72, "expected_revision": 4}]
    assert connection.commits == 1
    sql = persistence._demote_single_ordered_cover_selection_sql()
    assert "jsonb_array_length(metadata -> 'selected_covers') <= 1" in sql
    assert "cover_path" not in sql.split("set", 1)[1].split("where", 1)[0], "the published cover stays"


@pytest.mark.parametrize("metadata", [_ordered_metadata(2), _ordered_metadata(3), {}, {"selected_covers": "broken"}])
def test_a_cover_stack_or_an_album_without_one_is_never_demoted(metadata):
    connection = DemoteConnection(metadata)
    adapter = persistence.PostgresScanCacheAdapter(DATABASE_CONFIG, connect=lambda _url: connection)

    assert adapter.demote_single_ordered_cover_selection(track_paths={"/music/a/01.mp3"}) is False
    assert connection.demoted() == []


def _scope_reads(connection):
    return [sql for sql, _params in connection.operations
            if sql in (persistence._load_legacy_cover_mutation_scope_sql(lock=True),
                       persistence._load_legacy_cover_mutation_scope_sql())]


@pytest.mark.parametrize("count", [0, 1])
def test_a_single_cover_save_demotes_a_selection_of_at_most_one_cover_in_one_album_read(count):
    # The save's guard and its demotion share one locked read of the album (each read once on its own before).
    connection = DemoteConnection(_ordered_metadata(count))
    adapter = persistence.PostgresScanCacheAdapter(DATABASE_CONFIG, connect=lambda _url: connection)

    adapter.prepare_single_cover_save(track_paths={"/music/a/01.mp3"})

    assert _scope_reads(connection) == [persistence._load_legacy_cover_mutation_scope_sql(lock=True)]
    assert connection.demoted() == [{"album_id": 72, "expected_revision": 4}]
    assert connection.commits == 1


@pytest.mark.parametrize("metadata", [_ordered_metadata(2), _ordered_metadata(3), {"selected_covers": "broken"}])
def test_a_single_cover_save_refuses_a_cover_stack_in_one_album_read(metadata):
    connection = DemoteConnection(metadata)
    adapter = persistence.PostgresScanCacheAdapter(DATABASE_CONFIG, connect=lambda _url: connection)

    with pytest.raises(persistence.OrderedCoverSelectionConflict):
        adapter.prepare_single_cover_save(track_paths={"/music/a/01.mp3"})

    assert len(_scope_reads(connection)) == 1
    assert connection.demoted() == []


def test_a_single_cover_save_of_an_album_without_a_selection_reads_it_once():
    connection = DemoteConnection({})
    adapter = persistence.PostgresScanCacheAdapter(DATABASE_CONFIG, connect=lambda _url: connection)

    adapter.prepare_single_cover_save(track_paths={"/music/a/01.mp3"})

    assert len(_scope_reads(connection)) == 1
    assert connection.demoted() == []


def test_a_single_cover_save_checks_again_when_another_save_changed_the_selection_first():
    # The demotion's revision no longer matches: the selection is read again, as the separate guard did.
    connection = DemoteConnection(_ordered_metadata(1), updated=False)
    answer = connection.execute

    def execute(sql, params=None):
        # The guard's own read (unlocked) sees the selection the other save left.
        locked = persistence._load_legacy_cover_mutation_scope_sql(lock=True)
        return answer(locked if sql == persistence._load_legacy_cover_mutation_scope_sql() else sql, params)

    connection.execute = execute
    adapter = persistence.PostgresScanCacheAdapter(DATABASE_CONFIG, connect=lambda _url: connection)

    with pytest.raises(persistence.OrderedCoverSelectionConflict):
        adapter.prepare_single_cover_save(track_paths={"/music/a/01.mp3"})

    assert len(_scope_reads(connection)) == 2  # the locked read, then the guard's own


@pytest.mark.parametrize("track_paths", [set(), {"/music/a/01.mp3"}])
def test_a_single_cover_save_of_files_naming_no_album_is_refused(track_paths):
    connection = DemoteConnection({})
    connection.execute = lambda sql, params=None: (connection.operations.append((sql, params)), setattr(connection, "row", None), connection)[2]
    adapter = persistence.PostgresScanCacheAdapter(DATABASE_CONFIG, connect=lambda _url: connection)

    with pytest.raises(ValueError):
        adapter.prepare_single_cover_save(track_paths=track_paths)
