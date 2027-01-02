from __future__ import annotations

from music_app.services.log_history import HistoryScope

import asyncio
import base64
from copy import deepcopy
import hashlib
import io
import json
import logging
import importlib
from pathlib import Path
from threading import Event, Thread, Timer
from types import SimpleNamespace
from uuid import UUID

from fastapi import FastAPI
import pytest

from music_app.services.cover_lookup_tasks import (
    list_cover_lookup_tasks,
    reset_cover_lookup_runtime_state,
)
from music_app.services.cover_provider_candidates import (
    CoverCandidate,
    cover_candidate_to_lookup_match,
)
from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from tests.py.asgi_testing import create_test_asgi_app
from tests.py.asgi_testing import decode_json as _decode_json
from tests.py.asgi_testing import collect_route_methods as _collect_route_methods
from tests.py.asgi_testing import collect_route_paths as _collect_route_paths
from tests.py.asgi_testing import run_asgi_request as _run_asgi_request
from tests.py.asgi_testing import run_asgi_request_async as _run_asgi_request_async
from tests.py.asgi_testing import runtime_app_from_asgi_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    return runtime_app_from_asgi_app(create_test_asgi_app(tmp_path, monkeypatch))


@pytest.fixture(autouse=True)
def postgres_runtime_fakes(app, monkeypatch):
    from music_app.services.library_roots import normalize_library_root_settings

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    persisted_notifications: list[dict[str, object]] = []
    persisted_root_settings = normalize_library_root_settings(
        {},
        fallback_main_root=Path(app.config["MUSIC_DIR"]).expanduser().resolve(strict=False),
    )

    class FakeCoverLookupTasksPostgresAdapter:
        def __init__(self, _config):
            pass

        def load_notifications(self):
            return list(persisted_notifications)

        def load_reusable_notification(self, track_paths, *, manual_urls, excluded_task_ids):
            normalize = lambda paths: {str(Path(path).resolve()).casefold() for path in paths}
            return next((dict(task) for task in persisted_notifications if (
                task.get("id") not in excluded_task_ids
                and task.get("status") in {"completed", "failed", "canceled"}
                and not task.get("internal")
                and normalize(task.get("track_paths", [])) == normalize(track_paths)
            )), None)

        def load_notification(self, task_id):
            return next(
                (
                    dict(task)
                    for task in persisted_notifications
                    if str(task.get("id") or "") == str(task_id or "")
                ),
                None,
            )

        def count_notifications(self):
            active_count = sum(
                1 for task in persisted_notifications if task.get("status") in {"pending", "running"}
            )
            return {
                "total_count": len(persisted_notifications),
                "active_count": active_count,
                "finished_count": len(persisted_notifications) - active_count,
            }

        def load_notification_summary_page(self, *, limit, cursor, active_only):
            if cursor is not None:
                raise ValueError("invalid cover lookup notification cursor")
            from music_app.services.cover_lookup_tasks import list_cover_lookup_tasks

            items = list_cover_lookup_tasks(config=app.config)
            if active_only:
                items = [task for task in items if task.get("status") in {"pending", "running"}]
            return {
                "items": items[:limit],
                "next_cursor": None,
                "counts": self.count_notifications(),
            }

        def save_notifications(self, tasks):
            persisted_notifications[:] = list(tasks)

    class FakePostgresLibraryRootSettingsStore:
        def __init__(self, config):
            self._config = config

        def load_settings(self):
            return dict(persisted_root_settings)

        def save_settings(self, raw_payload):
            persisted_root_settings.clear()
            persisted_root_settings.update(
                normalize_library_root_settings(
                    raw_payload,
                    fallback_main_root=Path(self._config["MUSIC_DIR"]).expanduser().resolve(strict=False),
                )
            )
            return dict(persisted_root_settings)

    class FakeAlbumCoverCandidateSnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return 41 if track_paths else None

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            assert album_id == 41
            return None

        def mark_seen(self, *, album_id):
            assert album_id == 41
            return None

    def fake_select_runtime_persistence_adapter(_seam_id, _config):
        return SimpleNamespace(effective_backend="postgres")

    monkeypatch.setattr(
        "music_app.services.cover_lookup_notifications.CoverLookupTasksPostgresAdapter",
        FakeCoverLookupTasksPostgresAdapter,
    )
    monkeypatch.setattr(
        "music_app.services.cover_lookup_notifications.select_runtime_persistence_adapter",
        fake_select_runtime_persistence_adapter,
    )
    monkeypatch.setattr(
        "music_app.services.persistence_selection.select_runtime_persistence_adapter",
        fake_select_runtime_persistence_adapter,
    )
    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresLibraryRootSettingsStore,
    )
    monkeypatch.setattr(
        "music_app.routes.api_wave_d_asgi_routes.AlbumCoverCandidateSnapshotRepository",
        FakeAlbumCoverCandidateSnapshotRepository,
    )
    app.config["PERSISTENCE_BACKENDS"] = {
        **dict(app.config.get("PERSISTENCE_BACKENDS") or {}),
        "cover_lookup_tasks": "postgres",
        "library_roots": "postgres",
    }
    app.config["_TEST_COVER_LOOKUP_NOTIFICATIONS"] = persisted_notifications


@pytest.fixture
def seeded_state_is_the_stored_selection(monkeypatch):
    """Delete reads the album's selection from Postgres; for these tests that is the state they seed."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    load = asgi_routes._load_selected_album_state

    def stored_selection(config, state, paths):
        return state if all(path in state.get("file_cache", {}) for path in paths) else load(config, state, paths)

    monkeypatch.setattr(asgi_routes, "_load_selected_album_state", stored_selection)


@pytest.fixture(autouse=True)
def no_automatic_write_is_recorded(monkeypatch):
    """A save reads which automatic writes exist before it waits; these tests have no database, so none does."""
    from contextlib import nullcontext

    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import user_cover_choice

    read = user_cover_choice.read_chosen_image
    monkeypatch.setattr(user_cover_choice, "_automatic_writes", lambda _connection, _path, accept=False: [
        {"accepted_order": 1, "album_id": None, "write_id": None, "revision": None, "is_current": None},
    ] if accept else [])
    # Nor a file claim or a route-level accepted order (0322): test_shared_folder_cover_choice_postgres proves them.
    monkeypatch.setattr(asgi_routes, "_accept_cover_save", lambda _config: 1)
    monkeypatch.setattr(user_cover_choice, "_claim_file", lambda _connection, _chosen: False)
    monkeypatch.setattr(
        user_cover_choice, "read_chosen_image",
        lambda _connect, path: read(nullcontext, path),
    )
    read_all = user_cover_choice.read_chosen_images
    monkeypatch.setattr(
        user_cover_choice, "read_chosen_images",
        lambda _connect, paths: read_all(nullcontext, paths),
    )


class _FilesystemCoverInventory:
    """Route tests have no isolated database for the Postgres-backed local cover
    inventory, so resolve an album's folder from its track paths instead."""

    def __init__(self):
        self.repository = self

    @staticmethod
    def root_for_tracks(paths):
        # The inventory stores the physical album folder: a disc folder's parent.
        from music_app.services.album_local_membership import DISC_FOLDER as _DISC_FOLDER

        roots = set()
        for path in paths or ():
            parent = Path(str(path)).parent
            roots.add(parent.parent if _DISC_FOLDER.search(parent.name) else parent)
        return roots.pop() if len(roots) == 1 else None




def _writer_commits(kwargs):
    """As the real single-cover writer: after its checks it hands its commit to the caller's guard."""
    guard = kwargs.get("commit_guard")
    if guard is not None:
        guard(lambda: None)


@pytest.fixture(autouse=True)
def no_ordered_cover_selection(monkeypatch):
    """These albums have no ordered cover selection; the guard's refusals are tested below with a rejecting double."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    preflights: list[dict[str, object]] = []

    def allowed(**kwargs):
        preflights.append(kwargs)
        return {"album_id": None, "cover_path": None, "metadata": {}}

    monkeypatch.setattr(
        asgi_routes, "select_scan_cache_adapter",
        lambda _config: SimpleNamespace(
            assert_legacy_cover_mutation_allowed=allowed,
            # Nothing to give way: these albums hold no ordered selection.
            demote_single_ordered_cover_selection=lambda *, track_paths: False,
            prepare_single_cover_save=lambda *, track_paths: preflights.append({"prepare": track_paths}),
        ),
    )
    return preflights


@pytest.fixture(autouse=True)
def cover_mutation_without_database(app, monkeypatch):
    """The adapter's cover mutation (Postgres-only) as these database-free tests need it.

    The stored selection is the runtime state the test seeds; a selection the effect changes is persisted
    through `persist_cover_selection_for_tracks`, the seam these tests control, and the effect is rolled back
    when anything before the commit fails, as the adapter does.
    """
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services.cover_mutation import CoverMutationEffect
    from music_app.services.cover_state import active_cover_path_for_track_paths

    def run_cover_mutation(config, *, track_paths, mutate, commit_guard=None, **_kwargs):
        active = active_cover_path_for_track_paths(app.library_state.get("file_cache") or {}, track_paths)
        scope = {"album_id": None, "cover_path": str(active) if active else None, "metadata": {}}
        effect = None
        committed = False
        try:
            effect = mutate(scope)
            assert isinstance(effect, CoverMutationEffect)
            if effect.selection is not None:
                selection = dict(effect.selection)
                width, height = selection.pop("local_cover_width", None), selection.pop("local_cover_height", None)
                asgi_routes.persist_cover_selection_for_tracks(
                    set(track_paths), selection.pop("selected_cover_path"), config=config,
                    **({"local_cover_dimensions": (width, height)} if width and height else {}), **selection,
                )

            def commit():
                nonlocal committed
                committed = True

            if commit_guard is not None:
                commit_guard(commit, effect)
            else:
                commit()
            assert committed
        except BaseException:
            if not committed and effect is not None and effect.rollback is not None:
                effect.rollback()
            raise
        if effect.complete is not None:
            effect.complete()
        return {"value": effect.value, "selection": effect.selection}

    monkeypatch.setattr(asgi_routes, "run_cover_mutation_for_config", run_cover_mutation)


@pytest.fixture(autouse=True)
def _isolated_remote_image_cache(monkeypatch):
    from collections import OrderedDict

    from music_app.services import cover_lookup_runtime

    monkeypatch.setattr(cover_lookup_runtime, "_REMOTE_IMAGE_CACHE", OrderedDict())
    monkeypatch.setattr(cover_lookup_runtime, "_REMOTE_IMAGE_CACHE_BYTES", 0)

def _make_wave_d_app(flask_app):
    from music_app.routes.api_wave_d_asgi_routes import router
    from music_app.services.local_cover_inventory import LocalCoverInventoryWorker

    if isinstance(flask_app.config.get("_LOCAL_COVER_INVENTORY"), LocalCoverInventoryWorker):
        flask_app.config["_LOCAL_COVER_INVENTORY"] = _FilesystemCoverInventory()
    asgi_app = FastAPI()
    from tests.py.asgi_testing import configure_test_bootstrap_actor
    configure_test_bootstrap_actor(asgi_app)
    asgi_app.state.flask_app = flask_app
    asgi_app.state.config = flask_app.config
    asgi_app.state.library_state = flask_app.library_state
    asgi_app.state.logger = flask_app.logger
    asgi_app.include_router(router)
    return asgi_app


@pytest.mark.parametrize("indexed, valid_identity", [(True, True), (False, True), (False, False)])
def test_indexed_cover_gallery_api_uses_validated_inventory_without_filesystem_reads(app, monkeypatch, indexed, valid_identity):
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services import cover_state
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    root = Path(app.config["MUSIC_DIR"]) / "Artist" / "Indexed Album"
    track = root / "song.mp3"
    events = []
    candidates = [
        {"path": str(root / name), "filename": name, "is_squareish": square,
         "width": 600, "height": 600 if square else 300, "sha256": "a" * 64}
        for name, square in [("front.jpg", True), ("alternate.jpg", True), ("booklet.jpg", False)]
    ]

    def validated_context(_self, **kwargs):
        events.append("validated_context")
        return {"album_id": 41, "album_key": "artist::indexed album", "track_paths": [str(track)]}

    def validate_tracks(_self, *, track_paths):
        assert track_paths == {str(track)}
        events.append("validated_tracks")
        return 41 if valid_identity else None

    def request_context(paths):
        assert "validated_tracks" in events
        assert set(paths) == {str(track)}
        events.append("queue_context")

    repository = SimpleNamespace(
        root_for_tracks=lambda paths: root if indexed and paths else None,
        get=lambda selected_root: {
            "available": True, "complete": True, "candidates": candidates, "version": "1766400000000000",
        },
    )
    worker = SimpleNamespace(
        repository=repository, note_foreground_activity=lambda: None,
        request=lambda selected_root: events.append("queue_root"), request_context=request_context,
        recheck_context=lambda paths: events.append("queue_recheck"),
        wait_for_context=lambda paths, since, timeout: events.append("wait_context"),
        queue_depth=lambda: {}, finished_ticket=lambda: 0,
    )
    monkeypatch.setattr(routes.AlbumCoverCandidateSnapshotRepository, "resolve_album_track_context", validated_context, raising=False)
    monkeypatch.setattr(routes.AlbumCoverCandidateSnapshotRepository, "resolve_album_id_for_track_paths", validate_tracks)
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths", lambda *args: {})
    app.config["_LOCAL_COVER_INVENTORY"] = worker
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.local_cover_inventory = worker

    def forbidden(*args, **kwargs):
        raise AssertionError("Indexed gallery request must not touch the filesystem")

    with monkeypatch.context() as patches:
        for name in ("resolve_album_context", "_resolve_distributed_album_context", "image_dimensions"):
            patches.setattr(routes, name, forbidden)
        patches.setattr(cover_state.os, "scandir", forbidden)
        patches.setattr(cover_state, "_file_sha256", forbidden)
        patches.setattr(Path, "stat", forbidden)
        status, _, body = _run_asgi_request(
            asgi_app, "POST", "/utilities/cover-lookup/gallery",
            json_body={"album": {"album_id": 41, "name": "Indexed Album", "tracks": []}},
        )
    if not valid_identity:
        assert status == 409
        assert not any(event.startswith("queue_") for event in events)
        return
    assert status == 200
    payload = _decode_json(body)
    assert "validated_context" in events
    assert "validated_tracks" in events
    if indexed:
        assert [item["filename"] for item in payload["local_covers"]] == ["front.jpg", "alternate.jpg"]
        assert [item["filename"] for item in payload["other_art"]] == ["booklet.jpg"]
        assert payload["local_inventory_complete"] is True
        assert events.count("queue_recheck") == 1, "the stored folder is re-resolved off the response"
        assert "wait_context" not in events, "re-resolving adds no wait to the open"
        assert payload["local_inventory_pending"] is False, "an unchanged answer never flashes Checking"
        assert not payload["local_inventory_error"]
        assert payload["local_listing_version"] == "1766400000000000"
    else:
        assert payload["local_inventory_pending"] is True
        assert payload["local_inventory_complete"] is False
        assert "local_covers" not in payload
        assert "other_art" not in payload
        assert events.count("queue_context") == 1


def test_listing_version_answers_only_the_version_of_the_named_tracks_folder(app):
    asked = []
    inventory = SimpleNamespace(repository=SimpleNamespace(
        listing_version=lambda paths: asked.append(paths) or "1766400000000000",
    ))
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.local_cover_inventory = inventory

    def ask(body):
        status, _headers, answer = _run_asgi_request(
            asgi_app, "POST", "/utilities/cover-lookup/gallery/listing-version", json_body=body,
        )
        return status, _decode_json(answer)

    assert ask({"album": {"tracks": [{"path": "a.mp3"}, {"path": "b.mp3"}]}}) == (200, {"version": "1766400000000000"})
    assert asked == [{"a.mp3", "b.mp3"}]
    assert ask({"album": {"tracks": []}}) == ask({}) == (200, {"version": None})
    assert len(asked) == 1, "without tracks nothing is read"


def test_cover_gallery_waits_for_the_first_listing_of_an_unlisted_folder(app, monkeypatch, caplog):
    """Owner (2026-11-18): an album opened before its folder was listed showed "not listed yet", then asked again."""
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    root = Path(app.config["MUSIC_DIR"]) / "Artist" / "Unlisted Album"
    track = root / "song.mp3"
    listing = [{"path": str(root / "front.jpg"), "filename": "front.jpg", "is_squareish": True,
                "width": 600, "height": 600, "sha256": "b" * 64}]
    reads = []
    requested = []
    waits = []

    def get(_root):
        reads.append(_root)
        return {"available": True, "complete": True, "candidates": listing} if waits else None

    def wait_for_listing(folder, since, timeout):
        # The worker publishes while the request waits, then wakes it.
        assert 0 < timeout <= routes._UNLISTED_INVENTORY_WAIT_SECONDS
        waits.append(folder)
        return {"outcome": "woken", "waited_ms": 12}

    worker = SimpleNamespace(
        repository=SimpleNamespace(root_for_tracks=lambda paths: root, get=get),
        note_foreground_activity=lambda: None,
        request=requested.append,
        request_context=lambda paths: pytest.fail("a known folder needs no context request"),
        recheck_context=lambda paths: None,
        wait_for_listing=wait_for_listing,
        queue_depth=lambda: {"listings_opened": 0}, finished_ticket=lambda: 0,
    )
    monkeypatch.setattr(routes.AlbumCoverCandidateSnapshotRepository, "resolve_album_track_context",
                        lambda _self, **_kwargs: {"album_id": 42, "album_key": "artist::unlisted album", "track_paths": [str(track)]},
                        raising=False)
    monkeypatch.setattr(routes.AlbumCoverCandidateSnapshotRepository, "resolve_album_id_for_track_paths",
                        lambda _self, *, track_paths: 42)
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths", lambda *args: {})
    app.config["_LOCAL_COVER_INVENTORY"] = worker
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.local_cover_inventory = worker

    with caplog.at_level(logging.DEBUG, logger=routes.LOGGER.name):
        status, _, body = _run_asgi_request(
            asgi_app, "POST", "/utilities/cover-lookup/gallery",
            json_body={"album": {"album_id": 42, "name": "Unlisted Album", "tracks": []}},
        )

    assert status == 200
    # 6.5 (FTC-COVERS-019P): one passive DEBUG line per open says how each wait ended, without paths.
    [record] = [record for record in caplog.records if '"cover_lookup_local_inventory_wait"' in record.getMessage()]
    assert record.levelno == logging.DEBUG
    logged = json.loads(record.getMessage())
    assert logged["folder_known"] is True
    assert logged["queue_at_request"] == {"listings_opened": 0}
    assert logged["context_wait"] == "not_needed"
    assert logged["listing_wait"] == {"outcome": "woken", "waited_ms": 12}
    assert str(root) not in json.dumps(logged) and "Unlisted" not in json.dumps(logged)
    payload = _decode_json(body)
    assert payload["local_inventory_complete"] is True
    assert [item["filename"] for item in payload["local_covers"]] == ["front.jpg"]
    assert requested == [root]
    # Freeze guard (BI-05): the worker wakes the request; one read before the wait and one after, no polling.
    assert waits == [root]
    assert len(reads) == 2


def test_cover_gallery_answers_after_the_albums_queued_save_remote_finishes(app, monkeypatch):
    """FTC-COVERS-019: Save answers before its worker downloads, writes and selects the cover, and a save made
    from a fresh lookup is an internal task the page never polls. A lookup reopened at once read the album
    before that save and kept showing the earlier (Spotify) selection. The read now waits for the save."""
    from concurrent.futures import Future
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services import cover_lookup_runtime
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    root = Path(app.config["MUSIC_DIR"]) / "Artist" / "Saving Album"
    track = root / "song.mp3"
    save = Future()
    read_after_save = []

    def cover_state_entries(_self, paths):
        read_after_save.append(save.done())
        return {}

    worker = SimpleNamespace(
        repository=SimpleNamespace(
            root_for_tracks=lambda paths: root,
            get=lambda _root: {"available": True, "complete": True, "candidates": []},
        ),
        note_foreground_activity=lambda: None, request=lambda _root: None,
        request_context=lambda paths: None, recheck_context=lambda paths: None,
        queue_depth=lambda: {}, finished_ticket=lambda: 0,
    )
    monkeypatch.setattr(routes.AlbumCoverCandidateSnapshotRepository, "resolve_album_track_context",
                        lambda _self, **_kwargs: {"album_id": 43, "album_key": "artist::saving album", "track_paths": [str(track)]},
                        raising=False)
    monkeypatch.setattr(routes.AlbumCoverCandidateSnapshotRepository, "resolve_album_id_for_track_paths",
                        lambda _self, *, track_paths: 43)
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths", cover_state_entries)
    app.config["_LOCAL_COVER_INVENTORY"] = worker
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.local_cover_inventory = worker
    cover_lookup_runtime.track_album_cover_save(root, save)
    finish = Timer(0.3, save.set_result, args=(None,))
    finish.start()
    try:
        status, _, _body = _run_asgi_request(
            asgi_app, "POST", "/utilities/cover-lookup/gallery",
            json_body={"album": {"album_id": 43, "name": "Saving Album", "tracks": []}},
        )
    finally:
        finish.cancel()
        save.done() or save.set_result(None)

    assert status == 200
    assert read_after_save == [True], "the lookup read the album only after its queued save finished"
    assert cover_lookup_runtime.pending_album_cover_saves(root) == [], "a finished save is forgotten"


def test_a_wake_that_leaves_the_folder_unlisted_waits_again_until_the_original_deadline():
    """6.5: a wake ends one wait only. If the folder's own state still shows no listing (a newer change
    raced it), the request waits again for the worker's next finish, from a fresh count, within the
    original 1.5 s, instead of returning early with an empty listing."""
    import asyncio
    from music_app.routes import api_wave_d_asgi_routes as routes

    root = Path("C:/Music/Artist/Raced Album")
    listing = {"available": True, "complete": True, "candidates": [{"filename": "front.jpg"}]}
    reads, waits, tickets = [], [], iter(range(10, 20))

    def get(_root):
        reads.append(_root)
        return listing if len(waits) == 2 else None

    def wait_for_listing(folder, since, timeout):
        waits.append((since, timeout))
        return {"outcome": "woken"}

    worker = SimpleNamespace(
        repository=SimpleNamespace(get=get), queue_depth=lambda: {}, finished_ticket=lambda: next(tickets),
        recheck_context=lambda paths: None, request=lambda folder: None, wait_for_listing=wait_for_listing,
    )
    album_root, inventory = asyncio.run(routes._gallery_local_inventory(worker, root, {"C:/Music/Artist/Raced Album/01.mp3"}))

    assert inventory is listing
    assert [since for since, _timeout in waits] == [10, 11], "the second wait counts from a fresh ticket"
    assert waits[1][1] <= waits[0][1] <= routes._UNLISTED_INVENTORY_WAIT_SECONDS, "one deadline for both waits"
    assert len(reads) == 3, "one read before the first wait and one after each wake, no polling (BI-05)"


def test_an_open_answers_with_a_listing_stored_before_picture_signatures_and_queues_it_to_be_read_again():
    """Owner 2026-12-08: a folder listed before picture signatures existed still answers at once; the open
    only queues that one folder for the background worker, which signs its images."""
    import asyncio
    from music_app.routes import api_wave_d_asgi_routes as routes

    root = Path("C:/Music/Dragonland/Holy Wars")
    listing = {"available": True, "complete": True, "unsigned": True, "candidates": [{"filename": "cover.jpg"}]}
    queued, reads = [], []

    def get(folder):
        reads.append(folder)
        return listing

    worker = SimpleNamespace(
        repository=SimpleNamespace(get=get), queue_depth=lambda: {}, finished_ticket=lambda: 0,
        recheck_context=lambda paths: None, request=lambda folder: queued.append(("request", folder)),
        request_picture_signatures=lambda folder: queued.append(("sign", folder)),
    )
    album_root, inventory = asyncio.run(routes._gallery_local_inventory(worker, root, {f"{root}/01.mp3"}))

    assert inventory is listing and album_root == root
    assert queued == [("sign", root)], "only this folder is queued, and only to be signed"
    assert reads == [root], "one read; nothing waits for the signatures"


class _FatalFlaskBridge:
    def __init__(self, reason: str = "route must not use Flask bridge"):
        self._reason = reason

    @property
    def config(self):
        raise AssertionError(self._reason)

    @property
    def logger(self):
        raise AssertionError(self._reason)

    def app_context(self):
        raise AssertionError(self._reason)


def test_asgi_wave_d_routes_register_natively(asgi_app):
    route_paths = _collect_route_paths(asgi_app)
    for route_path in (
        "/utilities/cover-lookup/tasks",
        "/utilities/cover-lookup/tasks/clear-completed",
        "/utilities/cover-lookup/task/{task_id}/clear",
        "/utilities/cover-lookup/task/{task_id}/mark-action-taken",
        "/utilities/cover-lookup/gallery",
        "/utilities/cover-lookup/gallery/mark-seen",
        "/utilities/cover-lookup/check",
        "/utilities/cover-lookup/changes",
        "/utilities/cover-lookup/start",
        "/utilities/cover-lookup/task/{task_id}/cancel",
        "/utilities/cover-lookup/local-delete",
        "/utilities/cover-lookup/pasted-image-save",
        "/utilities/cover-lookup/add-remote",
        "/utilities/cover-lookup/remote-image",
        "/utilities/fetch-cover",
        "/utilities/fetch-covers-unsuccessful",
        "/utilities/cancel-cover-scan",
    ):
        assert route_path in route_paths


def _album_payload(track_path: Path) -> dict[str, object]:
    return {
        "name": "Test Album",
        "album_artist": "Test Artist",
        "year": 2001,
        "edition": "",
        "tracks": [{"path": str(track_path)}],
    }


def _seed_album_state(library_state: dict[str, object], track_path: Path) -> None:
    track = SimpleNamespace(
        path=str(track_path),
        title="Song",
        track_number=1,
        disc_number=1,
        disc_number_raw="1",
        artist="Test Artist",
        album="Test Album",
        album_artist="Test Artist",
        year="2001",
        release_date=None,
        edition="",
        album_rating=0,
        exception_type=None,
        duration_seconds=0,
        cover_path=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
    )
    album = SimpleNamespace(
        key="album-1",
        name="Test Album",
        album_artist="Test Artist",
        artists=["Test Artist"],
        cover_path=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year="2001",
        edition="",
        album_rating=0,
        total_duration_seconds=0,
        tracks=[track],
        is_compilation=False,
    )
    library_state["albums"] = [album]
    library_state["file_cache"] = {
        str(track_path): {
            "path": str(track_path),
            "album": "Test Album",
            "album_artist": "Test Artist",
            "artist": "Test Artist",
            "cover_path": None,
        }
    }


def _jpeg_bytes(color: tuple[int, int, int], *, size: tuple[int, int] = (12, 12)) -> bytes:
    image_module = importlib.import_module("music_app.services.covers").Image
    assert image_module is not None
    buffer = io.BytesIO()
    image_module.new("RGB", size, color).save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


def _jpeg_data_url(color: tuple[int, int, int], *, size: tuple[int, int] = (12, 12)) -> str:
    return f"data:image/jpeg;base64,{base64.b64encode(_jpeg_bytes(color, size=size)).decode('ascii')}"


def test_asgi_wave_d_router_exports_cover_endpoint_urls_and_methods(app):
    asgi_app = _make_wave_d_app(app)

    route_methods = _collect_route_methods(asgi_app)

    assert route_methods["/utilities/cover-lookup/tasks"] == {"GET"}
    assert route_methods["/utilities/cover-lookup/tasks/clear-completed"] == {"POST"}
    assert route_methods["/utilities/cover-lookup/task/{task_id}/clear"] == {"POST"}
    assert route_methods["/utilities/cover-lookup/task/{task_id}/mark-action-taken"] == {"POST"}
    assert route_methods["/utilities/cover-lookup/gallery"] == {"POST"}
    assert route_methods["/utilities/cover-lookup/gallery/mark-seen"] == {"POST"}
    assert route_methods["/utilities/cover-lookup/start"] == {"POST"}
    assert route_methods["/utilities/cover-lookup/task/{task_id}/cancel"] == {"POST"}
    assert route_methods["/utilities/cover-lookup/local-delete"] == {"POST"}
    assert route_methods["/utilities/cover-lookup/pasted-image-save"] == {"POST"}
    assert route_methods["/utilities/cover-lookup/add-remote"] == {"POST"}
    assert route_methods["/utilities/cover-lookup/remote-image"] == {"GET"}
    assert route_methods["/utilities/fetch-cover"] == {"POST"}
    assert route_methods["/utilities/fetch-covers-unsuccessful"] == {"POST"}
    assert route_methods["/utilities/cancel-cover-scan"] == {"POST"}


def test_asgi_cover_lookup_notification_counts_and_page_contract(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    page_calls = []
    monkeypatch.setattr(
        asgi_routes,
        "count_cover_lookup_task_notifications",
        lambda *, config: {
            "total_count": 528,
            "active_count": 2,
            "finished_count": 526,
            "membership_revision": "membership-v2",
        },
    )

    def fake_page(*, limit, cursor, active_only, config):
        page_calls.append((limit, cursor, active_only, config))
        if cursor == "bad-cursor":
            raise ValueError("invalid cover lookup notification cursor")
        return {
            "items": [{"id": "task-528"}],
            "next_cursor": "next-page",
            "counts": {
                "total_count": 528,
                "active_count": 2,
                "finished_count": 526,
                "membership_revision": "membership-v2",
            },
        }

    monkeypatch.setattr(asgi_routes, "load_cover_lookup_task_summary_page", fake_page)
    asgi_app = _make_wave_d_app(app)

    count_status, _count_headers, count_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/tasks/counts",
    )
    page_status, _page_headers, page_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/tasks",
        query={"limit": 75, "cursor": "page-1", "active_only": "true"},
    )
    invalid_status, _invalid_headers, invalid_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/tasks",
        query={"cursor": "bad-cursor"},
    )

    assert count_status == 200
    assert _decode_json(count_body) == {
        "ok": True,
        "total_count": 528,
        "active_count": 2,
        "finished_count": 526,
        "membership_revision": "membership-v2",
    }
    assert page_status == 200
    assert _decode_json(page_body) == {
        "ok": True,
        "tasks": [{"id": "task-528"}],
        "next_cursor": "next-page",
        "total_count": 528,
        "active_count": 2,
        "finished_count": 526,
        "membership_revision": "membership-v2",
    }
    assert page_calls[0][:3] == (50, "page-1", True)
    assert invalid_status == 400
    assert _decode_json(invalid_body) == {
        "ok": False,
        "error": "Invalid cover lookup notification cursor",
    }


def test_cover_lookup_notification_reads_use_threadpool_boundary(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    inside_threadpool = False
    threadpool_calls = []

    async def fake_run_in_threadpool(function, *args, **kwargs):
        nonlocal inside_threadpool
        threadpool_calls.append(function)
        inside_threadpool = True
        try:
            return function(*args, **kwargs)
        finally:
            inside_threadpool = False

    def fake_counts(*, config):
        assert inside_threadpool, "notification counts must not block the ASGI event loop"
        return {
            "total_count": 1,
            "active_count": 0,
            "finished_count": 1,
            "membership_revision": "membership-v1",
        }

    def fake_page(*, limit, cursor, active_only, config):
        assert inside_threadpool, "notification history must not block the ASGI event loop"
        return {
            "items": [{"id": "task-1"}],
            "next_cursor": None,
            "counts": {
                "total_count": 1,
                "active_count": 0,
                "finished_count": 1,
                "membership_revision": "membership-v1",
            },
        }

    def fake_unpaged(*, config):
        assert inside_threadpool, "legacy notification history must not block the ASGI event loop"
        return [{"id": "legacy-task"}]

    monkeypatch.setattr(asgi_routes, "run_in_threadpool", fake_run_in_threadpool)
    monkeypatch.setattr(asgi_routes, "count_cover_lookup_task_notifications", fake_counts)
    monkeypatch.setattr(asgi_routes, "load_cover_lookup_task_summary_page", fake_page)
    monkeypatch.setattr(asgi_routes, "list_cover_lookup_task_summaries", fake_unpaged)
    asgi_app = _make_wave_d_app(app)

    count_status, _count_headers, _count_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/tasks/counts",
    )
    page_status, _page_headers, _page_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/tasks",
        query={"limit": 50},
    )
    legacy_status, _legacy_headers, _legacy_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/tasks",
    )

    assert count_status == 200
    assert page_status == 200
    assert legacy_status == 200
    assert threadpool_calls == [
        asgi_routes.count_cover_lookup_task_notifications,
        asgi_routes.load_cover_lookup_task_summary_page,
        asgi_routes.list_cover_lookup_task_summaries,
    ]


def test_cover_lookup_active_poll_includes_bounded_mounted_terminal_task_ids(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    page_calls = []

    def fake_page(*, limit, cursor, active_only, task_ids, config):
        page_calls.append((limit, cursor, active_only, task_ids, config))
        return {
            "items": [
                {"id": "running", "status": "running"},
                {
                    "id": "mounted-terminal",
                    "status": "completed",
                    "notification_action_taken": True,
                },
            ],
            "next_cursor": None,
            "counts": {
                "total_count": 2,
                "active_count": 1,
                "finished_count": 1,
                "membership_revision": "membership-v1",
            },
        }

    monkeypatch.setattr(asgi_routes, "load_cover_lookup_task_summary_page", fake_page)
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/tasks",
        query={
            "limit": 50,
            "active_only": "true",
            "task_ids": "mounted-terminal,older-mounted-terminal",
        },
    )

    assert status == 200
    assert [task["id"] for task in _decode_json(body)["tasks"]] == [
        "running",
        "mounted-terminal",
    ]
    assert page_calls[0][2:4] == (
        True,
        ("mounted-terminal", "older-mounted-terminal"),
    )


def test_asgi_cover_lookup_notification_page_preserves_each_album_payload(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    items = [
        {
            "id": "angels-task",
            "album": "Ангелы",
            "album_payload": {
                "album_id": 41,
                "key": "black-obelisk::angels::2005",
                "cover_preview_url": "/cover?path=angels&v=one",
            },
        },
        {
            "id": "garip-task",
            "album": "Garip",
            "album_payload": {
                "album_id": 84,
                "key": "altin-gun::garip::2026",
                "cover_preview_url": "/cover?path=garip&v=two",
            },
        },
        {
            "id": "revelations-task",
            "album": "Revelations of Divine Love",
            "album_payload": {
                "album_id": 126,
                "key": "susanne-sundfor::revelations::2026",
                "cover_preview_url": "/cover?path=revelations&v=three",
            },
        },
    ]
    monkeypatch.setattr(
        asgi_routes,
        "load_cover_lookup_task_summary_page",
        lambda **_kwargs: {
            "items": items,
            "next_cursor": None,
            "counts": {
                "total_count": 3,
                "active_count": 0,
                "finished_count": 3,
                "membership_revision": "membership-v3",
            },
        },
    )

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "GET",
        "/utilities/cover-lookup/tasks",
        query={"limit": 50},
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["tasks"] == items
    assert [task["album_payload"]["album_id"] for task in payload["tasks"]] == [
        41,
        84,
        126,
    ]
    assert len({task["album_payload"]["cover_preview_url"] for task in payload["tasks"]}) == 3


@pytest.mark.parametrize("operation", ["clear", "mark-action-taken", "cancel"])
def test_asgi_stale_cover_notification_id_returns_only_not_found_and_preserves_other_tasks(app, operation):
    from music_app.services import cover_lookup_tasks

    reset_cover_lookup_runtime_state()
    track_path = (app.config["MUSIC_DIR"] / "Private Artist" / "Private Album" / "song.mp3").resolve()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    before = deepcopy(cover_lookup_tasks.cover_lookup_result(task_id))
    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        f"/utilities/cover-lookup/task/removed-notification/{operation}",
    )
    assert status == 404
    assert _decode_json(body) == {"ok": False, "error": "Lookup task not found"}
    assert cover_lookup_tasks.cover_lookup_result(task_id) == before


def test_asgi_cover_lookup_task_list_mark_clear_and_cancel(app):
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    reset_cover_lookup_runtime_state()
    completed_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    unreviewed_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    cancel_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    cover_lookup_tasks.update_cover_lookup_task(completed_id, status="completed")
    cover_lookup_tasks.update_cover_lookup_task(unreviewed_id, status="completed")

    asgi_app = _make_wave_d_app(app)
    list_status, _list_headers, list_body = _run_asgi_request(asgi_app, "GET", "/utilities/cover-lookup/tasks")
    mark_status, _mark_headers, mark_body = _run_asgi_request(
        asgi_app,
        "POST",
        f"/utilities/cover-lookup/task/{completed_id}/mark-action-taken",
        json_body={},
    )
    clear_status, _clear_headers, clear_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/tasks/clear-completed",
        json_body={},
    )
    cancel_status, _cancel_headers, cancel_body = _run_asgi_request(
        asgi_app,
        "POST",
        f"/utilities/cover-lookup/task/{cancel_id}/cancel",
    )

    assert list_status == 200
    assert {item["id"] for item in _decode_json(list_body)["tasks"]}.issuperset({completed_id, cancel_id})
    assert mark_status == 200
    assert _decode_json(mark_body)["task"]["notification_action_taken"] is True
    assert clear_status == 200
    assert _decode_json(clear_body)["removed_count"] == 1
    assert unreviewed_id in {item["id"] for item in _decode_json(clear_body)["tasks"]}
    assert cancel_status == 200
    canceled = _decode_json(cancel_body)["task"]
    assert canceled["id"] == cancel_id
    assert canceled["status"] == "canceled"
    assert canceled["cancel_requested"] is True


def test_asgi_cancel_of_a_finished_cover_search_answers_finished_and_leaves_it_as_it_ended(app):
    # FTC-COVERS-012 (hosted, 2026-12-16): a Cancel that reached a search after it ended answered ok and put
    # "Canceling..." on the finished task; the drawer then showed "No covers found" where Canceled was expected.
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    cover_lookup_tasks.update_cover_lookup_task(
        task_id, status="completed", progress=100, progress_label="Completed",
        message="No better results found on the Internet.", result_kind="no-results",
    )
    before = deepcopy(cover_lookup_tasks.cover_lookup_result(task_id))

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app), "POST", f"/utilities/cover-lookup/task/{task_id}/cancel",
    )

    assert status == 409
    answer = _decode_json(body)
    assert answer["ok"] is False
    assert answer["code"] == "cover_lookup_task_finished"
    assert answer["error"] == "This search had already finished."
    assert answer["task"]["id"] == task_id
    assert answer["task"]["status"] == "completed"
    assert answer["task"]["progress_label"] == "Completed"
    assert answer["task"]["cancel_requested"] is False
    assert cover_lookup_tasks.cover_lookup_result(task_id) == before


def test_asgi_cover_lookup_notification_routes_use_asgi_config_without_flask_bridge(app):
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    notifications_path = Path(app.config["DATA_DIR"]) / "cover_lookup_notifications.json"
    notifications_path.parent.mkdir(parents=True, exist_ok=True)
    notifications_path.write_text(
        '{"tasks":[{"id":"stale-file-task","status":"completed"}]}',
        encoding="utf-8",
    )
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        finished_at="2026-05-18T01:30:00+00:00",
        config=app.config,
    )
    reset_cover_lookup_runtime_state()
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge("notification routes must use ASGI config")

    list_status, _list_headers, list_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/tasks",
    )
    mark_status, _mark_headers, mark_body = _run_asgi_request(
        asgi_app,
        "POST",
        f"/utilities/cover-lookup/task/{task_id}/mark-action-taken",
        json_body={},
    )
    clear_status, _clear_headers, clear_body = _run_asgi_request(
        asgi_app,
        "POST",
        f"/utilities/cover-lookup/task/{task_id}/clear",
        json_body={},
    )

    assert list_status == 200
    assert [item["id"] for item in _decode_json(list_body)["tasks"]] == [task_id]
    assert mark_status == 200
    assert _decode_json(mark_body)["task"]["notification_action_taken"] is True
    assert clear_status == 200
    assert _decode_json(clear_body)["removed_count"] == 1
    assert app.config["_TEST_COVER_LOOKUP_NOTIFICATIONS"] == []
    assert notifications_path.read_text(encoding="utf-8") == (
        '{"tasks":[{"id":"stale-file-task","status":"completed"}]}'
    )


@pytest.mark.parametrize("ends_before_answer", [False, True])
def test_a_cover_chosen_while_its_search_runs_is_answered_as_kept_and_an_unknown_search_as_not_found(
    app, monkeypatch, ends_before_answer,
):
    """FTC-COVERS-037: the page sends the choice while the search runs; a 404 for a kept choice reads as a failure."""
    from music_app.services import cover_lookup_tasks

    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task({"album_artist": "Artist", "name": "Album"}, set())
    cover_lookup_tasks.update_cover_lookup_task(task_id, status="running", progress=10)
    asgi_app = _make_wave_d_app(app)
    read_stored = cover_lookup_tasks.load_cover_lookup_notifications

    def end_search_then_read(config):
        # The first step after the choice was kept: the search ends exactly here.
        cover_lookup_tasks.update_cover_lookup_task(task_id, status="completed", progress=100, result_kind="no-results")
        return read_stored(config)

    if ends_before_answer:
        monkeypatch.setattr(cover_lookup_tasks, "load_cover_lookup_notifications", end_search_then_read)
    try:
        kept, _headers, body = _run_asgi_request(
            asgi_app, "POST", f"/utilities/cover-lookup/task/{task_id}/mark-action-taken", json_body={})
        unknown, _headers, _body = _run_asgi_request(
            asgi_app, "POST", "/utilities/cover-lookup/task/no-such-search/mark-action-taken", json_body={})
        ended = cover_lookup_tasks.cover_lookup_result(task_id)
    finally:
        reset_cover_lookup_runtime_state()
    assert (kept, unknown) == (200, 404)
    assert _decode_json(body)["task"]["status"] == "running"
    assert ended["status"] == ("completed" if ends_before_answer else "running")
    assert ended["notification_action_taken"] is True


@pytest.mark.parametrize("stale_local", [False, True])
def test_cover_lookup_start_returns_remote_execution_without_local_worker(app, monkeypatch, stale_local):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    remote = {
        "id": "shared-notification", "status": "running", "search_generation": "current-run",
        "artist": "Artist", "album": "Album", "track_paths": [str(track_path)],
        "progress": 17, "progress_label": "Searching Apple Music", "notification_action_taken": False,
        "created_at": "2026-11-02T12:00:00+00:00", "started_at": "2026-11-02T12:00:00+00:00",
    }
    cover_lookup_tasks.reset_cover_lookup_runtime_state()
    if stale_local:
        cover_lookup_tasks._COVER_LOOKUP_TASKS[remote["id"]] = {
            **remote, "search_generation": "old-run", "status": "failed", "progress": 100,
            "progress_label": "Failed", "notification_action_taken": True,
            "started_at": "2026-10-01T12:00:00+00:00",
        }
    monkeypatch.setitem(app.config, "ALBUM_HAVEN_APP_DATABASE_URL", "postgresql://unit.invalid/owned")
    monkeypatch.setattr(cover_lookup_tasks, "load_cover_lookup_notification",
                        lambda _config, task_id: dict(remote) if task_id == remote["id"] else None)
    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_task", lambda *_args, **_kwargs: remote["id"])
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *_args, **_kwargs: None)
    try:
        status, _headers, body = _run_asgi_request(
            _make_wave_d_app(app), "POST", "/utilities/cover-lookup/start",
            json_body={"album": _album_payload(track_path)},
        )
        assert status == 200
        task = _decode_json(body)["task"]
        for key in ("id", "status", "search_generation", "progress", "progress_label", "started_at", "notification_action_taken"):
            assert task[key] == remote[key]
        assert remote["id"] not in cover_lookup_tasks._COVER_LOOKUP_FUTURES
        if not stale_local:
            assert cover_lookup_tasks.cover_lookup_result(remote["id"]) == {}
    finally:
        cover_lookup_tasks.reset_cover_lookup_runtime_state()


def test_cover_lookup_start_reports_finishing_worker_without_creating_a_task(app, monkeypatch):
    import json
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = Path(app.config["MUSIC_DIR"]) / "Artist" / "Album" / "song.mp3"
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    def finishing(*_args, **_kwargs):
        raise asgi_routes.CoverLookupFinishingError("Previous cover search is still finishing. Try again shortly.")

    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_task", finishing)
    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app), "POST", "/utilities/cover-lookup/start",
        json_body={"album": _album_payload(track_path)},
    )
    assert status == 409
    assert json.loads(body)["error"] == "Previous cover search is still finishing. Try again shortly."


@pytest.mark.parametrize("compact_album", [False, True])
def test_asgi_cover_lookup_gallery_validation_and_start_queue(app, monkeypatch, compact_album):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths",
        lambda _self, _paths: {},
    )
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    (track_path.parent / "cover.jpg").write_bytes(b"cover")
    start_album = _album_payload(track_path)
    if compact_album:
        start_album = {**start_album, "album_id": 42, "tracks": []}
        monkeypatch.setattr(
            asgi_routes.AlbumCoverCandidateSnapshotRepository,
            "resolve_album_track_context",
            lambda _self, **_kwargs: {
                "album_id": 42, "album_key": "artist::album", "track_paths": [str(track_path)],
            },
            raising=False,
        )
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository, "build_album_detail_payload_by_id",
        lambda *_args, **_kwargs: pytest.fail("search admission must not build full album details"),
    )
    queued_calls: list[dict[str, object]] = []
    logged_events: list[dict[str, object]] = []

    def fake_queue_cover_lookup_task(album, requested_track_paths, manual_urls, **kwargs):
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        queued_calls.append(
            {
                "requested_track_paths": requested_track_paths,
                "manual_urls": manual_urls,
                "config": kwargs.get("config"),
                "logger": kwargs.get("logger"),
                "user_agent": kwargs.get("user_agent"),
            }
        )
        task_id, _cancel_event = cover_lookup_tasks.create_cover_lookup_task(
            album,
            requested_track_paths,
            manual_urls,
        )
        return task_id

    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_task", fake_queue_cover_lookup_task)
    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        lambda *_args, **_kwargs: pytest.fail("search-only lookup must not mutate cover ownership"),
    )

    def fake_log_app_event(config, logger, message, **kwargs):
        logged_events.append(
            {
                "config": config,
                "logger": logger,
                "message": message,
                "level": kwargs.get("level"),
            }
        )

    monkeypatch.setattr(asgi_routes, "log_app_event", fake_log_app_event)
    reset_cover_lookup_runtime_state()
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    invalid_status, _invalid_headers, invalid_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": "nope"},
    )
    start_status, _start_headers, start_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/start",
        json_body={
            "album": start_album,
            "manual_urls": [" https://covers.example/one.jpg ", "", None],
        },
    )
    gallery_status, _gallery_headers, gallery_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": _album_payload(track_path)},
    )
    assert invalid_status == 400
    assert _decode_json(invalid_body) == {"ok": False, "error": "Invalid album payload"}
    assert start_status == 200
    payload = _decode_json(start_body)
    assert payload["ok"] is True
    assert payload["task"]["status"] == "pending"
    assert payload["task"]["job_contract"]["job_kind"] == "candidate_lookup"
    assert payload["task"]["job_contract"]["provider_groups"] == [
        "music_services",
        "manual_urls",
        "bandcamp",
        "cover_art_archive",
        "discogs",
        "artist_website_fallback",
    ]
    assert payload["task"]["manual_urls"] == ["https://covers.example/one.jpg"]
    assert "gallery" not in payload
    assert gallery_status == 200
    gallery_payload = _decode_json(gallery_body)
    assert gallery_payload["ok"] is True
    assert "album_root" not in gallery_payload
    assert gallery_payload["task"] is None
    assert queued_calls == [
        {
            "requested_track_paths": {str(track_path)},
            "manual_urls": ["https://covers.example/one.jpg"],
            "config": app.config,
            "logger": asgi_app.state.logger if hasattr(asgi_app.state, "logger") else asgi_routes.LOGGER,
            "user_agent": app.config["MUSICBRAINZ_USER_AGENT"],
        }
    ]
    assert logged_events == [
        {
            "config": app.config,
            "logger": asgi_app.state.logger,
            "message": "Cover lookup task queued",
            "level": "info",
        }
    ]


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_asgi_cover_lookup_local_cover_actions_update_asgi_state_without_flask_bridge(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cache as cache_module
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    # The delete re-reads the album's Problematic Files detail by its track paths; this album has none.
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_problematic_album_payload_by_track_paths",
                        lambda _self, _track_paths: None)

    revision_loads: list[int] = []
    snapshot_saves: list[int | None] = []

    class FakeScanCacheAdapter:
        def load_cover_mutation_revision(self):
            revision_loads.append(0)
            return 0

        def load_snapshot(self, _root_identity):
            return (
                {
                    path: dict(entry)
                    for path, entry in app.library_state["file_cache"].items()
                },
                0.0,
                {},
                0.0,
                None,
            )

        def save_snapshot(
            self,
            _file_cache,
            _root_identity,
            _last_scan,
            *,
            expected_cover_mutation_revision=None,
            **_kwargs,
        ):
            snapshot_saves.append(expected_cover_mutation_revision)

    class CompletedFuture:
        def exception(self):
            return None

        def add_done_callback(self, callback):
            callback(self)

    class InlineExecutor:
        def submit(self, callback, *args, **kwargs):
            callback(*args, **kwargs)
            return CompletedFuture()

    fake_adapter = FakeScanCacheAdapter()
    monkeypatch.setattr(
        cache_module,
        "_select_runtime_scan_cache_adapter",
        lambda _config: fake_adapter,
    )
    monkeypatch.setattr(cache_module, "_CACHE_WRITE_EXECUTOR", InlineExecutor())

    monkeypatch.setattr("music_app.services.problematic_albums.load_ignored_repair_keys", lambda _config: set())
    monkeypatch.setattr("music_app.services.problematic_albums.load_separate_release_keys", lambda _config: set())
    persisted_origins: list[tuple[str, str | None]] = []

    def persist_user_cover(_track_paths, cover_path, **kwargs):
        persisted_origins.append(
            (str(cover_path) if cover_path else "", kwargs.get("cover_selection_origin"))
        )
        _writer_commits(kwargs)
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", persist_user_cover)
    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    selected_image = track_path.parent / "selected.jpg"
    selected_image.write_bytes(_jpeg_bytes((40, 180, 220)))
    fallback_image = track_path.parent / "fallback.jpg"
    fallback_image.write_bytes(_jpeg_bytes((220, 160, 30)))
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    select_status, _select_headers, select_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )
    selected_cover_path = str(selected_image)  # owner 2026-12-06: selected in place

    assert select_status == 200
    select_payload = _decode_json(select_body)
    assert select_payload["selected_cover_path"] == selected_cover_path
    assert "gallery" not in select_payload
    assert asgi_app.state.library_state["file_cache"][str(track_path)]["cover_path"] == selected_cover_path

    delete_status, _delete_headers, delete_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(track_path), "source_path": selected_cover_path},
    )

    assert delete_status == 200
    delete_payload = _decode_json(delete_body)
    next_cover_path = asgi_app.state.library_state["file_cache"][str(track_path)]["cover_path"]
    assert next_cover_path
    assert next_cover_path != selected_cover_path
    assert delete_payload["gallery"]["active_cover_path"] == next_cover_path

    from music_app.services import library_browse_postgres

    hydrated_entry = dict(asgi_app.state.library_state["file_cache"][str(track_path)])
    hydrated_entry["title"] = "Song"
    hydrated_album = _album_payload(track_path)

    class FakePostgresLibraryBrowseRepository:
        def __init__(self, selected_config):
            assert selected_config is app.config

        def build_album_payloads_by_track_paths(self, track_paths):
            assert track_paths == {str(track_path)}
            return [hydrated_album]

        def build_track_file_entries_by_paths(self, track_paths):
            assert track_paths == {str(track_path)}
            return {str(track_path): hydrated_entry}

    monkeypatch.setattr(
        library_browse_postgres,
        "PostgresLibraryBrowseRepository",
        FakePostgresLibraryBrowseRepository,
    )
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://fixture"
    asgi_app.state.library_state["file_cache"] = {}
    asgi_app.state.library_state["albums"] = []

    pasted_status, _pasted_headers, pasted_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/pasted-image-save",
        json_body={"album": _album_payload(track_path), "data_url": _jpeg_data_url((20, 40, 220))},
    )

    assert pasted_status == 200
    pasted_payload = _decode_json(pasted_body)
    pasted_cover_path = str(track_path.parent / "cover.jpg")
    assert pasted_payload["selected_cover_path"] == pasted_cover_path
    pasted_revision = pasted_payload["cover_revision"]
    assert pasted_revision
    assert "gallery" not in pasted_payload
    assert pasted_payload["updated_album"]["cover_revision"] == pasted_revision
    # The selected album is answered request-locally; only inventory owners
    # publish into the shared state.
    assert asgi_app.state.library_state["file_cache"] == {}
    assert asgi_app.state.library_state["albums"] == []
    assert revision_loads == []
    assert snapshot_saves == []
    assert persisted_origins == [
        (selected_cover_path, "user"),
        (next_cover_path, "user"),
        (pasted_cover_path, "user"),
    ]


def test_asgi_cover_lookup_gallery_labels_a_renamed_notification_with_its_current_album(app, monkeypatch):
    """FTC-COVERS-044: a saved card whose album was renamed answers its first gallery request with the current name."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Current Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    saved_album = {"id": 2147483646, "key": "artist::saved name", "name": "Saved Name", "album_artist": "Artist", "year": 2026}
    reset_cover_lookup_runtime_state()
    task_id, _cancel = cover_lookup_tasks.create_cover_lookup_task(saved_album, {str(track_path)})
    current = {"album_id": 41, "album_key": "artist::current album", "name": "Current Album",
               "album_artist": "Artist", "year": 2001}
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths", lambda _self, _paths: {})
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_album_payloads_by_track_paths",
                        lambda _self, _paths: [{"key": "artist::current album", "name": "Current Album",
                                                "tracks": [{"path": str(track_path)}]}])

    class SnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_track_context(self, *, album_id, album_key):
            assert album_id == 41
            return {"album_id": 41, "album_key": "artist::current album", "track_paths": [str(track_path)]}

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            return None

    class LineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, *, album_id, album_key, track_paths):
            assert (album_id, album_key, track_paths) == (41, "artist::current album", {str(track_path)})
            return {"status": "current", "album": current, "choices": []}

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", SnapshotRepository)
    monkeypatch.setattr(asgi_routes, "AlbumIdentityLineageRepository", LineageRepository)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app), "POST", "/utilities/cover-lookup/gallery",
        json_body={"album": saved_album, "task_id": task_id},
    )

    assert status == 200, body
    album = _decode_json(body)["album"]
    assert (album["album_id"], album["key"], album["name"], album["year"]) == (41, "artist::current album", "Current Album", 2001)

def test_asgi_cover_lookup_gallery_rehydrates_compact_notification_album(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    hydrated_album_ids = []

    def build_album_detail(*_args, **_kwargs):
        raise AssertionError("Cover Lookup must not build the global album-detail projection")

    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "build_album_detail_payload_by_id",
        build_album_detail,
    )
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "build_cover_state_entries_by_paths",
        lambda _self, _paths: {},
    )
    snapshot_reads = []

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_track_context(self, *, album_id, album_key):
            hydrated_album_ids.append(album_id)
            assert album_key is None or album_key == "test artist::test album"
            return {
                "album_id": 41,
                "album_key": "test artist::test album",
                "track_paths": [str(track_path)],
            }

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            snapshot_reads.append(album_id)
            return None

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={
            "album": {
                "id": 41,
                "name": "Test Album",
                "album_artist": "Test Artist",
                "year": 2001,
                "edition": "",
            }
        },
    )

    assert status == 200
    assert "album_root" not in _decode_json(body)

    key_status, _key_headers, key_body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={
            "album": {
                "key": "test artist::test album",
                "name": "Test Album",
                "album_artist": "Test Artist",
                "year": 2001,
                "edition": "",
            }
        },
    )

    assert key_status == 200
    assert "album_root" not in _decode_json(key_body)
    assert hydrated_album_ids == [41, None]
    assert snapshot_reads == [41, 41]


def test_asgi_cover_lookup_gallery_reads_postgres_off_the_event_loop(app, monkeypatch):
    """Owner 2026-11-21: Cover Look Up loaded very slowly after a cover save.

    The save leaves background projection work on Postgres; a gallery read that waits for the
    database on the event loop stalls every other request of the open (and the whole app) with it.
    """
    import threading

    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "build_cover_state_entries_by_paths",
        lambda _self, _paths: {},
    )
    event_loop_thread = threading.get_ident()
    database_threads: dict[str, int] = {}

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            database_threads["album identity"] = threading.get_ident()
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            database_threads["candidate snapshot"] = threading.get_ident()
            return None

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)

    status, _headers, _body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": {**_album_payload(track_path), "id": 41}},
    )

    assert status == 200
    assert set(database_threads) == {"album identity", "candidate snapshot"}
    assert [name for name, thread in database_threads.items() if thread == event_loop_thread] == []


@pytest.mark.parametrize("snapshot_matches_task", [True, False])
@pytest.mark.parametrize("separate_execution_generation", [True, False])
def test_asgi_cover_lookup_gallery_uses_only_matching_snapshot_for_exact_notification_album(
    app,
    monkeypatch,
    snapshot_matches_task,
    separate_execution_generation,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    album = {**_album_payload(track_path), "id": 41, "album_id": 41}

    cover_lookup_tasks.reset_cover_lookup_runtime_state()
    task_id, _cancel_event = cover_lookup_tasks.create_cover_lookup_task(
        album,
        {str(track_path)},
    )
    from uuid import UUID

    generation = "current-execution" if separate_execution_generation else str(UUID(task_id))
    from types import SimpleNamespace

    monkeypatch.setitem(app.config, "_LOCAL_COVER_INVENTORY", SimpleNamespace(
        repository=SimpleNamespace(root_for_tracks=lambda paths: track_path.parent),
    ))
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[],
        search_generation=generation if separate_execution_generation else "",
    )

    candidate = {
        "id": "current-caa-cover",
        "source": "cover_art_archive",
        "source_label": "Cover Art Archive",
        "lookup_group": "cover_art_archive",
        "url": "https://coverartarchive.org/release/current/front",
        "thumbnail_url": "https://coverartarchive.org/release/current/front-250",
    }

    class SnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_track_context(self, *, album_id, album_key):
            assert album_id == 41
            assert album_key in {None, "test artist::test album"}
            return {
                "album_id": 41,
                "album_key": "test artist::test album",
                "track_paths": [str(track_path)],
            }

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            assert album_id == 41
            return {
                "album_id": 41,
                "search_generation": generation if snapshot_matches_task else "other-generation",
                "search_kind": "automatic",
                "status": "completed",
                "revision": 1,
                "candidates": [candidate],
                "best_candidate_id": candidate["id"],
            }

    class LineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, *, album_id, album_key, track_paths):
            assert album_id == 41
            assert album_key in {None, "test artist::test album"}
            assert track_paths == {str(track_path)}
            return {
                "status": "resolved",
                "album": {
                    "album_id": 41,
                    "album_key": "test artist::test album",
                    "name": "Current Album", "album_artist": "Current Artist", "year": 2026,
                },
                "choices": [],
            }

    monkeypatch.setattr(
        asgi_routes,
        "AlbumCoverCandidateSnapshotRepository",
        SnapshotRepository,
    )
    monkeypatch.setattr(asgi_routes, "AlbumIdentityLineageRepository", LineageRepository)
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "build_cover_state_entries_by_paths",
        lambda _self, _paths: {},
    )

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": album, "task_id": task_id},
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["album"]["name"] == "Current Album"
    assert payload["album"]["album_artist"] == "Current Artist"
    assert payload["album"]["year"] == 2026
    assert payload["album"]["preview_only"] is True
    assert payload["task"]["id"] == task_id
    # The modal keeps its own album; the task's stored album and paths would only slow the opening.
    assert "album_payload" not in payload["task"]
    assert "track_paths" not in payload["task"]
    snapshot_candidates = (payload.get("candidate_snapshot") or {}).get("candidates", [])
    if snapshot_matches_task:
        assert snapshot_candidates == [candidate]
    else:
        assert candidate not in snapshot_candidates


def test_asgi_cover_lookup_gallery_checks_a_notification_split_while_resolving_its_album(app, monkeypatch):
    # Opening from a notification waits for this answer (UI-5), so the split check must not queue behind the
    # album resolution: both start together.
    import threading

    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    album_dir = app.config["MUSIC_DIR"] / "Artist" / "Album"
    album_dir.mkdir(parents=True, exist_ok=True)
    track_paths = []
    for name in ("one.mp3", "two.mp3"):
        path = (album_dir / name).resolve()
        path.write_bytes(b"track")
        track_paths.append(str(path))
    album = {
        "name": "Test Album", "album_artist": "Test Artist", "year": 2001, "edition": "",
        "tracks": [{"path": path} for path in track_paths], "id": 41, "album_id": 41,
    }
    cover_lookup_tasks.reset_cover_lookup_runtime_state()
    task_id, _cancel_event = cover_lookup_tasks.create_cover_lookup_task(album, set(track_paths))
    cover_lookup_tasks.update_cover_lookup_task(task_id, status="completed", possible_matches=[])
    from types import SimpleNamespace

    monkeypatch.setitem(app.config, "_LOCAL_COVER_INVENTORY", SimpleNamespace(
        repository=SimpleNamespace(root_for_tracks=lambda paths: album_dir),
    ))
    split_check_started = threading.Event()
    overlapped = []

    def build_album_payloads_by_track_paths(_self, paths):
        split_check_started.set()
        assert set(paths) == set(track_paths)
        return [{**album, "album_id": 41}]

    class SnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_track_context(self, *, album_id, album_key):
            overlapped.append(split_check_started.wait(timeout=2))
            return {"album_id": 41, "album_key": "test artist::test album", "track_paths": track_paths}

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            return None

    class LineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, *, album_id, album_key, track_paths):
            overlapped.append(split_check_started.wait(timeout=2))
            return {
                "status": "resolved",
                "album": {"album_id": 41, "album_key": "test artist::test album",
                          "name": "Test Album", "album_artist": "Test Artist", "year": 2001},
                "choices": [],
            }

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", SnapshotRepository)
    monkeypatch.setattr(asgi_routes, "AlbumIdentityLineageRepository", LineageRepository)
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_album_payloads_by_track_paths",
                        build_album_payloads_by_track_paths)
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths",
                        lambda _self, _paths: {})

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": album, "task_id": task_id},
    )

    assert status == 200, _decode_json(body)
    assert _decode_json(body)["task"]["id"] == task_id
    assert overlapped and overlapped[0] is True, overlapped


def test_asgi_cover_lookup_gallery_keeps_persisted_task_scope_out_of_any_superset(
    app, monkeypatch
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    track_path = (
        app.config["MUSIC_DIR"] / "Яруга" / "Я хочу умереть в лесу" / "01.flac"
    ).resolve()
    unrelated_path = (
        app.config["MUSIC_DIR"] / "Unrelated" / "Unknown Album" / "99.flac"
    ).resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    reset_cover_lookup_runtime_state()
    task_id, _cancel_event = cover_lookup_tasks.create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
    )
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[
            {
                "id": "yaruga-caa-cover",
                "source": "cover_art_archive",
                "url": "https://coverartarchive.org/release/yaruga/front",
                "thumbnail_url": "https://coverartarchive.org/release/yaruga/front-250",
            }
        ],
    )

    class FakeSnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 417655

        def resolve_album_track_context(self, *, album_id, album_key):
            assert album_id == 417655
            assert album_key in {None, "legacy catch-all::"}
            return {
                "album_id": 417655,
                "album_key": "legacy catch-all::",
                "track_paths": [str(track_path), str(unrelated_path)],
            }

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            raise AssertionError(
                "A task-scoped lookup must not read a superset album snapshot"
            )

    def build_cover_state_entries(_self, track_paths):
        assert track_paths == {str(track_path)}
        return {}

    monkeypatch.setattr(
        asgi_routes,
        "AlbumCoverCandidateSnapshotRepository",
        FakeSnapshotRepository,
    )
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "build_cover_state_entries_by_paths",
        build_cover_state_entries,
    )

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={
            "album": {
                "name": "Я хочу умереть в лесу",
                "album_artist": "Яруга",
                "year": 2021,
            },
            "task_id": task_id,
        },
    )

    payload = _decode_json(body)
    assert status == 200, payload
    assert "album_root" not in payload
    assert payload["task"]["possible_matches"][0]["id"] == "yaruga-caa-cover"


def test_asgi_cover_lookup_save_remote_rehydrates_compact_notification_album(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    hydrated_album_ids: list[int] = []
    queued_calls: list[tuple[object, ...]] = []

    def build_album_detail(*_args, **_kwargs):
        raise AssertionError("Cover Lookup must not build the global album-detail projection")

    class FakeSnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_track_context(self, *, album_id, album_key):
            hydrated_album_ids.append(album_id)
            assert album_key is None
            return {
                "album_id": 41,
                "album_key": "test artist::test album",
                "track_paths": [str(track_path)],
            }

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "build_album_detail_payload_by_id",
        build_album_detail,
    )
    monkeypatch.setattr(
        asgi_routes,
        "AlbumCoverCandidateSnapshotRepository",
        FakeSnapshotRepository,
    )
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **_kwargs: queued_calls.append(args),
    )
    monkeypatch.setattr(
        asgi_routes,
        "AlbumIdentityLineageRepository",
        lambda _config: SimpleNamespace(resolve=lambda **_kwargs: {"status": "unresolved", "album": None, "choices": []}),
    )
    reset_cover_lookup_runtime_state()
    task_id, _cancel = cover_lookup_tasks.create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
    )
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[{
            "id": "candidate-1",
            "art_kind": "cover",
            "url": "https://images.example/cover.jpg",
            "source": "manual",
            "source_label": "Manual URL",
        }],
    )

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={
            "album": {
                "id": 41,
                "name": "Test Album",
                "album_artist": "Test Artist",
                "year": 2001,
                "edition": "",
            },
            "task_id": task_id,
            "candidate_id": "candidate-1",
        },
    )

    assert status == 200, _decode_json(body)
    assert hydrated_album_ids == [41]
    assert queued_calls[0][2] == {str(track_path)}


def test_asgi_cover_lookup_save_remote_scopes_persisted_unknown_album_notification(
    app,
    monkeypatch,
    caplog,
):
    caplog.set_level("INFO", logger="music_app.routes.api_wave_d_asgi_routes")
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    album_root = (app.config["MUSIC_DIR"] / "Unknown Artist" / "Unknown Album").resolve()
    task_track = album_root / "01.flac"
    unrelated_track = album_root / "99.flac"
    album_root.mkdir(parents=True, exist_ok=True)
    task_track.write_bytes(b"task track")
    unrelated_track.write_bytes(b"unrelated track")
    task_id = "bcfeb05cdbaf494db4473d62216817ba"
    persisted_task = {
        "id": task_id,
        "status": "completed",
        "album_payload": {
            "id": 419738,
            "album_id": 419738,
            "key": "yaruga::vaiga::2020",
            "name": "Vaiga",
            "album_artist": "Yaruga",
            "year": 2020,
            "tracks": [{"path": str(task_track)}],
        },
        "track_paths": [str(task_track)],
        "possible_matches": [
            {
                "id": "yaruga-cover",
                "art_kind": "cover",
                "url": "https://images.example/yaruga.jpg",
                "source": "manual",
                "source_label": "Manual URL",
            }
        ],
    }
    queued_calls: list[tuple[object, ...]] = []

    class FakeSnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(task_track)}
            return 417655

    cover_lookup_tasks.reset_cover_lookup_runtime_state()
    monkeypatch.setattr(
        asgi_routes,
        "load_cover_lookup_notification",
        lambda _config, requested_task_id: (
            persisted_task if requested_task_id == task_id else None
        ),
    )
    monkeypatch.setattr(
        asgi_routes,
        "AlbumCoverCandidateSnapshotRepository",
        FakeSnapshotRepository,
    )
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **_kwargs: queued_calls.append(args),
    )

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={
            "album": {
                "id": 417655,
                "album_id": 417655,
                "key": "unknown artist::",
                "name": "Unknown Album",
                "album_artist": "Unknown Artist",
                "tracks": [
                    {"path": str(task_track)},
                    {"path": str(unrelated_track)},
                ],
            },
            "task_id": task_id,
            "candidate_id": "yaruga-cover",
        },
    )

    assert status == 200, _decode_json(body)
    # One line names where an accepted save's time went, without the album or a path.
    [line] = [message for message in caplog.messages if message.startswith("Cover save accepted ")]
    timings = json.loads(line.removeprefix("Cover save accepted "))
    assert set(timings) == {"elapsed_ms", "phase_ms"}
    assert {"read", "order.rest", "task.rest", "queue.rest"} <= set(timings["phase_ms"])
    assert sum(timings["phase_ms"].values()) <= timings["elapsed_ms"] + 0.1
    assert "Vaiga" not in line and "Unknown" not in line
    assert queued_calls[0][2] == {str(task_track)}
    restored_task = cover_lookup_tasks.cover_lookup_result(task_id)
    assert restored_task["album_payload"]["name"] == "Vaiga"
    assert restored_task["possible_matches"][0]["id"] == "yaruga-cover"


@pytest.mark.parametrize("include_local", [True, False])
def test_asgi_cover_lookup_gallery_reads_saved_snapshot_without_task_or_provider_search(
    app,
    monkeypatch,
    include_local,
):
    from music_app.services import cover_state
    if not include_local:
        monkeypatch.setattr(cover_state, "iter_local_cover_candidates",
                            lambda *_args, **_kwargs: pytest.fail("progress polling must not scan local art"))
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths",
        lambda _self, _paths: {},
    )
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    album = {**_album_payload(track_path), "album_id": 41}
    from threading import get_ident
    event_loop_thread = get_ident()
    repository_calls: list[dict[str, object]] = []
    candidate = {
        "id": "candidate-1",
        "url": "https://images.example/cover.jpg",
        "source": "discogs",
        "source_label": "Discogs",
    }

    class FakeRepository:
        def __init__(self, selected_config):
            assert selected_config is app.config

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            assert get_ident() != event_loop_thread, "saved candidates must not block the ASGI event loop"
            repository_calls.append({"album_id": album_id})
            return {
                "album_id": album_id,
                "search_kind": "automatic",
                "status": "running",
                "revision": 6,
                "candidates": [candidate],
                "best_candidate_id": "candidate-1",
                "automatic_improvement_revision": 2,
                "seen_automatic_improvement_revision": 1,
            }

    monkeypatch.setattr(
        asgi_routes,
        "AlbumCoverCandidateSnapshotRepository",
        FakeRepository,
        raising=False,
    )
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_task",
        lambda *_args, **_kwargs: pytest.fail("opening saved candidates must not start provider search"),
    )
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": album, "include_local": include_local},
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["local_inventory_complete"] is include_local
    assert ("local_covers" in payload) is include_local
    assert payload["task"] is None
    assert payload["candidate_snapshot"] == {
        "candidates": [candidate],
        "search_kind": "automatic",
        "status": "running",
        "revision": 6,
        "best_candidate_id": "candidate-1",
        "automatic_improvement_revision": 2,
        "seen_automatic_improvement_revision": 1,
        "unseen_automatic_improvement": True,
        "diagnostic": None,
    }
    assert repository_calls == [{"album_id": 41}]


def test_asgi_cover_lookup_gallery_opens_the_current_album_for_a_card_id_a_save_retired(app, monkeypatch):
    """Owner (2026-12-09): after a partial tag save re-keyed ДДТ "Ремиксы", Cover Look Up showed "Album identity
    does not match the resolved track inventory" and no local art. The card's tracks are the current album's."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths", lambda _self, _paths: {})
    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    snapshot_reads: list[int] = []

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def current_album_key_replacing(self, *, stale_album_id, album_id):
            assert (stale_album_id, album_id) == (17, 41)
            return "artist::album"

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            snapshot_reads.append(album_id)
            return None

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)
    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": {**_album_payload(track_path), "id": 17, "album_id": 17, "key": "artist::album::year::2000"}},
    )

    assert status == 200
    payload = _decode_json(body)
    assert (payload["album"]["id"], payload["album"]["album_id"], payload["album"]["key"]) == (41, 41, "artist::album")
    assert snapshot_reads == [41]


def test_asgi_cover_lookup_gallery_opens_an_album_shown_from_the_device_copy(app, monkeypatch):
    """A page opened from the copy kept on the device names each track by that copy's token, which no file
    answers to: Cover Look Up said "Album identity does not match the resolved track inventory". The album the
    page names by id is opened with its own tracks, and the answer carries them for the page's later requests."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths", lambda _self, _paths: {})
    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    asked: list[object] = []

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_track_context(self, *, album_id, album_key):
            asked.append((album_id, album_key))
            return {"album_id": album_id, "album_key": "artist::album", "library_id": 2 if album_id == 77 else 1,
                    "track_paths": [str(track_path)]} if album_id in (41, 77) else None

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return 41 if track_paths == {str(track_path)} else None

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            return None

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)
    kept = {**_album_payload(track_path), "tracks": [{"path": "offline:13"}]}

    def opened(album):
        return _run_asgi_request(_make_wave_d_app(app), "POST", "/utilities/cover-lookup/gallery", json_body={"album": album})

    status, _headers, body = opened({**kept, "id": 41, "album_id": 41})
    assert status == 200, _decode_json(body)
    assert _decode_json(body)["album"]["tracks"] == [{"path": str(track_path)}]
    assert asked == [(41, None)]
    # An album the library no longer has, and a page that names none, are refused as before.
    assert opened({**kept, "id": 99, "album_id": 99})[0] != 200
    assert opened(kept)[0] != 200
    # Nor an album of another library, nor one that has other tracks by now than the kept page shows.
    assert opened({**kept, "id": 77, "album_id": 77})[0] != 200
    assert opened({**kept, "id": 41, "album_id": 41, "tracks": [{"path": "offline:13"}, {"path": "offline:14"}]})[0] != 200
    # Tracks named by their files are never looked up by the album's number.
    asked.clear()
    assert opened({**_album_payload(track_path), "id": 41, "album_id": 41})[0] == 200
    assert asked == []


@pytest.mark.parametrize(
    ("route_path", "extra_payload"),
    [
        ("/utilities/cover-lookup/gallery", {}),
        ("/utilities/cover-lookup/gallery/mark-seen", {}),
        (
            "/utilities/cover-lookup/save-remote",
            {
                "snapshot_generation": "saved-generation",
                "candidate_id": "candidate-1",
            },
        ),
    ],
)
@pytest.mark.parametrize("resolved_album_id", [41, None], ids=["another-album", "removed-album"])
def test_asgi_cover_snapshot_routes_reject_client_album_id_from_another_album(
    app,
    monkeypatch,
    route_path,
    extra_payload,
    resolved_album_id,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist A" / "Album A" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    calls: list[str] = []

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return resolved_album_id

        def current_album_key_replacing(self, *, stale_album_id, album_id):
            # Album 99 still holds its own current tracks: it is another album, not one a save retired.
            assert (stale_album_id, album_id) == (99, resolved_album_id)
            return None

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            calls.append(f"read:{album_id}")
            pytest.fail("mismatched client album ID must not read either snapshot")

        def mark_seen(self, *, album_id):
            calls.append(f"mark:{album_id}")
            pytest.fail("mismatched client album ID must not mutate either snapshot")

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *_args, **_kwargs: pytest.fail("mismatched album must not queue a save"),
    )
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        route_path,
        json_body={
            "album": {**_album_payload(track_path), "album_id": 99},
            **extra_payload,
        },
    )

    assert status == 409
    assert _decode_json(body) == {
        "ok": False,
        "error": "Album identity does not match the resolved track inventory",
    }
    assert calls == []


@pytest.mark.parametrize(
    ("route_path", "extra_payload"),
    [
        ("/utilities/cover-lookup/gallery", {}),
        (
            "/utilities/cover-lookup/save-remote",
            {"candidate_id": "task-b-candidate"},
        ),
    ],
)
def test_asgi_cover_routes_reject_lookup_task_from_another_album(
    app,
    monkeypatch,
    route_path,
    extra_payload,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_a = (app.config["MUSIC_DIR"] / "Artist A" / "Album A" / "one.mp3").resolve()
    track_b = (app.config["MUSIC_DIR"] / "Artist B" / "Album B" / "one.mp3").resolve()
    for track_path in (track_a, track_b):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
    reset_cover_lookup_runtime_state()
    task_id, _cancel = cover_lookup_tasks.create_cover_lookup_task(
        {**_album_payload(track_b), "album_id": 42},
        {str(track_b)},
    )
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        possible_matches=[{
            "id": "task-b-candidate",
            "art_kind": "cover",
            "url": "https://images.example/b.jpg",
        }],
    )
    snapshot_calls: list[int] = []

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return 41 if track_paths == {str(track_a)} else 42

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            snapshot_calls.append(album_id)
            return None

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *_args, **_kwargs: pytest.fail("cross-album task must not queue a save"),
    )
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        route_path,
        json_body={
            "album": {
                **_album_payload(track_a),
                "album_id": 41,
                "identity_resolution": "album_split_choice",
            },
            "task_id": task_id,
            **extra_payload,
        },
    )

    assert status == 409
    assert _decode_json(body) == {
        "ok": False,
        "error": "Lookup task does not belong to this album",
    }
    assert snapshot_calls == []


def test_asgi_cover_lookup_gallery_offers_split_choice_before_the_split_is_recorded(
    app,
    monkeypatch,
):
    """UI-5 (owner, 11-10): opened from its notification right after the split, the old album still read as current
    with all the task's tracks; the release chooser must still open first."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    first_track = (app.config["MUSIC_DIR"] / "Artist" / "Old Album" / "one.mp3").resolve()
    second_track = (app.config["MUSIC_DIR"] / "Artist" / "Old Album" / "two.mp3").resolve()
    for track_path in (first_track, second_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
    old_album = {
        **_album_payload(first_track),
        "album_id": 40,
        "name": "Old Album",
        "tracks": [{"path": str(first_track)}, {"path": str(second_track)}],
    }
    reset_cover_lookup_runtime_state()
    task_id, _cancel = cover_lookup_tasks.create_cover_lookup_task(
        old_album,
        {str(first_track), str(second_track)},
    )
    current_releases = [
        {
            "key": "artist::first release",
            "album_artist": "Artist",
            "name": "First Release",
            "year": 2001,
            "edition": "Expanded",
            "tracks": [{"path": str(first_track)}],
        },
        {
            "key": "artist::second release",
            "album_artist": "Artist",
            "name": "Second Release",
            "year": 2002,
            "tracks": [{"path": str(second_track)}],
        },
    ]

    class SnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            if track_paths == {str(first_track), str(second_track)}:
                return 40
            if track_paths == {str(first_track)}:
                return 41
            if track_paths == {str(second_track)}:
                return 42
            raise AssertionError(track_paths)

        def resolve_album_ids_for_track_path_sets(self, track_path_sets):
            return [self.resolve_album_id_for_track_paths(track_paths=paths) for paths in track_path_sets]

    class BrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, track_paths):
            assert track_paths == {str(first_track), str(second_track)}
            return current_releases

    class LineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, *, album_id, album_key, track_paths):
            assert album_id == 40
            assert track_paths == {str(first_track), str(second_track)}
            return {"status": "current", "album": {"album_id": 40, "album_key": "artist::old album"}, "choices": []}

    monkeypatch.setattr(
        asgi_routes,
        "AlbumCoverCandidateSnapshotRepository",
        SnapshotRepository,
    )
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", BrowseRepository)
    monkeypatch.setattr(asgi_routes, "AlbumIdentityLineageRepository", LineageRepository)

    async def serialize_gallery(*_args, **_kwargs):
        return {"ok": True, "local_covers": [], "other_art": []}

    monkeypatch.setattr(asgi_routes, "_serialize_cover_gallery_from_asgi", serialize_gallery)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": old_album, "task_id": task_id},
    )

    assert status == 409
    assert _decode_json(body) == {
        "ok": False,
        "error": "This album was split—choose the current release",
        "resolution_kind": "album_split",
        "current_releases": [
            {
                "album_id": 41,
                "identity_resolution": "album_split_choice",
                "key": "artist::first release",
                "album_artist": "Artist",
                "name": "First Release",
                "year": 2001,
                "edition": "Expanded",
                "track_count": 1,
            },
            {
                "album_id": 42,
                "identity_resolution": "album_split_choice",
                "key": "artist::second release",
                "album_artist": "Artist",
                "name": "Second Release",
                "year": 2002,
                "edition": "",
                "track_count": 1,
            },
        ],
    }
    assert [release["album_id"] for release in _decode_json(body)["current_releases"]] == [41, 42]


def test_asgi_cover_lookup_gallery_splits_a_card_listed_without_tracks_by_its_own_tracks(app, monkeypatch):
    """Owner (BUGFIX-05 case 1, 2026-11-18): the card's album (key only, listed without tracks) was split, keeping
    its key on one half. Opening the card offers the chooser, never that half's lookup."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    first_track = (app.config["MUSIC_DIR"] / "ДДТ" / "Ремиксы" / "01.mp3").resolve()
    second_track = (app.config["MUSIC_DIR"] / "ДДТ" / "Ремиксы" / "04.mp3").resolve()
    for track_path in (first_track, second_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
    reset_cover_lookup_runtime_state()
    task_id, _cancel = cover_lookup_tasks.create_cover_lookup_task(
        {**_album_payload(first_track), "name": "Ремиксы", "album_artist": "ДДТ",
         "tracks": [{"path": str(first_track)}, {"path": str(second_track)}]},
        {str(first_track), str(second_track)},
    )
    listed_card_album = {"key": "ддт::ремиксы", "album_artist": "ДДТ", "name": "Ремиксы", "year": 2000}
    halves = [
        {"key": "ддт::ремиксы", "album_artist": "ДДТ", "name": "Ремиксы", "year": 2000, "tracks": [{"path": str(first_track)}]},
        {"key": "ддт::ремиксы2", "album_artist": "ДДТ", "name": "Ремиксы2", "year": 2000, "tracks": [{"path": str(second_track)}]},
    ]

    class SnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return {frozenset({str(first_track)}): 41, frozenset({str(second_track)}): 42}.get(frozenset(track_paths), 41)

        def resolve_album_ids_for_track_path_sets(self, track_path_sets):
            return [self.resolve_album_id_for_track_paths(track_paths=paths) for paths in track_path_sets]

        def resolve_album_track_context(self, *, album_id, album_key):
            return {"album_id": 41, "album_key": "ддт::ремиксы", "track_paths": [str(first_track)]}

    class BrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, track_paths):
            return halves

    class LineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, *, album_id, album_key, track_paths):
            assert track_paths == {str(first_track), str(second_track)}
            return {"status": "split", "album": None, "choices": [
                {"album_id": 41, "album_key": "ддт::ремиксы", "name": "Ремиксы", "album_artist": "ДДТ", "year": 2000, "track_count": 1},
                {"album_id": 42, "album_key": "ддт::ремиксы2", "name": "Ремиксы2", "album_artist": "ДДТ", "year": 2000, "track_count": 1}]}

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", SnapshotRepository)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", BrowseRepository)
    monkeypatch.setattr(asgi_routes, "AlbumIdentityLineageRepository", LineageRepository)
    # As on sandbox2, the half that kept the key resolves to a real album folder.
    monkeypatch.setattr(asgi_routes, "_resolve_album_or_distributed_context", lambda _config, _album: object())

    async def serialize_gallery(*_args, **_kwargs):
        raise AssertionError("a split card must not open one half's lookup")

    monkeypatch.setattr(asgi_routes, "_serialize_cover_gallery_from_asgi", serialize_gallery)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app), "POST", "/utilities/cover-lookup/gallery",
        json_body={"album": listed_card_album, "task_id": task_id},
    )

    payload = _decode_json(body)
    assert status == 409, payload
    assert payload["resolution_kind"] == "album_split"
    assert [release["name"] for release in payload["current_releases"]] == ["Ремиксы", "Ремиксы2"]


def test_asgi_cover_lookup_gallery_returns_safe_current_release_choices_for_split_album(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    first_track = (app.config["MUSIC_DIR"] / "Artist" / "Old Album" / "one.mp3").resolve()
    second_track = (app.config["MUSIC_DIR"] / "Artist" / "Old Album" / "two.mp3").resolve()
    for track_path in (first_track, second_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
    old_album = {
        **_album_payload(first_track),
        "album_id": 40,
        "name": "Old Album",
        "tracks": [{"path": str(first_track)}, {"path": str(second_track)}],
    }
    reset_cover_lookup_runtime_state()
    task_id, _cancel = cover_lookup_tasks.create_cover_lookup_task(
        old_album,
        {str(first_track), str(second_track)},
    )
    current_releases = [
        {
            "key": "artist::first release",
            "album_artist": "Artist",
            "name": "First Release",
            "year": 2001,
            "edition": "Expanded",
            "tracks": [{"path": str(first_track)}],
        },
        {
            "key": "artist::second release",
            "album_artist": "Artist",
            "name": "Second Release",
            "year": 2002,
            "tracks": [{"path": str(second_track)}],
        },
    ]

    class SnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            if track_paths == {str(first_track), str(second_track)}:
                return None
            if track_paths == {str(first_track)}:
                return 41
            if track_paths == {str(second_track)}:
                return 42
            raise AssertionError(track_paths)

        def resolve_album_ids_for_track_path_sets(self, track_path_sets):
            # One connection for every split choice, never one per album.
            return [self.resolve_album_id_for_track_paths(track_paths=paths) for paths in track_path_sets]

    class BrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, track_paths):
            assert track_paths == {str(first_track), str(second_track)}
            return current_releases

    class LineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, *, album_id, album_key, track_paths):
            assert album_id == 40
            assert album_key is None
            assert track_paths == {str(first_track), str(second_track)}
            return {"status": "split", "album": None, "choices": []}

    monkeypatch.setattr(
        asgi_routes,
        "AlbumCoverCandidateSnapshotRepository",
        SnapshotRepository,
    )
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", BrowseRepository)
    monkeypatch.setattr(asgi_routes, "AlbumIdentityLineageRepository", LineageRepository)

    async def serialize_gallery(*_args, **_kwargs):
        return {"ok": True, "local_covers": [], "other_art": []}

    monkeypatch.setattr(asgi_routes, "_serialize_cover_gallery_from_asgi", serialize_gallery)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": old_album, "task_id": task_id},
    )

    assert status == 409
    assert _decode_json(body) == {
        "ok": False,
        "error": "This album was split—choose the current release",
        "resolution_kind": "album_split",
        "current_releases": [
            {
                "album_id": 41,
                "identity_resolution": "album_split_choice",
                "key": "artist::first release",
                "album_artist": "Artist",
                "name": "First Release",
                "year": 2001,
                "edition": "Expanded",
                "track_count": 1,
            },
            {
                "album_id": 42,
                "identity_resolution": "album_split_choice",
                "key": "artist::second release",
                "album_artist": "Artist",
                "name": "Second Release",
                "year": 2002,
                "edition": "",
                "track_count": 1,
            },
        ],
    }
    assert "path" not in body.decode("utf-8").casefold()

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={
            "album": {
                **current_releases[1],
                "album_id": 42,
                "identity_resolution": "album_split_choice",
            },
            "task_id": task_id,
        },
    )

    assert status == 200
    assert _decode_json(body)["ok"] is True


def test_asgi_cover_lookup_gallery_split_choice_ignores_a_task_track_the_library_dropped(app, monkeypatch):
    """Owner (2026-12-11): a split saved only part of the album; the library then dropped the missing file the
    save left unsaved. The task still lists that track. The notification offers the chooser for the releases
    that exist, and choosing one opens Cover Look Up for that release, never 409 "does not belong"."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    album_dir = app.config["MUSIC_DIR"] / "ДДТ" / "Ремиксы"
    kept_track, moved_track, dropped_track = (
        (album_dir / name).resolve() for name in ("01.mp3", "04.mp3", "03.mp3")
    )
    for track_path in (kept_track, moved_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
    old_album = {
        **_album_payload(kept_track),
        "album_id": 40,
        "name": "Ремиксы",
        "album_artist": "ДДТ",
        "tracks": [{"path": str(path)} for path in (kept_track, moved_track, dropped_track)],
    }
    reset_cover_lookup_runtime_state()
    task_id, _cancel = cover_lookup_tasks.create_cover_lookup_task(
        old_album,
        {str(kept_track), str(moved_track), str(dropped_track)},
    )
    current_releases = [
        {"key": "ддт::ремиксы", "album_artist": "ДДТ", "name": "Ремиксы", "year": 2000,
         "tracks": [{"path": str(kept_track)}]},
        {"key": "ддт::ремиксы2", "album_artist": "ДДТ", "name": "Ремиксы2", "year": 2000,
         "tracks": [{"path": str(moved_track)}]},
    ]
    ids_by_paths = {frozenset({str(kept_track)}): 40, frozenset({str(moved_track)}): 42}

    class SnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return ids_by_paths.get(frozenset(track_paths))

        def resolve_album_ids_for_track_path_sets(self, track_path_sets):
            return [self.resolve_album_id_for_track_paths(track_paths=paths) for paths in track_path_sets]

    class BrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, track_paths):
            # The library no longer has the dropped track, so no album lists it.
            return current_releases

    class LineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, *, album_id, album_key, track_paths):
            return {"status": "unresolved", "album": None, "choices": []}

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", SnapshotRepository)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", BrowseRepository)
    monkeypatch.setattr(asgi_routes, "AlbumIdentityLineageRepository", LineageRepository)

    async def serialize_gallery(*_args, **_kwargs):
        return {"ok": True, "local_covers": [], "other_art": []}

    monkeypatch.setattr(asgi_routes, "_serialize_cover_gallery_from_asgi", serialize_gallery)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app), "POST", "/utilities/cover-lookup/gallery",
        json_body={"album": old_album, "task_id": task_id},
    )
    payload = _decode_json(body)
    assert status == 409, payload
    assert payload["resolution_kind"] == "album_split"
    assert [(release["album_id"], release["name"]) for release in payload["current_releases"]] == [
        (40, "Ремиксы"), (42, "Ремиксы2"),
    ]

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app), "POST", "/utilities/cover-lookup/gallery",
        json_body={
            "album": {**current_releases[1], "album_id": 42, "identity_resolution": "album_split_choice"},
            "task_id": task_id,
        },
    )
    payload = _decode_json(body)
    assert status == 200, payload
    assert payload["ok"] is True


def test_asgi_cover_lookup_gallery_names_a_page_known_release_by_its_current_identity(app, monkeypatch):
    """Owner (2026-12-11, Sandbox1): the chooser the page showed from its own split offers Ремиксы2 as the page
    built it (key ддт::ремиксы2, no id). Its Cover Look Up answers with the album's current id and key, so the
    header's album link opens Album Details of Ремиксы2 instead of a 404."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    album_dir = app.config["MUSIC_DIR"] / "ДДТ" / "Ремиксы"
    kept_track, moved_track = ((album_dir / name).resolve() for name in ("01.mp3", "04.mp3"))
    for track_path in (kept_track, moved_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
    reset_cover_lookup_runtime_state()
    task_id, _cancel = cover_lookup_tasks.create_cover_lookup_task(
        {**_album_payload(kept_track), "album_id": 40, "name": "Ремиксы", "album_artist": "ДДТ",
         "tracks": [{"path": str(kept_track)}, {"path": str(moved_track)}]},
        {str(kept_track), str(moved_track)},
    )
    page_release = {
        "key": "ддт::ремиксы2", "album_artist": "ДДТ", "name": "Ремиксы2", "year": 2000,
        "identity_resolution": "album_split_choice", "tracks": [{"path": str(moved_track)}],
    }
    releases = [
        {"key": "ддт::ремиксы::year::2000", "album_artist": "ДДТ", "name": "Ремиксы", "year": 2000,
         "tracks": [{"path": str(kept_track)}]},
        {"key": "ддт::ремиксы2::year::2000", "album_artist": "ДДТ", "name": "Ремиксы2", "year": 2000,
         "tracks": [{"path": str(moved_track)}]},
    ]
    ids_by_paths = {frozenset({str(kept_track)}): 40, frozenset({str(moved_track)}): 42}

    class SnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return ids_by_paths.get(frozenset(track_paths))

        def resolve_album_ids_for_track_path_sets(self, track_path_sets):
            return [self.resolve_album_id_for_track_paths(track_paths=paths) for paths in track_path_sets]

        def resolve_album_track_context(self, *, album_id, album_key):
            assert (album_id, album_key) == (42, None)
            return {"album_id": 42, "album_key": "ддт::ремиксы2::year::2000", "track_paths": [str(moved_track)]}

        def get_for_album_context(self, **_kwargs):
            return None

    class BrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, track_paths):
            return releases

    class LineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, *, album_id, album_key, track_paths):
            return {"status": "unresolved", "album": None, "choices": []}

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", SnapshotRepository)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", BrowseRepository)
    monkeypatch.setattr(asgi_routes, "AlbumIdentityLineageRepository", LineageRepository)

    async def serialize_gallery(*_args, **_kwargs):
        return {"ok": True, "local_covers": [], "other_art": []}

    monkeypatch.setattr(asgi_routes, "_serialize_cover_gallery_from_asgi", serialize_gallery)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app), "POST", "/utilities/cover-lookup/gallery",
        json_body={"album": page_release, "task_id": task_id},
    )
    payload = _decode_json(body)
    assert status == 200, payload
    assert {key: payload["album"].get(key) for key in ("album_id", "key", "name")} == {
        "album_id": 42, "key": "ддт::ремиксы2::year::2000", "name": "Ремиксы2",
    }


@pytest.mark.parametrize("task_status", ["pending", "completed"])
@pytest.mark.parametrize("chosen_album_id", [40, 42])
def test_asgi_cover_lookup_gallery_binds_the_notification_to_the_chosen_split_release(
    app, monkeypatch, chosen_album_id, task_status,
):
    """Owner (2026-12-11, Sandbox1): a release chosen in the split chooser owns the notification for good, the one
    that kept the album's id (Ремиксы) as much as the new one (Ремиксы2). The task then names that release and its
    tracks, so reopening the notification on any page opens that release's lookup, never the chooser."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    album_dir = app.config["MUSIC_DIR"] / "ДДТ" / "Ремиксы"
    kept_track, moved_track = ((album_dir / name).resolve() for name in ("01.mp3", "04.mp3"))
    for track_path in (kept_track, moved_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
    reset_cover_lookup_runtime_state()
    original = {**_album_payload(kept_track), "album_id": 40, "key": "ддт::ремиксы::year::2000", "name": "Ремиксы",
                "album_artist": "ДДТ", "year": 2000, "tracks": [{"path": str(kept_track)}, {"path": str(moved_track)}]}
    task_id, _cancel = cover_lookup_tasks.create_cover_lookup_task(original, {str(kept_track), str(moved_track)})
    cover_lookup_tasks.update_cover_lookup_task(task_id, config=app.config, status=task_status)
    releases = {
        40: {"album_id": 40, "key": "ддт::ремиксы::year::2000", "album_artist": "ДДТ", "name": "Ремиксы",
             "year": 2000, "tracks": [{"path": str(kept_track)}]},
        42: {"album_id": 42, "key": "ддт::ремиксы2::year::2000", "album_artist": "ДДТ", "name": "Ремиксы2",
             "year": 2000, "tracks": [{"path": str(moved_track)}]},
    }
    ids_by_paths = {frozenset({str(kept_track)}): 40, frozenset({str(moved_track)}): 42}

    class SnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return ids_by_paths.get(frozenset(track_paths))

        def resolve_album_ids_for_track_path_sets(self, track_path_sets):
            return [self.resolve_album_id_for_track_paths(track_paths=paths) for paths in track_path_sets]

        def get_for_album_context(self, **_kwargs):
            return None

    class BrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, track_paths):
            return [release for release in releases.values() if {item["path"] for item in release["tracks"]} & track_paths]

    class LineageRepository:
        def __init__(self, _config):
            pass

        def resolve(self, *, album_id, album_key, track_paths):
            return {"status": "unresolved", "album": None, "choices": []}

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", SnapshotRepository)
    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", BrowseRepository)
    monkeypatch.setattr(asgi_routes, "AlbumIdentityLineageRepository", LineageRepository)

    async def serialize_gallery(*_args, **_kwargs):
        return {"ok": True, "local_covers": [], "other_art": []}

    monkeypatch.setattr(asgi_routes, "_serialize_cover_gallery_from_asgi", serialize_gallery)
    gallery = lambda album: _run_asgi_request(  # noqa: E731
        _make_wave_d_app(app), "POST", "/utilities/cover-lookup/gallery", json_body={"album": album, "task_id": task_id},
    )

    status, _headers, body = gallery(original)
    assert (status, _decode_json(body)["resolution_kind"]) == (409, "album_split")
    chosen = releases[chosen_album_id]
    # The page's own record of the release that kept the album's id still lists every pre-split track.
    page_record = {**chosen, "tracks": original["tracks"]} if chosen_album_id == 40 else chosen
    status, _headers, body = gallery({**page_record, "identity_resolution": "album_split_choice"})
    assert status == 200, _decode_json(body)

    task = cover_lookup_tasks.read_cover_lookup_task(task_id, config=app.config)
    assert (task["album"], task["track_paths"]) == (chosen["name"], [chosen["tracks"][0]["path"]])
    # A fresh page reads the stored notification, also while the lookup still runs.
    stored = cover_lookup_tasks.load_cover_lookup_notification(dict(app.config), task_id)
    assert stored is not None and stored["status"] == task_status
    assert (stored["album"], stored["album_payload"]["album_id"]) == (chosen["name"], chosen_album_id)
    # Reopened from the notification on a fresh page: the task's own album, and no chooser.
    status, _headers, body = gallery(stored["album_payload"])
    payload = _decode_json(body)
    assert status == 200, payload
    assert (payload["album"]["album_id"], payload["album"]["name"]) == (chosen_album_id, chosen["name"])


@pytest.mark.parametrize(
    ("repository_result", "repository_error", "expected_diagnostic"),
    [
        (
            {
                "search_kind": "manual",
                "status": "completed",
                "revision": 3,
                "candidates": {"invalid": "object"},
            },
            None,
            "malformed_candidate_snapshot",
        ),
        (None, RuntimeError("database unavailable"), "candidate_snapshot_read_failed"),
    ],
)
def test_asgi_cover_lookup_gallery_fails_closed_without_searching_on_snapshot_error(
    app,
    monkeypatch,
    repository_result,
    repository_error,
    expected_diagnostic,
):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths",
        lambda _self, _paths: {},
    )
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            assert album_id == 41
            if repository_error is not None:
                raise repository_error
            return repository_result

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository, raising=False)
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_task",
        lambda *_args, **_kwargs: pytest.fail("snapshot read failure must not start provider search"),
    )
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": {**_album_payload(track_path), "album_id": 41}},
    )

    assert status == 200
    snapshot = _decode_json(body)["candidate_snapshot"]
    assert snapshot["candidates"] == []
    assert snapshot["diagnostic"] == expected_diagnostic
    assert snapshot["unseen_automatic_improvement"] is False


def test_asgi_cover_lookup_mark_seen_is_album_scoped_and_returns_refreshed_snapshot(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    calls: list[int] = []

    class FakeRepository:
        def __init__(self, selected_config):
            assert selected_config is app.config

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def mark_seen(self, *, album_id):
            calls.append(album_id)
            return {
                "album_id": album_id,
                "search_kind": "automatic",
                "status": "completed",
                "revision": 8,
                "candidates": [],
                "best_candidate_id": None,
                "automatic_improvement_revision": 4,
                "seen_automatic_improvement_revision": 4,
            }

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository, raising=False)
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/gallery/mark-seen",
        json_body={"album": {**_album_payload(track_path), "album_id": 41}},
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["ok"] is True
    assert payload["candidate_snapshot"]["unseen_automatic_improvement"] is False
    assert payload["candidate_snapshot"]["seen_automatic_improvement_revision"] == 4
    assert calls == [41]


def test_asgi_cover_check_asks_for_one_album_and_says_why_it_is_refused(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    asked, answers = [], [True, False]

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository, raising=False)
    monkeypatch.setattr(asgi_routes, "ask_for_cover_check", lambda _config, album_id: asked.append(album_id) or answers.pop(0))
    asgi_app = _make_wave_d_app(app)

    def ask():
        status, _headers, body = _run_asgi_request(
            asgi_app, "POST", "/utilities/cover-lookup/check", json_body={"album": {**_album_payload(track_path), "album_id": 41}})
        return status, _decode_json(body)

    assert ask() == (200, {"ok": True})
    status, body = ask()
    assert status == 409 and "you chose no cover" in body["error"] and asked == [41, 41]


def _as_actor(asgi_app, **changed):
    """The fixture's owner with these fields changed, as every request's actor."""
    from dataclasses import replace

    actor = replace(asgi_app.state.current_actor_resolver.resolve(None), **changed)

    @asgi_app.middleware("http")
    async def signed_in(request, call_next):
        request.state.current_actor = actor
        return await call_next(request)

    return asgi_app


def test_asgi_cover_changes_are_listed_a_page_at_a_time_for_the_current_library_and_tell_no_path(app, monkeypatch):
    from music_app.services import cover_changes
    from music_app.services.current_actor import LibraryRelationship
    from music_app.services.private_route_boundary import private_action_for_route

    asked = []
    row = {"id": 12, "album_id": 3, "album_key": "amberline/amber cedar", "artist_name": "Amberline", "album_title": "Amber Cedar",
           "year": 1993, "kind": "own_from_release", "reason": "Replaced with this album's own cover.",
           "changed_at": "2026-01-01T10:00:00+00:00", "undo_until": "2026-01-08T10:00:00+00:00", "can_undo": True,
           "ended_at": None, "ended_as": None, "width": 1400, "height": 1400}

    def page(_config, library_id, *, before=None, limit=50):
        asked.append((library_id, before, limit))
        return {"changes": [row], "next_before": 12 if before is None else None}

    def read(asgi_app, **query):
        status, _headers, body = _run_asgi_request(asgi_app, "GET", path, query=query)
        return status, _decode_json(body)

    monkeypatch.setattr(cover_changes, "applied_cover_changes", page)
    path = "/utilities/cover-lookup/changes"
    assert private_action_for_route("GET", path) == "library.problems.read"
    owner = _make_wave_d_app(app)

    assert read(owner) == (200, {"changes": [row], "next_before": 12})
    assert read(owner, before=12, limit=100) == (200, {"changes": [row], "next_before": None})
    assert asked == [(1, None, 50), (1, 12, 100)] and not any("path" in name for name in row)
    # A page is at most 100 rows, and starts before a row that can exist.
    for query in ({"limit": 0}, {"limit": 101}, {"before": 0}):
        assert read(owner, **query) == (400, {"detail": "Invalid page."})
    assert read(owner, before="first")[0] == 422 and len(asked) == 2
    # The library is the one the session is in: a request cannot name another.
    assert read(owner, library_id=2)[0] == 200 and asked.pop() == (1, None, 50)
    in_another = _as_actor(_make_wave_d_app(app), current_library_id=2,
                           library_relationships=(LibraryRelationship(1, "owner", True), LibraryRelationship(2, "owner", True)))
    assert read(in_another)[0] == 200 and asked.pop() == (2, None, 50)
    # Only the library's owner reads the list, as the Edits Queue's own lists.
    member = _as_actor(_make_wave_d_app(app), library_relationships=(LibraryRelationship(1, "member", False),))
    elsewhere = _as_actor(_make_wave_d_app(app), current_library_id=2)
    for refused in (member, elsewhere):
        status, body = read(refused)
        assert status == 403 and "changes" not in body
    assert len(asked) == 2

    def unavailable(*_values, **_page):
        raise RuntimeError("private detail")
    monkeypatch.setattr(cover_changes, "applied_cover_changes", unavailable)
    status, body = read(owner)
    assert status == 503 and "private" not in json.dumps(body)


def test_asgi_cover_check_on_a_database_that_needs_an_update_says_so_and_asks_nothing(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    def never(*_args, **_kwargs):
        raise AssertionError("the database is not asked")

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", never, raising=False)
    monkeypatch.setattr(asgi_routes, "ask_for_cover_check", never)
    asgi_app = _make_wave_d_app(app)
    # What the worker's start found once and kept.
    asgi_app.state.cover_check_needs_migration = "0720_look_again_at_anothers_cover_after_a_release_change.sql"

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/check", json_body={"album": {**_album_payload(track_path), "album_id": 41}})

    # The button is not offered there either; elsewhere the album's own state decides.
    told = {"state": "not_checked", "can_check": True}
    request = SimpleNamespace(app=asgi_app)
    assert asgi_routes._as_this_server_checks(request, told) == {"state": "not_checked", "can_check": False}
    assert asgi_routes._as_this_server_checks(request, None) is None
    asgi_app.state.cover_check_needs_migration = None
    assert asgi_routes._as_this_server_checks(request, told) is told
    asgi_app.state.cover_check_needs_migration = "0720_look_again_at_anothers_cover_after_a_release_change.sql"
    # Readable, and without the migration's name: that is in the log for whoever runs the server.
    assert (status, _decode_json(body)) == (
        409, {"ok": False, "error": "Covers cannot be checked: this server's database needs an update."})


def test_asgi_cover_lookup_mark_seen_failure_keeps_unseen_improvement_active(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def mark_seen(self, *, album_id):
            assert album_id == 41
            raise RuntimeError("database unavailable")

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            assert album_id == 41
            return {
                "album_id": album_id,
                "search_kind": "automatic",
                "status": "completed",
                "revision": 8,
                "candidates": [],
                "best_candidate_id": None,
                "automatic_improvement_revision": 4,
                "seen_automatic_improvement_revision": 3,
            }

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository, raising=False)
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/gallery/mark-seen",
        json_body={"album": {**_album_payload(track_path), "album_id": 41}},
    )

    assert status == 503
    payload = _decode_json(body)
    assert payload["ok"] is False
    assert payload["candidate_snapshot"]["unseen_automatic_improvement"] is True
    assert payload["candidate_snapshot"]["diagnostic"] == "mark_seen_failed"


def test_asgi_local_cover_selection_response_and_runtime_preserve_explicit_authority(app, monkeypatch):
    from music_app.models.library import Album, Track
    from music_app.routes import api_cover_helpers, api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    selected_image = track_path.parent / "Front.jpg"
    selected_image.write_bytes(_jpeg_bytes((40, 180, 220), size=(4000, 4000)))
    _seed_album_state(app.library_state, track_path)
    app.library_state["albums"] = [Album(
        key="album-1", name="Test Album", album_artist="Test Artist",
        local_cover_width=1600, local_cover_height=1600,
        tracks=[Track(path=track_path, title="Song", album="Test Album", album_artist="Test Artist")],
    )]
    asgi_app = _make_wave_d_app(app)
    persisted = []
    def persist_selection(*_args, **kwargs):
        persisted.append(kwargs)
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}
    monkeypatch.setattr(api_cover_helpers, "persist_cover_selection_for_tracks_for_config", persist_selection)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        api_cover_helpers,
        "build_problematic_album_detail_payload",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cover selection must not build Problematic Files details")
        ),
    )
    monkeypatch.setattr(
        asgi_routes,
        "_serialize_cover_gallery_from_asgi",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("cover selection must not rebuild the gallery before acknowledgement")
        ),
    )
    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )
    assert status == 200
    response_payload = _decode_json(body)
    updated = response_payload["updated_album"]
    assert updated["cover_selection_origin"] == "user"
    assert updated["cover_selection_provenance"] == "explicit"
    assert (updated["local_cover_width"], updated["local_cover_height"]) == (4000, 4000)
    assert (persisted[0]["local_cover_width"], persisted[0]["local_cover_height"]) == (4000, 4000)
    assert app.library_state["albums"][0].cover_selection_origin == "user"
    assert app.library_state["albums"][0].cover_selection_provenance == "explicit"
    assert app.library_state["albums"][0].local_cover_width == 4000
    assert app.library_state["albums"][0].tracks[0].local_cover_width == 4000
    assert app.library_state["file_cache"][str(track_path)]["cover_selection_origin"] == "user"
    assert app.library_state["file_cache"][str(track_path)]["cover_selection_provenance"] == "explicit"
    assert app.library_state["file_cache"][str(track_path)]["local_cover_width"] == 4000
    assert response_payload["updated_problematic_album"] is None
    assert "gallery" not in response_payload


def test_asgi_local_cover_selection_persists_before_success_and_logs_safe_completion(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    selected_image = track_path.parent / "Front.jpg"
    selected_image.write_bytes(_jpeg_bytes((40, 180, 220)))
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        lambda *_args, **_kwargs: {"album_rows_updated": 1, "track_file_rows_updated": 1},
    )
    operations: list[str] = []
    logged_events: list[dict[str, object]] = []

    def fake_persist_cover_selection_for_tracks(track_paths, cover_path, **kwargs):
        operations.append("persist")
        assert track_paths == {str(track_path)}
        # Owner 2026-12-06: the selected file itself is the cover; nothing is copied to cover.jpg.
        assert cover_path == selected_image
        assert kwargs["selected_local_cover_source_path"] == selected_image
        assert kwargs["config"] is app.config
        assert kwargs["logger"] is asgi_app.state.logger
        assert kwargs["cover_revision"] == hashlib.sha256(selected_image.read_bytes()).hexdigest()
        assert kwargs["cover_selection_origin"] == "user"
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}

    def fake_apply_cover_path_for_tracks(track_paths, cover_path, **kwargs):
        operations.append("apply-runtime")
        assert track_paths == {str(track_path)}
        assert kwargs["selected_local_cover_source_path"] == selected_image
        return [
            {
                **_album_payload(track_path),
                "cover_path": str(cover_path),
                "tracks": [{"path": str(track_path), "cover_path": str(cover_path)}],
            }
        ], None

    def fake_log_app_event(config, logger, message, **extra):
        operations.append("log-success")
        logged_events.append(
            {
                "config": config,
                "logger": logger,
                "message": message,
                **extra,
            }
        )

    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        fake_persist_cover_selection_for_tracks,
        raising=False,
    )
    monkeypatch.setattr(asgi_routes, "apply_cover_path_for_tracks", fake_apply_cover_path_for_tracks)
    monkeypatch.setattr(asgi_routes, "log_app_event", fake_log_app_event)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )

    assert status == 200
    assert _decode_json(body)["selected_cover_path"] == str(selected_image)
    assert operations == ["persist", "apply-runtime", "log-success"]
    assert len(logged_events) == 1
    event = logged_events[0]
    assert {key: event[key] for key in (
        "config", "logger", "message", "history_scope", "level", "history",
        "artist", "album", "year", "target_filename", "album_rows_updated",
        "track_file_rows_updated",
    )} == {
        "config": app.config,
        "logger": asgi_app.state.logger,
        "message": "Local cover selection persisted",
        "history_scope": HistoryScope(account_id=1, library_id=1, origin_kind="request"),
        "level": "info",
        "history": True,
        "artist": "Test Artist",
        "album": "Test Album",
        "year": 2001,
        "target_filename": "Front.jpg",
        "album_rows_updated": 1,
        "track_file_rows_updated": 1,
    }
    assert set(event["timings_ms"]) == {
        "resolve_and_validate",
        "promotion",
        "hash",
        "persistence",
        "lock_wait",
        "database",
        "runtime_refresh",
        "total",
    }
    assert all(value >= 0 for value in event["timings_ms"].values())
    event_text = repr(event)
    assert str(track_path.parent) not in event_text
    assert str(track_path) not in event_text
    assert str(selected_image) not in event_text
    assert selected_image.is_file()
    assert not (track_path.parent / "cover.jpg").exists()
    assert list(track_path.parent.glob("cover-existing-*.jpg")) == []


def test_asgi_local_cover_selection_selects_the_existing_file_and_writes_nothing(app, monkeypatch):
    # Owner 2026-12-06: "when I select already existing local cover NOTHING should get rewritten - that cover is
    # just selected."
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    prior_cover = track_path.parent / "cover.jpg"
    prior_cover.write_bytes(_jpeg_bytes((220, 30, 30)))
    selected_image = track_path.parent / "Art" / "Front.jpg"
    selected_image.parent.mkdir()
    selected_image.write_bytes(_jpeg_bytes((30, 30, 220)))
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in track_path.parent.rglob("*") if path.is_file()}
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    persisted: list[dict[str, object]] = []

    def fake_persist(track_paths, cover_path, **kwargs):
        persisted.append({"cover_path": cover_path, **kwargs})
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", fake_persist, raising=False)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["selected_cover_path"] == str(selected_image)
    assert payload["replaced_cover_backup"] is None
    assert [item["cover_path"] for item in persisted] == [selected_image]
    assert persisted[0]["selected_local_cover_source_path"] == selected_image
    assert persisted[0]["cover_file_written"] is False
    after = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in track_path.parent.rglob("*") if path.is_file()}
    assert after == before, "no file is written, copied or renamed"


def test_asgi_pasted_cover_of_art_the_album_has_selects_that_file_and_names_it(app, monkeypatch):
    # Owner 2026-12-06: "if user is trying to save card that already exist we can scroll to existing cover and
    # highlight it in green. If cover is bigger in size - override".
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    existing = track_path.parent / "Front.jpg"
    existing.write_bytes(_jpeg_bytes((30, 30, 220), size=(400, 400)))
    before = {path: path.read_bytes() for path in track_path.parent.rglob("*") if path.is_file()}
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    persisted: list[dict[str, object]] = []

    def fake_persist(track_paths, cover_path, **kwargs):
        persisted.append({"cover_path": cover_path, **kwargs})
        kwargs["commit_guard"](lambda: None)
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", fake_persist, raising=False)
    monkeypatch.setattr("music_app.services.problematic_albums.load_ignored_repair_keys", lambda _config: set())
    monkeypatch.setattr("music_app.services.problematic_albums.load_separate_release_keys", lambda _config: set())

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-image-save",
        json_body={"album": _album_payload(track_path), "data_url": _jpeg_data_url((30, 30, 220), size=(100, 100))},
    )

    assert status == 200, body
    payload = _decode_json(body)
    assert payload["selected_cover_path"] == str(existing)
    assert payload["matched_cover_path"] == str(existing)
    assert payload["replaced_cover_backup"] is None
    assert [item["cover_path"] for item in persisted] == [existing]
    assert persisted[0]["cover_file_written"] is False
    assert {path: path.read_bytes() for path in track_path.parent.rglob("*") if path.is_file()} == before

def test_asgi_local_cover_selection_persistence_failure_restores_prior_cover_and_removes_reserve_artifact(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    prior_cover = track_path.parent / "cover.jpg"
    prior_bytes = _jpeg_bytes((220, 30, 30))
    prior_cover.write_bytes(prior_bytes)
    prior_mtime_ns = prior_cover.stat().st_mtime_ns
    selected_image = track_path.parent / "Front.jpg"
    selected_bytes = _jpeg_bytes((30, 30, 220))
    selected_image.write_bytes(selected_bytes)
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("database unavailable")),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )

    assert status == 500
    assert _decode_json(body)["error"] == "Selected cover art could not be persisted."
    assert prior_cover.read_bytes() == prior_bytes
    assert prior_cover.stat().st_mtime_ns == prior_mtime_ns
    assert selected_image.read_bytes() == selected_bytes
    assert list(track_path.parent.glob("cover-existing-*.jpg")) == []


def test_asgi_local_cover_selection_answers_readably_when_the_clicked_images_read_has_no_database(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import postgres_connections, user_cover_choice

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    selected_image = track_path.parent / "Front.jpg"
    selected_image.write_bytes(_jpeg_bytes((30, 30, 220)))
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)

    def no_connection(*_args, **_kwargs):
        raise RuntimeError("database unavailable")

    logged = []
    monkeypatch.setattr(user_cover_choice, "read_chosen_image", lambda connect, _path: connect())
    monkeypatch.setattr(postgres_connections, "leased_connection", no_connection)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda _config, _logger, message, **_extra: logged.append(message))

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )

    assert status == 500
    assert _decode_json(body) == {"ok": False, "error": "Selected cover art could not be persisted."}
    assert "Local cover selection persistence failed" in logged
    assert not (track_path.parent / "cover.jpg").exists()


def test_asgi_local_cover_revision_failure_after_promotion_restores_prior_cover_before_persistence(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    prior_cover = track_path.parent / "cover.jpg"
    prior_bytes = _jpeg_bytes((220, 30, 30))
    prior_cover.write_bytes(prior_bytes)
    prior_mtime_ns = prior_cover.stat().st_mtime_ns
    selected_image = track_path.parent / "Front.jpg"
    selected_bytes = _jpeg_bytes((30, 30, 220))
    selected_image.write_bytes(selected_bytes)
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    persistence_calls: list[object] = []
    monkeypatch.setattr(
        asgi_routes,
        "cover_revision_for_path",
        lambda _path: (_ for _ in ()).throw(RuntimeError("revision unavailable")),
    )
    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        lambda *args, **kwargs: persistence_calls.append((args, kwargs)),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )

    assert status == 500
    assert _decode_json(body) == {
        "ok": False,
        "error": "Selected cover art could not be persisted.",
    }
    assert persistence_calls == []
    assert prior_cover.read_bytes() == prior_bytes
    assert prior_cover.stat().st_mtime_ns == prior_mtime_ns
    assert selected_image.read_bytes() == selected_bytes
    assert list(track_path.parent.glob("cover-existing-*.jpg")) == []


def test_asgi_local_cover_selection_runtime_refresh_failure_keeps_committed_success_and_logs_safely(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    selected_image = track_path.parent / "Front.jpg"
    selected_image.write_bytes(_jpeg_bytes((40, 180, 220)))
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    logged_events: list[dict[str, object]] = []
    private_failure = f"runtime refresh failed for {track_path}"

    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        lambda *_args, **_kwargs: {"album_rows_updated": 1, "track_file_rows_updated": 1},
    )
    monkeypatch.setattr(
        asgi_routes,
        "apply_cover_path_for_tracks",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError(private_failure)),
    )
    monkeypatch.setattr(
        asgi_routes,
        "log_app_event",
        lambda config, logger, message, **extra: logged_events.append(
            {"message": message, **extra}
        ),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["selected_cover_path"] == str(selected_image)
    assert payload["cover_revision"] == hashlib.sha256(selected_image.read_bytes()).hexdigest()
    assert len(payload["updated_albums"]) == 1
    authoritative_album = payload["updated_album"]
    assert authoritative_album["cover_path"] == str(selected_image)
    assert authoritative_album["cover_revision"] == payload["cover_revision"]
    remote_fields = (
        "remote_cover_url",
        "remote_cover_thumbnail_url",
        "remote_cover_source",
        "remote_cover_source_label",
        "remote_cover_album_url",
        "remote_cover_width",
        "remote_cover_height",
    )
    assert all(authoritative_album[field] is None for field in remote_fields)
    assert authoritative_album["tracks"][0]["cover_path"] == str(selected_image)
    assert authoritative_album["tracks"][0]["cover_revision"] == payload["cover_revision"]
    assert all(authoritative_album["tracks"][0][field] is None for field in remote_fields)
    assert [event["message"] for event in logged_events] == [
        "Local cover runtime refresh failed",
        "Local cover selection persisted",
    ]
    refresh_event = logged_events[0]
    assert refresh_event["error_kind"] == "RuntimeError"
    assert private_failure not in repr(refresh_event)
    assert str(track_path) not in repr(refresh_event)


def test_asgi_local_cover_selection_runtime_fallback_repairs_live_state_before_success(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services.cover_state import active_cover_path_for_track_paths

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    stale_cover = track_path.parent / "Art" / "Back.jpg"
    stale_cover.parent.mkdir(parents=True, exist_ok=True)
    stale_cover.write_bytes(_jpeg_bytes((180, 40, 40)))
    selected_image = track_path.parent / "Front.jpg"
    selected_image.write_bytes(_jpeg_bytes((40, 180, 220)))
    _seed_album_state(app.library_state, track_path)
    album = app.library_state["albums"][0]
    track = album.tracks[0]
    stale_remote_fields = {
        "remote_cover_url": "https://covers.invalid/stale.jpg",
        "remote_cover_thumbnail_url": "https://covers.invalid/stale-thumb.jpg",
        "remote_cover_source": "stale-provider",
        "remote_cover_source_label": "Stale Provider",
        "remote_cover_album_url": "https://covers.invalid/stale-album",
        "remote_cover_width": 640,
        "remote_cover_height": 640,
    }
    app.library_state["file_cache"][str(track_path)].update(
        {
            "cover_path": str(stale_cover),
            "cover_revision": "stale-cover-revision",
            **stale_remote_fields,
        }
    )
    for media_item in (album, track):
        media_item.cover_path = str(stale_cover)
        media_item.cover_revision = "stale-cover-revision"
        for field, value in stale_remote_fields.items():
            setattr(media_item, field, value)

    def fake_persist_cover_selection(*_args, **kwargs):
        return kwargs["commit_guard"](
            lambda: {"album_rows_updated": 1, "track_file_rows_updated": 1}
        )

    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        fake_persist_cover_selection,
    )
    monkeypatch.setattr(
        asgi_routes,
        "apply_cover_path_for_tracks",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("runtime refresh failed before mutation")
        ),
    )
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *_args, **_kwargs: None)
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )

    payload = _decode_json(body)
    selected_cover = selected_image  # owner 2026-12-06: selected in place
    selected_revision = hashlib.sha256(selected_image.read_bytes()).hexdigest()
    assert status == 200
    assert payload["selected_cover_path"] == str(selected_cover)
    file_entry = asgi_app.state.library_state["file_cache"][str(track_path)]
    assert active_cover_path_for_track_paths(
        asgi_app.state.library_state["file_cache"],
        {str(track_path)},
    ) == selected_cover
    live_album = asgi_app.state.library_state["albums"][0]
    live_track = live_album.tracks[0]
    assert file_entry["cover_path"] == str(selected_cover)
    assert file_entry["cover_revision"] == selected_revision
    assert live_album.cover_path == str(selected_cover)
    assert live_album.cover_revision == selected_revision
    assert live_track.cover_path == str(selected_cover)
    assert live_track.cover_revision == selected_revision
    for field in stale_remote_fields:
        assert file_entry.get(field) is None
        assert getattr(live_album, field) is None
        assert getattr(live_track, field) is None


def test_asgi_local_cover_selection_requeues_interrupted_manual_full_rescan(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    selected_image = track_path.parent / "Front.jpg"
    selected_image.write_bytes(_jpeg_bytes((40, 180, 220)))
    _seed_album_state(app.library_state, track_path)
    app.library_state.update(
        {
            "scan_generation": 12,
            "scan_in_progress": True,
            "scan_mode": "manual_full_rescan",
            "scan_phase": "publishing",
            "rescan_ignore_existing_cache": False,
        }
    )
    requeued_scans: list[dict[str, object]] = []

    def fake_persist_cover_selection(*_args, **kwargs):
        return kwargs["commit_guard"](
            lambda: {"album_rows_updated": 1, "track_file_rows_updated": 1}
        )

    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        fake_persist_cover_selection,
    )
    monkeypatch.setattr(
        asgi_routes,
        "apply_cover_path_for_tracks",
        lambda *_args, **_kwargs: ([], None),
    )
    monkeypatch.setattr(
        asgi_routes.state_service,
        "start_background_refresh_for_state",
        lambda state, config, logger, **kwargs: requeued_scans.append(
            {"state": state, "config": config, "logger": logger, **kwargs}
        ),
    )
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *_args, **_kwargs: None)
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )

    assert status == 200
    assert _decode_json(body)["ok"] is True
    assert app.library_state["rescan_ignore_existing_cache"] is True
    assert len(requeued_scans) == 1
    assert requeued_scans[0] == {
        "state": app.library_state,
        "config": app.config,
        "logger": asgi_app.state.logger,
        "force": True,
        "scan_mode": "manual_full_rescan",
    }


def test_asgi_local_cover_selection_expands_partial_payload_to_full_live_album(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    album_root = (app.config["MUSIC_DIR"] / "Artist" / "Album").resolve()
    first_track_path = album_root / "01 first.mp3"
    second_track_path = album_root / "02 second.mp3"
    album_root.mkdir(parents=True, exist_ok=True)
    first_track_path.write_bytes(b"first-track")
    second_track_path.write_bytes(b"second-track")
    selected_image = album_root / "Front.jpg"
    selected_image.write_bytes(_jpeg_bytes((40, 180, 220)))
    _seed_album_state(app.library_state, first_track_path)
    album = app.library_state["albums"][0]
    first_track = album.tracks[0]
    second_track = SimpleNamespace(**vars(first_track))
    second_track.path = str(second_track_path)
    second_track.title = "Second Song"
    second_track.track_number = 2
    album.tracks.append(second_track)
    app.library_state["file_cache"][str(second_track_path)] = {
        **app.library_state["file_cache"][str(first_track_path)],
        "path": str(second_track_path),
        "title": "Second Song",
    }
    stale_cover = album_root / "Art" / "Back.jpg"
    stale_remote_fields = {
        "remote_cover_url": "https://covers.invalid/stale.jpg",
        "remote_cover_thumbnail_url": "https://covers.invalid/stale-thumb.jpg",
        "remote_cover_source": "stale-provider",
        "remote_cover_source_label": "Stale Provider",
        "remote_cover_album_url": "https://covers.invalid/stale-album",
        "remote_cover_width": 640,
        "remote_cover_height": 640,
    }
    for path in (first_track_path, second_track_path):
        app.library_state["file_cache"][str(path)].update(
            {
                "cover_path": str(stale_cover),
                "cover_revision": "stale-revision",
                **stale_remote_fields,
            }
        )
    for media_item in (album, first_track, second_track):
        media_item.cover_path = str(stale_cover)
        media_item.cover_revision = "stale-revision"
        for field, value in stale_remote_fields.items():
            setattr(media_item, field, value)

    persisted_track_paths: list[set[str]] = []

    def fake_persist_cover_selection(track_paths, _cover_path, **kwargs):
        persisted_track_paths.append(set(track_paths))
        return kwargs["commit_guard"](
            lambda: {
                "album_rows_updated": 1,
                "track_file_rows_updated": len(track_paths),
            }
        )

    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        fake_persist_cover_selection,
    )
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *_args, **_kwargs: None)
    asgi_app = _make_wave_d_app(app)
    partial_album_payload = _album_payload(first_track_path)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": partial_album_payload, "source_path": str(selected_image)},
    )

    payload = _decode_json(body)
    selected_cover = selected_image  # owner 2026-12-06: selected in place
    selected_revision = hashlib.sha256(selected_image.read_bytes()).hexdigest()
    expected_track_paths = {str(first_track_path), str(second_track_path)}
    assert status == 200
    assert payload["ok"] is True
    assert persisted_track_paths == [expected_track_paths]
    live_album = asgi_app.state.library_state["albums"][0]
    assert {track.path for track in live_album.tracks} == expected_track_paths
    for path in expected_track_paths:
        file_entry = asgi_app.state.library_state["file_cache"][path]
        assert file_entry["cover_path"] == str(selected_cover)
        assert file_entry["cover_revision"] == selected_revision
        assert all(file_entry.get(field) is None for field in stale_remote_fields)
    assert live_album.cover_path == str(selected_cover)
    assert live_album.cover_revision == selected_revision
    assert all(getattr(live_album, field) is None for field in stale_remote_fields)
    for live_track in live_album.tracks:
        assert live_track.cover_path == str(selected_cover)
        assert live_track.cover_revision == selected_revision
        assert all(getattr(live_track, field) is None for field in stale_remote_fields)


def test_asgi_local_cover_selection_persistence_failure_is_safe_and_never_reports_success(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    selected_image = track_path.parent / "Front.jpg"
    selected_image.write_bytes(_jpeg_bytes((40, 180, 220)))
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    apply_calls: list[object] = []
    logged_events: list[dict[str, object]] = []
    private_failure = f"could not update {track_path.parent / 'cover.jpg'}"

    def fail_persist_cover_selection_for_tracks(*_args, **_kwargs):
        raise RuntimeError(private_failure)

    def forbidden_apply_cover_path_for_tracks(*args, **kwargs):
        apply_calls.append((args, kwargs))
        return [], None

    def fake_log_app_event(config, logger, message, **extra):
        logged_events.append(
            {
                "config": config,
                "logger": logger,
                "message": message,
                **extra,
            }
        )

    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        fail_persist_cover_selection_for_tracks,
        raising=False,
    )
    monkeypatch.setattr(asgi_routes, "apply_cover_path_for_tracks", forbidden_apply_cover_path_for_tracks)
    monkeypatch.setattr(asgi_routes, "log_app_event", fake_log_app_event)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )

    assert status == 500
    assert _decode_json(body) == {
        "ok": False,
        "error": "Selected cover art could not be persisted.",
    }
    assert apply_calls == []
    assert len(logged_events) == 1
    event = logged_events[0]
    assert event == {
        "config": app.config,
        "logger": asgi_app.state.logger,
        "message": "Local cover selection persistence failed",
        "history_scope": HistoryScope(account_id=1, library_id=1, origin_kind="request"),
        "level": "error",
        "history": True,
        "artist": "Test Artist",
        "album": "Test Album",
        "year": 2001,
        "target_filename": "Front.jpg",
        "error_kind": "RuntimeError",
    }
    event_text = repr(event)
    assert private_failure not in event_text
    assert str(track_path.parent) not in event_text
    assert str(track_path) not in event_text
    assert str(selected_image) not in event_text


@pytest.mark.parametrize(
    ("persistence_fails", "expected_status"),
    [(False, 200), (True, 500)],
)
def test_asgi_local_cover_selection_log_history_failure_never_masks_persistence_outcome(
    app,
    monkeypatch,
    persistence_fails,
    expected_status,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    selected_image = track_path.parent / "Front.jpg"
    selected_image.write_bytes(_jpeg_bytes((40, 180, 220)))
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    apply_calls: list[object] = []

    def persist(*_args, **_kwargs):
        if persistence_fails:
            raise RuntimeError("database unavailable")
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}

    def apply(*args, **kwargs):
        apply_calls.append((args, kwargs))
        return [], None

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", persist)
    monkeypatch.setattr(asgi_routes, "apply_cover_path_for_tracks", apply)
    monkeypatch.setattr(
        asgi_routes,
        "log_app_event",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("history unavailable")),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )

    assert status == expected_status
    assert len(apply_calls) == (0 if persistence_fails else 1)
    if persistence_fails:
        assert _decode_json(body) == {
            "ok": False,
            "error": "Selected cover art could not be persisted.",
        }
    else:
        assert _decode_json(body)["ok"] is True


def test_asgi_pasted_cover_save_names_the_backup_of_the_replaced_cover(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Pasted Backup" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    previous_cover = track_path.parent / "cover.jpg"
    previous_bytes = _jpeg_bytes((200, 30, 30))
    previous_cover.write_bytes(previous_bytes)
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    invalidated: list[list[Path]] = []
    asgi_app.state.local_cover_inventory = type(
        "Inventory", (), {"invalidate_paths": staticmethod(lambda paths: invalidated.append(list(paths)))},
    )()

    async def fail_if_pasted_save_rebuilds_gallery(*_args, **_kwargs):
        raise AssertionError("pasted cover save must not rebuild the gallery")

    monkeypatch.setattr(asgi_routes, "_serialize_cover_gallery_from_asgi", fail_if_pasted_save_rebuilds_gallery)
    monkeypatch.setattr(asgi_routes, "apply_cover_path_for_tracks", lambda *_args, **_kwargs: ([], None))
    persist_failures = [RuntimeError("database unavailable"), None]

    def persist(*_args, **_kwargs):
        failure = persist_failures.pop(0)
        if failure is not None:
            raise failure
        _writer_commits(_kwargs)

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", persist)
    monkeypatch.setattr(
        asgi_routes, "mark_cover_lookup_notifications_action_taken_for_track_paths", lambda *_a, **_k: [],
    )
    backup = track_path.parent / "cover-existing-1.jpg"

    # A failed persistence answers a fixed message; the database's own text stays in the server log.
    failed_status, _headers, failed_body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-image-save",
        json_body={"album": _album_payload(track_path), "data_url": _jpeg_data_url((20, 40, 220))},
    )
    assert failed_status == 500
    assert _decode_json(failed_body) == {"ok": False, "error": "Pasted cover art could not be saved. Try again."}
    assert previous_cover.read_bytes() == previous_bytes
    assert not backup.exists(), "a failed save must not leave a backup card behind"

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-image-save",
        json_body={"album": _album_payload(track_path), "data_url": _jpeg_data_url((20, 40, 220))},
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["selected_cover_path"] == str(previous_cover)
    assert payload["replaced_cover_backup"] == {
        "candidate_cover_path": str(backup),
        "filename": "cover-existing-1.jpg",
        "relative_path": "cover-existing-1.jpg",
        "sort_relative_path": "cover-existing-1.jpg",
    }
    assert backup.read_bytes() == previous_bytes
    assert invalidated[-1] == [previous_cover, backup]


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_asgi_cover_lookup_local_select_delete_and_pasted_image_validation(app, monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    outside_image = (app.config["MUSIC_DIR"] / "Artist" / "other.jpg").resolve()
    outside_image.parent.mkdir(parents=True, exist_ok=True)
    outside_image.write_bytes(_jpeg_bytes((120, 40, 200)))
    selected_image = track_path.parent / "selected.jpg"
    selected_image.write_bytes(_jpeg_bytes((40, 180, 220)))
    outside_delete_image = outside_image.parent / "delete-outside.jpg"
    outside_delete_image.write_bytes(_jpeg_bytes((80, 80, 80)))
    missing_image = track_path.parent / "missing.jpg"
    managed_preview = (
        track_path.parent
        / ".album-haven"
        / "cover_variants"
        / "aa"
        / "aabb.jpg"
    )
    managed_preview.parent.mkdir(parents=True)
    managed_preview.write_bytes(_jpeg_bytes((80, 80, 80)))
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    apply_calls: list[dict[str, object]] = []
    persist_calls: list[dict[str, object]] = []
    actioned_track_paths: list[set[str]] = []

    def fake_apply_cover_path_for_tracks(track_paths, cover_path, **kwargs):
        apply_calls.append(
            {
                "track_paths": track_paths,
                "cover_path": cover_path,
                "config": kwargs.get("config"),
                "logger": kwargs.get("logger"),
                "library_state": kwargs.get("library_state"),
                "schedule_cache_update": kwargs.get("schedule_cache_update"),
                "include_problematic_album": kwargs.get("include_problematic_album"),
                "selected_local_cover_source_path": kwargs.get(
                    "selected_local_cover_source_path"
                ),
            }
        )
        return [{"tracks": [{"path": str(track_path), "cover_path": str(cover_path) if cover_path else None}]}], None

    monkeypatch.setattr(asgi_routes, "apply_cover_path_for_tracks", fake_apply_cover_path_for_tracks)
    def fake_persist_cover_selection_for_tracks(track_paths, cover_path, **kwargs):
        persist_calls.append(
            {
                "track_paths": set(track_paths),
                "cover_path": cover_path,
                "selected_local_cover_source_path": kwargs.get(
                    "selected_local_cover_source_path"
                ),
            }
        )
        _writer_commits(kwargs)
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}

    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        fake_persist_cover_selection_for_tracks,
    )
    monkeypatch.setattr(
        asgi_routes,
        "mark_cover_lookup_notifications_action_taken_for_track_paths",
        lambda track_paths, **_kwargs: actioned_track_paths.append(set(track_paths)) or [],
    )
    # The adapter delete builds the Problematic Files detail after its commit, outside apply.
    problematic_detail_keys: list[str] = []
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository, "build_problematic_album_payload_by_track_paths",
        lambda _self, track_paths: problematic_detail_keys.append(""),
    )

    select_success_status, _select_success_headers, select_success_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(selected_image)},
    )
    # The selection wrote nothing (owner 2026-12-06); a cover.jpg left by an older copy is still deleted as before.
    assert not (track_path.parent / "cover.jpg").exists()
    (track_path.parent / "cover.jpg").write_bytes(selected_image.read_bytes())
    asgi_app.state.library_state["file_cache"][str(track_path)]["cover_path"] = str(track_path.parent / "cover.jpg")
    delete_success_status, _delete_success_headers, delete_success_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(track_path), "source_path": str(track_path.parent / "cover.jpg")},
    )
    async def fail_if_pasted_save_rebuilds_gallery(*_args, **_kwargs):
        raise AssertionError("pasted cover save must not block on a redundant gallery rebuild")

    monkeypatch.setattr(
        asgi_routes,
        "_serialize_cover_gallery_from_asgi",
        fail_if_pasted_save_rebuilds_gallery,
    )
    pasted_success_status, _pasted_success_headers, pasted_success_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/pasted-image-save",
        json_body={"album": _album_payload(track_path), "data_url": _jpeg_data_url((20, 40, 220))},
    )

    select_status, _select_headers, select_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(outside_image)},
    )
    delete_status, _delete_headers, delete_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(track_path), "source_path": str(missing_image)},
    )
    delete_outside_status, _delete_outside_headers, delete_outside_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(track_path), "source_path": str(outside_delete_image)},
    )
    managed_select_status, _managed_select_headers, managed_select_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-select",
        json_body={"album": _album_payload(track_path), "source_path": str(managed_preview)},
    )
    managed_delete_status, _managed_delete_headers, managed_delete_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(track_path), "source_path": str(managed_preview)},
    )
    pasted_status, _pasted_headers, pasted_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/pasted-image-save",
        json_body={"album": _album_payload(track_path), "data_url": "not-a-data-url"},
    )

    assert select_success_status == 200
    select_success_payload = _decode_json(select_success_body)
    assert select_success_payload["ok"] is True
    assert select_success_payload["selected_cover_path"] == str(selected_image)
    assert "gallery" not in select_success_payload
    assert delete_success_status == 200
    delete_success_payload = _decode_json(delete_success_body)
    assert delete_success_payload["ok"] is True
    assert "album_root" not in delete_success_payload["gallery"]
    assert pasted_success_status == 200
    pasted_success_payload = _decode_json(pasted_success_body)
    assert pasted_success_payload["ok"] is True
    assert pasted_success_payload["selected_cover_path"] == str(track_path.parent / "cover.jpg")
    assert pasted_success_payload["replaced_cover_backup"] is None
    assert "gallery" not in pasted_success_payload
    assert persist_calls[-1]["selected_local_cover_source_path"] == track_path.parent / "cover.jpg"
    assert apply_calls[-1]["selected_local_cover_source_path"] == track_path.parent / "cover.jpg"
    assert actioned_track_paths == [{str(track_path)}]
    assert apply_calls == [
        {
            "track_paths": {str(track_path)},
            "cover_path": selected_image,
            "config": app.config,
            "logger": asgi_app.state.logger,
            "library_state": asgi_app.state.library_state,
            "schedule_cache_update": False,
            "include_problematic_album": False,
            "selected_local_cover_source_path": selected_image,
        },
        {
            "track_paths": {str(track_path)},
            "cover_path": selected_image,
            "config": app.config,
            "logger": asgi_app.state.logger,
            "library_state": asgi_app.state.library_state,
            "schedule_cache_update": False,
            "include_problematic_album": False,
            "selected_local_cover_source_path": selected_image,  # the next card, selected in place (owner 2026-12-10)
        },
        {
            "track_paths": {str(track_path)},
            "cover_path": track_path.parent / "cover.jpg",
            "config": app.config,
            "logger": asgi_app.state.logger,
            "library_state": asgi_app.state.library_state,
            "schedule_cache_update": False,
            "include_problematic_album": None,
            "selected_local_cover_source_path": track_path.parent / "cover.jpg",
        },
    ]
    assert problematic_detail_keys == [""], "the delete refreshes the album's Problematic Files detail once"
    assert select_status == 400
    assert _decode_json(select_body) == {"ok": False, "error": "Selected image is outside the album folder"}
    assert delete_status == 404
    assert _decode_json(delete_body) == {"ok": False, "error": "Selected image was not found"}
    assert delete_outside_status == 400
    assert _decode_json(delete_outside_body) == {"ok": False, "error": "Selected image is outside the album folder"}
    assert managed_select_status == 400
    assert _decode_json(managed_select_body) == {
        "ok": False,
        "error": "Selected image is an internal managed preview",
    }
    assert managed_delete_status == 400
    assert _decode_json(managed_delete_body) == {
        "ok": False,
        "error": "Selected image is an internal managed preview",
    }
    assert managed_preview.is_file()
    assert pasted_status == 400
    assert _decode_json(pasted_body) == {"ok": False, "error": "Clipboard image format is invalid."}


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_asgi_cover_lookup_delete_inactive_local_cover_preserves_active_selection(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services.local_cover_inventory import discover_local_cover_inventory

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    active_cover = track_path.parent / "cover.jpg"
    active_cover.write_bytes(_jpeg_bytes((40, 180, 220)))
    inactive_cover = track_path.parent / "back.jpg"
    inactive_cover.write_bytes(_jpeg_bytes((220, 160, 30)))
    _seed_album_state(app.library_state, track_path)
    app.library_state["file_cache"][str(track_path)]["cover_path"] = str(active_cover)

    def fail_if_selection_changes(*_args, **_kwargs):
        raise AssertionError("deleting inactive artwork must not rewrite the active selection")

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", fail_if_selection_changes)
    monkeypatch.setattr(asgi_routes, "apply_cover_path_for_tracks", fail_if_selection_changes)
    asgi_app = _make_wave_d_app(app)
    candidates = discover_local_cover_inventory(track_path.parent, app.config)
    removed = []

    def remove_inventory_path(path):
        removed.append(path)
        candidates[:] = [item for item in candidates if item["path"] != str(path)]

    asgi_app.state.local_cover_inventory = SimpleNamespace(
        remove_path=remove_inventory_path,
        request_context=lambda paths: None,
        recheck_context=lambda paths: None,
        queue_depth=lambda: {}, finished_ticket=lambda: 0,
        repository=SimpleNamespace(
            get=lambda root: {"available": True, "complete": True, "candidates": candidates},
        ),
    )

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(track_path), "source_path": str(inactive_cover)},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert not inactive_cover.exists()
    assert removed == [inactive_cover]
    assert str(inactive_cover) not in [item["candidate_cover_path"] for item in payload["gallery"]["local_covers"]]
    assert active_cover.exists()
    assert payload["gallery"]["active_cover_path"] == str(active_cover)
    assert [
        candidate["candidate_cover_path"]
        for candidate in payload["gallery"]["local_covers"]
        if candidate["is_active"]
    ] == [str(active_cover)]


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_asgi_cover_lookup_delete_selected_cover_selects_the_card_the_lookup_chose(app, monkeypatch):
    # Owner (2026-11-24): after deleting the selected cover, the first LOCAL card is selected (the 11-12 rule).
    # The lookup names that card; the server uses it rather than its own best-remaining choice, so nothing jumps.
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    active_cover = track_path.parent / "cover.jpg"
    active_cover.write_bytes(_jpeg_bytes((40, 180, 220)))
    first_card = track_path.parent / "front.jpg"
    first_card.write_bytes(_jpeg_bytes((220, 160, 30)))
    larger = track_path.parent / "folder.jpg"
    larger.write_bytes(_jpeg_bytes((30, 60, 200), size=(64, 64)))
    _seed_album_state(app.library_state, track_path)
    app.library_state["file_cache"][str(track_path)]["cover_path"] = str(active_cover)
    persisted = []
    monkeypatch.setattr(
        asgi_routes, "persist_cover_selection_for_tracks",
        lambda _paths, cover, **_kwargs: persisted.append(cover),
    )
    monkeypatch.setattr(
        asgi_routes, "apply_cover_path_for_tracks",
        lambda _paths, cover, **_kwargs: ([{"cover_path": str(cover), "key": "album-key"}], None),
    )
    # The adapter delete builds the Problematic Files detail after its commit, outside apply.
    monkeypatch.setattr(
        PostgresLibraryBrowseRepository, "build_problematic_album_payload_by_track_paths",
        lambda _self, _track_paths: {"key": "album-key"},
    )

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(track_path), "source_path": str(active_cover),
                   "next_cover_path": str(first_card)},
    )

    assert status == 200, body
    assert not active_cover.exists()
    assert persisted == [first_card]
    assert _decode_json(body)["updated_album"]["cover_path"] == str(first_card)
    assert _decode_json(body)["updated_problematic_album"] == {"key": "album-key"}


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_cover_lookup_names_images_by_reference_and_acts_on_the_named_one(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services.cover_reference_boundary import CoverReferenceBoundary
    from tests.py.asgi_testing import InMemoryCoverReferences

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    active_cover = track_path.parent / "cover.jpg"
    active_cover.write_bytes(_jpeg_bytes((40, 180, 220)))
    inactive_cover = track_path.parent / "back.jpg"
    inactive_cover.write_bytes(_jpeg_bytes((220, 160, 30)))
    _seed_album_state(app.library_state, track_path)
    app.library_state["file_cache"][str(track_path)]["cover_path"] = str(active_cover)
    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", lambda *_args, **kwargs: _writer_commits(kwargs))
    asgi_app = _make_wave_d_app(app)
    asgi_app.add_middleware(CoverReferenceBoundary)
    back_reference = asgi_app.state.cover_reference_store.references_for(1, {str(inactive_cover): "candidate"})
    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(track_path), "source_cover_ref": back_reference[str(inactive_cover)]},
    )

    assert status == 200, body
    assert not inactive_cover.exists() and active_cover.exists()
    gallery = _decode_json(body)["gallery"]
    assert gallery["active_cover_ref"] == InMemoryCoverReferences.reference(active_cover)
    assert [item["candidate_cover_ref"] for item in gallery["local_covers"]] == [InMemoryCoverReferences.reference(active_cover)]
    assert str(track_path.parent) not in body.decode("utf-8")


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_asgi_cover_lookup_delete_final_local_cover_durably_clears_selection(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    cover_path = track_path.parent / "cover.jpg"
    cover_path.write_bytes(_jpeg_bytes((40, 180, 220)))
    _seed_album_state(app.library_state, track_path)
    app.library_state["file_cache"][str(track_path)]["cover_path"] = str(cover_path)
    persisted: list[tuple[set[str], object]] = []

    def persist(track_paths, selected_cover_path, **_kwargs):
        persisted.append((set(track_paths), selected_cover_path))
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}

    def apply(track_paths, selected_cover_path, **_kwargs):
        assert set(track_paths) == {str(track_path)}
        app.library_state["file_cache"][str(track_path)]["cover_path"] = selected_cover_path
        return [], None

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", persist)
    monkeypatch.setattr(asgi_routes, "apply_cover_path_for_tracks", apply)
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(track_path), "source_path": str(cover_path)},
    )

    assert status == 200
    assert _decode_json(body)["ok"] is True
    assert persisted == [({str(track_path)}, None)]
    assert app.library_state["file_cache"][str(track_path)]["cover_path"] is None


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_asgi_cover_lookup_delete_final_local_cover_persistence_failure_restores_file_and_state(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    cover_path = track_path.parent / "cover.jpg"
    cover_bytes = _jpeg_bytes((40, 180, 220))
    cover_path.write_bytes(cover_bytes)
    _seed_album_state(app.library_state, track_path)
    app.library_state["file_cache"][str(track_path)]["cover_path"] = str(cover_path)
    runtime_state_before = deepcopy(app.library_state)
    apply_calls: list[object] = []

    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("database unavailable")),
    )
    monkeypatch.setattr(
        asgi_routes,
        "apply_cover_path_for_tracks",
        lambda *args, **kwargs: apply_calls.append((args, kwargs)),
    )
    asgi_app = _make_wave_d_app(app)

    try:
        status, _headers, _body = _run_asgi_request(
            asgi_app,
            "POST",
            "/utilities/cover-lookup/local-delete",
            json_body={"album": _album_payload(track_path), "source_path": str(cover_path)},
        )
    except RuntimeError as exc:
        assert str(exc) == "database unavailable"
    else:
        assert status == 500

    assert cover_path.read_bytes() == cover_bytes
    assert app.library_state == runtime_state_before
    assert apply_calls == []


def test_asgi_pasted_cover_invalidation_failure_keeps_committed_identity(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    _seed_album_state(app.library_state, track_path)
    cover_path = track_path.parent / "cover.jpg"
    persist_calls: list[tuple[set[str], object, object]] = []
    apply_calls: list[tuple[set[str], object, object]] = []
    invalidation_attempts: list[list[object]] = []
    scheduled_retries: list[list[object]] = []

    def persist(track_paths, selected_cover_path, **kwargs):
        persist_calls.append(
            (
                set(track_paths),
                selected_cover_path,
                kwargs.get("selected_local_cover_source_path"),
            )
        )
        _writer_commits(kwargs)
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}

    def apply(track_paths, selected_cover_path, **kwargs):
        apply_calls.append(
            (
                set(track_paths),
                selected_cover_path,
                kwargs.get("selected_local_cover_source_path"),
            )
        )
        return ([{
            "tracks": [{"path": str(track_path), "cover_path": str(selected_cover_path)}],
            "cover_path": str(selected_cover_path),
            "cover_revision": kwargs.get("cover_revision"),
        }], None)

    class FailingInventoryWorker:
        def invalidate_paths(self, paths):
            invalidation_attempts.append(list(paths))
            raise RuntimeError("inventory database unavailable")

        def schedule_invalidation_retry(self, paths):
            scheduled_retries.append(list(paths))

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", persist)
    monkeypatch.setattr(asgi_routes, "apply_cover_path_for_tracks", apply)
    monkeypatch.setattr(
        asgi_routes,
        "mark_cover_lookup_notifications_action_taken_for_track_paths",
        lambda *_args, **_kwargs: [],
    )
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.local_cover_inventory = FailingInventoryWorker()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/pasted-image-save",
        json_body={"album": _album_payload(track_path), "data_url": _jpeg_data_url((20, 40, 220))},
    )

    payload = _decode_json(body)
    assert status == 200
    assert payload["ok"] is True
    assert payload["selected_cover_path"] == str(cover_path)
    assert payload["updated_album"]["cover_path"] == str(cover_path)
    assert payload["updated_album"]["cover_revision"] == payload["cover_revision"]
    assert cover_path.is_file()
    assert persist_calls == [({str(track_path)}, cover_path, cover_path)]
    assert apply_calls == [({str(track_path)}, cover_path, cover_path)]
    assert invalidation_attempts == [[cover_path]]
    assert scheduled_retries == [[cover_path]]


def test_asgi_pasted_cover_persistence_failure_restores_prior_cover_bytes_and_state(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    cover_path = track_path.parent / "cover.jpg"
    prior_bytes = _jpeg_bytes((220, 40, 80))
    cover_path.write_bytes(prior_bytes)
    _seed_album_state(app.library_state, track_path)
    app.library_state["file_cache"][str(track_path)]["cover_path"] = str(cover_path)
    apply_calls: list[object] = []

    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("database unavailable")),
    )
    monkeypatch.setattr(
        asgi_routes,
        "apply_cover_path_for_tracks",
        lambda *args, **kwargs: apply_calls.append((args, kwargs)),
    )
    asgi_app = _make_wave_d_app(app)

    try:
        status, _headers, _body = _run_asgi_request(
            asgi_app,
            "POST",
            "/utilities/cover-lookup/pasted-image-save",
            json_body={"album": _album_payload(track_path), "data_url": _jpeg_data_url((20, 40, 220))},
        )
    except RuntimeError as exc:
        assert str(exc) == "database unavailable"
    else:
        assert status == 500
    assert cover_path.read_bytes() == prior_bytes
    assert app.library_state["file_cache"][str(track_path)]["cover_path"] == str(cover_path)
    assert apply_calls == []


def test_asgi_cover_lookup_add_remote_merges_existing_candidates_and_remote_image_fetch(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://unused@localhost/test"
    persisted_remote_url = "https://images.example/persisted-active.jpg"
    cover_state_loads: list[set[str]] = []

    def build_cover_state_entries_by_paths(_repository, track_paths):
        cover_state_loads.append(set(track_paths))
        return {
            str(track_path): {
                "path": str(track_path),
                "remote_cover_url": persisted_remote_url,
            }
        }

    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "build_cover_state_entries_by_paths",
        build_cover_state_entries_by_paths,
    )
    extraction_calls: list[dict[str, object]] = []
    fetch_calls: list[dict[str, object]] = []
    log_calls: list[dict[str, object]] = []
    update_calls: list[dict[str, object]] = []

    def fake_add_manual_cover_candidates_from_urls(urls, **kwargs):
        extraction_calls.append({"urls": urls, **kwargs})
        return [{"id": "candidate-new", "url": "https://images.example/new.jpg", "art_kind": "cover"}]

    monkeypatch.setattr(asgi_routes, "add_manual_cover_candidates_from_urls", fake_add_manual_cover_candidates_from_urls)

    def fake_fetch_remote_cover_bytes(image_url, **kwargs):
        fetch_calls.append({"image_url": image_url, **kwargs})
        return b"image-bytes", "image/jpeg"

    monkeypatch.setattr(asgi_routes, "fetch_remote_cover_bytes", fake_fetch_remote_cover_bytes)
    original_update_cover_lookup_task = asgi_routes.update_cover_lookup_task

    def fake_log_app_event(config, logger, message, **kwargs):
        log_calls.append({"config": config, "logger": logger, "message": message, **kwargs})

    def recording_update_cover_lookup_task(task_id, **kwargs):
        update_calls.append({"task_id": task_id, **kwargs})
        return original_update_cover_lookup_task(task_id, **kwargs)

    monkeypatch.setattr(asgi_routes, "log_app_event", fake_log_app_event)
    monkeypatch.setattr(asgi_routes, "update_cover_lookup_task", recording_update_cover_lookup_task)
    monkeypatch.setattr(
        asgi_routes, "mark_cover_lookup_task_notification_action_taken",
        lambda *_args, **_kwargs: pytest.fail("Extract must not mark artwork chosen"),
    )
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[
            {
                "id": "candidate-old",
                "url": "https://images.example/old.jpg",
                "source": "discogs",
                "width": 700,
            }
        ],
    )
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    add_status, _add_headers, add_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/add-remote",
        json_body={
            "album": _album_payload(track_path),
            "task_id": task_id,
            "urls": [" https://manual.example/cover ", ""],
        },
    )
    image_status, image_headers, image_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/remote-image",
        query={"url": "https://images.example/new.jpg"},
    )
    missing_status, _missing_headers, missing_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/remote-image",
    )

    assert add_status == 200
    payload = _decode_json(add_body)
    assert payload["ok"] is True
    assert payload["task"].get("notification_action_taken", False) is False
    assert payload["gallery"]["task"].get("notification_action_taken", False) is False
    assert [item["id"] for item in payload["task"]["possible_matches"]] == ["candidate-old", "candidate-new"]
    assert payload["task"]["possible_matches"][0]["source"] == "discogs"
    assert payload["task"]["possible_matches"][0]["width"] == 700
    assert [item["id"] for item in payload["gallery"]["task"]["possible_matches"]] == [
        "candidate-old",
        "candidate-new",
    ]
    assert payload["gallery"]["remote_cover"]["url"] == persisted_remote_url
    assert cover_state_loads == [{str(track_path)}]
    assert extraction_calls[0]["urls"] == ["https://manual.example/cover"]
    assert extraction_calls[0]["user_agent"] == app.config["MUSICBRAINZ_USER_AGENT"]
    assert [call["message"] for call in log_calls] == [
        "Manual cover link extraction requested",
        "Manual cover link extraction completed",
    ]
    assert all(call["config"] is app.config for call in log_calls)
    assert all(call["logger"] is asgi_app.state.logger for call in log_calls)
    assert update_calls[0]["config"] is app.config
    assert image_status == 200
    assert image_headers["cache-control"] == "private, max-age=3600"
    assert image_headers["content-type"] == "image/jpeg"
    assert image_body == b"image-bytes"
    assert fetch_calls == [
        {
            "image_url": "https://images.example/new.jpg",
            "config": app.config,
            "user_agent": app.config["MUSICBRAINZ_USER_AGENT"],
        }
    ]
    assert missing_status == 400
    assert _decode_json(missing_body) == {"ok": False, "error": "Missing remote image URL"}

    monkeypatch.setattr(asgi_routes, "fetch_remote_cover_bytes", lambda image_url, **kwargs: (None, None))
    failed_status, _failed_headers, failed_body = _run_asgi_request(
        asgi_app,
        "GET",
        "/utilities/cover-lookup/remote-image",
        query={"url": "https://images.example/fails.jpg"},
    )

    assert failed_status == 502
    assert _decode_json(failed_body) == {"ok": False, "error": "Failed to load remote image"}


def test_remote_card_preview_is_downscaled_and_cached_apart_from_the_original(app, monkeypatch):
    import io

    from PIL import Image

    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    original = io.BytesIO()
    Image.new("RGB", (2400, 2400), (10, 120, 200)).save(original, "JPEG", quality=95)
    fetches = []

    def fetch(image_url, **_kwargs):
        fetches.append(image_url)
        return original.getvalue(), "image/jpeg"

    monkeypatch.setattr(asgi_routes, "fetch_remote_cover_bytes", fetch)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    url = "https://images.example/apple-3000.jpg"

    def get(**query):
        return _run_asgi_request(asgi_app, "GET", "/utilities/cover-lookup/remote-image", query={"url": url, **query})

    first_status, first_headers, first_body = get(size="480", key="candidate")
    again_status, _again_headers, again_body = get(size="480", key="candidate")
    full_status, _full_headers, full_body = get()
    unsupported_status, _unsupported_headers, unsupported_body = get(size="4000")

    assert (first_status, again_status, full_status, unsupported_status) == (200, 200, 200, 200)
    assert first_headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(first_body)) as preview:
        assert preview.size == (480, 480)
    assert again_body == first_body
    # The lightbox keeps the original, remembered from the card's fetch; only the card edge is ever resized.
    assert full_body == unsupported_body == original.getvalue()
    assert fetches == [url]


class _RemotePreviewRows:
    """A stand-in for `library.remote_cover_previews`: one row per key, read and written by key only."""

    def __init__(self):
        self.rows = {}
        self.statements = []

    def __call__(self, _database_url, **_kwargs):
        rows = self

        class _Connection:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def execute(self, sql, params):
                rows.statements.append(" ".join(sql.split()))
                if sql.lstrip().startswith("select"):
                    row = rows.rows.get(params[0])
                    return SimpleNamespace(fetchone=lambda: None if row is None else {"payload": row[0], "mime_type": row[1]})
                if sql.lstrip().startswith("insert"):
                    rows.rows[params[0]] = (params[1], params[2])
                return SimpleNamespace(fetchone=lambda: None)

        return _Connection()


def test_remote_card_preview_after_an_app_restart_is_read_from_its_stored_row_not_the_provider(app, monkeypatch):
    """COVER-LOOKUP-FIRST-OPEN: the first Cover Look Up after a restart waited seconds on every provider."""
    import io
    from collections import OrderedDict

    from PIL import Image

    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_runtime

    original = io.BytesIO()
    Image.new("RGB", (1200, 1200), (200, 40, 40)).save(original, "JPEG", quality=90)
    fetches = []

    def fetch(image_url, **_kwargs):
        fetches.append(image_url)
        return original.getvalue(), "image/jpeg"

    rows = _RemotePreviewRows()
    monkeypatch.setattr(asgi_routes, "fetch_remote_cover_bytes", fetch)
    monkeypatch.setattr(cover_lookup_runtime, "leased_connection", rows, raising=False)
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://app@127.0.0.1:1/remote_previews"
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    url = "https://coverartarchive.org/release/slow/front-500.jpg"

    def card():
        return _run_asgi_request(asgi_app, "GET", "/utilities/cover-lookup/remote-image", query={"url": url, "size": "480"})

    first_status, _headers, first_body = card()
    # The restart: this process remembers nothing.
    monkeypatch.setattr(cover_lookup_runtime, "_REMOTE_IMAGE_CACHE", OrderedDict())
    monkeypatch.setattr(cover_lookup_runtime, "_REMOTE_IMAGE_CACHE_BYTES", 0)
    restarted_status, restarted_headers, restarted_body = card()

    assert (first_status, restarted_status) == (200, 200)
    assert restarted_body == first_body
    assert restarted_headers["content-type"] == "image/jpeg"
    assert fetches == [url], "the restarted app asked the provider again"
    assert len(rows.rows) == 1
    # Rows are read and written by key; the only other statement is the writer's bounded, indexed expiry.
    assert all("where cache_key = %s" in sql or "on conflict (cache_key)" in sql
               or "order by updated_at limit %s" in sql for sql in rows.statements)


def test_remote_card_preview_in_a_browse_only_app_reads_rows_but_never_writes(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_runtime

    rows = _RemotePreviewRows()
    monkeypatch.setattr(asgi_routes, "fetch_remote_cover_bytes", lambda image_url, **_kwargs: (b"tiny", "image/png"))
    monkeypatch.setattr(cover_lookup_runtime, "leased_connection", rows, raising=False)
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://app@127.0.0.1:1/remote_previews"
    app.config["SHARED_LIBRARY_BROWSE_ONLY"] = True
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app, "GET", "/utilities/cover-lookup/remote-image",
        query={"url": "https://images.example/browse-only.png", "size": "480"},
    )

    assert (status, body) == (200, b"tiny")
    assert rows.rows == {}
    assert all(sql.startswith("select") for sql in rows.statements)


def test_remote_candidate_image_download_does_not_block_cover_lookup_api(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    download_started = Event()
    release_download = Event()
    download_finished = Event()

    def held_remote_cover_fetch(_image_url, **_kwargs):
        download_started.set()
        release_download.wait()
        download_finished.set()
        return b"image-bytes", "image/jpeg"

    monkeypatch.setattr(asgi_routes, "fetch_remote_cover_bytes", held_remote_cover_fetch)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    async def exercise_concurrent_requests():
        image_request = asyncio.create_task(
            _run_asgi_request_async(
                asgi_app,
                "GET",
                "/utilities/cover-lookup/remote-image",
                query={"url": "https://images.example/slow.jpg"},
            )
        )
        while not download_started.is_set() and not image_request.done():
            await asyncio.sleep(0.001)
        tasks_request = asyncio.create_task(
            _run_asgi_request_async(asgi_app, "GET", "/utilities/cover-lookup/tasks")
        )
        tasks_status, _tasks_headers, tasks_body = await tasks_request
        image_still_loading = download_started.is_set() and not download_finished.is_set()
        release_download.set()
        image_status, _image_headers, image_body = await image_request
        return tasks_status, tasks_body, image_still_loading, image_status, image_body

    deadlock_watchdog = Timer(5, release_download.set)
    deadlock_watchdog.daemon = True
    deadlock_watchdog.start()
    try:
        tasks_status, tasks_body, image_still_loading, image_status, image_body = asyncio.run(
            exercise_concurrent_requests()
        )
    finally:
        release_download.set()
        deadlock_watchdog.cancel()

    assert tasks_status == 200
    assert _decode_json(tasks_body)["ok"] is True
    assert image_still_loading is True
    assert image_status == 200
    assert image_body == b"image-bytes"


def test_bulk_cover_preparation_does_not_block_cover_lookup_api(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    preparation_started = Event()
    release_preparation = Event()
    preparation_finished = Event()

    def held_preparation(**_kwargs):
        preparation_started.set()
        release_preparation.wait()
        preparation_finished.set()
        return {"started": True, "queued_count": 3}

    monkeypatch.setattr(asgi_routes, "start_manual_cover_refresh_request", held_preparation)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    async def exercise_concurrent_requests():
        preparation_request = asyncio.create_task(
            _run_asgi_request_async(
                asgi_app, "POST", "/utilities/fetch-covers-unsuccessful",
                json_body={"force_search": True},
            )
        )
        try:
            while not preparation_started.is_set() and not preparation_request.done():
                await asyncio.sleep(0.001)
            tasks_status, _tasks_headers, tasks_body = await _run_asgi_request_async(
                asgi_app, "GET", "/utilities/cover-lookup/tasks"
            )
            preparation_still_running = (
                preparation_started.is_set() and not preparation_finished.is_set()
            )
        finally:
            release_preparation.set()
            preparation_response = await preparation_request
        return tasks_status, tasks_body, preparation_still_running, preparation_response

    deadlock_watchdog = Timer(5, release_preparation.set)
    deadlock_watchdog.daemon = True
    deadlock_watchdog.start()
    try:
        tasks_status, tasks_body, still_running, preparation_response = asyncio.run(
            exercise_concurrent_requests()
        )
    finally:
        release_preparation.set()
        deadlock_watchdog.cancel()
        deadlock_watchdog.join()

    assert tasks_status == 200
    assert _decode_json(tasks_body)["ok"] is True
    assert still_running is True
    status, _headers, body = preparation_response
    assert status == 200
    assert _decode_json(body)["queued_count"] == 3


def test_asgi_cover_lookup_save_remote_queues_selected_candidate(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    queued_calls: list[dict[str, object]] = []
    update_calls: list[dict[str, object]] = []
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[
            {
                "id": "candidate-1",
                "art_kind": "cover",
                "url": "https://images.example/cover.jpg",
                "thumbnail_url": "https://images.example/thumb.jpg",
                "source": "manual",
                "source_label": "Manual URL",
                "width": 1000,
                "height": 1000,
            }
        ],
    )

    original_update_cover_lookup_task = asgi_routes.update_cover_lookup_task

    def recording_update_cover_lookup_task(task_id, **kwargs):
        update_calls.append({"task_id": task_id, **kwargs})
        return original_update_cover_lookup_task(task_id, **kwargs)

    monkeypatch.setattr(asgi_routes, "update_cover_lookup_task", recording_update_cover_lookup_task)
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **kwargs: queued_calls.append({"args": args, "kwargs": kwargs}),
    )
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={"album": _album_payload(track_path), "task_id": task_id, "candidate_id": "candidate-1"},
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["ok"] is True
    assert payload["queued"] is True
    assert payload["optimistic_cover_path"] == str(track_path.parent / "cover.jpg")
    assert payload["optimistic_remote_url"] == "https://images.example/cover.jpg"
    assert payload["optimistic_remote_thumbnail_url"] == "https://images.example/thumb.jpg"
    assert payload["optimistic_remote_source"] == "manual"
    assert payload["optimistic_remote_source_label"] == "Manual URL"
    assert payload["optimistic_remote_album_url"] == ""
    assert payload["optimistic_remote_width"] == 1000
    assert payload["optimistic_remote_height"] == 1000
    assert payload["optimistic_remote_cover"] is None
    assert payload["task"]["selected_candidate_id"] == "candidate-1"
    assert "gallery" not in payload
    assert update_calls[0]["config"] is app.config
    assert update_calls[0]["job_contract"]["job_kind"] == "save_remote_selection"
    assert update_calls[0]["job_contract"]["provider_groups"] == [
        "remote_image_download",
        "cover_writeback",
    ]
    assert len(queued_calls) == 1
    assert queued_calls[0]["args"][1] == track_path.parent
    assert queued_calls[0]["args"][2] == {str(track_path)}
    assert queued_calls[0]["kwargs"]["config"] is app.config
    assert queued_calls[0]["kwargs"]["logger"] is asgi_app.state.logger
    assert queued_calls[0]["kwargs"]["library_state"] is asgi_app.state.library_state
    assert queued_calls[0]["kwargs"]["user_agent"] == app.config["MUSICBRAINZ_USER_AGENT"]
    assert queued_calls[0]["kwargs"]["cover_selection_origin"] == "user"


def test_asgi_cover_lookup_save_remote_returns_the_linked_remote_card_for_a_display_only_cover(app, monkeypatch):
    # B10/UI-2: a linked-only cover writes no file, so Cover Look Up reopens with this REMOTE card selected at once.
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks
    from music_app.services.cover_state import active_remote_cover_for_track_paths

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Linked Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    candidate = {
        "id": "spotify-1",
        "art_kind": "cover",
        "url": "https://images.example/spotify.jpg",
        "thumbnail_url": "https://images.example/spotify-thumb.jpg",
        "source": "spotify",
        "source_label": "Spotify",
        "album_url": "https://open.example/album/1",
        "width": 640,
        "height": 640,
        "display_only": True,
    }
    cover_lookup_tasks.update_cover_lookup_task(task_id, status="completed", possible_matches=[candidate])
    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_save_remote_task", lambda *args, **kwargs: None)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={"album": _album_payload(track_path), "task_id": task_id, "candidate_id": "spotify-1"},
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["optimistic_cover_path"] == ""
    # The same card the gallery lists once the worker persists the linked cover.
    persisted = active_remote_cover_for_track_paths({str(track_path): {
        "remote_cover_url": candidate["url"],
        "remote_cover_thumbnail_url": candidate["thumbnail_url"],
        "remote_cover_source": candidate["source"],
        "remote_cover_source_label": candidate["source_label"],
        "remote_cover_album_url": candidate["album_url"],
        "remote_cover_width": candidate["width"],
        "remote_cover_height": candidate["height"],
    }}, {str(track_path)})
    assert payload["optimistic_remote_cover"] == persisted
    assert payload["optimistic_remote_cover"]["resolution"] == "640x640"


@pytest.mark.parametrize(
    ("source", "source_label", "expected_display_only"),
    [
        ("apple", "Apple Music", False),
        ("deezer", "Deezer", False),
        ("youtube_music", "YouTube Music", False),
        ("spotify", "Spotify", True),
    ],
)
def test_asgi_cover_lookup_save_remote_honors_serialized_provider_storage_policy(
    app,
    monkeypatch,
    source,
    source_label,
    expected_display_only,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / source / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    candidate = cover_candidate_to_lookup_match(
        CoverCandidate(
            source=source,
            url=f"https://images.example/{source}.jpg",
            width=1600,
            height=1600,
            score=0.99,
            debug_payload={
                "source_label": source_label,
                "thumbnail_url": f"https://images.example/{source}-thumb.jpg",
                "album_url": f"https://catalog.example/{source}/album-1",
            },
        ),
        lookup_group="service",
    )
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
    )
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[candidate],
    )
    queued_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **kwargs: queued_calls.append({"args": args, "kwargs": kwargs}),
    )
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={
            "album": _album_payload(track_path),
            "task_id": task_id,
            "candidate_id": candidate["id"],
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert candidate["display_only"] is expected_display_only
    assert payload["optimistic_cover_path"] == (
        "" if expected_display_only else str(track_path.parent / "cover.jpg")
    )
    assert payload["optimistic_remote_source"] == source
    assert len(queued_calls) == 1
    queued_image = queued_calls[0]["args"][4]
    assert queued_image["source"] == source
    assert queued_image["display_only"] is expected_display_only


def test_asgi_cover_lookup_save_remote_allows_explicit_secondary_art_selection_from_any_provider(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    candidate = cover_candidate_to_lookup_match(
        CoverCandidate(
            source="cover_art_archive",
            url="https://images.example/caa-booklet.jpg",
            debug_payload={"art_kind": "other", "art_label": "Booklet"},
        ),
        lookup_group="cover_art_archive",
    )
    candidate["display_only"] = True  # Existing snapshots used the old preview-only policy.
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
    )
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[candidate],
    )
    queued_calls = []
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **kwargs: queued_calls.append({"args": args, "kwargs": kwargs}),
    )
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={
            "album": _album_payload(track_path),
            "task_id": task_id,
            "candidate_id": candidate["id"],
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["queued"] is True
    assert payload["optimistic_cover_path"] == str(track_path.parent / "cover.jpg")
    assert len(queued_calls) == 1
    assert queued_calls[0]["args"][4]["art_kind"] == "other"
    assert queued_calls[0]["args"][4]["display_only"] is False


def test_asgi_cover_lookup_save_remote_rejects_obsolete_snapshot_generation_before_queueing(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    reset_cover_lookup_runtime_state()
    repository_reads = []

    class CurrentSnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            repository_reads.append(album_id)
            return {
                "album_id": album_id,
                "search_generation": "current-generation",
                "status": "completed",
                "candidates": [{
                    "id": "same-candidate-id",
                    "art_kind": "cover",
                    "url": "https://private-provider.example/current-cover.jpg",
                }],
            }

    def forbidden_save(*_args, **_kwargs):
        pytest.fail("An obsolete snapshot must not create or queue a save task")

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", CurrentSnapshotRepository)
    monkeypatch.setattr(asgi_routes, "create_cover_lookup_task", forbidden_save)
    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_save_remote_task", forbidden_save)
    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={
            "album": {**_album_payload(track_path), "album_id": 41},
            "snapshot_generation": "obsolete-generation",
            "candidate_id": "same-candidate-id",
        },
    )
    assert status == 404
    assert _decode_json(body) == {
        "ok": False,
        "error": "Saved cover candidate generation was not found",
    }
    assert repository_reads == [41]
    assert list_cover_lookup_tasks(config=app.config) == []


def test_asgi_cover_lookup_save_remote_accepts_equivalent_snapshot_uuid_after_restart(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    queued_calls: list[dict[str, object]] = []
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
        config=app.config,
    )
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        config=app.config,
        status="completed",
        progress=100,
        finished_at="2026-10-24T00:00:00+00:00",
        result_kind="possible-matches",
    )
    generation = UUID(task_id)
    reset_cover_lookup_runtime_state()
    assert [task["id"] for task in list_cover_lookup_tasks(config=app.config)] == [task_id]

    class PersistedSnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            assert album_id == 41
            return {
                "album_id": album_id,
                "search_generation": str(generation),
                "status": "completed",
                "candidates": [{
                    "id": "youtube-candidate",
                    "art_kind": "cover",
                    "url": "https://images.example/youtube.jpg",
                    "source": "youtube",
                }],
            }

    monkeypatch.setattr(
        asgi_routes,
        "AlbumCoverCandidateSnapshotRepository",
        PersistedSnapshotRepository,
    )
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **kwargs: queued_calls.append({"args": args, "kwargs": kwargs}),
    )

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={
            "album": {**_album_payload(track_path), "album_id": 41},
            "task_id": generation.hex,
            "snapshot_generation": generation.hex,
            "candidate_id": "youtube-candidate",
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["ok"] is True
    assert payload["task"]["id"] == generation.hex
    assert len(queued_calls) == 1
    assert queued_calls[0]["args"][0] == generation.hex
    assert queued_calls[0]["args"][4]["url"] == "https://images.example/youtube.jpg"


def test_asgi_cover_lookup_save_remote_accepts_canonical_snapshot_uuid_for_live_task(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    queued_calls: list[dict[str, object]] = []
    commit_guard_states: list[dict[str, object]] = []
    persisted_calls: list[dict[str, object]] = []
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
    )
    canonical_generation = str(UUID(task_id))
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[{
            "id": "generation-a-candidate",
            "art_kind": "cover",
            "url": "https://images.example/generation-a.jpg",
            "source": "apple",
        }],
    )

    class CurrentSnapshotRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            assert album_id == 41
            return {
                "album_id": album_id,
                "search_generation": str(UUID(int=2)),
                "status": "running",
                "candidates": [{
                    "id": "generation-b-candidate",
                    "art_kind": "cover",
                    "url": "https://images.example/generation-b.jpg",
                }],
            }

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", CurrentSnapshotRepository)
    monkeypatch.setattr(
        asgi_routes.state_service,
        "run_authoritative_cover_commit_for_state",
        lambda state, commit_action: (
            commit_guard_states.append(state),
            commit_action(),
        )[1],
    )

    def fake_persist_cover_selection(track_paths, cover_path, **kwargs):
        commit_guard = kwargs.get("commit_guard")
        assert callable(commit_guard)
        commit_result = commit_guard(lambda: "committed")
        persisted_calls.append({
            "track_paths": track_paths,
            "cover_path": cover_path,
            "kwargs": kwargs,
            "commit_result": commit_result,
        })
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}

    monkeypatch.setattr(
        asgi_routes,
        "persist_cover_selection_for_tracks",
        fake_persist_cover_selection,
    )
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **kwargs: queued_calls.append({"args": args, "kwargs": kwargs}),
    )
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={
            "album": {**_album_payload(track_path), "album_id": 41},
            "task_id": canonical_generation,
            "snapshot_generation": canonical_generation,
            "candidate_id": "generation-a-candidate",
        },
    )

    assert status == 200
    assert _decode_json(body)["task"]["selected_candidate_id"] == "generation-a-candidate"
    assert len(queued_calls) == 1
    assert queued_calls[0]["args"][0] == task_id
    assert queued_calls[0]["args"][4]["url"] == "https://images.example/generation-a.jpg"
    persist_callback = queued_calls[0]["kwargs"]["persist_cover_selection_for_tracks"]
    persisted_cover = track_path.parent / "cover.jpg"
    assert persist_callback(
        {str(track_path)},
        persisted_cover,
        cover_selection_origin="user",
        explicit_selection=True,
    ) == {"album_rows_updated": 1, "track_file_rows_updated": 1}
    assert commit_guard_states == [app.library_state]
    assert persisted_calls[0]["commit_result"] == "committed"


def test_asgi_cover_lookup_save_remote_queues_candidate_from_persisted_snapshot(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    queued_calls: list[dict[str, object]] = []
    repository_calls: list[int] = []
    reset_cover_lookup_runtime_state()

    class FakeRepository:
        def __init__(self, selected_config):
            assert selected_config is app.config

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            repository_calls.append(album_id)
            return {
                "album_id": album_id,
                "search_generation": "saved-generation",
                "search_kind": "automatic",
                "status": "completed",
                "revision": 4,
                "candidates": [
                    {
                        "id": "saved-candidate",
                        "art_kind": "cover",
                        "url": "https://images.example/saved.jpg",
                        "source": "apple",
                        "source_label": "Apple Music",
                        "width": 1400,
                        "height": 1400,
                    }
                ],
                "best_candidate_id": "saved-candidate",
            }

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **kwargs: queued_calls.append({"args": args, "kwargs": kwargs}),
    )
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={
            "album": {**_album_payload(track_path), "album_id": 41},
            "snapshot_generation": "saved-generation",
            "candidate_id": "saved-candidate",
        },
    )

    assert status == 200
    payload = _decode_json(body)
    assert payload["ok"] is True
    assert payload["task"]["selected_candidate_id"] == "saved-candidate"
    assert repository_calls == [41]
    assert len(queued_calls) == 1
    assert queued_calls[0]["args"][4]["url"] == "https://images.example/saved.jpg"
    assert queued_calls[0]["kwargs"]["cover_selection_origin"] == "user"
    assert queued_calls[0]["kwargs"]["notification_action_taken"] is True
    assert list_cover_lookup_tasks(config=app.config) == []


def test_asgi_cover_lookup_save_remote_uses_requested_snapshot_candidate_when_task_exists(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    queued_calls: list[dict[str, object]] = []
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
    )
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[
            {
                "id": "task-candidate",
                "art_kind": "cover",
                "url": "https://images.example/task.jpg",
                "source": "apple",
            }
        ],
    )

    class FakeRepository:
        def __init__(self, selected_config):
            assert selected_config is app.config

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            assert album_id == 41
            return {
                "album_id": album_id,
                "search_generation": "saved-generation",
                "search_kind": "automatic",
                "status": "completed",
                "revision": 4,
                "candidates": [
                    {
                        "id": "saved-candidate",
                        "art_kind": "cover",
                        "url": "https://images.example/saved.jpg",
                        "source": "apple",
                        "source_label": "Apple Music",
                        "width": 1400,
                        "height": 1400,
                    }
                ],
                "best_candidate_id": "saved-candidate",
            }

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **kwargs: queued_calls.append({"args": args, "kwargs": kwargs}),
    )
    asgi_app = _make_wave_d_app(app)

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={
            "album": {**_album_payload(track_path), "album_id": 41},
            "task_id": task_id,
            "snapshot_generation": "saved-generation",
            "candidate_id": "saved-candidate",
        },
    )

    assert status == 200
    assert _decode_json(body)["task"]["selected_candidate_id"] == "saved-candidate"
    assert len(queued_calls) == 1
    assert queued_calls[0]["args"][4]["url"] == "https://images.example/saved.jpg"


def test_asgi_cover_lookup_save_remote_saves_prior_generation_choice_on_the_reused_task(app, monkeypatch):
    """FTC-COVERS-031: after a repeated search reuses the album's task, generation A's choice still saves."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    queued_calls: list[dict[str, object]] = []
    reset_cover_lookup_runtime_state()
    generation_a = "0f8d2a1e-3b4c-4d5e-8f90-a1b2c3d4e5f6"
    generation_b = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
    choice_a = {"id": "candidate-a", "art_kind": "cover", "url": "https://images.example/a.jpg", "source": "apple"}
    candidate_b = {"id": "candidate-b", "art_kind": "cover", "url": "https://images.example/b.jpg", "source": "apple"}
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    # The reused task runs generation B and retains generation A's card as its retained prefix.
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="running",
        search_generation=generation_b,
        possible_matches=[choice_a, candidate_b],
        retained_candidate_count=1,
    )

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            return {
                "album_id": album_id,
                "search_generation": generation_b,
                "search_kind": "manual",
                "status": "running",
                "candidates": [choice_a, candidate_b],
            }

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **kwargs: queued_calls.append({"args": args, "kwargs": kwargs}),
    )
    asgi_app = _make_wave_d_app(app)

    def save(candidate_id, *, named_task=generation_a):
        return _run_asgi_request(
            asgi_app,
            "POST",
            "/utilities/cover-lookup/save-remote",
            json_body={
                "album": {**_album_payload(track_path), "album_id": 41},
                # An older client names generation A as the task; the current one names the reused task.
                "task_id": named_task,
                "snapshot_generation": generation_a,
                "candidate_id": candidate_id,
            },
        )

    status, _headers, body = save("candidate-b")
    assert status == 404, "a card generation A never showed does not save under generation A"
    assert queued_calls == []

    status, _headers, body = save("candidate-a")
    assert status == 200
    payload = _decode_json(body)
    assert payload["task"]["id"] == task_id
    assert payload["task"]["selected_candidate_id"] == "candidate-a"
    assert len(queued_calls) == 1
    assert queued_calls[0]["args"][4]["url"] == "https://images.example/a.jpg"
    assert queued_calls[0]["kwargs"]["notification_action_taken"] is True, "a completed search's choice reads Art chosen"

    queued_calls.clear()
    cover_lookup_tasks.update_cover_lookup_task(
        task_id, status="running", search_generation=generation_b,
        possible_matches=[choice_a, candidate_b], retained_candidate_count=1,
    )
    status, _headers, body = save("candidate-a", named_task=task_id)
    assert status == 200
    assert _decode_json(body)["task"]["selected_candidate_id"] == "candidate-a"
    assert queued_calls[0]["kwargs"]["notification_action_taken"] is True


def test_asgi_cover_lookup_save_remote_recovers_task_from_snapshot_generation(
    app,
    monkeypatch,
):
    from uuid import UUID

    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    reset_cover_lookup_runtime_state()
    candidate = {
        "id": "saved-candidate",
        "art_kind": "cover",
        "url": "https://images.example/saved.jpg",
        "source": "apple",
    }
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
    )
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="running",
        possible_matches=[candidate],
    )
    snapshot_generation = str(UUID(task_id))

    class FakeRepository:
        def __init__(self, selected_config):
            assert selected_config is app.config

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 41

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            return {
                "album_id": album_id,
                "search_generation": snapshot_generation,
                "search_kind": "manual",
                "status": "running",
                "revision": 1,
                "candidates": [candidate],
                "best_candidate_id": candidate["id"],
            }

    queued_calls = []
    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda queued_task_id, *_args, **kwargs: queued_calls.append({
            "task_id": queued_task_id,
            "kwargs": kwargs,
        }),
    )

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={
            "album": {**_album_payload(track_path), "album_id": 41},
            "snapshot_generation": snapshot_generation,
            "candidate_id": candidate["id"],
        },
    )

    assert status == 200
    assert _decode_json(body)["task"]["id"] == task_id
    assert [call["task_id"] for call in queued_calls] == [task_id]
    assert queued_calls[0]["kwargs"]["notification_action_taken"] is False


def test_asgi_cover_lookup_save_remote_keeps_action_taken_through_background_completion(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        config=app.config,
        status="completed",
        finished_at="2026-05-18T05:00:00+00:00",
        possible_matches=[
            {
                "id": "candidate-1",
                "art_kind": "cover",
                "url": "https://images.example/cover.jpg",
                "source": "manual",
                "source_label": "Manual URL",
            }
        ],
    )
    queued_calls = []
    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *_args, **kwargs: queued_calls.append(kwargs),
    )
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={"album": _album_payload(track_path), "task_id": task_id, "candidate_id": "candidate-1"},
    )
    queued_task = next(
        task for task in cover_lookup_tasks.list_cover_lookup_tasks(config=app.config) if task["id"] == task_id
    )
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        config=app.config,
        status="completed",
        progress=100,
        progress_label="Completed",
        finished_at="2026-05-18T05:00:05+00:00",
        selected_candidate_id="candidate-1",
        result_kind="cover-updated",
        notification_action_taken=True,
    )

    assert status == 200
    response_task = _decode_json(body)["task"]
    assert response_task["status"] == "running"
    assert response_task["result_kind"] == ""
    assert response_task["finished_at"] is None
    assert response_task["save_generation"]
    assert queued_calls[0]["save_generation"] == response_task["save_generation"]
    assert queued_calls[0]["notification_action_taken"] is True
    assert queued_task["status"] == "running"
    assert queued_task["save_generation"] == response_task["save_generation"]
    assert queued_task["notification_action_taken"] is False
    completed_task = next(
        task for task in cover_lookup_tasks.list_cover_lookup_tasks(config=app.config) if task["id"] == task_id
    )
    assert completed_task["notification_action_taken"] is True
    assert completed_task["notification_completed_at"] == "2026-05-18T05:00:00+00:00"
    persisted_task = next(
        task for task in app.config["_TEST_COVER_LOOKUP_NOTIFICATIONS"] if task["id"] == task_id
    )
    assert persisted_task["notification_action_taken"] is True
    assert persisted_task["notification_completed_at"] == "2026-05-18T05:00:00+00:00"


def test_asgi_cover_lookup_save_remote_failure_remains_unactioned_and_not_bulk_clearable(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    original_lookup_completed_at = "2026-05-18T05:00:00+00:00"
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        config=app.config,
        status="completed",
        finished_at=original_lookup_completed_at,
        possible_matches=[
            {
                "id": "candidate-1",
                "art_kind": "cover",
                "url": "https://images.example/cover.jpg",
                "source": "manual",
                "source_label": "Manual URL",
            }
        ],
    )
    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_save_remote_task", lambda *_args, **_kwargs: None)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    save_status, _save_headers, _save_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={"album": _album_payload(track_path), "task_id": task_id, "candidate_id": "candidate-1"},
    )
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        config=app.config,
        status="failed",
        progress=100,
        progress_label="Save failed",
        finished_at="2026-05-18T05:00:05+00:00",
        message="Failed to download the selected cover",
    )
    failed_task = next(
        task for task in cover_lookup_tasks.list_cover_lookup_tasks(config=app.config) if task["id"] == task_id
    )
    actioned_task_ids = [
        task["id"]
        for task in cover_lookup_tasks.list_cover_lookup_tasks(config=app.config)
        if task["notification_action_taken"]
    ]
    clear_status, _clear_headers, clear_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/tasks/clear-completed",
        json_body={"task_ids": actioned_task_ids},
    )

    assert save_status == 200
    assert failed_task["status"] == "failed"
    assert failed_task["progress_label"] == "Save failed"
    assert failed_task["notification_action_taken"] is False
    assert failed_task["notification_completed_at"] == original_lookup_completed_at
    assert actioned_task_ids == []
    assert clear_status == 200
    clear_payload = _decode_json(clear_body)
    assert clear_payload["removed_count"] == 0
    assert [task["id"] for task in clear_payload["tasks"]] == [task_id]


def test_asgi_cover_lookup_save_remote_validates_task_and_candidate_before_queueing(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[
            {"id": "candidate-other", "art_kind": "cover", "url": "https://images.example/other.jpg"},
            {"id": "candidate-preview", "art_kind": "preview", "url": "https://images.example/preview.jpg"},
        ],
    )

    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("Invalid selections must not queue")),
    )
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    missing_task_status, _missing_task_headers, missing_task_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={"album": _album_payload(track_path), "task_id": "missing-task", "candidate_id": "candidate-1"},
    )
    missing_candidate_status, _missing_candidate_headers, missing_candidate_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={"album": _album_payload(track_path), "task_id": task_id, "candidate_id": "candidate-missing"},
    )
    preview_status, _preview_headers, preview_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={"album": _album_payload(track_path), "task_id": task_id, "candidate_id": "candidate-preview"},
    )

    assert missing_task_status == 404
    assert _decode_json(missing_task_body) == {"ok": False, "error": "Lookup task not found"}
    assert missing_candidate_status == 404
    assert _decode_json(missing_candidate_body) == {
        "ok": False,
        "error": "Selected remote candidate was not found",
    }
    assert preview_status == 400
    assert _decode_json(preview_body) == {
        "ok": False,
        "error": "This remote image is preview-only and cannot be selected as the album cover",
    }


def test_asgi_cover_lookup_save_remote_rejects_unsafe_roots_and_queues_distributed_albums(
    app,
    monkeypatch,
    tmp_path: Path,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_tasks
    from music_app.services.library_roots import save_library_root_settings

    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Artist" / "Album").resolve()
    lp_one = (album_root / "LP 1" / "one.mp3").resolve()
    lp_two = (album_root / "LP 2" / "two.mp3").resolve()
    traversal_target = (tmp_path / "Outside" / "Artist" / "Album" / "outside.mp3").resolve()
    other_root = (tmp_path / "OtherLibrary").resolve()
    cross_root_track = (other_root / "Artist" / "Album" / "two.mp3").resolve()
    mixed_album_track = (library_root / "Artist" / "Other Album" / "three.mp3").resolve()
    for track_path in (lp_one, lp_two, traversal_target, cross_root_track, mixed_album_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
        app.library_state["file_cache"][str(track_path)] = {"path": str(track_path)}
    valid_album = {
        "name": "Test Album",
        "album_artist": "Test Artist",
        "year": 2001,
        "edition": "",
        "tracks": [{"path": str(lp_one)}, {"path": str(lp_two)}],
    }
    traversal_album = {
        **valid_album,
        "tracks": [{"path": str(library_root / ".." / "Outside" / "Artist" / "Album" / "outside.mp3")}],
    }
    mixed_unsafe_album = {
        **valid_album,
        "tracks": [{"path": str(lp_one)}, {"path": str(library_root / ".." / "Outside" / "Artist" / "Album" / "outside.mp3")}],
    }
    cross_root_album = {
        **valid_album,
        "tracks": [{"path": str(lp_one)}, {"path": str(cross_root_track)}],
    }
    mixed_album_folders = {
        **valid_album,
        "tracks": [{"path": str(lp_one)}, {"path": str(mixed_album_track)}],
    }
    queued_calls: list[dict[str, object]] = []

    save_library_root_settings(
        app.config,
        {
            "main_library_roots": [
                {"id": "main-1", "path": str(library_root), "layout_mode": "artist"},
                {"id": "main-2", "path": str(other_root), "layout_mode": "artist"},
            ],
        },
    )
    reset_cover_lookup_runtime_state()
    task_id, _ = cover_lookup_tasks.create_cover_lookup_task(valid_album, {str(lp_one), str(lp_two)})
    candidate = {"id": "candidate-1", "art_kind": "cover", "url": "https://images.example/cover.jpg"}
    cover_lookup_tasks.update_cover_lookup_task(
        task_id,
        status="completed",
        possible_matches=[candidate],
    )

    monkeypatch.setattr(
        asgi_routes,
        "queue_cover_lookup_save_remote_task",
        lambda *args, **kwargs: queued_calls.append({"args": args, "kwargs": kwargs}),
    )
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    valid_status, _valid_headers, valid_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/save-remote",
        json_body={"album": valid_album, "task_id": task_id, "candidate_id": "candidate-1"},
    )
    invalid_payloads = [traversal_album, mixed_unsafe_album]
    for album in invalid_payloads:
        assert asgi_routes.resolve_album_context(app.config, album) is None
        invalid_task_id, _ = cover_lookup_tasks.create_cover_lookup_task(
            album,
            {str(track["path"]) for track in album["tracks"]},
        )
        cover_lookup_tasks.update_cover_lookup_task(
            invalid_task_id,
            status="completed",
            possible_matches=[candidate],
        )
        status, _headers, body = _run_asgi_request(
            asgi_app,
            "POST",
            "/utilities/cover-lookup/save-remote",
            json_body={"album": album, "task_id": invalid_task_id, "candidate_id": "candidate-1"},
        )
        assert status == 400
        assert _decode_json(body) == {"ok": False, "error": "Album root could not be resolved"}

    for album in (cross_root_album, mixed_album_folders):
        distributed_task_id, _ = cover_lookup_tasks.create_cover_lookup_task(
            album,
            {str(track["path"]) for track in album["tracks"]},
        )
        cover_lookup_tasks.update_cover_lookup_task(
            distributed_task_id,
            status="completed",
            possible_matches=[candidate],
        )
        status, _headers, body = _run_asgi_request(
            asgi_app,
            "POST",
            "/utilities/cover-lookup/save-remote",
            json_body={"album": album, "task_id": distributed_task_id, "candidate_id": "candidate-1"},
        )
        assert status == 200, body

    assert valid_status == 200
    assert _decode_json(valid_body)["optimistic_cover_path"] == str(album_root / "cover.jpg")
    assert len(queued_calls) == 3
    assert queued_calls[0]["args"][1] == album_root
    assert queued_calls[1]["args"][1] == lp_one.parent
    assert queued_calls[2]["args"][1] == lp_one.parent
    assert not (traversal_target.parent / "cover.jpg").exists()
    assert not (library_root / "Artist" / "cover.jpg").exists()
    assert not (tmp_path / "cover.jpg").exists()


def test_asgi_cover_lookup_gallery_rebinds_persisted_notification_after_album_identity_change(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "build_cover_state_entries_by_paths",
        lambda _self, _paths: {},
    )

    track_path = (
        app.config["MUSIC_DIR"]
        / "Аквариум"
        / "Сергей Курёхин в Аквариуме"
        / "CD2"
        / "01.mp3"
    ).resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    _seed_album_state(app.library_state, track_path)

    stale_album = {
        "album_id": 418526,
        "key": "аквариум::сергей курёхин в аквариуме: концерт в жуковском",
        "name": "Сергей Курёхин в Аквариуме: Концерт в Жуковском",
        "tracks": [],
    }
    persisted_task = {
        "id": "persisted-stale-notification",
        "status": "completed",
        "track_paths": [str(track_path)],
        "possible_matches": [
            {
                "id": "preserved-candidate",
                "art_kind": "cover",
                "url": "https://images.example/preserved.jpg",
            }
        ],
        "album_payload": stale_album,
    }
    resolved_context_calls = []

    class FakeRepository:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            assert track_paths == {str(track_path)}
            return 641037

        def resolve_album_track_context(self, *, album_id, album_key):
            resolved_context_calls.append((album_id, album_key))
            assert album_id == 641037
            assert album_key is None
            return {
                "album_id": 641037,
                "album_key": "аквариум::сергей курёхин в «аквариуме»::концерт в жуковском",
                "track_paths": [str(track_path)],
            }

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            assert album_id == 641037
            return None

    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeRepository)
    monkeypatch.setattr(
        asgi_routes,
        "AlbumIdentityLineageRepository",
        lambda _config: SimpleNamespace(resolve=lambda **_kwargs: {"status": "unresolved", "album": None, "choices": []}),
    )
    monkeypatch.setattr(asgi_routes, "cover_lookup_result", lambda _task_id: {})
    monkeypatch.setattr(
        asgi_routes,
        "load_cover_lookup_notification",
        lambda _config, task_id: persisted_task if task_id == persisted_task["id"] else None,
        raising=False,
    )
    # The route reads the task through cover_lookup_tasks.read_cover_lookup_task.
    monkeypatch.setattr(
        asgi_routes,
        "read_cover_lookup_task",
        lambda task_id, *, config: persisted_task if task_id == persisted_task["id"] else {},
    )

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/gallery",
        json_body={"album": stale_album, "task_id": persisted_task["id"]},
    )
    payload = _decode_json(body)

    assert status == 200
    assert payload["ok"] is True
    assert "album_root" not in payload
    assert payload["task"]["id"] == persisted_task["id"]
    assert payload["task"]["possible_matches"][0]["id"] == "preserved-candidate"
    assert resolved_context_calls == [(641037, None)]


def test_asgi_cover_refresh_routes_preserve_manual_payloads_and_cancel_status(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import state as state_module

    monkeypatch.setattr("music_app.services.problematic_albums.load_ignored_repair_keys", lambda _config: set())
    monkeypatch.setattr("music_app.services.problematic_albums.load_separate_release_keys", lambda _config: set())
    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    _seed_album_state(app.library_state, track_path)
    app.library_state["covers_in_progress"] = True

    single_refresh_calls: list[dict[str, object]] = []
    background_refresh_calls: list[dict[str, object]] = []
    cache_snapshot_calls: list[dict[str, object]] = []
    unsuccessful_refresh_calls: list[dict[str, object]] = []
    bulk_start_calls: list[dict[str, object]] = []

    def fake_refresh_cover_artwork_for_track_paths_for_state(
        library_state,
        config,
        logger,
        track_paths,
        *,
        force_search,
    ):
        single_refresh_calls.append(
            {
                "library_state": library_state,
                "config": config,
                "logger": logger,
                "track_paths": track_paths,
                "force_search": force_search,
            }
        )
        return {
            "processed": 1,
            "downloaded": 1,
            "skipped": 0,
            "failed": 0,
            "job_results": [{"path": str(track_path), "status": "downloaded"}],
        }

    monkeypatch.setattr(
        asgi_routes.state_service,
        "refresh_cover_artwork_for_track_paths_for_state",
        fake_refresh_cover_artwork_for_track_paths_for_state,
    )

    def fake_start_background_refresh_for_state(library_state, config, logger, **kwargs):
        background_refresh_calls.append(
            {
                "library_state": library_state,
                "config": config,
                "logger": logger,
                "force": kwargs.get("force"),
                "scan_mode": kwargs.get("scan_mode"),
            }
        )

    monkeypatch.setattr(
        asgi_routes.state_service,
        "start_background_refresh_for_state",
        fake_start_background_refresh_for_state,
    )

    def fake_unsuccessful_cover_candidate_entries(config):
        cache_snapshot_calls.append({"config": config})
        return {"snap": {"path": "snap"}}

    monkeypatch.setattr(
        asgi_routes.state_service,
        "unsuccessful_cover_candidate_entries",
        fake_unsuccessful_cover_candidate_entries,
    )

    prepared_request = object()

    def fake_refresh_unsuccessful_cover_artwork_for_state(library_state, config, logger, *, force_search, prepared=None):
        assert prepared is prepared_request
        unsuccessful_refresh_calls.append(
            {
                "library_state": library_state,
                "config": config,
                "logger": logger,
                "force_search": force_search,
            }
        )
        return {"processed": 3}

    monkeypatch.setattr(
        asgi_routes.state_service,
        "refresh_unsuccessful_cover_artwork_for_state",
        fake_refresh_unsuccessful_cover_artwork_for_state,
    )

    def fake_start_manual_cover_refresh_request(**kwargs):
        bulk_start_calls.append(
            {
                "config": kwargs.get("config"),
                "logger": kwargs.get("logger"),
                "state": kwargs["get_state"](),
                "snapshot": kwargs["get_file_cache_snapshot"](),
                "submit_cover_job": kwargs.get("submit_cover_job"),
                "force_search": kwargs.get("force_search"),
                "defer_preparation": kwargs.get("defer_preparation"),
            }
        )
        kwargs["refresh_unsuccessful_cover_artwork"](force_search=True, prepared=prepared_request)
        return {
            "started": True,
            "already_running": False,
            "queued_after_indexing": False,
            "queued_count": 3,
            "current_folder": "Artist/Album",
        }

    monkeypatch.setattr(asgi_routes, "start_manual_cover_refresh_request", fake_start_manual_cover_refresh_request)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        asgi_routes,
        "find_problematic_album_by_track_paths_in_state",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("Cover refresh must not build the global Problematic Files payload")
        ),
        raising=False,
    )
    detail_calls: list[set[str]] = []

    class AlbumsByTrackPaths:
        """The fetched album and its Problematic Files detail, read from Postgres by the requested paths."""

        def __init__(self, config):
            assert config is app.config

        def build_album_payloads_by_track_paths(self, track_paths):
            return [{"key": "album-1"}] if track_paths == {str(track_path)} else []

        def build_problematic_album_payload_by_track_paths(self, track_paths):
            detail_calls.append(set(track_paths))
            return {"key": "album-1"}

    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", AlbumsByTrackPaths)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge("manual cover-refresh routes must use ASGI state")

    single_status, _single_headers, single_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/fetch-cover",
        json_body={"album": _album_payload(track_path)},
    )
    bulk_status, _bulk_headers, bulk_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/fetch-covers-unsuccessful",
        json_body={"force_search": True},
    )
    cancel_status, _cancel_headers, cancel_body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cancel-cover-scan",
    )

    single_payload = _decode_json(single_body)
    assert single_status == 200
    assert single_payload["mode"] == "manual-single"
    assert single_payload["force_search_used"] is True
    assert single_payload["processed_count"] == 1
    assert single_payload["job_result"] == {"path": str(track_path), "status": "downloaded"}
    assert single_payload["updated_album"]["key"] == "album-1"
    assert single_payload["updated_problematic_album"] == {"key": "album-1"}
    assert detail_calls == [{str(track_path)}]
    assert single_refresh_calls == [
        {
            "library_state": asgi_app.state.library_state,
            "config": app.config,
            "logger": asgi_app.state.logger,
            "track_paths": {str(track_path)},
            "force_search": True,
        }
    ]
    bulk_payload = _decode_json(bulk_body)
    assert bulk_status == 200
    assert bulk_payload["mode"] == "manual-bulk"
    assert bulk_payload["started"] is True
    assert bulk_payload["queued_count"] == 3
    assert bulk_payload["force_search_used"] is True
    assert bulk_start_calls == [
        {
            "config": app.config,
            "logger": asgi_app.state.logger,
            "state": asgi_app.state.library_state,
            "snapshot": {"snap": {"path": "snap"}},
            "submit_cover_job": asgi_routes.state_service._COVER_EXECUTOR.submit,
            "force_search": True,
            "defer_preparation": True,
        }
    ]
    # The batch plans from the indexed poor-art candidates by key, and starts no scan (audit 2026-12-09, L15).
    assert background_refresh_calls == []
    assert cache_snapshot_calls == [{"config": app.config}]
    assert unsuccessful_refresh_calls == [
        {
            "library_state": asgi_app.state.library_state,
            "config": app.config,
            "logger": asgi_app.state.logger,
            "force_search": True,
        }
    ]
    assert cancel_status == 200
    assert _decode_json(cancel_body) == {"ok": True, "cancelled": True, "covers_in_progress": False}
    assert asgi_app.state.library_state["covers_in_progress"] is False


def test_asgi_cover_refresh_manual_single_returns_500_on_refresh_failure(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    log_calls: list[dict[str, object]] = []

    def fail_refresh(*_args, **_kwargs):
        raise RuntimeError("boom")

    def fake_log_app_event(config, logger, message, **kwargs):
        log_calls.append({"config": config, "logger": logger, "message": message, **kwargs})

    monkeypatch.setattr(asgi_routes.state_service, "refresh_cover_artwork_for_track_paths_for_state", fail_refresh)
    monkeypatch.setattr(asgi_routes, "log_app_event", fake_log_app_event)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()

    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/fetch-cover",
        json_body={"album": _album_payload(track_path)},
    )

    assert status == 500
    assert _decode_json(body) == {"ok": False, "error": "boom"}
    assert log_calls == [
        {
            "config": app.config,
            "logger": asgi_app.state.logger,
            "message": "Cover art update failed",
            "history_scope": HistoryScope(account_id=1, library_id=1, origin_kind="request"),
            "level": "error",
            "history": True,
            "artist": "Test Artist",
            "album": "Test Album",
            "error": "boom",
            "mode": "manual",
        }
    ]


def test_local_cover_selection_uses_postgres_inventory_with_empty_runtime_state(app, monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    original_seed = _seed_album_state
    inventory = {}

    def seed_database_inventory(state, track_path):
        original_seed(state, track_path)
        inventory.update({path: {**entry, "title": "Song"} for path, entry in state["file_cache"].items()})
        state["file_cache"] = {}
        state["albums"] = []

    def selected_entries(self, paths):
        return {path: inventory[path] for path in paths if path in inventory}

    def selected_albums(self, paths):
        return [{"key": "artist-album", "tracks": [
            {**entry, "path": path} for path, entry in selected_entries(self, paths).items()
        ]}]

    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://unused@localhost/test"
    monkeypatch.setitem(globals(), "_seed_album_state", seed_database_inventory)
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_track_file_entries_by_paths", selected_entries)
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths", selected_entries)
    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_album_payloads_by_track_paths", selected_albums)
    test_asgi_local_cover_selection_persists_before_success_and_logs_safe_completion(app, monkeypatch)


@pytest.mark.parametrize("cached", [False, True])
def test_cover_gallery_reads_saved_remote_cover_from_postgres_when_runtime_cache_is_stale(
    app,
    monkeypatch,
    cached,
):
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    entry = {
        "remote_cover_url": "https://images.example/saved-cover.jpg",
        "remote_cover_thumbnail_url": "https://images.example/saved-thumb.jpg",
        "remote_cover_source": "spotify",
        "remote_cover_source_label": "Spotify",
        "remote_cover_album_url": "https://open.spotify.com/album/saved",
        "remote_cover_width": 640,
        "remote_cover_height": 640,
    }
    cached_entry = {
        **entry,
        "remote_cover_url": "https://images.example/stale-cover.jpg",
        "remote_cover_thumbnail_url": "https://images.example/stale-thumb.jpg",
    }
    app.config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://unused@localhost/test"
    app.library_state["file_cache"] = (
        {str(track_path): dict(cached_entry)} if cached else {}
    )
    app.library_state["albums"] = []
    loads = []

    def selected_entries(self, paths):
        loads.append(set(paths))
        return {str(track_path): dict(entry)}

    monkeypatch.setattr(PostgresLibraryBrowseRepository, "build_cover_state_entries_by_paths", selected_entries)
    repository = SimpleNamespace(get_for_album_context=lambda **kwargs: {})
    monkeypatch.setattr(routes, "_resolved_snapshot_album_context", lambda *args: (repository, 41, None))
    status, _, body = _run_asgi_request(
        _make_wave_d_app(app), "POST", "/utilities/cover-lookup/gallery",
        json_body={"album": _album_payload(track_path)},
    )
    assert status == 200, body
    remote = _decode_json(body)["remote_cover"]
    assert remote is not None
    assert remote["url"] == entry["remote_cover_url"]
    assert remote["thumbnail_url"] == entry["remote_cover_thumbnail_url"]
    assert remote["source"] == "spotify"
    assert remote["source_label"] == "Spotify"
    assert remote["album_url"] == entry["remote_cover_album_url"]
    assert (remote["width"], remote["height"]) == (640, 640)
    assert loads == [{str(track_path)}]
    assert app.library_state["file_cache"] == (
        {str(track_path): cached_entry} if cached else {}
    )


def test_cover_lookup_task_identity_does_not_repeat_validated_album_resolution():
    from music_app.routes import api_wave_d_asgi_routes as routes

    assert routes._task_matches_album_context(
        {"track_paths": ["C:/Music/Artist/Album/song.mp3"]},
        track_paths={"C:/Music/Artist/Album/song.mp3"},
    ) is True


@pytest.mark.parametrize("compact_request", [False, True])
def test_cover_lookup_start_uses_recorded_edit_destination_before_stale_album_lookup(
    app,
    monkeypatch,
    compact_request,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    monkeypatch.setattr(asgi_routes, "perf_counter", lambda: 100.0)

    stale_path = (
        app.config["MUSIC_DIR"] / "Ovderhead" / "Telepathic Minds" / "05.mp3"
    ).resolve()
    current_path = (
        app.config["MUSIC_DIR"] / "Overhead" / "Telepathic Minds" / "05.mp3"
    ).resolve()
    stale_path.parent.mkdir(parents=True, exist_ok=True)
    stale_path.write_bytes(b"stale track")
    current_path.parent.mkdir(parents=True, exist_ok=True)
    current_path.write_bytes(b"track")
    album = {
        **_album_payload(stale_path),
        "album_id": 14674,
        "key": "ovderhead::telepathic minds",
    }
    if compact_request:
        album["tracks"] = []
    refreshed_album = {
        **_album_payload(current_path),
        "album_id": 24674,
        "key": "overhead::telepathic minds",
        "album_artist": "Overhead",
    }
    compact_source_album = {
        **_album_payload(stale_path),
        "album_id": 14674,
        "tracks": [],
    }
    monkeypatch.setattr(
        asgi_routes.AlbumCoverCandidateSnapshotRepository,
        "resolve_album_track_context",
        lambda _self, **_kwargs: {
            "album_id": 14674, "album_key": "ovderhead::telepathic minds",
            "track_paths": [str(stale_path)],
        },
        raising=False,
    )
    events = []

    def refresh_album(_self, album_id, *, client_surface_class=None):
        events.append(("refreshed", album_id, client_surface_class))
        if album_id == 14674:
            return compact_source_album
        return refreshed_album if album_id == 24674 else None

    def latest_structural_destination(resource_keys, *, completed_after_monotonic):
        assert completed_after_monotonic == pytest.approx(70.0)
        events.append(("reconciled", resource_keys, completed_after_monotonic))
        return {"destination_album_id": 24674}

    def queue_lookup(queued_album, track_paths, manual_urls, **kwargs):
        events.append(
            ("queued", queued_album, track_paths, manual_urls, kwargs.get("prepare"))
        )
        return "task-1"

    monkeypatch.setattr(
        PostgresLibraryBrowseRepository,
        "build_album_detail_payload_by_id",
        refresh_album,
        raising=False,
    )
    monkeypatch.setattr(
        asgi_routes,
        "latest_structural_tag_edit_destination",
        latest_structural_destination,
        raising=False,
    )
    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_task", queue_lookup)
    monkeypatch.setattr(
        asgi_routes,
        "cover_lookup_result",
        lambda task_id: {"id": task_id, "status": "queued"},
    )
    monkeypatch.setattr(
        asgi_routes,
        "serialize_cover_lookup_task_payload",
        lambda payload: payload,
    )
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *_args, **_kwargs: None)

    asgi_app = _make_wave_d_app(app)
    status, _headers, body = _run_asgi_request(
        asgi_app,
        "POST",
        "/utilities/cover-lookup/start",
        json_body={"album": album, "manual_urls": []},
    )

    assert status == 200
    assert _decode_json(body)["ok"] is True
    assert [event[0] if isinstance(event, tuple) else event for event in events] == [
        "queued"
    ]
    queued = events[0]
    assert queued[1] == ({**album, "id": 14674, "tracks": [{"path": str(stale_path)}]}
                         if compact_request else album)
    assert queued[2] == {str(stale_path)}
    assert callable(queued[4])

    prepared_album, prepared_paths = queued[4](queued[1], queued[2], Event())

    # Owner (11-16): preparing never takes or waits for the tag-edit reservation.
    reconciled = events[1]
    assert reconciled[0] == "reconciled"
    assert "album:ovderhead::telepathic minds" in reconciled[1]
    stale_path_key = next(iter(asgi_routes.structural_tag_edit_resource_keys(
        "",
        {str(stale_path)},
    )))
    assert stale_path_key in reconciled[1]
    assert reconciled[2] > 0
    assert events[2] == ("refreshed", 24674, None)
    assert len(events) == 3
    assert prepared_album["album_artist"] == "Overhead"
    assert prepared_paths == {str(current_path)}


def test_cover_lookup_start_recovers_compact_notification_album_from_persisted_task(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (
        app.config["MUSIC_DIR"] / "Eden" / "Perelandra" / "01.mp3"
    ).resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    compact_album = {
        "key": "eden::perelandra",
        "album_artist": "Eden",
        "name": "Perelandra",
        "year": 1980,
    }
    persisted_task = {
        "id": "persisted-eden-lookup",
        "status": "failed",
        "album_payload": _album_payload(track_path),
    }
    captured = {}

    async def resolve_context(_config, album, *, fallback_track_paths=None):
        captured["fallback_track_paths"] = fallback_track_paths
        hydrated_album = {**album, "tracks": [{"path": str(track_path)}]}
        return hydrated_album, asgi_routes.CoverAlbumContext(
            album_root=track_path.parent,
            track_paths={str(track_path)},
        )

    def queue_lookup(album, track_paths, _manual_urls, **_kwargs):
        captured["queued_album"] = album
        captured["queued_paths"] = track_paths
        captured.update(_kwargs)
        return "new-eden-lookup"

    monkeypatch.setattr(asgi_routes, "_resolve_album_payload_context", resolve_context)
    monkeypatch.setattr(
        asgi_routes,
        "load_cover_lookup_notification",
        lambda _config, task_id: persisted_task if task_id == persisted_task["id"] else None,
    )
    monkeypatch.setattr(
        asgi_routes,
        "cover_lookup_result",
        lambda task_id: (
            {"id": task_id, "status": "pending"}
            if task_id == "new-eden-lookup"
            else {}
        ),
    )
    # The route reads the task through cover_lookup_tasks.read_cover_lookup_task.
    monkeypatch.setattr(
        asgi_routes,
        "read_cover_lookup_task",
        lambda task_id, *, config: persisted_task if task_id == persisted_task["id"] else {},
    )
    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_task", queue_lookup)
    monkeypatch.setattr(
        asgi_routes,
        "serialize_cover_lookup_task_payload",
        lambda payload: payload,
    )
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *_args, **_kwargs: None)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/start",
        json_body={
            "album": compact_album,
            "task_id": persisted_task["id"],
            "manual_urls": [],
        },
    )

    assert status == 200, body
    assert captured["fallback_track_paths"] == {str(track_path)}
    assert captured["queued_paths"] == {str(track_path)}
    assert captured["preferred_task_id"] == persisted_task["id"]
    assert captured["allow_preferred_path_rebind"] is True


def test_cover_lookup_reconciliation_uses_inline_album_detail_track_rows():
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_row = {"path": "C:/Music/Overhead/Telepathic Minds/05.mp3"}
    compact_album = {
        "tracks": [],
        "gallery_list_block": {
            "track_rows_source": "inline",
            "track_rows": [track_row],
        },
    }

    hydrated_album = asgi_routes._album_with_context_tracks(compact_album)

    assert hydrated_album["tracks"] == [track_row]
    assert compact_album["tracks"] == []


def test_cover_lookup_start_recovers_empty_id_projection_by_track_paths(
    app,
    monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    track_path = (
        app.config["MUSIC_DIR"] / "Ovderhead" / "Telepathic Minds" / "05.mp3"
    ).resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    source_album = {
        **_album_payload(track_path),
        "album_id": 14674,
        "key": "ovderhead::telepathic minds",
    }
    compact_source_album = {**source_album, "tracks": []}
    current_album = {
        **_album_payload(track_path),
        "album_id": 24674,
        "key": "overhead::telepathic minds",
        "album_artist": "Overhead",
    }
    queued = []

    class Repository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload_by_id(self, album_id, *, client_surface_class=None):
            assert album_id == 14674
            return compact_source_album

        def build_album_payloads_by_track_paths(self, track_paths):
            assert track_paths == {str(track_path)}
            return [current_album]

    def queue_lookup(album, track_paths, _manual_urls, **kwargs):
        queued.append((album, track_paths, kwargs.get("prepare")))
        return "task-1"

    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(
        asgi_routes,
        "latest_structural_tag_edit_destination",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_task", queue_lookup)
    monkeypatch.setattr(
        asgi_routes,
        "cover_lookup_result",
        lambda task_id: {"id": task_id, "status": "queued"},
    )
    monkeypatch.setattr(
        asgi_routes,
        "serialize_cover_lookup_task_payload",
        lambda payload: payload,
    )
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *_args, **_kwargs: None)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/start",
        json_body={"album": source_album, "manual_urls": []},
    )

    assert status == 200, body
    assert queued[0][0] == source_album
    assert queued[0][1] == {str(track_path)}
    assert callable(queued[0][2])

    prepared_album, prepared_paths = queued[0][2](
        queued[0][0],
        queued[0][1],
        Event(),
    )

    assert prepared_album["album_artist"] == "Overhead"
    assert prepared_paths == {str(track_path)}


def test_asgi_second_artbox_accepts_only_new_album_art(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import album_additional_artworks_postgres as artworks_module
    from music_app.services import library_browse_postgres as browse_module

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Testimony" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    cover = track_path.parent / "cover.jpg"
    cover.write_bytes(_jpeg_bytes((10, 10, 10)))
    back = track_path.parent / "back.jpg"
    back.write_bytes(_jpeg_bytes((200, 10, 10)))
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    saved: list[dict[str, object]] = []

    monkeypatch.setattr(asgi_routes, "_resolved_snapshot_album_context", lambda *_args: (None, 41, None))

    class FakeBrowse:
        def __init__(self, _config):
            pass

        def album_cover_by_id(self, album_id):
            assert album_id == 41
            return {"cover_path": str(cover.resolve()), "remote_cover_url": "https://img.example/front.jpg"}

    class FakeSnapshots:
        def __init__(self, _config):
            pass

        def get_for_album_context(self, *, album_id, finish_stale_before=None):
            return {"candidates": [
                {"url": "https://img.example/front.jpg"},
                {"url": "https://img.example/back.jpg", "thumbnail_url": "https://img.example/back-thumb.jpg"},
            ]}

    class FakeArtworks:
        def __init__(self, _config):
            pass

        def save(self, **kwargs):
            saved.append(kwargs)
            return [{"slot": 1, "position": 1, "source_kind": kwargs["covers"][0]["source_kind"]}]

    monkeypatch.setattr(browse_module, "PostgresLibraryBrowseRepository", FakeBrowse)
    monkeypatch.setattr(asgi_routes, "AlbumCoverCandidateSnapshotRepository", FakeSnapshots)
    monkeypatch.setattr(artworks_module, "AlbumAdditionalArtworkRepository", FakeArtworks)

    def post(slot, *covers):
        status, _headers, response = _run_asgi_request(
            asgi_app, "POST", "/utilities/cover-lookup/additional-artwork",
            json_body={"album": _album_payload(track_path), "slot": slot, "covers": list(covers)},
        )
        return status, _decode_json(response)

    assert post(2, {"source_kind": "local", "source_path": str(back)})[0] == 400
    status, body = post(1, {"source_kind": "local", "source_path": str(cover)})
    assert (status, body["error"]) == (409, "This art is already in the first artbox")
    status, body = post(1, {"source_kind": "remote", "remote_url": "https://img.example/front.jpg"})
    assert status == 409
    status, body = post(1, {"source_kind": "remote", "remote_url": "https://elsewhere.example/x.jpg"})
    assert (status, body["error"]) == (400, "Choose one of this album's cover candidates")
    assert saved == []

    status, body = post(1, {"source_kind": "local", "source_path": str(back)})
    assert status == 200 and body["additional_artworks"] == [{"slot": 1, "position": 1, "source_kind": "local"}]
    status, body = post(1, {"source_kind": "remote", "remote_url": "https://img.example/back-thumb.jpg"})
    assert status == 200
    assert [(item["album_id"], item["slot"], item["covers"]) for item in saved] == [
        (41, 1, [{"source_kind": "local", "cover_path": str(back.resolve()), "remote_url": None}]),
        (41, 1, [{"source_kind": "remote", "cover_path": None, "remote_url": "https://img.example/back-thumb.jpg"}]),
    ]


def test_asgi_second_artbox_saves_up_to_three_ordered_covers(app, monkeypatch):
    """Owner 2026-12-11: "Yes, up to 3 covers". The second artbox saves its numbered stack in order, as the album
    cover does; a fourth cover or a repeated one is refused before anything is written."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import album_additional_artworks_postgres as artworks_module
    from music_app.services import library_browse_postgres as browse_module

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Holy War" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    back = track_path.parent / "back.jpg"
    back.write_bytes(_jpeg_bytes((200, 10, 10)))
    inlay = track_path.parent / "inlay.jpg"
    inlay.write_bytes(_jpeg_bytes((10, 200, 10)))
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    saved: list[dict[str, object]] = []
    read: list[list[str]] = []
    remote_url = "https://img.example/booklet.jpg"

    monkeypatch.setattr(asgi_routes, "_resolved_snapshot_album_context", lambda *_args: (None, 41, None))
    monkeypatch.setattr(
        browse_module, "PostgresLibraryBrowseRepository",
        lambda _config: SimpleNamespace(album_cover_by_id=lambda _album_id: {"cover_path": ""}),
    )
    monkeypatch.setattr(
        asgi_routes, "AlbumCoverCandidateSnapshotRepository",
        lambda _config: SimpleNamespace(get_for_album_context=lambda album_id: {"candidates": [{"url": remote_url}]}),
    )

    def read_chosen(_config, paths):
        read.append([str(path) for path in paths])
        return []

    monkeypatch.setattr(asgi_routes, "_read_chosen_images", read_chosen)

    class FakeArtworks:
        def __init__(self, _config):
            pass

        def save(self, *, prepare=None, **kwargs):
            saved.append(kwargs)
            return [{"slot": 1, "position": index + 1} for index, _cover in enumerate(kwargs["covers"])]

    real_repository = artworks_module.AlbumAdditionalArtworkRepository
    monkeypatch.setattr(artworks_module, "AlbumAdditionalArtworkRepository", FakeArtworks)

    def post(*covers):
        status, _headers, response = _run_asgi_request(
            asgi_app, "POST", "/utilities/cover-lookup/additional-artwork",
            json_body={"album": _album_payload(track_path), "slot": 1, "covers": list(covers)},
        )
        return status, _decode_json(response)

    local_back = {"source_kind": "local", "source_path": str(back)}
    local_inlay = {"source_kind": "local", "source_path": str(inlay)}
    remote = {"source_kind": "remote", "remote_url": remote_url}

    status, body = post(local_inlay, remote, local_back)
    assert status == 200, body
    assert body["additional_artworks"] == [{"slot": 1, "position": 1}, {"slot": 1, "position": 2}, {"slot": 1, "position": 3}]
    assert saved[-1]["covers"] == [
        {"source_kind": "local", "cover_path": str(inlay.resolve()), "remote_url": None},
        {"source_kind": "remote", "cover_path": None, "remote_url": remote_url},
        {"source_kind": "local", "cover_path": str(back.resolve()), "remote_url": None},
    ]
    assert read == [[str(inlay.resolve()), str(back.resolve())]], "every clicked image is read in one pass"

    assert post(local_back, local_inlay, remote, local_back)[0] == 400
    assert len(saved) == 1
    # Owner 2026-12-11: "second artbox cannot deselect all covers and save, like first can". No cover empties it.
    status, body = post()
    assert (status, body["additional_artworks"]) == (200, [])
    assert saved[-1]["covers"] == [] and read[-1:] == [[str(inlay.resolve()), str(back.resolve())]], (
        "no cover reads no image")
    with pytest.raises(ValueError):
        real_repository({}, connect=lambda _url: pytest.fail("must not connect")).save(
            album_id=41, slot=1, account_id=None,
            covers=[{"source_kind": "local", "cover_path": str(back)}] * 2,
        )


@pytest.mark.parametrize(("chosen", "first_artbox", "second_artbox_saved", "expected"), [
    ("front-copy.jpg", "cover", [], 409),  # a re-encoded copy of the album cover
    ("front-copy.jpg", "ordered", [], 409),  # a copy of one of the first artbox's numbered pictures
    ("back.png", "cover", [], 200),  # a different picture on the same background
    # Holy Wars: the second artbox's saved shared choice stays allowed while it remains selected there.
    ("front-copy.jpg", "cover", ["front-copy.jpg"], 200),
])
def test_asgi_second_artbox_refuses_a_picture_visually_the_same_as_the_first_artboxs(
    app, monkeypatch, chosen, first_artbox, second_artbox_saved, expected,
):
    """Owner 2026-12-08: the server judges sameness by the album folder's stored picture signatures."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import artbox_same_picture
    from music_app.services import album_additional_artworks_postgres as artworks_module
    from music_app.services import library_browse_postgres as browse_module

    images = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "picture-signature"
                         / "synthetic-covers.json").read_text(encoding="utf-8"))["images"]
    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Holy Wars" / "song.mp3").resolve()
    album = track_path.parent
    album.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    for name, image in images.items():
        (album / name).write_bytes(base64.b64decode(image["base64"]))
    front = str(album / "front.png")
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    asgi_app.state.flask_app = _FatalFlaskBridge()
    saved: list[dict[str, object]] = []
    monkeypatch.setattr(asgi_routes, "_resolved_snapshot_album_context", lambda *_args: (None, 41, None))
    monkeypatch.setattr(asgi_routes, "_read_chosen_images", lambda _config, paths: [])
    statements: list[tuple[str, dict[str, object]]] = []

    class SaveConnection:
        """The artbox save's own connection: one keyed statement answers the stored pictures of both artboxes."""

        def execute(self, sql, params):
            statements.append((sql, params))
            assert sql == artbox_same_picture.ARTBOX_PICTURES_SQL and params["album_id"] == 41
            return SimpleNamespace(fetchone=lambda: {
                "first_artbox": [front],  # the album cover, or the first of the numbered selection
                "second_artbox": [str(album / name) for name in second_artbox_saved],
                "signatures": {str(album / name): image["picture_signature"] for name, image in images.items()},
            })

    class FakeBrowse:
        def __init__(self, _config):
            pass

        def album_cover_by_id(self, album_id):
            return {"cover_path": front if first_artbox == "cover" else None}

    class FakeArtworks:
        def __init__(self, _config):
            pass

        def save(self, *, prepare=None, **kwargs):
            prepare(SaveConnection())
            saved.append(kwargs)
            return [{"slot": 1, "source_kind": "local"}]

    monkeypatch.setattr(browse_module, "PostgresLibraryBrowseRepository", FakeBrowse)
    monkeypatch.setattr(artworks_module, "AlbumAdditionalArtworkRepository", FakeArtworks)

    status, _headers, response = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/additional-artwork",
        json_body={"album": _album_payload(track_path), "slot": 1,
                   "covers": [{"source_kind": "local", "source_path": str(album / chosen)}]},
    )

    body = _decode_json(response)
    assert status == expected, body
    if expected == 409:
        assert body == {"ok": False, "error": "This art is already in the first artbox"}
        assert saved == []
    else:
        assert [cover["cover_path"] for item in saved for cover in item["covers"]] == [str((album / chosen).resolve())]
    assert len(statements) == 1, "the check is one statement on the save's connection"


@pytest.mark.parametrize("failing", ["clicked_image_read", "local_save", "remote_save"])
def test_asgi_second_artbox_answers_readably_when_the_database_fails(app, monkeypatch, failing):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import album_additional_artworks_postgres as artworks_module
    from music_app.services import library_browse_postgres as browse_module

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Testimony" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    back = track_path.parent / "back.jpg"
    back.write_bytes(_jpeg_bytes((200, 10, 10)))
    _seed_album_state(app.library_state, track_path)
    asgi_app = _make_wave_d_app(app)
    remote_url = "https://img.example/back.jpg"

    def no_database(*_args, **_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(asgi_routes, "_resolved_snapshot_album_context", lambda *_args: (None, 41, None))
    monkeypatch.setattr(
        browse_module, "PostgresLibraryBrowseRepository",
        lambda _config: SimpleNamespace(album_cover_by_id=lambda _album_id: {"cover_path": ""}),
    )
    monkeypatch.setattr(
        asgi_routes, "AlbumCoverCandidateSnapshotRepository",
        lambda _config: SimpleNamespace(get_for_album_context=lambda album_id: {"candidates": [{"url": remote_url}]}),
    )
    monkeypatch.setattr(artworks_module, "AlbumAdditionalArtworkRepository", lambda _config: SimpleNamespace(save=no_database))
    if failing == "clicked_image_read":
        monkeypatch.setattr(asgi_routes, "_read_chosen_images", no_database)
    elif failing == "local_save":
        monkeypatch.setattr(asgi_routes, "_save_local_second_artbox", no_database)
    selection = (
        {"source_kind": "remote", "remote_url": remote_url} if failing == "remote_save"
        else {"source_kind": "local", "source_path": str(back)}
    )

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/additional-artwork",
        json_body={"album": _album_payload(track_path), "slot": 1, "covers": [selection]},
    )

    assert status == 500
    assert _decode_json(body) == {"ok": False, "error": "Selected art could not be saved."}


@pytest.mark.parametrize(("size", "poor"), [(400, True), (1400, False)])
def test_saved_cover_recomputes_the_album_details_poor_art_alert(tmp_path, size, poor):
    from PIL import Image
    from music_app.routes import api_wave_d_asgi_routes as routes

    cover = tmp_path / "cover.jpg"
    Image.new("RGB", (size, size), (10, 20, 30)).save(cover, format="JPEG")
    album = {"key": "artist::album", "poor_art_quality": True, "tracks": [{"path": str(tmp_path / "01.flac")}]}
    payload = routes._authoritative_local_cover_album_payload(album, cover_path=cover, cover_revision="rev")
    assert payload["poor_art_quality"] is poor


def test_asgi_cover_saves_persist_off_the_event_loop(app, monkeypatch):
    """Cover saves once promoted, hashed and persisted on the event loop, stalling every request."""
    import threading

    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    source_path = track_path.parent / "front.jpg"
    source_path.write_bytes(_jpeg_bytes((10, 140, 30)))
    _seed_album_state(app.library_state, track_path)
    loop_thread = threading.get_ident()
    persistence_threads: list[int] = []

    def record_persistence(*_args, **_kwargs):
        persistence_threads.append(threading.get_ident())
        raise RuntimeError("stop after recording the persistence thread")

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", record_persistence)
    asgi_app = _make_wave_d_app(app)
    for path, body in (
        ("/utilities/cover-lookup/pasted-image-save",
         {"album": _album_payload(track_path), "data_url": _jpeg_data_url((20, 40, 220))}),
        ("/utilities/cover-lookup/local-select",
         {"album": _album_payload(track_path), "source_path": str(source_path)}),
    ):
        try:
            _run_asgi_request(asgi_app, "POST", path, json_body=body)
        except RuntimeError:
            pass
    assert len(persistence_threads) == 2
    assert loop_thread not in persistence_threads


def test_cover_lookup_start_prepares_album_split_across_part_folders(app, monkeypatch):
    # Owner (11-16): Последнее Испытание keeps its tracks in "Часть 1".."Часть 4"; its lookup failed with
    # "Album does not contain any tracks" because preparing it only accepted a single track folder.
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    album_folder = (app.config["MUSIC_DIR"] / "Artist" / "2009 - Album").resolve()
    track_paths = [(album_folder / f"Часть {part}" / f"0{part}.mp3").resolve() for part in (1, 2)]
    for track_path in track_paths:
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
    album = {
        **_album_payload(track_paths[0]),
        "album_id": 5001,
        "key": "artist::album",
        "tracks": [{"path": str(path)} for path in track_paths],
    }
    queued = []

    class Repository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload_by_id(self, album_id, *, client_surface_class=None):
            assert album_id == 5001
            return album

    def queue_lookup(queued_album, queued_paths, _manual_urls, **kwargs):
        queued.append((queued_album, queued_paths, kwargs.get("prepare")))
        return "task-1"

    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(asgi_routes, "latest_structural_tag_edit_destination", lambda *_a, **_k: None)
    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_task", queue_lookup)
    monkeypatch.setattr(asgi_routes, "cover_lookup_result", lambda task_id: {"id": task_id, "status": "queued"})
    monkeypatch.setattr(asgi_routes, "serialize_cover_lookup_task_payload", lambda payload: payload)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *_args, **_kwargs: None)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app),
        "POST",
        "/utilities/cover-lookup/start",
        json_body={"album": album, "manual_urls": []},
    )

    assert status == 200, body
    prepared_album, prepared_paths = queued[0][2](queued[0][0], queued[0][1], Event())
    assert prepared_paths == {str(path) for path in track_paths}
    assert prepared_album["album_id"] == 5001


def test_cover_lookup_prepare_never_waits_for_a_tag_edit_on_the_album(app, monkeypatch):
    # Owner (11-16): a cover search must not wait while a tag edit on the same album saves; it searches
    # with what it was started with. A real reservation is held for the album's keys during prepare.
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services.save_tasks import (
        acquire_structural_tag_edit_reservation,
        structural_tag_edit_resource_keys,
    )

    album_folder = (app.config["MUSIC_DIR"] / "Artist" / "2000 - Held").resolve()
    track_path = (album_folder / "01.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    album = {**_album_payload(track_path), "album_id": 5002, "key": "artist::held"}
    queued = []

    class Repository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload_by_id(self, album_id, *, client_surface_class=None):
            return album

    def queue_lookup(queued_album, queued_paths, _manual_urls, **kwargs):
        queued.append((queued_album, queued_paths, kwargs.get("prepare")))
        return "task-held"

    monkeypatch.setattr(asgi_routes, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(asgi_routes, "latest_structural_tag_edit_destination", lambda *_a, **_k: None)
    monkeypatch.setattr(asgi_routes, "queue_cover_lookup_task", queue_lookup)
    monkeypatch.setattr(asgi_routes, "cover_lookup_result", lambda task_id: {"id": task_id, "status": "queued"})
    monkeypatch.setattr(asgi_routes, "serialize_cover_lookup_task_payload", lambda payload: payload)
    monkeypatch.setattr(asgi_routes, "log_app_event", lambda *_args, **_kwargs: None)

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app), "POST", "/utilities/cover-lookup/start",
        json_body={"album": album, "manual_urls": []},
    )
    assert status == 200, body

    held = acquire_structural_tag_edit_reservation(
        structural_tag_edit_resource_keys("artist::held", {str(track_path)})
    )
    try:
        result = {}
        worker = Thread(
            target=lambda: result.update(prepared=queued[0][2](queued[0][0], queued[0][1], Event())),
            daemon=True,
        )
        worker.start()
        worker.join(timeout=3)
        assert not worker.is_alive(), "prepare waited for the tag edit's reservation"
    finally:
        held.release()
        worker.join(timeout=3)
    prepared_album, prepared_paths = result["prepared"]
    assert prepared_paths == {str(track_path)}
    assert prepared_album["album_id"] == 5002


def test_selected_cover_inventory_contract_builds_only_the_selected_album_at_production_library_size(tmp_path, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import library as library_module
    from music_app.services import library_browse_postgres
    from tests.py.bounded_interactions import OperationCounts
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    selected_paths = {str(tmp_path / "Selected" / "Album" / name) for name in ("01.mp3", "02.mp3")}
    real_build = library_module.build_albums_from_file_cache

    class FakePostgresLibraryBrowseRepository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, track_paths):
            assert track_paths == {min(selected_paths)}
            return [{"tracks": [{"path": path} for path in sorted(selected_paths)]}]

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path, "title": Path(path).stem, "album": "Album", "album_artist": "Selected"} for path in track_paths}

    monkeypatch.setattr(library_browse_postgres, "PostgresLibraryBrowseRepository", FakePostgresLibraryBrowseRepository)

    def run(album_count: int) -> OperationCounts:
        counts = OperationCounts()

        def counting_build(file_cache, *args, **kwargs):
            counts.count("builder_calls")
            counts.count("candidate_rows", len(file_cache))
            return real_build(file_cache, *args, **kwargs)

        shared_cache = {
            f"{tmp_path}/Artist {index}/track.mp3": {"path": f"{tmp_path}/Artist {index}/track.mp3", "title": "t", "album": f"A{index}"}
            for index in range(album_count * 160)
        }
        shared_albums = [object()]
        library_state = {"file_cache": shared_cache, "albums": shared_albums}
        monkeypatch.setattr(library_module, "build_albums_from_file_cache", counting_build)
        with count_filesystem_and_media(monkeypatch, counts):
            selected = asyncio.run(asgi_routes._selected_cover_inventory_state(
                {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"},
                library_state,
                {min(selected_paths)},
            ))
        assert set(selected["file_cache"]) == selected_paths
        assert [album.name for album in selected["albums"]] == ["Album"]
        assert library_state["file_cache"] is shared_cache and library_state["albums"] is shared_albums
        return counts

    # The helper's own bound; test_cover_save_bounded_contracts measures the route.
    for album_count in (20, 1_000):
        counts = run(album_count)
        assert counts.builder_calls == 1 and counts.candidate_rows == 2
        assert counts.filesystem_enumerations == 0 and counts.stat_calls == 0


def _with_signed_in_actor(asgi_app):
    """The bare route app has no auth middleware: name the fixture's owner as this request's actor."""

    @asgi_app.middleware("http")
    async def signed_in(request, call_next):
        request.state.current_actor = asgi_app.state.current_actor_resolver.resolve(None)
        return await call_next(request)

    return asgi_app


class _FakePastedImages:
    """Per-key double of CoverLookupPastedImageRepository: (account, album, hash) -> (bytes, mime)."""

    rows: dict[tuple[int, int, str], tuple[bytes, str]] = {}

    def __init__(self, _config):
        pass

    def list_for_album(self, *, account_id, album_id):
        return [{"id": key[2]} for key in self.rows if key[:2] == (account_id, album_id)]

    def add(self, *, account_id, album_id, image, filename, width, height):
        import hashlib

        from music_app.services.cover_lookup_pasted_images_postgres import pasted_image_mime_type

        image_id = hashlib.sha256(image).hexdigest()
        self.rows[(account_id, album_id, image_id)] = (image, pasted_image_mime_type(image))
        return {"item": {"id": image_id, "filename": filename}, "evicted_ids": []}

    def read_image(self, *, account_id, album_id, image_id):
        return self.rows.get((account_id, album_id, image_id))

    def delete(self, *, account_id, album_id, image_id):
        return self.rows.pop((account_id, album_id, image_id), None) is not None


def test_asgi_pasted_images_are_kept_per_signed_in_user_and_read_back_by_key(app, monkeypatch):
    from music_app.services import cover_lookup_pasted_images_postgres as pasted_images

    monkeypatch.setattr(_FakePastedImages, "rows", {})
    monkeypatch.setattr(pasted_images, "CoverLookupPastedImageRepository", _FakePastedImages)
    asgi_app = _with_signed_in_actor(_make_wave_d_app(app))
    data_url = _jpeg_data_url((20, 40, 220))
    image = base64.b64decode(data_url.split(",", 1)[1])
    image_id = hashlib.sha256(image).hexdigest()

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-images",
        json_body={"album_id": 41, "data_url": data_url, "filename": "front.jpg", "width": 12, "height": 12},
    )
    assert status == 200 and _decode_json(body)["item"]["id"] == image_id
    assert set(_FakePastedImages.rows) == {(1, 41, image_id)}, "rows belong to the signed-in account"

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-images/list", json_body={"album_id": 41},
    )
    assert status == 200 and _decode_json(body)["items"] == [{"id": image_id}]

    status, headers, body = _run_asgi_request(asgi_app, "GET", f"/utilities/cover-lookup/pasted-images/41/{image_id}")
    assert status == 200 and body == image
    assert dict(headers).get("content-type", "").startswith("image/jpeg")
    assert dict(headers).get("x-content-type-options") == "nosniff"
    # Owner (11-29): a kept pasted image is served no-store, like every private answer: the route sets no
    # storable policy of its own, so the private boundary's "private, no-store" applies
    # (test_private_cache_policy checks that policy through the app's real middleware).
    assert "cache-control" not in dict(headers)

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-images/delete", json_body={"album_id": 41, "image_id": image_id},
    )
    assert status == 200 and _decode_json(body)["deleted"] is True
    status, _headers, _body = _run_asgi_request(asgi_app, "GET", f"/utilities/cover-lookup/pasted-images/41/{image_id}")
    assert status == 404

    status, _headers, _body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-images",
        json_body={"album_id": 41, "data_url": "data:text/plain;base64,aGVsbG8="},
    )
    assert status == 400


def test_asgi_pasted_images_keep_only_decoded_raster_images_typed_by_their_bytes(app, monkeypatch):
    """L2: a declared image/* type is not trusted; SVG and non-images are refused, a PNG is kept as PNG."""
    import io

    from PIL import Image

    from music_app.services import cover_lookup_pasted_images_postgres as pasted_images

    monkeypatch.setattr(_FakePastedImages, "rows", {})
    monkeypatch.setattr(pasted_images, "CoverLookupPastedImageRepository", _FakePastedImages)
    asgi_app = _with_signed_in_actor(_make_wave_d_app(app))
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    png = io.BytesIO()
    Image.new("RGB", (2, 2), (200, 10, 10)).save(png, "PNG")

    for declared, data in (("image/svg+xml", svg), ("image/png", b"plain text, not pixels")):
        status, _headers, body = _run_asgi_request(
            asgi_app, "POST", "/utilities/cover-lookup/pasted-images",
            json_body={"album_id": 41, "data_url": f"data:{declared};base64," + base64.b64encode(data).decode()},
        )
        assert status == 400 and _decode_json(body)["ok"] is False, declared
    assert _FakePastedImages.rows == {}

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-images",
        json_body={"album_id": 41, "data_url": "data:image/jpeg;base64," + base64.b64encode(png.getvalue()).decode()},
    )
    image_id = _decode_json(body)["item"]["id"]
    assert status == 200
    status, headers, body = _run_asgi_request(asgi_app, "GET", f"/utilities/cover-lookup/pasted-images/41/{image_id}")
    assert status == 200 and body == png.getvalue()
    assert dict(headers).get("content-type", "").startswith("image/png")
    assert dict(headers).get("x-content-type-options") == "nosniff"


def test_asgi_a_stored_pasted_image_of_a_non_raster_type_is_never_served(app, monkeypatch):
    """L2: a row kept before bytes were checked (an SVG) is refused, not sent from the app origin."""
    from music_app.services import cover_lookup_pasted_images_postgres as pasted_images

    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    image_id = hashlib.sha256(svg).hexdigest()
    monkeypatch.setattr(_FakePastedImages, "rows", {(1, 41, image_id): (svg, "image/svg+xml")})
    monkeypatch.setattr(pasted_images, "CoverLookupPastedImageRepository", _FakePastedImages)
    asgi_app = _with_signed_in_actor(_make_wave_d_app(app))

    status, headers, body = _run_asgi_request(asgi_app, "GET", f"/utilities/cover-lookup/pasted-images/41/{image_id}")

    assert status == 404
    assert svg not in body
    assert not dict(headers).get("content-type", "").startswith("image/")


def test_asgi_pasted_image_routes_require_cover_upload_permission():
    from music_app.services.private_route_boundary import _PRIVATE_ROUTE_ACTIONS

    for method, path in (
        ("POST", "/utilities/cover-lookup/pasted-images/list"),
        ("POST", "/utilities/cover-lookup/pasted-images"),
        ("POST", "/utilities/cover-lookup/pasted-images/delete"),
        ("GET", "/utilities/cover-lookup/pasted-images/{album_id}/{image_id}"),
    ):
        assert _PRIVATE_ROUTE_ACTIONS[(method, path)] == "library.covers.upload"


def test_asgi_saving_a_kept_pasted_image_as_the_cover_reads_it_by_key_and_forgets_it(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_pasted_images_postgres as pasted_images

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Kept Paste" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    _seed_album_state(app.library_state, track_path)
    asgi_app = _with_signed_in_actor(_make_wave_d_app(app))
    asgi_app.state.flask_app = _FatalFlaskBridge()
    monkeypatch.setattr(asgi_routes, "apply_cover_path_for_tracks", lambda *_args, **_kwargs: ([], None))
    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", lambda *_args, **kwargs: _writer_commits(kwargs))
    monkeypatch.setattr(
        asgi_routes, "mark_cover_lookup_notifications_action_taken_for_track_paths", lambda *_a, **_k: [],
    )
    image = base64.b64decode(_jpeg_data_url((20, 200, 40)).split(",", 1)[1])
    image_id = hashlib.sha256(image).hexdigest()
    monkeypatch.setattr(_FakePastedImages, "rows", {(1, 41, image_id): (image, "image/jpeg")})
    monkeypatch.setattr(pasted_images, "CoverLookupPastedImageRepository", _FakePastedImages)

    status, _headers, _body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-image-save",
        json_body={"album": {**_album_payload(track_path), "album_id": 41}, "pasted_image_id": image_id},
    )

    assert status == 200
    assert (track_path.parent / "cover.jpg").read_bytes() == image
    assert _FakePastedImages.rows == {}, "a pasted image saved as the cover leaves PASTED IMAGES"


def test_asgi_a_pasted_cover_save_forgets_the_kept_copy_before_notifications_and_reports_a_failed_forget(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes
    from music_app.services import cover_lookup_pasted_images_postgres as pasted_images

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Kept Paste Forget" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    _seed_album_state(app.library_state, track_path)
    asgi_app = _with_signed_in_actor(_make_wave_d_app(app))
    asgi_app.state.flask_app = _FatalFlaskBridge()
    monkeypatch.setattr(asgi_routes, "apply_cover_path_for_tracks", lambda *_args, **_kwargs: ([], None))
    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", lambda *_args, **kwargs: _writer_commits(kwargs))
    image = base64.b64decode(_jpeg_data_url((200, 20, 40)).split(",", 1)[1])
    image_id = hashlib.sha256(image).hexdigest()
    seen_when_notifying: list[dict] = []

    def notify(*_args, **_kwargs):
        seen_when_notifying.append(dict(_FakePastedImages.rows))
        return []

    monkeypatch.setattr(asgi_routes, "mark_cover_lookup_notifications_action_taken_for_track_paths", notify)
    monkeypatch.setattr(_FakePastedImages, "rows", {(1, 41, image_id): (image, "image/jpeg")})
    monkeypatch.setattr(pasted_images, "CoverLookupPastedImageRepository", _FakePastedImages)

    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-image-save",
        json_body={"album": {**_album_payload(track_path), "album_id": 41}, "pasted_image_id": image_id},
    )
    assert status == 200
    assert seen_when_notifying == [{}], "the kept copy is gone before the save finishes its follow-up work"
    assert "pasted_image_kept" not in _decode_json(body)

    # A delete that keeps failing is retried, and the answer says the image is still kept.
    attempts: list[str] = []

    class FailingDelete(_FakePastedImages):
        def delete(self, *, account_id, album_id, image_id):
            attempts.append(image_id)
            raise RuntimeError("permission denied for table cover_lookup_pasted_images")

    monkeypatch.setattr(_FakePastedImages, "rows", {(1, 41, image_id): (image, "image/jpeg")})
    monkeypatch.setattr(pasted_images, "CoverLookupPastedImageRepository", FailingDelete)
    status, _headers, body = _run_asgi_request(
        asgi_app, "POST", "/utilities/cover-lookup/pasted-image-save",
        json_body={"album": {**_album_payload(track_path), "album_id": 41}, "pasted_image_id": image_id},
    )
    assert status == 200
    assert attempts == [image_id, image_id]
    assert _decode_json(body)["pasted_image_kept"] is True



def _deletion_album(app, monkeypatch, *images):
    """An album whose selected image (the first) is served from the app's cover.jpg copy of it."""
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    files = {}
    for name, color in images:
        files[name] = track_path.parent / name
        files[name].write_bytes(_jpeg_bytes(color))
    _seed_album_state(app.library_state, track_path)
    persisted: list[dict[str, object]] = []

    def persist(_track_paths, cover_path, **kwargs):
        persisted.append({"cover_path": cover_path, **kwargs})
        return {"album_rows_updated": 1, "track_file_rows_updated": 1}

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", persist)
    monkeypatch.setattr("music_app.services.problematic_albums.load_ignored_repair_keys", lambda _config: set())
    monkeypatch.setattr("music_app.services.problematic_albums.load_separate_release_keys", lambda _config: set())
    asgi_app = _make_wave_d_app(app)
    selected = files[images[0][0]]
    # A selection saved before 2026-12-06 copied the chosen file to cover.jpg; selections now write nothing, so
    # that older state is laid down directly.
    copy = track_path.parent / "cover.jpg"
    copy.write_bytes(selected.read_bytes())
    entry = app.library_state["file_cache"][str(track_path)]
    entry.update(
        cover_path=str(copy), selected_local_cover_source_path=str(selected),
        cover_revision=hashlib.sha256(copy.read_bytes()).hexdigest(),
    )
    for album in app.library_state.get("albums") or []:
        for item in [album, *getattr(album, "tracks", [])]:
            item.cover_path = str(copy)
            item.selected_local_cover_source_path = str(selected)
    assert Path(entry["cover_path"]) == copy
    assert Path(entry["selected_local_cover_source_path"]) == selected
    return SimpleNamespace(app=asgi_app, track_path=track_path, files=files, copy=copy, persisted=persisted)


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_asgi_deleting_the_selected_image_replaces_its_cover_copy_with_the_named_next_card(app, monkeypatch):
    # Owner (2026-11-24): the deleted picture leaves with the app's copy of it; the next card takes its place.
    album = _deletion_album(app, monkeypatch, ("front.jpg", (40, 60, 200)), ("back.jpg", (220, 160, 30)),
                            ("large.jpg", (30, 200, 60)))
    front, back = album.files["front.jpg"], album.files["back.jpg"]
    deleted_bytes = front.read_bytes()

    status, _headers, body = _run_asgi_request(
        album.app, "POST", "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(album.track_path), "source_path": str(front),
                   "next_cover_path": str(back)},
    )

    assert status == 200, body
    assert not front.exists()
    # Owner 2026-12-06: the named next card is selected in place; the deleted picture's copy leaves and none is made.
    assert not album.copy.exists(), "the deleted picture's copy leaves with it"
    assert not list(album.copy.parent.glob("cover-existing-*.jpg")), "no backup keeps the deleted picture"
    assert all(path.read_bytes() != deleted_bytes for path in album.copy.parent.glob("*.jpg"))
    assert album.persisted[-1]["cover_path"] == back
    assert album.persisted[-1]["selected_local_cover_source_path"] == back
    entry = app.library_state["file_cache"][str(album.track_path)]
    assert Path(entry["selected_local_cover_source_path"]) == back
    assert Path(_decode_json(body)["updated_album"]["tracks"][0]["cover_path"]) == back


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_asgi_deleting_the_only_selected_image_removes_its_copy_and_clears_the_selection(app, monkeypatch):
    album = _deletion_album(app, monkeypatch, ("front.jpg", (40, 60, 200)))
    front = album.files["front.jpg"]

    status, _headers, body = _run_asgi_request(
        album.app, "POST", "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(album.track_path), "source_path": str(front)},
    )

    assert status == 200, body
    assert not front.exists() and not album.copy.exists()
    assert not list(album.copy.parent.glob("*.jpg"))
    assert album.persisted[-1]["cover_path"] is None
    assert album.persisted[-1]["clear_selection"] is True
    assert app.library_state["file_cache"][str(album.track_path)]["cover_path"] is None


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_asgi_deleting_the_selected_image_restores_both_files_when_the_next_selection_fails(app, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    album = _deletion_album(app, monkeypatch, ("front.jpg", (40, 60, 200)), ("back.jpg", (220, 160, 30)))
    front = album.files["front.jpg"]
    front_bytes, copy_bytes = front.read_bytes(), album.copy.read_bytes()

    def refused(*_args, **_kwargs):
        raise OrderedCoverSelectionConflict("Reload this album and use the full cover selection to change its artwork.")

    monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", refused)
    status, _headers, body = _run_asgi_request(
        album.app, "POST", "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(album.track_path), "source_path": str(front)},
    )

    assert status != 200, body
    assert _decode_json(body)["ok"] is False
    assert front.read_bytes() == front_bytes and album.copy.read_bytes() == copy_bytes


def _reject_ordered_selection(monkeypatch, no_ordered_cover_selection):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    def ordered(**kwargs):
        no_ordered_cover_selection.append(kwargs)
        raise OrderedCoverSelectionConflict("Reload this album and use the full cover selection to change its artwork.")

    def keeps_stack(**kwargs):
        # A stack of two or three covers never gives way to a single-cover save.
        no_ordered_cover_selection.append({"demote": kwargs["track_paths"]})
        return False

    def refuses_stack(**kwargs):
        # The single-cover save's guard and demotion in one read: a stack is refused, never demoted.
        no_ordered_cover_selection.append({"prepare": kwargs["track_paths"]})
        raise OrderedCoverSelectionConflict("Reload this album and use the full cover selection to change its artwork.")

    monkeypatch.setattr(
        asgi_routes, "select_scan_cache_adapter",
        lambda _config: SimpleNamespace(
            assert_legacy_cover_mutation_allowed=ordered, demote_single_ordered_cover_selection=keeps_stack,
            prepare_single_cover_save=refuses_stack,
        ),
    )


@pytest.mark.usefixtures("seeded_state_is_the_stored_selection")
def test_asgi_local_delete_never_removes_an_image_an_ordered_selection_holds(
    app, monkeypatch, no_ordered_cover_selection,
):
    from music_app.routes import api_wave_d_asgi_routes as asgi_routes

    album = _deletion_album(app, monkeypatch, ("front.jpg", (40, 60, 200)), ("back.jpg", (220, 160, 30)))
    front = album.files["front.jpg"]
    front_bytes, copy_bytes = front.read_bytes(), album.copy.read_bytes()
    _reject_ordered_selection(monkeypatch, no_ordered_cover_selection)
    monkeypatch.setattr(asgi_routes, "run_cover_mutation_for_config",
                        lambda *_args, **_kwargs: pytest.fail("an ordered image reached the delete"))
    no_ordered_cover_selection.clear()

    status, _headers, body = _run_asgi_request(
        album.app, "POST", "/utilities/cover-lookup/local-delete",
        json_body={"album": _album_payload(album.track_path), "source_path": str(front)},
    )

    assert status == 409
    assert _decode_json(body)["code"] == "ordered_cover_selection_conflict"
    assert front.read_bytes() == front_bytes and album.copy.read_bytes() == copy_bytes
    assert no_ordered_cover_selection == [
        {"track_paths": {str(album.track_path)}, "deleting_source_path": front},
    ]


@pytest.mark.parametrize("route, extra_payload", [
    ("/utilities/cover-lookup/local-select", {"source_path": "selected.jpg"}),
    ("/utilities/cover-lookup/save-remote", {"task_id": "task", "candidate_id": "candidate"}),
    ("/utilities/cover-lookup/pasted-image-save", {"data_url": _jpeg_data_url((20, 40, 220))}),
])
def test_asgi_single_cover_saves_refuse_an_album_with_an_ordered_selection(
    app, monkeypatch, no_ordered_cover_selection, route, extra_payload,
):
    # An album saved through the ordered selection changes its artwork only through that selection.
    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    selected = track_path.parent / "selected.jpg"
    selected.write_bytes(_jpeg_bytes((40, 180, 220)))
    _seed_album_state(app.library_state, track_path)
    _reject_ordered_selection(monkeypatch, no_ordered_cover_selection)
    pasted = route.endswith("pasted-image-save")
    refusals = []
    if pasted:
        from music_app.routes import api_wave_d_asgi_routes as asgi_routes

        # The pasted save checks in its own transaction: the writer refuses before its commit guard,
        # which is what writes cover.jpg (see test_ordered_cover_media_preflight for the real writer).
        def writer_refuses(track_paths, _cover_path, **kwargs):
            refusals.append(set(track_paths))
            raise OrderedCoverSelectionConflict("This album has an ordered cover selection.")

        monkeypatch.setattr(asgi_routes, "persist_cover_selection_for_tracks", writer_refuses)
    payload = {"album": _album_payload(track_path), **extra_payload}
    if "source_path" in payload:
        payload["source_path"] = str(selected)

    status, _headers, body = _run_asgi_request(_make_wave_d_app(app), "POST", route, json_body=payload)

    assert status == 409, body
    assert _decode_json(body)["code"] == "ordered_cover_selection_conflict"
    # Each single-cover save first lets a saved selection of at most one cover give way (owner, 2026-12-05);
    # local select and save remote check and demote in one read of the album.
    if pasted:
        assert refusals == [{str(track_path)}] and no_ordered_cover_selection == [{"demote": {str(track_path)}}]
    else:
        assert no_ordered_cover_selection == [{"prepare": {str(track_path)}}]
    assert not (track_path.parent / "cover.jpg").exists()


@pytest.mark.parametrize("route", ["/utilities/cover-lookup/save-remote", "/utilities/cover-lookup/pasted-image-save"])
def test_asgi_cover_saves_are_unavailable_on_tv(app, route):
    # Owner 2026-11-17: covers are never edited on TV, provider covers included.
    track_path = (app.config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    status, _headers, body = _run_asgi_request(
        _make_wave_d_app(app), "POST", route, headers={"x-album-haven-client-surface": "tv"},
        json_body={"album": _album_payload(track_path), "task_id": "task", "candidate_id": "candidate",
                   "data_url": _jpeg_data_url((20, 40, 220))},
    )

    assert status == 403
    assert _decode_json(body) == {"ok": False, "error": "Cover changes are unavailable on TV."}
    assert not (track_path.parent / "cover.jpg").exists()
