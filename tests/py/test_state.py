from __future__ import annotations

import hashlib
import io
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import cover_refresh_execution, deferred_missing_marks, edit_state
from music_app.services.library import build_albums_from_file_cache
from music_app.services import state as state_module
from tests.py.fake_server_cursor import NamedCursors
from tests.py.runtime_testing import configure_test_app_paths


class _LoggerStub:
    def __init__(self) -> None:
        self.handlers = []
        self.parent = None
        self.propagate = False
        self.verbose_messages: list[tuple[str, tuple[object, ...]]] = []
        self.info_messages: list[tuple[str, tuple[object, ...]]] = []
        self.warning_messages: list[tuple[str, tuple[object, ...]]] = []
        self.exception_messages: list[tuple[str, tuple[object, ...]]] = []

    def verbose(self, message: str, *args: object, **kwargs: object) -> None:
        self.verbose_messages.append((message, args))

    def info(self, message: str, *args: object, **kwargs: object) -> None:
        self.info_messages.append((message, args))

    def warning(self, message: str, *args: object, **kwargs: object) -> None:
        self.warning_messages.append((message, args))

    def exception(self, message: str, *args: object, **kwargs: object) -> None:
        self.exception_messages.append((message, args))


@pytest.fixture
def config(tmp_path, monkeypatch):
    paths = configure_test_app_paths(tmp_path, monkeypatch)
    paths["data_dir"].mkdir(parents=True, exist_ok=True)
    paths["music_dir"].mkdir(parents=True, exist_ok=True)
    return {
        "DATA_DIR": paths["data_dir"],
        "MUSIC_DIR": paths["music_dir"],
        "IMAGE_EXTENSIONS": {".jpg", ".jpeg", ".png"},
        "MUSICBRAINZ_USER_AGENT": "AlbumHavenTests/1.0",
        "SUPPORTED_EXTENSIONS": {".mp3", ".flac"},
        "TESTING": True,
    }


@pytest.fixture
def logger():
    return _LoggerStub()


@pytest.fixture
def library_state():
    carrier = SimpleNamespace()
    state_module.init_state(carrier)
    return carrier.library_state


def test_state_tests_do_not_depend_on_flask_runtime_helpers():
    source = Path(__file__).read_text(encoding="utf-8")
    forbidden_terms = [
        "tests.py." "flask_fixtures",
        "from " "flask",
        "has_" "app_context",
        "app." "app_context(",
        "app." "config",
        "app." "logger",
        "app." "library_state",
    ]

    assert not [term for term in forbidden_terms if term in source]


@pytest.mark.parametrize("selected", [None, "valid", "missing"])
def test_execute_cover_job_returns_local_cover_when_remote_lookup_raises(tmp_path: Path, monkeypatch, selected):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover_path = folder / "cover.jpg"
    cover_path.write_bytes(b"cover")
    selected_path = tmp_path / "selected.png"
    if selected == "valid":
        pytest.importorskip("PIL.Image").new("RGB", (400, 400), "red").save(selected_path)

    monkeypatch.setattr(
        cover_refresh_execution.cover_refresh_provider,
        "ensure_best_cover_for_folder",
        lambda **kwargs: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    resolved_cover, downloaded, detail = cover_refresh_execution.execute_cover_job(
        job={
            "folder": folder,
            "artist": "Artist",
            "album": "Album",
            "edition": "",
            "year": 1999,
            "selected_cover_path": str(selected_path) if selected else None,
        },
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=None,
        force_search=False,
        allow_apple_web_fallback=False,
        allow_apple_web_fallback_when_has_cover=False,
        negative_cache_ttl_seconds=None,
    )

    assert resolved_cover == (selected_path if selected == "valid" else None if selected else cover_path)
    assert downloaded is False
    assert detail["artist"] == "Artist"
    assert detail["album"] == "Album"
    assert detail["folder"] == str(folder)
    assert detail["reason"] == "exception_during_cover_fetch"
    assert detail["error"] == "boom"


def test_execute_cover_job_uses_extracted_refresh_provider_seam(tmp_path: Path, monkeypatch):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover_path = folder / "cover.jpg"
    cover_cache = object()
    captured = []

    def fake_ensure_best_cover_for_folder(**kwargs):
        captured.append(kwargs)
        return cover_path, True, {"reason": "cover_written", "written_path": str(cover_path)}

    monkeypatch.setattr(
        cover_refresh_execution.cover_refresh_provider,
        "ensure_best_cover_for_folder",
        fake_ensure_best_cover_for_folder,
    )

    resolved_cover, downloaded, detail = cover_refresh_execution.execute_cover_job(
        job={
            "folder": folder,
            "artist": "Artist",
            "album": "Album",
            "edition": "Deluxe",
            "year": 1999,
        },
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=cover_cache,
        force_search=True,
        allow_apple_web_fallback=True,
        allow_apple_web_fallback_when_has_cover=False,
        negative_cache_ttl_seconds=12.5,
    )

    assert resolved_cover == cover_path
    assert downloaded is True
    assert detail["reason"] == "cover_written"
    assert captured == [{
        "folder": folder,
        "artist": "Artist",
        "album": "Album",
        "edition": "Deluxe",
        "year": 1999,
        "image_extensions": {".jpg"},
        "cache": cover_cache,
        "user_agent": "Album Haven Test",
        "force_search": True,
        "allow_apple_web_fallback": True,
        "allow_apple_web_fallback_when_has_cover": False,
        "negative_cache_ttl_seconds": 12.5,
    }]


def test_execute_cover_job_marks_automatic_writes_and_requests_user_origin_recheck(
    tmp_path: Path,
    monkeypatch,
):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover_path = folder / "cover.jpg"
    captured = {}

    def fake_ensure_best_cover_for_folder(**kwargs):
        captured.update(kwargs)
        return cover_path, True, {"reason": "cover_written", "written_path": str(cover_path)}

    monkeypatch.setattr(
        cover_refresh_execution.cover_refresh_provider,
        "ensure_best_cover_for_folder",
        fake_ensure_best_cover_for_folder,
    )

    cover_refresh_execution.execute_cover_job(
        job={
            "folder": folder,
            "artist": "Artist",
            "album": "Album",
            "track_paths": [str(folder / "song.mp3")],
            "cover_selection_origin": None,
        },
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=object(),
        force_search=False,
        allow_apple_web_fallback=False,
        allow_apple_web_fallback_when_has_cover=False,
        negative_cache_ttl_seconds=None,
    )

    assert captured["cover_selection_origin"] == "automatic"
    assert captured["reject_if_user_controlled"] is True


def test_execute_cover_job_preserves_user_origin_for_comparison_only_search(
    tmp_path: Path,
    monkeypatch,
):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover_path = folder / "cover.jpg"
    cover_path.write_bytes(b"user-controlled-cover")
    captured = {}

    def fake_ensure_best_cover_for_folder(**kwargs):
        captured.update(kwargs)
        return cover_path, False, {"reason": "user_controlled_improvement_available"}

    monkeypatch.setattr(
        cover_refresh_execution.cover_refresh_provider,
        "ensure_best_cover_for_folder",
        fake_ensure_best_cover_for_folder,
    )

    resolved_cover, downloaded, _detail = cover_refresh_execution.execute_cover_job(
        job={
            "folder": folder,
            "artist": "Artist",
            "album": "Album",
            "track_paths": [str(folder / "song.mp3")],
            "cover_selection_origin": "user",
        },
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=object(),
        force_search=False,
        allow_apple_web_fallback=False,
        allow_apple_web_fallback_when_has_cover=False,
        negative_cache_ttl_seconds=None,
    )

    assert resolved_cover == cover_path
    assert downloaded is False
    assert captured["cover_selection_origin"] == "user"
    assert captured["reject_if_user_controlled"] is True


def test_automatic_write_guard_preserves_user_origin_for_same_art_upgrade(
    tmp_path: Path,
    monkeypatch,
):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover_path = folder / "cover.jpg"
    original_bytes = b"user-selected-cover"
    upgraded_bytes = b"higher-quality-same-art"
    cover_path.write_bytes(original_bytes)
    expected_revision = hashlib.sha256(original_bytes).hexdigest()
    captured = {}

    def write_action():
        cover_path.write_bytes(upgraded_bytes)
        return cover_path

    write_action.selected_cover_path = cover_path
    write_action.provisional_cover_revision = hashlib.sha256(upgraded_bytes).hexdigest()
    write_action.preserve_user_ownership = True
    write_action.expected_cover_revision = expected_revision
    write_action.prepared_cover_bytes = upgraded_bytes

    def persist(_config, track_paths, selected_cover_path, **kwargs):
        captured.update(
            track_paths=track_paths,
            selected_cover_path=selected_cover_path,
            **kwargs,
        )
        return kwargs["commit_guard"](lambda: None) or {
            "album_rows_updated": 1,
            "track_file_rows_updated": 1,
        }

    monkeypatch.setattr(
        cover_refresh_execution,
        "persist_cover_selection_in_shared_transaction",
        persist,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "images_are_visually_similar",
        lambda existing_path, raw_bytes: existing_path == cover_path and raw_bytes == upgraded_bytes,
        raising=False,
    )

    guard = cover_refresh_execution._build_automatic_cover_write_guard(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://same-art-upgrade"},
        folder=folder,
        track_paths={str(folder / "song.mp3")},
    )

    assert guard(write_action, cover_selection_origin="automatic") == cover_path
    assert cover_path.read_bytes() == upgraded_bytes
    assert captured["cover_selection_origin"] == "user"
    assert captured["reject_if_user_controlled"] is False
    assert captured["expected_cover_selection_origin"] == "user"
    assert captured["expected_cover_revision"] == expected_revision


def test_same_art_upgrade_of_a_chosen_file_writes_cover_jpg_and_keeps_the_choice(
    tmp_path: Path,
    monkeypatch,
):
    """Owner 2026-12-07, FTC-COVERS-019: "overwrite cover.jpg (previous cover.jpg gets backed up) and replace"."""
    from PIL import Image

    from music_app.services.cover_workflow import write_prepared_remote_cover_bytes

    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    chosen = folder / "front.png"
    Image.new("RGB", (64, 64), "green").save(chosen)
    chosen_bytes = chosen.read_bytes()
    cover_path = folder / "cover.jpg"
    Image.new("RGB", (64, 64), "blue").save(cover_path)
    previous_cover_bytes = cover_path.read_bytes()
    upgraded = io.BytesIO()
    Image.new("RGB", (128, 128), "green").save(upgraded, format="JPEG")
    upgraded_bytes = upgraded.getvalue()
    captured = {}

    def write_action():
        return write_prepared_remote_cover_bytes(folder, upgraded_bytes)

    write_action.selected_cover_path = cover_path
    write_action.user_selected_cover_path = chosen
    write_action.provisional_cover_revision = hashlib.sha256(upgraded_bytes).hexdigest()
    write_action.preserve_user_ownership = True
    write_action.expected_cover_revision = hashlib.sha256(chosen_bytes).hexdigest()
    write_action.prepared_cover_bytes = upgraded_bytes

    def persist(_config, track_paths, selected_cover_path, **kwargs):
        captured.update(selected_cover_path=selected_cover_path, **kwargs)
        return kwargs["commit_guard"](lambda: None) or {"album_rows_updated": 1, "track_file_rows_updated": 1}

    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)
    monkeypatch.setattr(
        cover_refresh_execution,
        "images_are_visually_similar",
        lambda existing_path, raw_bytes: Path(existing_path) == chosen and raw_bytes == upgraded_bytes,
        raising=False,
    )
    guard = cover_refresh_execution._build_automatic_cover_write_guard(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://same-art-upgrade"},
        folder=folder,
        track_paths={str(folder / "song.mp3")},
    )

    assert guard(write_action, cover_selection_origin="automatic") == cover_path
    assert chosen.read_bytes() == chosen_bytes
    assert cover_path.read_bytes() == upgraded_bytes
    assert (folder / "cover-existing-1.jpg").read_bytes() == previous_cover_bytes
    assert captured["selected_cover_path"] == cover_path
    assert captured["cover_selection_origin"] == "user"
    assert captured["expected_cover_selection_origin"] == "user"
    assert captured["expected_cover_revision"] == hashlib.sha256(chosen_bytes).hexdigest()
    # The written cover.jpg held other art: the album's second-artbox guard judges what it replaces.
    assert captured["replacement_is_same_art"] is False


def test_automatic_write_guard_rolls_back_cover_and_new_reserve_when_commit_fails(
    tmp_path: Path,
    monkeypatch,
):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover_path = folder / "cover.jpg"
    reserve_path = folder / "cover-existing-1.jpg"
    prior_cover_bytes = b"prior-cover-bytes"
    replacement_bytes = b"automatic-replacement-bytes"
    cover_path.write_bytes(prior_cover_bytes)
    commit_error = RuntimeError("Postgres cover commit failed")

    def write_action():
        reserve_path.write_bytes(cover_path.read_bytes())
        cover_path.write_bytes(replacement_bytes)
        return cover_path

    write_action.selected_cover_path = cover_path
    write_action.provisional_cover_revision = hashlib.sha256(
        replacement_bytes
    ).hexdigest()

    def persist(_config, _track_paths, _selected_cover_path, **kwargs):
        def fail_commit():
            raise commit_error

        return kwargs["commit_guard"](fail_commit)

    monkeypatch.setattr(
        cover_refresh_execution,
        "persist_cover_selection_in_shared_transaction",
        persist,
    )
    guard = cover_refresh_execution._build_automatic_cover_write_guard(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://commit-failure"},
        folder=folder,
        track_paths={str(folder / "song.mp3")},
    )

    with pytest.raises(RuntimeError) as exc_info:
        guard(write_action, cover_selection_origin="automatic")

    assert exc_info.value is commit_error
    assert cover_path.read_bytes() == prior_cover_bytes
    assert reserve_path.exists() is False


def test_automatic_write_guard_removes_new_cover_when_commit_fails_without_prior_cover(
    tmp_path: Path,
    monkeypatch,
):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover_path = folder / "cover.jpg"
    replacement_bytes = b"automatic-replacement-bytes"
    commit_error = RuntimeError("Postgres cover commit failed")

    def write_action():
        cover_path.write_bytes(replacement_bytes)
        return cover_path

    write_action.selected_cover_path = cover_path
    write_action.provisional_cover_revision = hashlib.sha256(
        replacement_bytes
    ).hexdigest()

    def persist(_config, _track_paths, _selected_cover_path, **kwargs):
        def fail_commit():
            raise commit_error

        return kwargs["commit_guard"](fail_commit)

    monkeypatch.setattr(
        cover_refresh_execution,
        "persist_cover_selection_in_shared_transaction",
        persist,
    )
    guard = cover_refresh_execution._build_automatic_cover_write_guard(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://commit-failure"},
        folder=folder,
        track_paths={str(folder / "song.mp3")},
    )

    with pytest.raises(RuntimeError) as exc_info:
        guard(write_action, cover_selection_origin="automatic")

    assert exc_info.value is commit_error
    assert cover_path.exists() is False


def test_same_art_automatic_guard_blocks_after_concurrent_manual_cover_change(
    tmp_path: Path,
    monkeypatch,
):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    cover_path = folder / "cover.jpg"
    searched_cover_bytes = b"cover-when-search-started"
    concurrent_manual_bytes = b"new-manual-selection"
    automatic_upgrade_bytes = b"automatic-same-art-upgrade"
    cover_path.write_bytes(concurrent_manual_bytes)

    def write_action():
        raise AssertionError("A stale automatic writer must not replace a manual selection")

    write_action.selected_cover_path = cover_path
    write_action.provisional_cover_revision = hashlib.sha256(
        automatic_upgrade_bytes
    ).hexdigest()
    write_action.preserve_user_ownership = True
    write_action.expected_cover_revision = hashlib.sha256(
        searched_cover_bytes
    ).hexdigest()
    write_action.prepared_cover_bytes = automatic_upgrade_bytes

    monkeypatch.setattr(
        cover_refresh_execution,
        "images_are_visually_similar",
        lambda *_args: True,
        raising=False,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "persist_cover_selection_in_shared_transaction",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("A stale automatic writer must be rejected before persistence")
        ),
    )

    guard = cover_refresh_execution._build_automatic_cover_write_guard(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://concurrent-manual"},
        folder=folder,
        track_paths={str(folder / "song.mp3")},
    )

    assert guard(write_action, cover_selection_origin="automatic") is False
    assert cover_path.read_bytes() == concurrent_manual_bytes


def test_dead_no_arg_state_wrappers_are_absent():
    for wrapper_name in (
        "scan_percent",
        "relations_percent",
        "refresh_cached_cover_paths_in_state",
        "refresh_cached_cover_paths_for_state",
        "cover_file_cache_snapshot",
        "hydrate_library_from_disk",
        "start_background_library_hydration",
        "refresh_cover_artwork",
        "refresh_cover_artwork_for_track_paths",
        "refresh_unsuccessful_cover_artwork",
        "refresh_library",
        "start_background_refresh",
        "cancel_background_refresh",
    ):
        assert not hasattr(state_module, wrapper_name)


def test_state_module_does_not_expose_flask_state_bridge():
    exposed_bridge_names = sorted(
        name for name in ("state", "current_app") if hasattr(state_module, name)
    )

    assert exposed_bridge_names == []


def test_refresh_cover_artwork_for_track_paths_for_state_uses_explicit_dependencies_without_flask_context(config, logger, monkeypatch):
    library_state = {"file_cache": {}, "cover_generation": 0}
    captured = []

    monkeypatch.setattr(
        state_module,
        "refresh_cover_artwork_for_track_paths_request",
        lambda **kwargs: captured.append(kwargs) or {"changed": False},
    )

    result = state_module.refresh_cover_artwork_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-1"},
        force_search=True,
    )

    assert result == {"changed": False}
    assert captured[0]["get_state"]() is library_state
    assert captured[0]["config"] is config
    assert captured[0]["logger"] is logger
    assert captured[0]["track_paths"] == {"track-1"}
    assert captured[0]["force_search"] is True


def test_watcher_cover_refresh_coalesces_paths_and_loads_committed_projection(
    config,
    logger,
    monkeypatch,
):
    library_state = {
        "scan_generation": 4,
        "cover_generation": 7,
        "separate_release_keys": {"artist::album::deluxe"},
    }
    submissions = []
    repository_calls = []
    refresh_calls = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, repository_config):
            assert repository_config is config

        def build_track_file_entries_by_paths(self, track_paths):
            repository_calls.append(("files", set(track_paths)))
            return {
                path: {"path": path, "album": "New Album", "album_artist": "Artist"}
                for path in track_paths
            }

        def build_album_payloads_by_track_paths(self, track_paths):
            repository_calls.append(("albums", set(track_paths)))
            return [{
                "album": "New Album",
                "tracks": [
                    {"path": sorted(track_paths)[0]},
                    {"path": "track-existing"},
                ],
            }]

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(
        state_module,
        "refresh_cover_artwork_request",
        lambda **kwargs: refresh_calls.append(kwargs),
    )

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-b"},
    )
    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a", "track-b"},
    )

    assert len(submissions) == 1
    submissions[0]()

    assert repository_calls == [
        ("albums", {"track-a", "track-b"}),
        ("files", {"track-a", "track-b", "track-existing"}),
    ]
    targeted_state = refresh_calls[0]["get_state"]()
    assert set(targeted_state["file_cache"]) == {
        "track-a",
        "track-b",
        "track-existing",
    }
    assert targeted_state["albums"][0]["album"] == "New Album"
    assert targeted_state["scan_generation"] == 4
    assert targeted_state["cover_generation"] == 7
    assert targeted_state["separate_release_keys"] == {"artist::album::deluxe"}
    assert library_state["_watcher_cover_refresh_pending_track_paths"] == set()
    assert library_state["_watcher_cover_refresh_scheduled"] is False


def test_watcher_cover_refresh_failure_retries_without_another_filesystem_event(
    config,
    logger,
    monkeypatch,
):
    library_state = {}
    submissions = []
    attempts = 0

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, _track_paths):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("database temporarily unavailable")
            return {}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(state_module, "refresh_cover_artwork_request", lambda **_kwargs: None)

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a"},
    )
    submissions[0]()

    assert logger.exception_messages
    assert len(submissions) == 2
    submissions[1]()
    assert attempts == 2
    assert library_state["_watcher_cover_refresh_pending_track_paths"] == set()
    assert library_state["_watcher_cover_refresh_scheduled"] is False


def test_watcher_cover_refresh_executor_rejection_retries_without_another_filesystem_event(
    config,
    logger,
    monkeypatch,
):
    library_state = {}
    submissions = []

    class ExecutorStub:
        attempts = 0

        @classmethod
        def submit(cls, callback):
            cls.attempts += 1
            if cls.attempts == 1:
                raise RuntimeError("executor shutting down")
            submissions.append(callback)

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a"},
    )

    assert library_state["_watcher_cover_refresh_pending_track_paths"] == {"track-a"}
    assert logger.exception_messages
    assert len(submissions) == 1


def test_watcher_cover_refresh_uses_live_state_as_its_commit_guard(
    config,
    logger,
    monkeypatch,
):
    library_state = {
        "scan_generation": 4,
        "cover_generation": 7,
        "inventory_mutation_revision": 11,
    }
    submissions = []
    captured = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(
        state_module,
        "refresh_cover_artwork_request",
        lambda **kwargs: captured.append(kwargs) or {"changed": False},
    )

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a"},
    )
    submissions[0]()

    get_state = captured[0]["get_state"]
    targeted_state = get_state()
    assert targeted_state is not library_state
    library_state["scan_in_progress"] = True
    stale_state = get_state()
    assert stale_state["scan_in_progress"] is True
    assert stale_state["scan_generation"] == -1
    assert stale_state["cover_generation"] == -1
    library_state["scan_in_progress"] = False
    library_state["inventory_mutation_revision"] = 12
    assert get_state()["scan_generation"] == -1


def test_watcher_cover_refresh_waits_for_a_scan_that_starts_during_lookup(
    config,
    logger,
    monkeypatch,
):
    library_state = {
        "scan_generation": 4,
        "cover_generation": 7,
        "inventory_mutation_revision": 11,
    }
    submissions = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    def stale_during_refresh(**_kwargs):
        library_state["inventory_mutation_revision"] = 12
        library_state["scan_in_progress"] = True
        return {"changed": False, "failed": 0}

    settle_delays = []
    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(state_module, "refresh_cover_artwork_request", stale_during_refresh)
    monkeypatch.setattr(
        state_module,
        "_schedule_watcher_cover_refresh_retry",
        lambda delay, callback: settle_delays.append(delay) or callback(),
    )

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a"},
        affected_album_keys=("artist::album",),
    )
    submissions[0]()

    # Case 65 (6.5): a scan started during the lookup. The album waits for that scan with its own track
    # paths; it never turns into the whole-library manual cover refresh after the scan.
    assert settle_delays == [], "no timer while the scan runs"
    assert len(submissions) == 1
    assert library_state["_watcher_cover_refresh_attempts_by_track_path"]["track-a"] == 0
    assert library_state["_watcher_cover_refresh_pending_track_paths"] == {"track-a"}
    assert library_state["_watcher_cover_refresh_attempts_by_track_path"] == {"track-a": 0}
    assert library_state["_watcher_cover_refresh_album_keys_by_track_path"] == {
        "track-a": {"artist::album"}
    }
    assert not library_state.get("pending_cover_refresh_after_scan")

    def end_scan(state, *_args, **_options):
        state["scan_in_progress"] = False

    monkeypatch.setattr(state_module, "refresh_library_for_state", end_scan)
    monkeypatch.setattr(state_module, "_start_queued_root_change_scan", lambda *_args: None)
    state_module._refresh_library_worker(library_state, config, logger, False)

    assert len(submissions) == 2, "the scan's end submits the album's own lookup again"
    assert not library_state.get("pending_cover_refresh_after_scan")


def test_watcher_cover_refresh_outlasts_an_album_that_is_still_being_copied(
    config,
    logger,
    monkeypatch,
):
    library_state = {"scan_generation": 4, "cover_generation": 7, "inventory_mutation_revision": 11}
    submissions = []
    refreshes = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    def refresh(**kwargs):
        refreshes.append(kwargs)
        # Each of the first five lookups races another copied file's commit.
        if len(refreshes) <= 5:
            library_state["inventory_mutation_revision"] += 1
        return {"changed": True, "failed": 0}

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(state_module, "refresh_cover_artwork_request", refresh)
    monkeypatch.setattr(state_module, "_schedule_watcher_cover_refresh_retry", lambda _delay, callback: callback())

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state, config, logger, {"Новые/Album/01.flac"},
    )
    while submissions:
        submissions.pop(0)()

    assert len(refreshes) == 6, "the lookup runs again once the copied album settles"
    assert library_state["_watcher_cover_refresh_pending_track_paths"] == set()
    assert library_state["_watcher_cover_refresh_settle_retries"] == 0


def test_watcher_cover_refresh_waits_out_a_long_scan_and_runs_when_it_ends(
    config,
    logger,
    monkeypatch,
):
    # Production: a full rescan ran for over an hour; every watcher cover
    # refresh failed as stale three times in a row within milliseconds and the
    # new folders were dropped, keeping their 200 px download covers.
    library_state = {"scan_in_progress": True, "scan_generation": 4}
    submissions = []
    refreshed = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    def refresh(**kwargs):
        refreshed.append(set(kwargs["get_state"]()["file_cache"]))
        return {"changed": False, "failed": 0}

    def finish_scan(state, _config, _logger, *, force, request_relation_catch_up=None):
        state["scan_in_progress"] = False
        state["scan_generation"] = 5

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(state_module, "refresh_cover_artwork_request", refresh)
    monkeypatch.setattr(state_module, "refresh_library_for_state", finish_scan)

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state, config, logger, {"track-a"},
    )
    for _ in range(state_module._WATCHER_COVER_REFRESH_MAX_ATTEMPTS + 1):
        if submissions:
            submissions.pop(0)()

    assert refreshed == []
    assert submissions == []
    assert library_state["_watcher_cover_refresh_pending_track_paths"] == {"track-a"}
    assert library_state["_watcher_cover_refresh_attempts_by_track_path"] == {"track-a": 0}

    state_module._refresh_library_worker(library_state, config, logger, False)

    assert len(submissions) == 1
    submissions.pop(0)()
    assert refreshed == [{"track-a"}]
    assert library_state["_watcher_cover_refresh_pending_track_paths"] == set()
    assert library_state["_watcher_cover_refresh_scheduled"] is False


def test_watcher_cover_refresh_retries_a_changed_inventory_without_spending_attempts(
    config,
    logger,
    monkeypatch,
):
    library_state = {"inventory_mutation_revision": 11}
    submissions = []
    refreshed = []
    concurrent_saves = state_module._WATCHER_COVER_REFRESH_MAX_ATTEMPTS + 2

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    def refresh(**kwargs):
        refreshed.append(kwargs["get_state"]()["inventory_mutation_revision"])
        if len(refreshed) <= concurrent_saves:
            library_state["inventory_mutation_revision"] += 1
        return {"changed": False, "failed": 0}

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(state_module, "refresh_cover_artwork_request", refresh)
    # Each reread waits one settle interval (the candidate's case-65 retry), run at once here.
    monkeypatch.setattr(state_module, "_schedule_watcher_cover_refresh_retry", lambda _delay, callback: callback())

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state, config, logger, {"track-a"},
    )
    while submissions:
        submissions.pop(0)()

    assert refreshed == list(range(11, 11 + concurrent_saves + 1))
    assert library_state["_watcher_cover_refresh_pending_track_paths"] == set()
    assert library_state.get("_watcher_cover_refresh_attempts_by_track_path", {}) == {}
    assert not logger.exception_messages


def test_watcher_cover_refresh_retries_failed_provider_work(
    config,
    logger,
    monkeypatch,
):
    library_state = {}
    submissions = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(
        state_module,
        "refresh_cover_artwork_request",
        lambda **_kwargs: {"changed": False, "failed": 1},
    )

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a"},
    )
    submissions[0]()

    assert len(submissions) == 2
    assert library_state["_watcher_cover_refresh_pending_track_paths"] == {"track-a"}


def test_watcher_cover_refresh_new_work_gets_a_fresh_retry_budget(
    config,
    logger,
    monkeypatch,
):
    library_state = {}
    submissions = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    def fail_after_new_work_arrives(**_kwargs):
        state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
            library_state,
            config,
            logger,
            {"track-b"},
        )
        return {"changed": False, "failed": 1}

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(
        state_module,
        "refresh_cover_artwork_request",
        fail_after_new_work_arrives,
    )

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a"},
    )
    library_state["_watcher_cover_refresh_attempts_by_track_path"]["track-a"] = 2
    submissions[0]()

    assert len(submissions) == 2
    assert library_state["_watcher_cover_refresh_pending_track_paths"] == {
        "track-b",
    }
    assert library_state["_watcher_cover_refresh_attempts"] == 0
    assert library_state["_watcher_cover_refresh_attempts_by_track_path"] == {
        "track-b": 0,
    }
    assert library_state.get("_watcher_cover_refresh_pending_album_keys", set()) == set()
    assert library_state.get("_watcher_cover_refresh_album_keys_by_track_path", {}) == {}


def test_watcher_cover_refresh_discards_exhausted_paths_and_their_album_keys(
    config,
    logger,
    monkeypatch,
):
    library_state = {}
    submissions = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    def fail_after_unrelated_work_arrives(**_kwargs):
        state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
            library_state,
            config,
            logger,
            {"track-b"},
        )
        return {"changed": False, "failed": 1}

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(
        state_module,
        "refresh_cover_artwork_request",
        fail_after_unrelated_work_arrives,
    )

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a"},
        affected_album_keys=("artist-a::album-a",),
    )
    library_state["_watcher_cover_refresh_attempts_by_track_path"]["track-a"] = 2
    submissions[0]()

    assert library_state["_watcher_cover_refresh_pending_track_paths"] == {"track-b"}
    assert library_state["_watcher_cover_refresh_attempts_by_track_path"] == {
        "track-b": 0,
    }
    assert library_state.get("_watcher_cover_refresh_pending_album_keys", set()) == set()
    assert library_state.get("_watcher_cover_refresh_album_keys_by_track_path", {}) == {}


def test_watcher_cover_refresh_does_not_mutate_newer_enqueue_for_same_path(
    config,
    logger,
    monkeypatch,
):
    library_state = {}
    submissions = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    def fail_after_reenqueue(**_kwargs):
        state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
            library_state,
            config,
            logger,
            {"track-a"},
            affected_album_keys=("artist-b::album-b",),
        )
        return {"changed": False, "failed": 1}

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(
        state_module,
        "refresh_cover_artwork_request",
        fail_after_reenqueue,
    )

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a"},
        affected_album_keys=("artist-a::album-a",),
    )
    library_state["_watcher_cover_refresh_attempts_by_track_path"]["track-a"] = 2
    submissions[0]()

    assert library_state["_watcher_cover_refresh_pending_track_paths"] == {"track-a"}
    assert library_state["_watcher_cover_refresh_attempts_by_track_path"] == {
        "track-a": 0,
    }
    assert library_state["_watcher_cover_refresh_album_keys_by_track_path"] == {
        "track-a": {"artist-b::album-b"},
    }


def test_watcher_cover_refresh_disables_full_snapshot_and_invalidates_after_commit(
    config,
    logger,
    monkeypatch,
):
    library_state = {
        "scan_generation": 4,
        "cover_generation": 7,
        "inventory_mutation_revision": 11,
    }
    submissions = []
    invalidations = []
    runner_calls = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    def fake_refresh(**kwargs):
        kwargs["run_cover_jobs"](marker="targeted")
        return {"changed": True}

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(state_module, "refresh_cover_artwork_request", fake_refresh)
    monkeypatch.setattr(
        state_module,
        "run_cover_jobs",
        lambda **kwargs: runner_calls.append(kwargs) or {"changed": True},
    )
    monkeypatch.setattr(
        state_module,
        "invalidate_targeted_cover_projections",
        lambda *args, **kwargs: invalidations.append((args, kwargs)),
    )

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a"},
        affected_album_keys=("artist::album",),
    )
    submissions[0]()

    assert runner_calls == [{
        "marker": "targeted",
        "expected_inventory_mutation_revision": 11,
    }]
    assert invalidations == [((library_state,), {
        "revision": 11,
        "affected_album_keys": ("artist::album",),
    })]


def test_watcher_cover_refresh_invalidates_successful_commit_before_retrying_failure(
    config,
    logger,
    monkeypatch,
):
    library_state = {
        "inventory_mutation_revision": 11,
    }
    submissions = []
    invalidations = []

    class ExecutorStub:
        @staticmethod
        def submit(callback):
            submissions.append(callback)

    class RepositoryStub:
        def __init__(self, _config):
            pass

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

        def build_album_payloads_by_track_paths(self, _track_paths):
            return []

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", ExecutorStub())
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", RepositoryStub)
    monkeypatch.setattr(
        state_module,
        "refresh_cover_artwork_request",
        lambda **_kwargs: {"changed": True, "failed": 1},
    )
    monkeypatch.setattr(
        state_module,
        "invalidate_targeted_cover_projections",
        lambda *args, **kwargs: invalidations.append((args, kwargs)),
    )

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state,
        config,
        logger,
        {"track-a"},
        affected_album_keys=("artist::album",),
    )
    submissions[0]()

    assert invalidations == [((library_state,), {
        "revision": 11,
        "affected_album_keys": ("artist::album",),
    })]
    assert len(submissions) == 2
    assert library_state["_watcher_cover_refresh_pending_track_paths"] == {"track-a"}


def test_hydrate_library_state_worker_uses_explicit_dependencies_without_flask_context(config, logger, monkeypatch):
    library_state = {"hydrate_in_progress": True, "last_error": None}
    captured = []

    def fake_hydrate_library_state_for_config(state_arg, config_arg, **kwargs):
        captured.append((state_arg, config_arg, kwargs))
        return True

    monkeypatch.setattr(
        state_module,
        "hydrate_library_state_for_config",
        fake_hydrate_library_state_for_config,
    )

    state_module._hydrate_library_state_worker(
        library_state,
        config,
        logger,
        ensure_relations=True,
        validate_cache=False,
    )

    assert captured == [(
        library_state,
        config,
        {
            "ensure_relations": True,
            "validate_cache": False,
            "logger_for_prewarm": logger,
        },
    )]
    assert library_state["hydrate_in_progress"] is False
    assert library_state["hydration_settled"] is True
    assert library_state["last_error"] is None
    assert logger.exception_messages == []


def test_hydrate_library_state_worker_records_and_logs_exceptions_without_flask_context(config, logger, monkeypatch):
    library_state = {"hydrate_in_progress": True, "last_error": None}

    def fake_hydrate_library_state_for_config(*args, **kwargs):
        raise RuntimeError("disk hydrate failed")

    monkeypatch.setattr(
        state_module,
        "hydrate_library_state_for_config",
        fake_hydrate_library_state_for_config,
    )

    state_module._hydrate_library_state_worker(
        library_state,
        config,
        logger,
        ensure_relations=False,
        validate_cache=True,
    )

    assert library_state["hydrate_in_progress"] is False
    assert library_state["last_error"] == "disk hydrate failed"
    assert logger.exception_messages == [("Background library hydration failed", ())]


class _RecordingHydrateExecutor:
    def __init__(self):
        self.queued = []

    def submit(self, function, *args, **kwargs):
        self.queued.append((function, args, kwargs))


def test_request_library_hydration_queues_one_background_owner_and_never_hydrates_inline(config, logger, monkeypatch):
    executor = _RecordingHydrateExecutor()
    monkeypatch.setattr(state_module, "_HYDRATE_EXECUTOR", executor)
    monkeypatch.setattr(
        state_module,
        "hydrate_library_state_for_config",
        lambda *_args, **_kwargs: pytest.fail("readers must not hydrate inline"),
    )
    library_state = {"albums": [], "scan_in_progress": False, "hydrate_in_progress": False, "hydration_settled": False}

    assert state_module.request_library_hydration_for_state(library_state, config, logger) is False
    assert state_module.request_library_hydration_for_state(library_state, config, logger) is False

    assert executor.queued == [(
        state_module._hydrate_library_state_worker,
        (library_state, config, logger),
        {"ensure_relations": False, "validate_cache": False},
    )]
    assert library_state["hydrate_in_progress"] is True


@pytest.mark.parametrize("published_state", [
    {"albums": ["album"]},
    {"scan_in_progress": True},
    {"hydration_settled": True},
])
def test_request_library_hydration_reads_published_state_without_queueing(config, logger, monkeypatch, published_state):
    executor = _RecordingHydrateExecutor()
    monkeypatch.setattr(state_module, "_HYDRATE_EXECUTOR", executor)
    library_state = {"albums": [], "hydrate_in_progress": False, **published_state}

    assert state_module.request_library_hydration_for_state(library_state, config, logger) is True
    assert executor.queued == []


def test_request_library_hydration_retries_after_a_failed_background_attempt(config, logger, monkeypatch):
    executor = _RecordingHydrateExecutor()
    monkeypatch.setattr(state_module, "_HYDRATE_EXECUTOR", executor)
    monkeypatch.setattr(
        state_module,
        "hydrate_library_state_for_config",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("database unavailable")),
    )
    library_state = {"albums": [], "hydrate_in_progress": False, "hydration_settled": False, "last_error": None}

    assert state_module.request_library_hydration_for_state(library_state, config, logger) is False
    function, args, kwargs = executor.queued.pop()
    function(*args, **kwargs)

    assert library_state["hydration_settled"] is False
    assert library_state["hydrate_in_progress"] is False
    # Status polls inside the retry interval queue no database attempt.
    for _poll in range(10):
        assert state_module.request_library_hydration_for_state(library_state, config, logger) is False
    assert executor.queued == []
    library_state["hydration_attempted_at"] -= state_module._HYDRATION_RETRY_SECONDS
    assert state_module.request_library_hydration_for_state(library_state, config, logger) is False
    assert len(executor.queued) == 1


def test_request_library_hydration_retries_after_persistence_adapter_was_unavailable(config, logger, monkeypatch):
    executor = _RecordingHydrateExecutor()
    monkeypatch.setattr(state_module, "_HYDRATE_EXECUTOR", executor)
    outcomes = [
        ValueError("Postgres runtime persistence adapter is unavailable for library_browse."),
        False,
    ]

    def fake_hydrate_from_disk(*_args, **_kwargs):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(state_module, "_call_hydrate_library_state_from_disk", fake_hydrate_from_disk)
    library_state = {"albums": [], "hydrate_in_progress": False, "hydration_settled": False, "last_error": None}

    assert state_module.request_library_hydration_for_state(library_state, config, logger) is False
    function, args, kwargs = executor.queued.pop()
    function(*args, **kwargs)

    assert library_state["hydration_settled"] is False
    assert library_state["hydrate_in_progress"] is False
    assert "adapter is unavailable" in library_state["last_error"]
    assert logger.exception_messages == []
    assert [message for message, _args in logger.warning_messages] == [
        "Background library hydration deferred: %s",
    ]

    library_state["hydration_attempted_at"] -= state_module._HYDRATION_RETRY_SECONDS
    assert state_module.request_library_hydration_for_state(library_state, config, logger) is False
    function, args, kwargs = executor.queued.pop()
    function(*args, **kwargs)

    assert library_state["hydration_settled"] is True
    assert state_module.request_library_hydration_for_state(library_state, config, logger) is True
    assert executor.queued == []


class _RecordingRequestLock:
    def __init__(self, on_enter=lambda: None):
        self.on_enter = on_enter
        self.held = False

    def __enter__(self):
        self.on_enter()
        self.held = True
        return self

    def __exit__(self, *_exc):
        self.held = False
        return False


def test_request_library_hydration_rechecks_publication_inside_the_request_lock(config, logger, monkeypatch):
    executor = _RecordingHydrateExecutor()
    monkeypatch.setattr(state_module, "_HYDRATE_EXECUTOR", executor)
    library_state = {"albums": [], "hydrate_in_progress": False, "hydration_settled": False}
    # The background owner publishes while this reader waits for the lock.
    publish = lambda: library_state.__setitem__("hydration_settled", True)
    monkeypatch.setattr(state_module, "_HYDRATION_REQUEST_LOCK", _RecordingRequestLock(publish))

    assert state_module.request_library_hydration_for_state(library_state, config, logger) is True
    assert executor.queued == []
    assert library_state["hydrate_in_progress"] is False


def test_hydrate_worker_settles_and_clears_in_progress_under_the_request_lock(config, logger, monkeypatch):
    request_lock = _RecordingRequestLock()
    observed = []

    def fake_hydrate(*_args, **_kwargs):
        observed.append(request_lock.held)
        return False

    class _ObservedState(dict):
        def __setitem__(self, key, value):
            if key in {"hydration_settled", "hydrate_in_progress"}:
                observed.append((key, value, request_lock.held))
            super().__setitem__(key, value)

    library_state = _ObservedState(
        albums=[], hydrate_in_progress=True, hydration_settled=False, last_error=None,
    )
    monkeypatch.setattr(state_module, "_HYDRATION_REQUEST_LOCK", request_lock)
    monkeypatch.setattr(state_module, "hydrate_library_state_for_config", fake_hydrate)

    state_module._hydrate_library_state_worker(
        library_state,
        config,
        logger,
        ensure_relations=False,
        validate_cache=False,
    )

    assert observed == [
        False,
        ("hydration_settled", True, True),
        ("hydrate_in_progress", False, True),
    ]


def test_startup_hydration_selects_strict_scan_cache_adapter_and_passes_it_explicitly(
    config,
    logger,
    monkeypatch,
):
    adapter = object()
    library_state = {"albums": [], "file_cache": {}, "last_error": None}
    app = SimpleNamespace(config=config, library_state=library_state, logger=logger)
    calls = []

    monkeypatch.setattr(
        "music_app.services.tag_edit_recovery.reconcile_unfinished_tag_edit_intents_on_startup",
        lambda runtime: calls.append(("recover", runtime)),
    )

    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda selected_config: adapter)
    monkeypatch.setattr(
        state_module,
        "_call_hydrate_library_state_from_disk",
        lambda state, selected_config, **kwargs: calls.append((state, selected_config, kwargs)) or True,
    )
    monkeypatch.setattr(
        state_module,
        "migrate_legacy_album_exclusions",
        lambda selected_config: calls.append(("migrate", selected_config)) or {
            "migrated_album_count": 0,
            "removed_legacy_rule_count": 0,
            "created_album_rule_count": 0,
        },
        raising=False,
    )

    assert state_module.hydrate_runtime_library_state_on_startup(app) is True
    assert calls == [
        ("recover", app),
        (
            library_state,
            config,
            {
                "ensure_relations": False,
                "validate_cache": False,
                "scan_cache_adapter": adapter,
                "strict_scan_cache_load": True,
                "logger": logger,
            },
        ),
        ("migrate", config),
    ]


def test_startup_hydration_propagates_strict_adapter_selection_failure(config, logger, monkeypatch):
    library_state = {"albums": [], "file_cache": {}, "last_error": None}
    app = SimpleNamespace(config=config, library_state=library_state, logger=logger)
    monkeypatch.setattr(
        "music_app.services.tag_edit_recovery.reconcile_unfinished_tag_edit_intents_on_startup",
        lambda _runtime: None,
    )
    monkeypatch.setattr(
        state_module,
        "select_scan_cache_adapter",
        lambda _config: (_ for _ in ()).throw(RuntimeError("strict Postgres adapter unavailable")),
    )
    monkeypatch.setattr(
        state_module,
        "_call_hydrate_library_state_from_disk",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("startup must not fall back after strict adapter selection fails")
        ),
    )

    with pytest.raises(RuntimeError, match="strict Postgres adapter unavailable"):
        state_module.hydrate_runtime_library_state_on_startup(app)

    assert library_state["last_error"] is None
    assert logger.warning_messages == []


def test_startup_hydration_propagates_snapshot_load_failures(config, logger, monkeypatch):
    app = SimpleNamespace(
        config=config,
        library_state={"albums": [], "file_cache": {}, "last_error": None},
        logger=logger,
    )
    monkeypatch.setattr(
        "music_app.services.tag_edit_recovery.reconcile_unfinished_tag_edit_intents_on_startup",
        lambda _runtime: None,
    )
    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: object())
    monkeypatch.setattr(
        state_module,
        "_call_hydrate_library_state_from_disk",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("snapshot load failed")),
    )

    with pytest.raises(RuntimeError, match="snapshot load failed"):
        state_module.hydrate_runtime_library_state_on_startup(app)


def test_mbid_assertion_follow_up_worker_uses_explicit_logger_without_flask_context(logger, monkeypatch):
    captured = []

    def fake_run_post_scan_artist_mbid_assertion_follow_up(**kwargs):
        captured.append(kwargs)
        return {"artist_count": 1}

    monkeypatch.setattr(
        state_module,
        "run_post_scan_artist_mbid_assertion_follow_up",
        fake_run_post_scan_artist_mbid_assertion_follow_up,
    )

    state_module._run_mbid_assertion_follow_up(
        logger,
        {"artist_names": ["Stereolab"], "scan_run_ref": "scan-1"},
    )

    assert captured == [{"artist_names": ["Stereolab"], "scan_run_ref": "scan-1"}]
    assert logger.exception_messages == []


def test_mbid_assertion_follow_up_worker_logs_exceptions_without_flask_context(logger, monkeypatch):
    def fake_run_post_scan_artist_mbid_assertion_follow_up(**kwargs):
        raise RuntimeError("mbid follow-up failed")

    monkeypatch.setattr(
        state_module,
        "run_post_scan_artist_mbid_assertion_follow_up",
        fake_run_post_scan_artist_mbid_assertion_follow_up,
    )

    state_module._run_mbid_assertion_follow_up(
        logger,
        {"artist_names": ["Stereolab"], "scan_run_ref": "scan-1"},
    )

    assert logger.exception_messages == [("Post-scan MBID assertion follow-up failed", ())]


def test_refresh_unsuccessful_cover_artwork_for_state_uses_explicit_dependencies_without_flask_context(config, logger, monkeypatch):
    library_state = {"file_cache": {}, "cover_generation": 0}
    captured = []

    monkeypatch.setattr(
        state_module,
        "refresh_unsuccessful_cover_artwork_request",
        lambda **kwargs: captured.append(kwargs) or {"changed": False},
    )

    prepared = (SimpleNamespace(), [])
    result = state_module.refresh_unsuccessful_cover_artwork_for_state(
        library_state,
        config,
        logger,
        force_search=True,
        prepared=prepared,
    )

    assert result == {"changed": False}
    assert captured[0]["get_state"]() is library_state
    assert captured[0]["config"] is config
    assert captured[0]["logger"] is logger
    assert captured[0]["force_search"] is True
    assert captured[0]["prepared"] is prepared
    assert captured[0]["bulk_negative_cache_ttl_seconds"] == state_module._BULK_NEGATIVE_CACHE_TTL_SECONDS


def test_refresh_unsuccessful_cover_artwork_for_state_uses_configured_bulk_cover_limits(
    config,
    logger,
    monkeypatch,
):
    library_state = {"file_cache": {}, "cover_generation": 0}
    captured = []
    config["BULK_COVER_NEGATIVE_CACHE_TTL_SECONDS"] = 0
    config["BULK_COVER_JOB_WORKERS"] = 4

    monkeypatch.setattr(
        state_module,
        "refresh_unsuccessful_cover_artwork_request",
        lambda **kwargs: captured.append(kwargs) or {"changed": False},
    )

    state_module.refresh_unsuccessful_cover_artwork_for_state(
        library_state,
        config,
        logger,
        force_search=False,
        prepared=(SimpleNamespace(), []),
    )

    assert captured[0]["bulk_negative_cache_ttl_seconds"] == 0
    assert captured[0]["job_workers"] == 4


def test_state_utility_prewarm_routes_to_authoritative_postgres_projections_when_effective(
    config,
    logger,
    library_state,
    monkeypatch,
):
    from music_app.services import problematic_albums, utility_rules

    queued_kinds = []
    legacy_calls = []
    repository_configs = []

    class RepositoryStub:
        def __init__(self, repository_config):
            repository_configs.append(repository_config)

        def queue_utility_projection_prewarm(self, kind):
            queued_kinds.append(kind)

    monkeypatch.setattr(
        state_module,
        "library_browse_postgres_is_effective",
        lambda repository_config: repository_config is config,
        raising=False,
    )
    monkeypatch.setattr(
        state_module,
        "PostgresLibraryBrowseRepository",
        RepositoryStub,
        raising=False,
    )
    # Problematic Files is kept by its index's maintenance, not a projection prewarm (251810c0e).
    monkeypatch.setattr(
        state_module.problematic_index,
        "queue_maintenance",
        lambda repository: queued_kinds.append("problematic-files") if isinstance(repository, RepositoryStub) else None,
    )
    monkeypatch.setattr(
        problematic_albums,
        "queue_problematic_albums_prewarm",
        lambda **_kwargs: legacy_calls.append("problematic-files"),
    )
    monkeypatch.setattr(
        utility_rules,
        "queue_utility_rules_prewarm",
        lambda **_kwargs: legacy_calls.append("rules"),
    )

    state_module._queue_problematic_albums_prewarm_for_state(library_state, config, logger)
    state_module._queue_utility_rules_prewarm_for_state(library_state, config, logger)

    assert repository_configs == [config, config]
    # No whole-library duplicate identity index is built at startup: candidates come from the keyed read.
    assert queued_kinds == ["problematic-files", "rules"]
    assert legacy_calls == []


def test_refresh_library_for_state_queues_a_scans_added_albums_into_its_own_cover_lookup(
    config, logger, library_state, monkeypatch,
):
    """Owner (2026-12-04): albums a scan adds are looked up in the same scan, by the lookup it started with,
    keyed by their own tracks; they do not wait for the watcher's queue or the next scan."""
    started = []
    album = SimpleNamespace(key="artist::added", tracks=[
        SimpleNamespace(path=Path("/music/Added/01.flac")), SimpleNamespace(path=Path("/music/Added/02.flac")),
    ])

    def fake_refresh_library_state(_library_state, **kwargs):
        kwargs["start_background_cover_refresh"](scan_generation=None)
        kwargs["finish_scan_cover_lookup"]([album])

    monkeypatch.setattr(state_module, "refresh_library_state", fake_refresh_library_state)
    monkeypatch.setattr(state_module, "start_background_cover_refresh_request", lambda **kwargs: started.append(kwargs))
    monkeypatch.setattr(
        state_module, "queue_watcher_cover_refresh_for_track_paths_for_state",
        lambda *_args, **_kwargs: pytest.fail("a scan's added album is not left to the watcher's queue"),
    )

    state_module.refresh_library_for_state(library_state, config, logger, force=False)

    assert len(started) == 1, "one cover lookup for the scan"
    lookup = library_state[state_module._SCAN_COVER_LOOKUP_KEY]
    assert lookup.queued == {"artist::added": {str(Path("/music/Added/01.flac")), str(Path("/music/Added/02.flac"))}}
    assert lookup.closed is True, "handing them over ends the scan's part"


def test_a_cover_run_asked_for_during_a_scan_replaces_that_scans_lookup_when_the_scan_ends(
    config, logger, library_state, monkeypatch,
):
    """The scan's lookup holds the cover run until the scan closes it; the run the user asked for meanwhile
    (queued after indexing) replaces it instead of being turned away as already running."""
    seen = []

    def fake_refresh_library_state(_library_state, **kwargs):
        kwargs["start_manual_cover_refresh"](force_search=True)

    monkeypatch.setattr(state_module, "refresh_library_state", fake_refresh_library_state)
    monkeypatch.setattr(state_module, "start_manual_cover_refresh_request", lambda **kwargs: seen.append(
        (library_state["covers_in_progress"], library_state["cover_generation"], kwargs["force_search"]),
    ) or {"started": True})
    library_state.update({"covers_in_progress": True, "covers_run_mode": "background", "cover_generation": 3})

    state_module.refresh_library_for_state(library_state, config, logger, force=False)

    assert seen == [(False, 4, True)], "the scan's lookup is cancelled before the requested run starts"


def test_refresh_library_for_state_threads_explicit_manual_cover_refresh_dependencies(config, logger, library_state, monkeypatch):
    captured = []
    scan_calls = []
    refresh_kwargs = []

    def fake_refresh_library_state(library_state, **kwargs):
        refresh_kwargs.append(kwargs)
        kwargs["scan_music_incremental"](use_existing_cache=False, expected_scan_generation=7)
        kwargs["start_manual_cover_refresh"](force_search=True)

    monkeypatch.setattr(state_module, "refresh_library_state", fake_refresh_library_state)
    monkeypatch.setattr(
        state_module,
        "scan_music_incremental",
        lambda **kwargs: scan_calls.append(kwargs) or ({}, 0.0),
    )
    monkeypatch.setattr(
        state_module,
        "start_manual_cover_refresh_request",
        lambda **kwargs: captured.append(kwargs) or {"started": True},
    )

    state_module.refresh_library_for_state(library_state, config, logger, force=False)

    assert len(captured) == 1
    assert len(scan_calls) == 1
    assert scan_calls[0]["config"] is config
    assert scan_calls[0]["logger"] is logger
    assert scan_calls[0]["library_state"] is library_state
    assert scan_calls[0]["use_existing_cache"] is False
    assert scan_calls[0]["expected_scan_generation"] == 7
    assert len(refresh_kwargs) == 1
    assert refresh_kwargs[0]["config"] is config
    assert refresh_kwargs[0]["logger"] is logger
    assert captured[0]["config"] is config
    assert captured[0]["logger"] is logger
    assert "app" not in captured[0]
    assert captured[0]["force_search"] is True


def test_refresh_library_for_state_runs_without_flask_context(config, logger, library_state, monkeypatch):
    scan_calls = []
    relation_calls = []
    manual_cover_calls = []
    background_cover_calls = []
    background_cover_refresh_calls = []
    problematic_calls = []
    utility_calls = []
    mbid_calls = []
    mbid_submissions = []
    refresh_kwargs = []

    class _MbidExecutorStub:
        def submit(self, *args):
            mbid_submissions.append(args)

    def fake_refresh_library_state(library_state, **kwargs):
        refresh_kwargs.append((library_state, kwargs))
        kwargs["scan_music_incremental"](use_existing_cache=False, expected_scan_generation=9)
        kwargs["refresh_relation_views"](
            expected_inventory_mutation_revision=23,
        )
        kwargs["start_manual_cover_refresh"](force_search=True)
        kwargs["start_background_cover_refresh"]()
        kwargs["queue_problematic_albums_prewarm"]()
        kwargs["queue_utility_rules_prewarm"]()
        kwargs["queue_mbid_assertion_follow_up"](library_state, previous_albums={"old": {}})

    monkeypatch.setattr(state_module, "refresh_library_state", fake_refresh_library_state)
    monkeypatch.setattr(
        state_module,
        "scan_music_incremental",
        lambda **kwargs: scan_calls.append(kwargs) or ({}, 0.0),
    )
    monkeypatch.setattr(
        state_module,
        "refresh_relation_views_for_state",
        lambda library_state, config, **kwargs: relation_calls.append(
            (library_state, config, kwargs)
        ),
    )
    monkeypatch.setattr(
        state_module,
        "start_manual_cover_refresh_request",
        lambda **kwargs: manual_cover_calls.append(kwargs) or {"started": True},
    )
    monkeypatch.setattr(
        state_module,
        "start_background_cover_refresh_request",
        lambda **kwargs: background_cover_calls.append(kwargs) or {"started": True},
    )
    monkeypatch.setattr(
        state_module,
        "refresh_cover_artwork_request",
        lambda **kwargs: background_cover_refresh_calls.append(kwargs)
        or {"changed": False},
    )
    monkeypatch.setattr(
        state_module,
        "queue_post_scan_artist_mbid_assertion_follow_up",
        lambda *args, **kwargs: mbid_calls.append((args, kwargs))
        or kwargs["submit_follow_up"](artist_names=["Stereolab"], scan_run_ref="scan-9"),
    )
    monkeypatch.setattr(state_module, "_MBID_ASSERTION_EXECUTOR", _MbidExecutorStub())
    monkeypatch.setattr(
        state_module,
        "_queue_problematic_albums_prewarm_for_state",
        lambda library_state, config, logger: problematic_calls.append((library_state, config, logger)),
        raising=False,
    )
    monkeypatch.setattr(
        state_module,
        "_queue_utility_rules_prewarm_for_state",
        lambda library_state, config, logger: utility_calls.append((library_state, config, logger)),
        raising=False,
    )

    class _IndexStub:
        def __init__(self, _config):
            pass

        def albums_with_poor_art_page(self, *, minimum_edge, after, limit):
            return [((0, 1), "album", {"album/01.flac"})] if after == (-1, 0) else []

        def build_track_file_entries_by_paths(self, track_paths):
            return {path: {"path": path} for path in track_paths}

    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", _IndexStub)

    state_module.refresh_library_for_state(library_state, config, logger, force=True)
    config["BULK_COVER_NEGATIVE_CACHE_TTL_SECONDS"] = 0
    config["BULK_COVER_JOB_WORKERS"] = 4
    state_module.close_scan_cover_lookup(library_state)  # the scan closes it as it ends
    background_cover_calls[0]["refresh_cover_artwork"]()

    assert refresh_kwargs[0][0] is library_state
    assert refresh_kwargs[0][1]["config"] is config
    assert refresh_kwargs[0][1]["logger"] is logger
    assert refresh_kwargs[0][1]["force"] is True
    assert scan_calls[0]["config"] is config
    assert scan_calls[0]["logger"] is logger
    assert scan_calls[0]["library_state"] is library_state
    assert relation_calls == [(
        library_state,
        config,
        {"expected_inventory_mutation_revision": 23},
    )]
    assert manual_cover_calls[0]["config"] is config
    assert manual_cover_calls[0]["logger"] is logger
    assert "app" not in manual_cover_calls[0]
    assert "app" not in background_cover_calls[0]
    assert background_cover_refresh_calls[0]["bulk_negative_cache_ttl_seconds"] == 0
    assert background_cover_refresh_calls[0]["job_workers"] == 4
    assert problematic_calls == [(library_state, config, logger)]
    assert utility_calls == [(library_state, config, logger)]
    assert mbid_calls[0][1]["config"] is config
    assert mbid_submissions == [(
        state_module._run_mbid_assertion_follow_up,
        logger,
        {"artist_names": ["Stereolab"], "scan_run_ref": "scan-9"},
        config,
    )]
    assert all(not hasattr(arg, "app_context") for arg in mbid_submissions[0])


def test_hydration_file_errors_use_bounded_structured_history(
    config,
    logger,
    library_state,
    monkeypatch,
):
    logged_events = []

    monkeypatch.setattr(
        state_module,
        "log_app_event",
        lambda _config, _logger, action, **fields: logged_events.append({
            "action": action,
            **fields,
        }),
    )

    hydrate_calls = 0

    def fake_hydrate(_library_state, _config, **kwargs):
        nonlocal hydrate_calls
        hydrate_calls += 1
        record_file_error = kwargs["record_file_error"]
        for index in range(30):
            record_file_error(
                "Library hydration directory read failed",
                path=f"call-{hydrate_calls}-blocked-{index:02d}",
                error="directory access denied",
                error_type="PermissionError",
            )
        return True

    monkeypatch.setattr(state_module, "hydrate_library_state_from_disk", fake_hydrate)
    library_state["scan_generation"] = 9

    first_hydrated = state_module._call_hydrate_library_state_from_disk(
        library_state,
        config,
        ensure_relations=False,
        validate_cache=True,
        logger=logger,
    )
    second_hydrated = state_module._call_hydrate_library_state_from_disk(
        library_state,
        config,
        ensure_relations=False,
        validate_cache=True,
        logger=logger,
    )

    assert first_hydrated is True
    assert second_hydrated is True
    assert hydrate_calls == 2
    assert len(logged_events) == 51
    assert [event["action"] for event in logged_events[:50]] == [
        "Library hydration directory read failed"
    ] * 50
    assert logged_events[-1] == {
        "action": "Additional library hydration file errors omitted",
        "level": "error",
        "history": True,
        "id": "library-hydration-file-errors-omitted:unattributed:9",
        "history_scope": None,
        "scan_generation": 9,
        "detail_limit": 50,
    }

def test_scan_music_incremental_bounds_structured_file_error_history(
    config,
    logger,
    library_state,
    tmp_path,
    monkeypatch,
):
    library_root = tmp_path / "Library"
    library_root.mkdir()
    logged_events = []

    monkeypatch.setattr(state_module, "iter_library_root_paths", lambda _config: [library_root])
    monkeypatch.setattr(state_module, "load_exception_overrides", lambda _config: {})
    monkeypatch.setattr(state_module, "get_library_roots", lambda _config: [])
    monkeypatch.setattr(
        state_module,
        "log_app_event",
        lambda _config, _logger, action, **fields: logged_events.append({
            "action": action,
            **fields,
        }),
    )

    def fake_scan_library_file_cache(_library_state, **kwargs):
        record_file_error = kwargs["record_file_error"]
        for index in range(52):
            record_file_error(
                "Library candidate file stat failed",
                path=str(library_root / f"blocked-{index:02d}.mp3"),
                error="file attributes unavailable",
                error_type="OSError",
            )
        return {}, 1.0

    monkeypatch.setattr(
        state_module,
        "scan_library_file_cache",
        fake_scan_library_file_cache,
    )

    result = state_module.scan_music_incremental(
        config=config,
        logger=logger,
        library_state=library_state,
        expected_scan_generation=14,
    )

    assert result == ({}, 1.0)
    assert len(logged_events) == 51
    assert all(event["history"] is True for event in logged_events)
    assert all(event["level"] == "error" for event in logged_events)
    assert all(event["scan_generation"] == 14 for event in logged_events)
    assert [event["action"] for event in logged_events[:50]] == [
        "Library candidate file stat failed"
    ] * 50
    assert logged_events[0]["path"].endswith("blocked-00.mp3")
    assert logged_events[0]["error"] == "file attributes unavailable"
    assert logged_events[0]["error_type"] == "OSError"
    assert logged_events[-1] == {
        "action": "Additional library file errors omitted",
        "level": "error",
        "history": True,
        "id": "library-file-errors-omitted:unattributed:14",
        "history_scope": None,
        "scan_generation": 14,
        "detail_limit": 50,
    }

def test_start_background_refresh_for_state_submits_explicit_worker_dependencies(config, logger, library_state, monkeypatch):
    submitted = []

    class _ExecutorStub:
        def submit(self, *args):
            submitted.append(args)

    monkeypatch.setattr(state_module, "_SCAN_EXECUTOR", _ExecutorStub())
    library_state["last_error"] = "Previous scan failed"

    accepted = state_module.start_background_refresh_for_state(
        library_state,
        config,
        logger,
        force=True,
        scan_mode="manual",
    )

    assert library_state["scan_in_progress"] is True
    assert library_state["scan_mode"] == "manual"
    assert library_state["scan_phase"] == "discovering"
    assert library_state["last_error"] is None
    assert accepted is True
    assert submitted
    worker, submitted_library_state, submitted_config, submitted_logger, force = submitted[0]
    assert worker.__name__ == "_refresh_library_worker"
    assert submitted_library_state is library_state
    assert submitted_config is config
    assert submitted_logger is logger
    assert force is True
    assert all(not hasattr(arg, "app_context") for arg in submitted[0])

    library_state["scan_processed"] = 41
    rejected = state_module.start_background_refresh_for_state(
        library_state,
        config,
        logger,
        force=True,
        scan_mode="manual_full_rescan",
        accepted_state_updates={"scan_processed": 0},
    )

    assert rejected is False
    assert len(submitted) == 1
    assert library_state["scan_mode"] == "manual"
    assert library_state["scan_processed"] == 41


def test_refresh_library_worker_uses_explicit_dependencies_without_flask_context(config, logger, library_state, monkeypatch):
    calls = []

    def fake_refresh_library_for_state(library_state, config, logger, *, force=False, request_relation_catch_up=None):
        calls.append(
            {
                "library_state": library_state,
                "config": config,
                "logger": logger,
                "force": force,
            }
        )

    monkeypatch.setattr(state_module, "refresh_library_for_state", fake_refresh_library_for_state)

    state_module._refresh_library_worker(library_state, config, logger, True)

    assert calls == [
        {
            "library_state": library_state,
            "config": config,
            "logger": logger,
            "force": True,
        }
    ]


def test_postgres_relation_refresh_uses_canonical_rebuild_and_adopts_committed_state(
    config,
    monkeypatch,
):
    config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
        "postgresql://album_haven_app@localhost/album_haven_test"
    )
    library_state = {
        "file_cache": {"track-1": {"path": "track-1", "album": "Album"}},
        "last_scan": 789.5,
        "relations_last_built": 321.25,
        "separate_release_keys": {"artist::album"},
        "relation_projection_startup_rebuilt": True,
        "relation_projection_rebuild_reason": "missing_projection",
        "relation_projection_duration_ms": 12.5,
    }
    canonical_views = {
        "artists": ["Canonical Artist"],
        "artists_sidebar": [{"artist": "Canonical Artist", "count": 1}],
        "alias_to_canonical": {"Canonical Artist": "Canonical Artist"},
        "canonical_to_aliases": {"Canonical Artist": ["Canonical Artist"]},
    }
    saved = []

    monkeypatch.setattr(
        state_module,
        "refresh_relation_views_in_state",
        lambda *_args, **_kwargs: pytest.fail(
            "Postgres relation refresh invoked the legacy filesystem builder"
        ),
    )
    monkeypatch.setattr(state_module, "library_root_cache_identity", lambda config_arg: f"root-{id(config_arg)}")

    def save_snapshot(config_arg, file_cache, root_identity, last_scan, **kwargs):
        saved.append((config_arg, file_cache, root_identity, last_scan, kwargs))
        return {
            "relation_views": canonical_views,
            "relations_last_built": 456.75,
        }

    monkeypatch.setattr(
        state_module,
        "save_cache_to_disk_for_config",
        save_snapshot,
    )

    state_module.refresh_relation_views_for_state(
        library_state,
        config,
        expected_inventory_mutation_revision=23,
    )

    # The scan's deferred missing marks are announced to this live library as a watcher event is.
    announced = []
    monkeypatch.setattr(state_module, "invalidate_targeted_library_projections",
                        lambda *args, **kwargs: announced.append((args, kwargs)))
    saved[0][4].pop("after_missing_marks")(
        7, deferred_missing_marks.MissingMarks(("artist::album",), ("track-1",)),
    )
    assert announced == [((library_state, config), {
        "revision": 7, "affected_album_keys": ("artist::album",), "track_paths": ("track-1",),
    })]
    assert saved == [(
        config,
        {"track-1": {"path": "track-1", "album": "Album"}},
        f"root-{id(config)}",
        789.5,
        {
            "separate_release_keys": {"artist::album"},
            "rebuild_relation_projection": True,
            "expected_inventory_mutation_revision": 23,
        },
    )]
    assert library_state["relation_views"] == canonical_views
    assert library_state["relations_last_built"] == 456.75
    assert library_state["relation_projection_ready"] is True
    assert "artist_family_projection_relations_last_built" not in library_state
    assert library_state["relation_projection_startup_rebuilt"] is True
    assert library_state["relation_projection_rebuild_reason"] == "missing_projection"
    assert library_state["relation_projection_duration_ms"] == 12.5


@pytest.mark.parametrize(
    ("build_timestamp", "expected_rebuilt", "expected_reason"),
    [
        ("2026-10-22T12:00:01+00:00", True, "missing_projection"),
        ("2026-10-22T11:59:59+00:00", False, "healthy"),
    ],
)
def test_runtime_relation_readiness_retains_rebuild_completed_during_startup(
    monkeypatch,
    build_timestamp,
    expected_rebuilt,
    expected_reason,
):
    from datetime import datetime

    runtime = SimpleNamespace(
        config={
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "SHARED_LIBRARY_BROWSE_ONLY": True,
        },
        logger=_LoggerStub(),
        library_state={},
        relation_projection_startup_started_at=datetime.fromisoformat(
            "2026-10-22T12:00:00+00:00"
        ),
    )
    monkeypatch.setattr(
        state_module,
        "ensure_relation_projection_ready",
        lambda *_args, **_kwargs: {
            "ready": True,
            "startup_rebuilt": False,
            "rebuild_reason": "healthy",
            "last_rebuild_reason": "missing_projection",
            "last_rebuild_timestamp": build_timestamp,
            "duration_ms": 1.0,
            "relation_views": {},
        },
    )

    result = state_module.ensure_runtime_relation_projection_ready(runtime)

    assert result["startup_rebuilt"] is expected_rebuilt
    assert result["rebuild_reason"] == expected_reason
    assert runtime.library_state["relation_projection_startup_rebuilt"] is expected_rebuilt
    assert runtime.library_state["relation_projection_rebuild_reason"] == expected_reason


def test_postgres_relation_refresh_publishes_terminal_status_from_committed_artists(
    config,
    monkeypatch,
):
    config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
        "postgresql://album_haven_app@localhost/album_haven_test"
    )
    library_state = {
        "file_cache": {},
        "last_scan": 10.0,
        "separate_release_keys": set(),
        "relations_in_progress": True,
        "relations_processed": 0,
        "relations_total": 0,
        "relations_phase": "Preparing artist names",
        "relations_source": "local",
    }
    canonical_artists = [f"Canonical Artist {index}" for index in range(100)]
    canonical_views = {
        "artists": canonical_artists,
        "artists_sidebar": [
            {"artist": artist, "count": 1}
            for artist in canonical_artists
        ],
    }

    monkeypatch.setattr(
        state_module,
        "refresh_relation_views_in_state",
        lambda *_args, **_kwargs: pytest.fail(
            "Postgres relation refresh invoked the legacy filesystem builder"
        ),
    )
    monkeypatch.setattr(
        state_module,
        "library_root_cache_identity",
        lambda _config: "root",
    )
    monkeypatch.setattr(
        state_module,
        "save_cache_to_disk_for_config",
        lambda *_args, **_kwargs: {
            "relation_views": canonical_views,
            "relations_last_built": 456.75,
        },
    )

    state_module.refresh_relation_views_for_state(library_state, config)

    assert library_state["relations_total"] == len(canonical_artists)
    assert library_state["relations_processed"] == len(canonical_artists)
    assert library_state["relations_phase"] == "Artist names ready"
    assert library_state["relations_source"] == "local"
    assert library_state["relations_in_progress"] is False


def test_postgres_scan_publication_waits_for_gallery_projection(config, monkeypatch):
    from music_app.services import gallery_projection_postgres

    config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
        "postgresql://album_haven_app@localhost/album_haven_test"
    )
    library_state = {"scan_generation": 7}
    publication_state = {
        "file_cache": {"track-1": {"path": "track-1", "album": "Album"}},
        "last_scan": 789.5,
        "separate_release_keys": set(),
    }
    canonical_views = {
        "artists": ["Canonical Artist"],
        "artists_sidebar": [{"artist": "Canonical Artist", "count": 1}],
    }
    events = []

    def save_snapshot(*_args, **_kwargs):
        events.append("snapshot")
        return {
            "relation_views": canonical_views,
            "relations_last_built": 456.75,
        }

    monkeypatch.setattr(
        state_module,
        "library_root_cache_identity",
        lambda _config: "root",
    )
    monkeypatch.setattr(
        state_module,
        "save_cache_to_disk_for_config",
        save_snapshot,
    )
    monkeypatch.setattr(
        gallery_projection_postgres,
        "ensure_gallery_projection_ready",
        lambda selected_config: events.append(("gallery", selected_config)),
    )

    state_module.refresh_relation_views_for_state(
        library_state,
        config,
        expected_scan_generation=7,
        publication_state=publication_state,
    )

    assert events == ["snapshot", ("gallery", config)]


def test_a_quick_scans_end_makes_the_gallery_scopes_current_after_its_relations(config, monkeypatch):
    """FTC-OPS-016: a startup preparation still running when a quick scan ended had read the library before the
    scan, and the sidebar refreshed at the scan's end never showed the new artist. The end catches the gallery
    headers up by key (owner, 12-04), after the scan's relations."""
    from music_app.services import gallery_projection_postgres

    events = []

    class Adapter:
        def finish_quick_scan(self, *, missing_paths, progress, **_options):
            events.append(("finish", missing_paths))
            progress({"state": "running", "phase": "Publishing changed albums", "step": 1, "steps": 2})
            events.append(("progress", dict(library_state)))
            return {"artist_count": 3}

    library_state = {"scan_generation": 7, "relation_projection_ready": True}
    publication_state = {"file_cache": {"kept.flac": {}}, "scan_root_identity": "root"}
    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: Adapter())
    monkeypatch.setattr(gallery_projection_postgres, "refresh_gallery_after_quick_scan",
                        lambda selected_config: events.append(("gallery", selected_config)))

    state_module.finish_quick_scan_for_state(
        library_state, config, expected_scan_generation=7, publication_state=publication_state,
        previous_file_cache={"kept.flac": {}, "gone.flac": {}},
    )

    assert events[0] == ("finish", {"gone.flac"})
    assert events[1][1]["relations_in_progress"] is True
    assert events[1][1]["relations_source"] == "local"
    assert events[2] == ("gallery", config)
    assert publication_state["relations_total"] == publication_state["relations_processed"] == 3
    assert publication_state["relations_in_progress"] is False


def test_a_quick_scans_end_leaves_the_relations_step_to_the_owner_that_holds_it(config, monkeypatch):
    """FTC-RELATIONS-RETRY-001: with the relations not ready, the start-up retry owns the relations step. A quick
    scan ending then must not report it finished: the page refreshed on that edge before the relations existed,
    and missed the retry's own short busy window. The scan's drain runs without writing the step."""
    from music_app.services import gallery_projection_postgres

    progress_callbacks = []

    class Adapter:
        def finish_quick_scan(self, *, progress, **_options):
            progress_callbacks.append(progress)
            return {"artist_count": 3}

    retry_step = {
        "relations_in_progress": True,
        "relations_phase": "Retrying artist relations in 10 s",
        "relations_source": "startup",
        "relations_processed": 0,
        "relations_total": 0,
    }
    library_state = {"scan_generation": 7, "relation_projection_ready": False, **retry_step}
    publication_state = {"file_cache": {}, "scan_root_identity": "root"}
    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: Adapter())
    monkeypatch.setattr(gallery_projection_postgres, "refresh_gallery_after_quick_scan", lambda _config: None)

    state_module.finish_quick_scan_for_state(
        library_state, config, expected_scan_generation=7, publication_state=publication_state,
        previous_file_cache={},
    )

    assert progress_callbacks == [None]
    assert {key: library_state[key] for key in retry_step} == retry_step
    assert not any(key.startswith("relations_") for key in publication_state)


def test_a_quick_scans_end_does_not_report_relations_ready_when_they_were_parked_while_it_ran(config, monkeypatch):
    """An owner may take the relations step while the scan runs (the reconciliation owner parks the index): the
    scan's end then reads the readiness again and leaves the step to that owner."""
    from music_app.services import gallery_projection_postgres

    library_state = {"scan_generation": 7, "relation_projection_ready": True}

    class Adapter:
        def finish_quick_scan(self, **_options):
            library_state["relation_projection_ready"] = False
            return {"artist_count": 3}

    publication_state = {"file_cache": {}, "scan_root_identity": "root"}
    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: Adapter())
    monkeypatch.setattr(gallery_projection_postgres, "refresh_gallery_after_quick_scan", lambda _config: None)

    state_module.finish_quick_scan_for_state(
        library_state, config, expected_scan_generation=7, publication_state=publication_state,
        previous_file_cache={},
    )

    assert not any(key.startswith("relations_") for key in publication_state)


@pytest.mark.parametrize("guarded", [False, True])
def test_postgres_cover_repair_publishes_committed_cache_and_rebuilds_albums(
    config, monkeypatch, guarded,
):
    from music_app.services import library

    config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://example"
    eligible = "C:/Music/Artist/Album/01.flac"
    excluded = "C:/Music/Random/01.flac"
    old = {"cover_path": "old.png", "cover_selection_origin": "user"}
    rejected = {**old, "local_album_membership_problem": "outside_album_folder"}
    canonical = {"cover_path": "repaired.png", "cover_revision": "new",
                 "cover_selection_origin": "automatic", "cover_selection_provenance": None,
                 "local_cover_width": 1600, "local_cover_height": 1600}
    library_state = {"file_cache": {eligible: old, excluded: rejected},
                     "albums": ["old"], "scan_generation": 7, "last_scan": 10.0}
    monkeypatch.setattr(state_module, "library_root_cache_identity", lambda _config: "root")
    monkeypatch.setattr(state_module, "save_cache_to_disk_for_config", lambda *_args, **_kwargs: {
        "relation_views": {"artists": []}, "relations_last_built": 456.75,
        "repaired_cover_entries": {eligible: canonical},
    })
    rebuilt = []

    def rebuild(cache, _separate):
        rebuilt.append(cache)
        return [cache[eligible]["cover_path"]]

    monkeypatch.setattr(library, "build_albums_from_file_cache", rebuild)
    state_module.refresh_relation_views_for_state(
        library_state, config, expected_scan_generation=7 if guarded else None,
    )
    assert library_state["file_cache"][eligible] == canonical
    assert library_state["file_cache"][excluded] == rejected
    assert library_state["albums"] == ["repaired.png"]
    assert rebuilt == [library_state["file_cache"]]


@pytest.mark.parametrize("detached_publication", [False, True])
def test_postgres_cover_repair_does_not_overwrite_manual_save_after_commit(
    config, monkeypatch, detached_publication,
):
    config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://example"
    path = "C:/Music/Artist/Album/01.flac"
    library_state = {"file_cache": {path: {"cover_path": "old.png"}},
                     "albums": ["old"], "scan_generation": 7, "last_scan": 10.0}
    publication = dict(library_state) if detached_publication else None
    newest = {"cover_path": "manual-5000.png", "cover_revision": "latest",
              "cover_selection_origin": "user", "cover_selection_provenance": "explicit",
              "local_cover_width": 5000, "local_cover_height": 5000}

    def persist(*_args, **_kwargs):
        def manual_save():
            library_state["file_cache"] = {path: newest}
            library_state["albums"] = ["manual-5000.png"]
        state_module.run_authoritative_cover_commit_for_state(library_state, manual_save)
        return {"relation_views": {"artists": []}, "relations_last_built": 456.75,
                "repaired_cover_entries": {path: {"cover_path": "manual-4000.png",
                    "cover_selection_origin": "user", "cover_selection_provenance": "explicit"}}}

    monkeypatch.setattr(state_module, "library_root_cache_identity", lambda _config: "root")
    monkeypatch.setattr(state_module, "save_cache_to_disk_for_config", persist)
    with pytest.raises(state_module.ScanCancelled):
        state_module.refresh_relation_views_for_state(
            library_state, config, expected_scan_generation=7, publication_state=publication,
        )
    assert library_state["file_cache"][path] == newest
    assert library_state["albums"] == ["manual-5000.png"]
    assert library_state["scan_generation"] == 8
    if detached_publication:
        assert publication["file_cache"][path]["cover_path"] == "old.png"


def _library_with_a_cover_saved_during_its_scan(config, monkeypatch, albums, repaired=None):
    """A scan's publication state of `albums` albums of two tracks; its save returns one album's newer cover. Every
    build and index made for it notes whether another thread could take the state's lock meanwhile."""
    from threading import Thread

    from music_app.services import edit_state, library, library_album_index as album_index

    config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://example"
    paths = {(album, track): str(Path(f"C:/Music/Artist {album}/Album {album}/{track:02}.flac"))
             for album in range(albums) for track in (1, 2)}
    entries = {path: {"path": path, "title": f"Title {track}", "artist": f"Artist {album}", "mtime": 1.0,
                      "album_artist": f"Artist {album}", "album": f"Album {album}", "cover_path": "old.png"}
               for (album, track), path in paths.items()}
    publication = {"file_cache": entries, "separate_release_keys": set(), "last_scan": 10.0}
    album_index.publish_library_albums(publication, library.build_albums_from_file_cache(entries))
    library_state = {"scan_generation": 7, "file_cache": {}, "albums": []}
    seen = SimpleNamespace(built=[], lock_was_free=[], during_build=lambda: None)

    def noting(work):
        def noted(*args, **options):
            free = []

            def take():
                free.append(state_module._CACHE_LOCK.acquire(timeout=1))
                if free[0]:
                    state_module._CACHE_LOCK.release()

            other = Thread(target=take)
            other.start()
            other.join()
            seen.lock_was_free += free
            if free[0]:  # a save in between needs that lock as well
                seen.during_build()
            return work(*args, **options)
        return noted

    build = library.build_albums_from_file_cache

    def counted(cache, *args):
        seen.built.append(len(cache))
        return build(cache, *args)

    monkeypatch.setattr(library, "build_albums_from_file_cache", noting(counted))
    monkeypatch.setattr(edit_state, "build_albums_from_file_cache", noting(counted))
    monkeypatch.setattr(album_index.LibraryAlbumIndex, "replaced", noting(album_index.LibraryAlbumIndex.replaced))
    cover = {"cover_path": "new.png", "cover_selection_origin": "automatic"}
    repaired = repaired or {paths[1, track]: cover for track in (1, 2)}
    monkeypatch.setattr(state_module, "library_root_cache_identity", lambda _config: "root")
    monkeypatch.setattr(state_module, "save_cache_to_disk_for_config", lambda *_args, **_kwargs: {
        "relation_views": {"artists": []}, "relations_last_built": 1.0, "repaired_cover_entries": repaired})
    monkeypatch.setattr("music_app.services.gallery_projection_postgres.ensure_gallery_projection_ready", lambda _config: None)
    publish = lambda: state_module.refresh_relation_views_for_state(  # noqa: E731
        library_state, config, expected_scan_generation=7, publication_state=publication)
    return SimpleNamespace(paths=paths, publication=publication, live=library_state, seen=seen, publish=publish)


def _shown(state):
    """Every album as shown: key, cover and titles, in the list's order; each found by its tracks as well."""
    from music_app.services.library_album_index import library_album_index

    index = library_album_index(state)
    for album in state["albums"]:
        assert all(index.albums_with_any_track([str(track.path)]) == [album] for track in album.tracks)
    return [(album.key, str(album.cover_path), [track.title for track in album.tracks]) for album in state["albums"]]


@pytest.mark.parametrize("albums", [12, 14_673])
def test_a_cover_saved_during_a_scan_builds_its_own_album_alone_and_outside_the_lock(config, monkeypatch, albums):
    """One such cover grouped the whole library under the lock that requests take."""
    from music_app.services import library

    case = _library_with_a_cover_saved_during_its_scan(config, monkeypatch, albums)
    before = {id(album) for album in case.publication["albums"]}
    case.publish()

    assert case.seen.lock_was_free and all(case.seen.lock_was_free), "a request could not take the lock"
    assert case.seen.built == [2], "entries built"
    built, = [album for album in case.publication["albums"] if id(album) not in before]
    assert (built.key, str(built.cover_path)) == ("artist 1::album 1", "new.png")
    assert len(case.publication["albums"]) == albums
    if albums == 12:  # the whole library's own build is the oracle
        assert _shown(case.publication) == [
            (album.key, str(album.cover_path), [track.title for track in album.tracks])
            for album in library.build_albums_from_file_cache(case.publication["file_cache"])]


def test_a_repaired_entry_that_moves_its_track_to_another_album_groups_the_library_outside_the_lock(config, monkeypatch):
    path = str(Path("C:/Music/Artist 1/Album 1/02.flac"))
    case = _library_with_a_cover_saved_during_its_scan(
        config, monkeypatch, 12, {path: {"album": "Album 2", "album_artist": "Artist 2"}})
    case.publish()

    assert all(case.seen.lock_was_free)
    assert case.seen.built == [2, 24], "the two tracks, then the whole library"
    assert sorted(len(titles) for _key, _cover, titles in _shown(case.publication))[0] == 1


@pytest.mark.parametrize("splits", [False, True], ids=["one album", "whole library"])
def test_a_tag_saved_while_a_repaired_cover_is_prepared_stays(config, monkeypatch, splits):
    from music_app.services.edit_state import rebuild_affected_albums_in_state
    from music_app.services.library_album_index import merge_file_cache_entries

    moved = {str(Path("C:/Music/Artist 1/Album 1/02.flac")): {"album": "Album 2", "album_artist": "Artist 2"}}
    case = _library_with_a_cover_saved_during_its_scan(config, monkeypatch, 12, moved if splits else None)
    saved = [case.paths[1, 1], case.paths[5, 1]]

    def save_tags():
        if splits and len(case.seen.built) < 1:
            return  # during the build of the whole library, the second one
        case.seen.during_build = lambda: None
        before = {path: case.publication["file_cache"][path] for path in saved}
        with state_module._CACHE_LOCK:
            live = merge_file_cache_entries(
                case.publication, {path: {**entry, "title": "Saved", "mtime": 5.0} for path, entry in before.items()})
        rebuild_affected_albums_in_state(case.publication, before, live, set(saved), set())

    case.seen.during_build = save_tags
    case.publish()

    titles = {key: titles for key, _cover, titles in _shown(case.publication)}
    assert "Saved" in titles["artist 1::album 1"] and "Saved" in titles["artist 5::album 5"], titles
    assert all(case.publication["file_cache"][path]["title"] == "Saved" for path in saved)
    if not splits:
        assert case.publication["file_cache"][saved[0]]["cover_path"] == "new.png"


def test_a_save_in_every_round_ends_with_one_build_of_the_library_that_keeps_them_all(config, monkeypatch):
    from music_app.services.edit_state import rebuild_affected_albums_in_state
    from music_app.services.library_album_index import merge_file_cache_entries

    case = _library_with_a_cover_saved_during_its_scan(config, monkeypatch, 12)
    during, saved = [], case.paths[5, 1]

    def save_a_tag():
        during.append(None)
        case.seen.during_build = lambda: None  # not in the save's own build
        before = {saved: case.publication["file_cache"][saved]}
        with state_module._CACHE_LOCK:
            live = merge_file_cache_entries(
                case.publication, {saved: {**before[saved], "title": f"Saved {len(during)}"}})
        rebuild_affected_albums_in_state(case.publication, before, live, {saved}, set())
        case.seen.during_build = save_a_tag

    case.seen.during_build = save_a_tag
    case.publish()

    assert case.seen.built.count(24) == 1, case.seen.built
    shown = {key: (cover, titles) for key, cover, titles in _shown(case.publication)}
    assert shown["artist 1::album 1"][0] == "new.png"
    assert shown["artist 5::album 5"][1][0] == f"Saved {len(during)}"


def test_a_save_between_the_two_reads_of_a_repaired_cover_stays(config, monkeypatch):
    """The entries and the album index are read one after the other: a save in between must be noticed."""
    from music_app.services.edit_state import rebuild_affected_albums_in_state

    case = _library_with_a_cover_saved_during_its_scan(
        config, monkeypatch, 12, {str(Path("C:/Music/Artist 1/Album 1/01.flac")): {"cover_path": "new.png"}})
    other, neighbour = case.paths[1, 2], case.paths[5, 1]
    added = str(Path("C:/Music/Artist 5/Album 5/03.flac"))
    read_index = state_module.library_album_index

    def save_first(state):
        monkeypatch.setattr(state_module, "library_album_index", read_index)
        save(state)
        return read_index(state)

    def save(state):
        before = state["file_cache"]
        # A new track publishes another mapping, as `merge_file_cache_entries` and a move do.
        state["file_cache"] = {**before, other: {**before[other], "title": "Saved"},
                               added: {**before[neighbour], "path": added, "title": "Added"}}
        rebuild_affected_albums_in_state(state, before, state["file_cache"], {other, added}, set())

    monkeypatch.setattr(state_module, "library_album_index", save_first)
    case.publish()

    shown = {key: (cover, titles) for key, cover, titles in _shown(case.publication)}
    assert shown["artist 1::album 1"][0] == "new.png"
    assert sorted(shown["artist 1::album 1"][1]) == ["Saved", "Title 1"]
    assert "Added" in shown["artist 5::album 5"][1]


def test_a_track_removed_while_the_library_is_grouped_for_a_repaired_cover_stays_removed(config, monkeypatch):
    from music_app.services.edit_state import rebuild_affected_albums_in_state

    split = {str(Path("C:/Music/Artist 1/Album 1/02.flac")): {"album": "Album 2", "album_artist": "Artist 2"}}
    case = _library_with_a_cover_saved_during_its_scan(config, monkeypatch, 12, split)
    removed = case.paths[5, 1]

    def remove():
        if not case.seen.built:
            return  # during the build of the whole library, the second one
        case.seen.during_build = lambda: None
        before = case.publication["file_cache"]
        case.publication["file_cache"] = {path: entry for path, entry in before.items() if path != removed}
        rebuild_affected_albums_in_state(case.publication, before, case.publication["file_cache"], {removed}, set())

    case.seen.during_build = remove
    case.publish()

    assert removed not in case.publication["file_cache"]
    assert {key: titles for key, _cover, titles in _shown(case.publication)}["artist 5::album 5"] == ["Title 2"]


def test_a_cover_chosen_by_hand_while_a_repaired_cover_is_prepared_wins(config, monkeypatch):
    case = _library_with_a_cover_saved_during_its_scan(config, monkeypatch, 12)

    def choose():
        case.seen.during_build = lambda: None
        state_module.run_authoritative_cover_commit_for_state(
            case.live, lambda: case.live.update(albums=["chosen by hand"]))

    case.seen.during_build = choose
    with pytest.raises(state_module.ScanCancelled):
        case.publish()
    assert case.live["albums"] == ["chosen by hand"]
    assert not any(entry["cover_path"] == "new.png" for entry in case.publication["file_cache"].values())


def test_postgres_relation_refresh_fails_loudly_without_committed_canonical_state(
    config,
    monkeypatch,
):
    config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
        "postgresql://album_haven_app@localhost/album_haven_test"
    )
    library_state = {
        "file_cache": {},
        "last_scan": 10.0,
        "separate_release_keys": set(),
        "relation_projection_ready": False,
    }
    monkeypatch.setattr(
        state_module,
        "refresh_relation_views_in_state",
        lambda *_args, **_kwargs: pytest.fail(
            "Postgres relation refresh invoked the legacy filesystem builder"
        ),
    )
    monkeypatch.setattr(state_module, "library_root_cache_identity", lambda _config: "root")
    monkeypatch.setattr(
        state_module,
        "save_cache_to_disk_for_config",
        lambda *_args, **_kwargs: None,
    )

    with pytest.raises(RuntimeError, match="canonical relation projection"):
        state_module.refresh_relation_views_for_state(library_state, config)

    assert library_state["relation_projection_ready"] is False


def test_file_backed_relation_refresh_keeps_legacy_in_memory_builder_contract(
    config,
    monkeypatch,
):
    config.pop("ALBUM_HAVEN_APP_DATABASE_URL", None)
    library_state = {
        "file_cache": {"track": {"path": "track"}},
        "last_scan": 10.0,
        "relations_last_built": 2.0,
        "separate_release_keys": set(),
    }
    legacy_views = {
        "artists": ["File Artist"],
        "artists_sidebar": [{"artist": "File Artist", "count": 1}],
        "alias_to_canonical": {"File Artist": "File Artist"},
        "canonical_to_aliases": {"File Artist": ["File Artist"]},
    }
    calls = []
    monkeypatch.setattr(
        state_module,
        "refresh_relation_views_in_state",
        lambda state, selected_config: calls.append((state, selected_config))
        or legacy_views,
    )
    monkeypatch.setattr(state_module, "library_root_cache_identity", lambda _config: "file-root")
    saved = []
    monkeypatch.setattr(
        state_module,
        "save_cache_to_disk_for_config",
        lambda *_args, **kwargs: saved.append(kwargs),
    )

    state_module.refresh_relation_views_for_state(library_state, config)

    assert calls == [(library_state, config)]
    assert saved == [{
        "relation_views": legacy_views,
        "relations_last_built": 2.0,
        "separate_release_keys": set(),
    }]
    assert library_state["relation_views"] == legacy_views


def test_refresh_relation_views_for_state_keeps_existing_projection_freshness_marker(config, monkeypatch):
    config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
        "postgresql://album_haven_app@localhost/album_haven_test"
    )
    library_state = {
        "file_cache": {"track-1": {"path": "track-1", "album": "Album"}},
        "last_scan": 789.5,
        "relations_last_built": 321.25,
        "artist_family_projection_relations_last_built": 12.0,
    }
    relation_views = {"artists": ["Artist"], "artists_sidebar": [{"artist": "Artist", "count": 1}]}

    monkeypatch.setattr(
        state_module,
        "refresh_relation_views_in_state",
        lambda *_args, **_kwargs: pytest.fail(
            "Postgres relation refresh invoked the legacy filesystem builder"
        ),
    )
    monkeypatch.setattr(state_module, "library_root_cache_identity", lambda _config_arg: "root")
    monkeypatch.setattr(
        state_module,
        "save_cache_to_disk_for_config",
        lambda *_args, **_kwargs: {
            "relation_views": relation_views,
            "relations_last_built": 321.25,
        },
    )
    state_module.refresh_relation_views_for_state(library_state, config)

    assert library_state["artist_family_projection_relations_last_built"] == 12.0


def test_scan_cancelled_during_postgres_publication_rolls_back_before_rating_seed(
    config,
    monkeypatch,
):
    from music_app.services import cache as cache_module
    from music_app.services import scan_cache_persistence
    from music_app.services.library_indexing import ScanCancelled

    class CursorStub:
        def __init__(self, rows=None):
            self._rows = list(rows or [])

        def fetchall(self):
            return list(self._rows)

        def fetchone(self):
            return self._rows[0] if self._rows else None

    class TransactionConnectionStub(NamedCursors):
        def __init__(self):
            self.cancelled_during_publication = False
            self.rolled_back = False
            self.executed = []
            self.commit_calls = 0
            self.cancel_requests = 0
            self.statements_at_cancel = None

        def cancel(self):
            self.cancel_requests += 1

        def __enter__(self):
            return self

        def __exit__(self, exc_type, _exc, _traceback):
            self.rolled_back = exc_type is not None
            return False

        def execute(self, sql, params=None):
            self.executed.append((sql, params))
            if "bootstrap_context_ready" in sql:
                return CursorStub([{"bootstrap_context_ready": 1}])
            if "metadata -> 'scan_cache'" in sql:
                return CursorStub()
            if "as normalized_builder_version" in sql:
                # Scoped relation publication resolves the library first.
                return CursorStub([{"library_id": 1}])
            if (
                "jsonb_build_object('scan_cache'" in sql
                and not self.cancelled_during_publication
            ):
                self.cancelled_during_publication = True
                assert state_module.cancel_background_refresh_for_state(library_state)
                self.statements_at_cancel = len(self.executed)
            return CursorStub()

        def commit(self):
            self.commit_calls += 1

    library_state = {
        "file_cache": {},
        "last_scan": 789.5,
        "relations_last_built": 321.25,
        "scan_generation": 1,
        "scan_in_progress": True,
        "scan_mode": "background",
    }
    connection = TransactionConnectionStub()
    config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
        "postgresql://album_haven_app@localhost/album_haven"
    )
    adapter = scan_cache_persistence.PostgresScanCacheAdapter(
        config,
        connect=lambda _database_url: connection,
        build_albums=lambda _file_cache, _selected_artists: [],
    )

    monkeypatch.setattr(state_module, "_CACHE_LOCK", threading.Lock())
    monkeypatch.setattr(
        state_module,
        "refresh_relation_views_in_state",
        lambda _state, _config: {"artists": []},
    )
    monkeypatch.setattr(
        state_module,
        "library_root_cache_identity",
        lambda _config: "root-identity",
    )
    monkeypatch.setattr(
        cache_module,
        "_select_runtime_scan_cache_adapter",
        lambda _config: adapter,
    )
    monkeypatch.setattr(scan_cache_persistence, "Jsonb", None)
    monkeypatch.setattr(
        scan_cache_persistence.PostgresAlbumRatingsService,
        "seed_missing_album_ratings_in_transaction",
        lambda _self, *args, **kwargs: None,
    )

    with pytest.raises(ScanCancelled):
        state_module.refresh_relation_views_for_state(
            library_state,
            config,
            final_scan_publication=True,
            expected_scan_generation=1,
        )

    assert connection.cancelled_during_publication is True
    # Seeding shares the publication's transaction, so it rolls back with it.
    assert connection.rolled_back is True
    assert connection.commit_calls == 0
    assert library_state["scan_generation"] == 2
    # The cancel reached the publication's own connection once, and the publication ran no further statement:
    # it does not finish work its commit guard would throw away.
    assert connection.cancel_requests == 1
    assert connection.executed[connection.statements_at_cancel:] == []
    assert state_module._SCAN_PUBLICATION_KEY not in library_state


def test_committed_scan_generation_rejects_cancel_waiting_on_publication_lock(
    monkeypatch,
):
    lock = threading.Lock()
    library_state = {
        "scan_generation": 7,
        "scan_in_progress": True,
        "scan_mode": "background",
    }
    seed_entered = threading.Event()
    release_seed = threading.Event()
    cancel_attempted = threading.Event()
    results = {}

    monkeypatch.setattr(state_module, "_CACHE_LOCK", lock)

    def seed_action():
        seed_entered.set()
        assert release_seed.wait(timeout=2)
        return "committed"

    def run_publication_guard():
        results["publication"] = state_module._run_scan_publication_commit_for_current_generation(
            library_state,
            7,
            seed_action,
        )

    def cancel_scan():
        cancel_attempted.set()
        results["cancelled"] = state_module.cancel_background_refresh_for_state(
            library_state
        )

    publication_thread = threading.Thread(target=run_publication_guard)
    cancellation_thread = threading.Thread(target=cancel_scan)
    publication_thread.start()
    assert seed_entered.wait(timeout=2)
    cancellation_thread.start()
    assert cancel_attempted.wait(timeout=2)
    cancellation_thread.join(timeout=0.05)
    assert cancellation_thread.is_alive()

    release_seed.set()
    publication_thread.join(timeout=2)
    cancellation_thread.join(timeout=2)

    assert not publication_thread.is_alive()
    assert not cancellation_thread.is_alive()
    assert results == {"publication": "committed", "cancelled": False}
    assert library_state["scan_generation"] == 7
    assert library_state["scan_committed_generation"] == 7
    assert library_state["scan_in_progress"] is True


def test_authoritative_cover_commit_invalidates_prepared_scan_publication(monkeypatch):
    lock = threading.Lock()
    scan_generation = 7
    track_path = "C:/Generated/Kaipa/Kaipa/01 Musiken ar ljuset.mp3"
    stale_cover_path = "C:/Generated/Kaipa/Kaipa/Art/Back.jpg"
    selected_cover_path = "C:/Generated/Kaipa/Kaipa/cover.jpg"
    stale_publication_state = {
        "file_cache": {
            track_path: {
                "path": track_path,
                "cover_path": stale_cover_path,
                "cover_revision": "stale-cover-revision",
            }
        },
        "albums": [
            SimpleNamespace(
                cover_path=stale_cover_path,
                cover_revision="stale-cover-revision",
            )
        ],
    }
    library_state = {
        "scan_generation": scan_generation,
        "scan_committed_generation": scan_generation,
        "scan_in_progress": True,
        "scan_mode": "background",
        "scan_phase": "publishing",
        **stale_publication_state,
    }
    monkeypatch.setattr(state_module, "_CACHE_LOCK", lock)

    def commit_authoritative_cover():
        library_state["file_cache"] = {
            track_path: {
                "path": track_path,
                "cover_path": selected_cover_path,
                "cover_revision": "selected-cover-revision",
            }
        }
        library_state["albums"] = [
            SimpleNamespace(
                cover_path=selected_cover_path,
                cover_revision="selected-cover-revision",
            )
        ]
        return {"ok": True, "selected_cover_path": selected_cover_path}

    commit_guard = getattr(
        state_module,
        "run_authoritative_cover_commit_for_state",
        None,
    )
    result = (
        commit_guard(library_state, commit_authoritative_cover)
        if callable(commit_guard)
        else commit_authoritative_cover()
    )

    # This is the final same-process publication check performed after the scan's
    # database transaction has committed but before its prepared state goes live.
    if int(library_state.get("scan_generation") or 0) == scan_generation:
        library_state.update(stale_publication_state)

    assert result == {"ok": True, "selected_cover_path": selected_cover_path}
    assert library_state["scan_outcome"] == "cancelled"
    assert {
        "scan_generation": library_state["scan_generation"],
        "scan_in_progress": library_state["scan_in_progress"],
        "file_cover_path": library_state["file_cache"][track_path]["cover_path"],
        "file_cover_revision": library_state["file_cache"][track_path]["cover_revision"],
        "album_cover_path": library_state["albums"][0].cover_path,
        "album_cover_revision": library_state["albums"][0].cover_revision,
    } == {
        "scan_generation": scan_generation + 1,
        "scan_in_progress": False,
        "file_cover_path": selected_cover_path,
        "file_cover_revision": "selected-cover-revision",
        "album_cover_path": selected_cover_path,
        "album_cover_revision": "selected-cover-revision",
    }


def test_relation_repair_waiting_for_database_allows_cancel_and_rejects_stale_commit(
    config,
    monkeypatch,
):
    lock = threading.Lock()
    library_state = {
        "file_cache": {},
        "last_scan": 789.5,
        "relations_last_built": 321.25,
        "scan_generation": 7,
        "scan_in_progress": True,
        "scan_mode": "background",
    }
    save_entered = threading.Event()
    release_save = threading.Event()
    cancel_attempted = threading.Event()
    results = {}

    monkeypatch.setattr(state_module, "_CACHE_LOCK", lock)
    monkeypatch.setattr(
        state_module,
        "refresh_relation_views_in_state",
        lambda _state, _config: {"artists": []},
    )
    monkeypatch.setattr(
        state_module,
        "library_root_cache_identity",
        lambda _config: "root-identity",
    )

    def save_snapshot(*_args, **kwargs):
        save_entered.set()
        assert release_save.wait(timeout=2)
        kwargs["publication_commit_guard"](
            lambda: results.update(database_committed=True)
        )
        return {
            "relation_views": {
                "artists": [],
                "artists_sidebar": [],
                "alias_to_canonical": {},
                "canonical_to_aliases": {},
            },
            "relations_last_built": 321.25,
        }

    monkeypatch.setattr(state_module, "save_cache_to_disk_for_config", save_snapshot)

    def repair_relations():
        try:
            state_module.refresh_relation_views_for_state(
                library_state,
                config,
                expected_scan_generation=7,
            )
            results["repaired"] = True
        except BaseException as exc:  # pragma: no cover - asserted below for thread handoff.
            results["repair_error"] = exc

    def cancel_scan():
        cancel_attempted.set()
        results["cancelled"] = state_module.cancel_background_refresh_for_state(
            library_state
        )

    repair_thread = threading.Thread(target=repair_relations)
    cancellation_thread = threading.Thread(target=cancel_scan)
    repair_thread.start()
    assert save_entered.wait(timeout=2)
    cancellation_thread.start()
    assert cancel_attempted.wait(timeout=2)
    cancellation_thread.join(timeout=0.25)
    cancellation_was_blocked = cancellation_thread.is_alive()

    release_save.set()
    repair_thread.join(timeout=2)
    cancellation_thread.join(timeout=2)

    assert not repair_thread.is_alive()
    assert not cancellation_thread.is_alive()
    assert cancellation_was_blocked is False
    assert results["cancelled"] is True
    assert isinstance(results["repair_error"], state_module.ScanCancelled)
    assert "database_committed" not in results
    assert "repaired" not in results
    assert library_state["scan_generation"] == 8


def test_guarded_relation_repair_waits_for_database_before_acquiring_cache_lock(
    config,
    monkeypatch,
):
    cache_lock = threading.Lock()
    library_state = {
        "file_cache": {},
        "last_scan": 789.5,
        "relations_last_built": 321.25,
        "scan_generation": 7,
        "scan_in_progress": True,
        "scan_mode": "background",
    }
    database_wait_entered = threading.Event()
    database_lock_acquired = threading.Event()
    publication_committed = threading.Event()
    events: list[str] = []
    errors: list[BaseException] = []

    monkeypatch.setattr(state_module, "_CACHE_LOCK", cache_lock)
    monkeypatch.setattr(
        state_module,
        "refresh_relation_views_in_state",
        lambda _state, _config: {"artists": ["Kaipa"]},
    )
    monkeypatch.setattr(
        state_module,
        "library_root_cache_identity",
        lambda _config: "generated-root",
    )

    def save_snapshot(*_args, **kwargs):
        events.append("database-wait-entered")
        database_wait_entered.set()
        cache_was_free_while_waiting_for_database = cache_lock.acquire(timeout=0.25)
        if not cache_was_free_while_waiting_for_database:
            raise AssertionError(
                "Guarded relation repair held _CACHE_LOCK while waiting for the database."
            )
        cache_lock.release()
        events.append("database-lock-acquired")
        database_lock_acquired.set()

        def commit_database_transaction():
            assert database_lock_acquired.is_set()
            cache_reacquired_inside_commit = cache_lock.acquire(timeout=0.05)
            if cache_reacquired_inside_commit:
                cache_lock.release()
                raise AssertionError(
                    "Publication commit ran without holding _CACHE_LOCK."
                )
            events.append("publication-commit")
            publication_committed.set()

        kwargs["publication_commit_guard"](commit_database_transaction)
        events.append("database-lock-released")
        return {
            "relation_views": {
                "artists": [],
                "artists_sidebar": [],
                "alias_to_canonical": {},
                "canonical_to_aliases": {},
            },
            "relations_last_built": 321.25,
        }

    monkeypatch.setattr(state_module, "save_cache_to_disk_for_config", save_snapshot)

    def repair_relations():
        try:
            state_module.refresh_relation_views_for_state(
                library_state,
                config,
                expected_scan_generation=7,
            )
        except BaseException as exc:  # pragma: no cover - asserted below for thread handoff.
            errors.append(exc)

    repair_thread = threading.Thread(target=repair_relations)
    repair_thread.start()
    assert database_wait_entered.wait(timeout=1)
    assert database_lock_acquired.wait(timeout=1)
    assert publication_committed.wait(timeout=1)
    repair_thread.join(timeout=1)

    assert not repair_thread.is_alive()
    assert errors == []
    assert events == [
        "database-wait-entered",
        "database-lock-acquired",
        "publication-commit",
        "database-lock-released",
    ]


def test_cover_file_cache_snapshot_for_state_uses_provided_state_without_flask_context():
    file_cache = {"track-1": {"path": "track-1"}}
    library_state = {"file_cache": file_cache}

    snapshot = state_module.cover_file_cache_snapshot_for_state(library_state)

    assert snapshot == file_cache
    assert snapshot is not file_cache
    assert snapshot["track-1"] is not file_cache["track-1"]


def test_cover_file_cache_snapshot_for_state_falls_back_to_persisted_snapshot(monkeypatch):
    persisted = {"track-1": {"path": "track-1"}}
    load_calls = []

    class Adapter:
        def load_snapshot(self, root_identity):
            load_calls.append(root_identity)
            return persisted, 123.0, {}, 0.0, None

    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda config: Adapter())
    monkeypatch.setattr(state_module, "library_root_cache_identity", lambda config: "roots")
    config = {}

    snapshot = state_module.cover_file_cache_snapshot_for_state({}, config)

    assert snapshot == persisted
    assert snapshot is persisted
    assert load_calls == ["roots"]


def test_progress_percent_helpers_use_provided_state_without_flask_context():
    library_state = {
        "scan_processed": 3,
        "scan_total": 6,
        "relations_processed": 2,
        "relations_total": 5,
    }

    assert state_module.scan_percent_for_state(library_state) == 50
    assert state_module.relations_percent_for_state(library_state) == 40
    assert state_module.scan_percent_for_state({"scan_processed": 1, "scan_total": 0}) == 0
    assert state_module.relations_percent_for_state({"relations_processed": 1, "relations_total": 0}) == 0


@pytest.mark.parametrize("downloaded", [True, False])
@pytest.mark.parametrize("existing_path", [True, False])
def test_run_cover_jobs_updates_cache_and_state(config, logger, library_state, monkeypatch, downloaded, existing_path):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    cover_path = track_path.parent / "cover.jpg"
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    cover_path.write_bytes(b"cover")

    library_state["file_cache"] = {
        str(track_path): {
            "path": str(track_path),
            "mtime": 1.0,
            "size": 1,
            "album": "Album",
            "album_artist": "Artist",
            "title": "Song",
            "track_number": 1,
            "disc_number": 1,
            "artist": "Artist",
            "duration_seconds": 0,
            "cover_path": str(cover_path) if existing_path else None,
            "cover_revision": "stale-revision",
        }
    }
    library_state["covers_in_progress"] = True
    library_state["last_scan"] = 123.0

    monkeypatch.setattr(
        cover_refresh_execution,
        "execute_cover_job",
        lambda **kwargs: (
            cover_path,
            downloaded,
            {"artist": "Artist", "album": "Album", "written_path": str(cover_path), "elapsed_ms": 5},
        ),
    )
    monkeypatch.setattr(
        edit_state,
        "build_albums_from_file_cache",
        lambda file_cache, separate_release_keys: [{"key": "album-1", "cover_path": file_cache[str(track_path)]["cover_path"]}],
    )

    recovery_commits = []
    def persist_recovered_selection(_config, paths, selected, **options):
        assert downloaded is False
        assert paths == {str(track_path)}
        assert selected == cover_path
        assert options["reject_if_user_controlled"] is True
        assert options["expected_cover_state"] == (None, "stale-revision")
        def commit():
            recovery_commits.append(options["cover_revision"])
            return {"updated": True}
        return options["commit_guard"](commit)
    monkeypatch.setattr(
        cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist_recovered_selection,
    )

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state,
        config=config,
        logger=logger,
        cache_lock=threading.Lock(),
        jobs=[
            {
                "folder": track_path.parent,
                "artist": "Artist",
                "album": "Album",
                "track_paths": [str(track_path)],
            }
        ],
        file_cache=dict(library_state["file_cache"]),
        separate_release_keys=set(),
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=type("CacheStub", (), {"save": lambda self: None})(),
    )

    assert result["changed"] is True
    assert result["downloaded"] == int(downloaded)
    assert result["downloaded_paths"] == ([str(cover_path)] if downloaded else [])
    assert library_state["file_cache"][str(track_path)]["cover_path"] == str(cover_path)
    assert library_state["file_cache"][str(track_path)]["cover_revision"] == cover_refresh_execution.cover_revision_for_path(cover_path)
    assert library_state["albums"] == [{"key": "album-1", "cover_path": str(cover_path)}]
    assert library_state["covers_in_progress"] is False
    assert library_state["covers_change_revision"] == 1
    assert len(recovery_commits) == int(not downloaded)


@pytest.fixture
def recovered_cover_case(config, logger, library_state, monkeypatch):
    folder = config["MUSIC_DIR"] / "Artist" / "Recovered"
    folder.mkdir(parents=True)
    cover = folder / "cover.jpg"
    cover.write_bytes(b"recovered-cover-bytes")
    tracks = [str(folder / "01.mp3"), str(folder / "02.mp3")]
    entries = {
        path: {"path": path, "title": Path(path).stem, "artist": "Artist",
               "album_artist": "Artist", "album": "Recovered",
               "cover_path": None, "cover_revision": "old-revision",
               "cover_selection_origin": "automatic"}
        for path in tracks
    }
    library_state.update(file_cache=entries, covers_in_progress=True)
    job = {"folder": folder, "artist": "Artist", "album": "Recovered",
           "track_paths": tracks, "cover_selection_origin": "automatic"}
    monkeypatch.setattr(
        cover_refresh_execution, "AlbumCoverCandidateSnapshotRepository",
        lambda _config: SimpleNamespace(resolve_album_id_for_track_paths=lambda **_kwargs: None),
    )
    monkeypatch.setattr(
        cover_refresh_execution, "execute_cover_job",
        lambda **_kwargs: (cover, False, {"reason": "satisfactory_local_cover_present"}),
    )
    return SimpleNamespace(
        cover=cover, tracks=tracks, entries=entries, job=job, state=library_state,
        kwargs=dict(get_state=lambda: library_state, config=config, logger=logger,
                    cache_lock=threading.Lock(), jobs=[job], file_cache=entries,
                    separate_release_keys=set(), image_extensions={".jpg"},
                    user_agent="AlbumHavenTests/1.0",
                    cover_cache=SimpleNamespace(save=lambda: None)),
    )


@pytest.mark.parametrize("downloaded", [False, True])
def test_recovered_cover_durable_batch_does_not_republish_inventory(recovered_cover_case, monkeypatch, downloaded):
    case = recovered_cover_case
    commits = []
    def persist(*_args, **options):
        options["commit_guard"](lambda: commits.append(True))
        return {"album_rows_updated": 1, "track_file_rows_updated": 2}
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)
    if downloaded:
        monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", lambda **kw: (case.cover, True, {"reason": "downloaded", "written_revision": cover_refresh_execution.cover_revision_for_path(case.cover), "decoded_width": 4000, "decoded_height": 4000}))
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert result["changed"] is True
    assert commits == ([] if downloaded else [True])
    assert all(entry["cover_path"] == str(case.cover) for entry in case.state["file_cache"].values())
    if downloaded:
        assert all((entry["local_cover_width"], entry["local_cover_height"]) == (4000, 4000)
                   for entry in case.state["file_cache"].values())


def test_cover_recovery_failure_is_one_failed_job_not_a_failed_refresh(
    recovered_cover_case,
    monkeypatch,
):
    case = recovered_cover_case
    scan_error = case.state.get("last_error")
    broken_job = {**case.job, "album": "Broken"}
    healthy_job = {**case.job, "album": "Healthy"}
    recovered = []

    def recover(*, job, **_kwargs):
        if job["album"] == "Broken":
            raise RuntimeError("album identity no longer matches")
        recovered.append(job["album"])
        return True, False

    monkeypatch.setattr(cover_refresh_execution, "_recover_existing_cover_selection", recover)
    case.kwargs["jobs"] = [broken_job, healthy_job]

    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert recovered == ["Healthy"]
    assert result["processed"] == 2
    assert result["failed"] == 1
    assert result["job_results"][0]["reason"] == "cover_selection_recovery_failed"
    assert case.state["covers_in_progress"] is False
    assert case.state.get("last_error") == scan_error


def test_downloaded_cover_refreshes_stale_dimensions_when_path_and_revision_are_unchanged(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    revision = cover_refresh_execution.cover_revision_for_path(case.cover)
    for entry in case.entries.values():
        entry.update(cover_path=str(case.cover), cover_revision=revision,
                     local_cover_width=1600, local_cover_height=1600)
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", lambda **_kwargs: (
        case.cover, True, {"reason": "cover_written", "decoded_width": 4000, "decoded_height": 4000},
    ))
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert result["changed"] is True
    for entry in case.state["file_cache"].values():
        assert entry["cover_path"] == str(case.cover)
        assert entry["cover_revision"] == revision
        assert (entry["local_cover_width"], entry["local_cover_height"]) == (4000, 4000)


def _never_persist(*_args, **_kwargs):
    raise AssertionError("A search that finds nothing must not write a cover selection.")


@pytest.mark.parametrize("origin", ["automatic", "user"])
@pytest.mark.parametrize("reason", ["remote_search_returned_no_candidate", "negative_cache_ttl_active"])
def test_missing_cover_file_keeps_the_saved_selection_and_reports_it(recovered_cover_case, monkeypatch, origin, reason):
    """Option 3: when the saved cover file is gone and the search finds
    nothing, the saved choice stays, whatever its origin, and the album's
    outcome says the cover file is missing. Nothing is written."""
    case = recovered_cover_case
    for entry in case.entries.values():
        entry.update(cover_path=str(case.cover.parent / "missing.jpg"), cover_selection_origin=origin)
    case.job["cover_selection_origin"] = origin
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", lambda **_kwargs: (None, False, {"reason": reason}))
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", _never_persist)

    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert result["changed"] is False
    # Open pages compare this revision from /status and keep their view as it is.
    assert case.state.get("covers_change_revision", 0) == 0
    assert case.state["file_cache"] == baseline
    (job_result,) = result["job_results"]
    assert job_result["reason"] == "selected_cover_file_missing"
    assert job_result["search_reason"] == reason
    assert job_result["message"] == "Cover file missing; saved choice kept."
    assert result["summary"] == "1 album(s) have a missing cover file; saved choice kept."


def test_real_find_replaces_a_missing_cover_selection(recovered_cover_case, monkeypatch):
    """A later fetch that downloads a cover replaces the missing one through
    the existing write path."""
    case = recovered_cover_case
    for entry in case.entries.values():
        entry["cover_path"] = str(case.cover.parent / "missing.jpg")
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", lambda **_kwargs: (
        case.cover, True, {"reason": "cover_written", "decoded_width": 1600, "decoded_height": 1600},
    ))
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", _never_persist)

    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert result["changed"] is True
    assert result["job_results"][0]["reason"] == "cover_written"
    assert "summary" not in result
    revision = cover_refresh_execution.cover_revision_for_path(case.cover)
    for entry in case.state["file_cache"].values():
        assert (entry["cover_path"], entry["cover_revision"], entry["cover_selection_origin"]) == (
            str(case.cover), revision, "automatic",
        )


def test_a_found_local_file_never_replaces_a_missing_user_selection(recovered_cover_case, monkeypatch):
    """Finding a file beside an album is not a new user choice: a missing
    user-owned cover stays as saved; only the guarded writer may replace it."""
    case = recovered_cover_case
    for entry in case.entries.values():
        entry.update(cover_path=str(case.cover.parent / "missing.jpg"), cover_selection_origin="user")
    case.job["cover_selection_origin"] = "user"
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", _never_persist)

    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert result["changed"] is False
    assert case.state["file_cache"] == baseline


def test_offline_library_root_skips_the_album_without_searching_or_writing(recovered_cover_case, monkeypatch):
    """An album whose library root is unreachable is never searched, and
    nothing about it is written or published; its outcome names the root by
    its label, never its path."""
    case = recovered_cover_case
    offline_root = case.cover.parent.parent.parent / "offline-share"
    folder = offline_root / "Artist" / "Recovered"
    tracks = [str(folder / "01.mp3")]
    entries = {tracks[0]: {**case.entries[case.tracks[0]], "path": tracks[0],
                           "cover_path": str(folder / "cover.jpg"), "library_root_category": "new_arrivals"}}
    baseline = {path: dict(entry) for path, entry in entries.items()}
    case.state.update(file_cache=entries)
    case.kwargs.update(file_cache=entries, jobs=[{**case.job, "folder": folder, "track_paths": tracks}])
    monkeypatch.setattr(cover_refresh_execution, "configured_library_root_paths_snapshot", lambda _config: (offline_root,))
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", lambda **_kwargs: pytest.fail("searched an offline album"))
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", _never_persist)
    monkeypatch.setattr(
        cover_refresh_execution, "AlbumCoverCandidateSnapshotRepository",
        lambda _config: pytest.fail("touched the database for an offline album"),
    )

    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert result["changed"] is False
    assert case.state["file_cache"] == baseline
    (job_result,) = result["job_results"]
    assert job_result["reason"] == "library_root_unavailable"
    assert job_result["library_root_label"] == "New Arrivals"
    assert job_result["message"] == "New Arrivals is offline, so this album was skipped. Its saved cover was not changed."
    assert str(offline_root) not in job_result["message"]
    assert (result["skipped"], result["failed"]) == (1, 0)
    assert result["summary"] == "Cover search skipped: New Arrivals is offline. Saved covers were not changed."


def test_offline_root_skip_leaves_albums_on_reachable_roots_searched(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    offline_root = case.cover.parent.parent.parent / "offline-share"
    offline_track = str(offline_root / "Other" / "Album" / "01.mp3")
    case.entries[offline_track] = {**case.entries[case.tracks[0]], "path": offline_track, "album": "Album"}
    case.kwargs["jobs"].append({**case.job, "folder": offline_root / "Other" / "Album", "track_paths": [offline_track]})
    monkeypatch.setattr(
        cover_refresh_execution, "configured_library_root_paths_snapshot",
        lambda _config: (case.cover.parent.parent.parent, offline_root),
    )
    searched = []
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", lambda *, job, **_kwargs: (
        searched.append(job["folder"]) or (case.cover, False, {"reason": "satisfactory_local_cover_present"})
    ))
    monkeypatch.setattr(
        cover_refresh_execution, "persist_cover_selection_in_shared_transaction",
        lambda *_args, **options: options["commit_guard"](lambda: {"album_rows_updated": 1}),
    )

    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert searched == [case.job["folder"]]
    reasons = {item["folder"]: item["reason"] for item in result["job_results"] if item.get("folder")}
    assert reasons[str(offline_root / "Other" / "Album")] == "library_root_unavailable"
    assert result["summary"] == (
        "1 album(s) skipped because a library drive or share is offline; their saved covers were not changed."
    )


def test_targeted_cover_refresh_never_publishes_a_partial_inventory_snapshot(
    recovered_cover_case,
    monkeypatch,
):
    case = recovered_cover_case
    for entry in case.entries.values():
        entry["cover_path"] = str(case.cover.parent / "missing.jpg")
    worker_entries = {path: dict(entry) for path, entry in case.entries.items()}
    case.kwargs.update(
        file_cache=worker_entries,
        cover_generation=2,
        scan_generation=4,
    )
    case.state.update(cover_generation=2, scan_generation=4)
    monkeypatch.setattr(
        cover_refresh_execution,
        "execute_cover_job",
        lambda **_kwargs: (None, False, {"reason": "no_match"}),
    )

    cover_refresh_execution.run_cover_jobs(**case.kwargs)


def test_cover_job_write_guard_rechecks_live_refresh_ownership(
    tmp_path,
    monkeypatch,
):
    writes = []

    def ensure_best_cover_for_folder(**kwargs):
        written = kwargs["automatic_write_guard"](
            lambda: writes.append(True),
            cover_selection_origin="automatic",
        )
        return None, False, {"reason": "automatic_write_blocked" if written is False else "written"}

    monkeypatch.setattr(
        cover_refresh_execution.cover_refresh_provider,
        "ensure_best_cover_for_folder",
        ensure_best_cover_for_folder,
    )

    _cover_path, downloaded, detail = cover_refresh_execution.execute_cover_job(
        job={
            "folder": tmp_path,
            "artist": "Artist",
            "album": "Album",
            "track_paths": ["track-a"],
            "cover_selection_origin": "automatic",
        },
        image_extensions={".jpg"},
        user_agent="AlbumHavenTests/1.0",
        cover_cache=object(),
        force_search=False,
        allow_apple_web_fallback=False,
        allow_apple_web_fallback_when_has_cover=False,
        negative_cache_ttl_seconds=None,
        automatic_write_guard=lambda action, **_kwargs: action(),
        automatic_write_is_current=lambda: False,
    )

    assert downloaded is False
    assert detail["reason"] == "automatic_write_blocked"
    assert writes == []


def test_automatic_cover_guard_rechecks_currentness_inside_album_lock(
    tmp_path,
    monkeypatch,
):
    current = [True]
    writes = []

    def run_after_waiting_for_lock(_folder, action):
        current[0] = False
        return action()

    monkeypatch.setattr(
        cover_refresh_execution,
        "run_serialized_cover_selection",
        run_after_waiting_for_lock,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "persist_cover_selection_in_shared_transaction",
        lambda *_args, **_kwargs: pytest.fail(
            "A stale automatic writer must stop inside the album lock"
        ),
    )

    guard = cover_refresh_execution._build_automatic_cover_write_guard(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://stale-watcher"},
        folder=tmp_path,
        track_paths={"track-a"},
        automatic_write_is_current=lambda: current[0],
        cache_lock=threading.Lock(),
    )
    write_action = lambda: writes.append(True)
    write_action.provisional_cover_revision = "candidate-revision"

    assert guard(
        write_action,
        cover_selection_origin="automatic",
    ) is False
    assert writes == []


def test_automatic_cover_guard_rechecks_currentness_immediately_before_commit(
    tmp_path,
    monkeypatch,
):
    current = [True]
    promotions = []
    writes = []
    selection_commits = []
    selected_cover = tmp_path / "cover.jpg"
    promotion = object()

    monkeypatch.setattr(
        cover_refresh_execution,
        "run_serialized_cover_selection",
        lambda _folder, action: action(),
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "begin_external_cover_write_promotion",
        lambda *_args, **_kwargs: promotions.append("begin") or promotion,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "record_external_cover_write",
        lambda _promotion: promotions.append("record"),
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "complete_local_image_promotion",
        lambda _promotion: promotions.append("complete"),
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "rollback_local_image_promotion",
        lambda _promotion: promotions.append("rollback"),
    )

    def persist_selection(*_args, commit_guard=None, **_kwargs):
        if commit_guard is not None:
            current[0] = False
            commit_guard(lambda: selection_commits.append("commit"))
        return {"album_rows_updated": 1}

    monkeypatch.setattr(
        cover_refresh_execution,
        "persist_cover_selection_in_shared_transaction",
        persist_selection,
    )

    guard = cover_refresh_execution._build_automatic_cover_write_guard(
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://stale-watcher"},
        folder=tmp_path,
        track_paths={"track-a"},
        automatic_write_is_current=lambda: current[0],
        cache_lock=threading.Lock(),
    )

    def write_action():
        writes.append("write")
        selected_cover.write_bytes(b"stale-cover")
        return selected_cover

    write_action.provisional_cover_revision = "candidate-revision"

    with pytest.raises(RuntimeError, match="changed before commit"):
        guard(write_action, cover_selection_origin="automatic")

    assert promotions == []
    assert writes == []
    assert selection_commits == []
    assert not selected_cover.exists()


def test_automatic_cover_commit_blocks_generation_invalidation_until_committed(
    config,
    logger,
    library_state,
    monkeypatch,
):
    from music_app.services import scan_cache_persistence

    # The cover run opens its one shared connection up front; this test's commits are stand-ins.
    monkeypatch.setattr(scan_cache_persistence, "_connect", lambda _url: SimpleNamespace(close=lambda: None))
    # Its library roots are configured nowhere; the reachability probe falls back to the drive.
    monkeypatch.setattr(cover_refresh_execution, "configured_library_root_paths_snapshot", lambda _config: ())
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    selected_cover = track_path.parent / "cover.jpg"
    file_cache = {
        str(track_path): {
            "path": str(track_path),
            "album_id": 101,
            "album": "Album",
            "album_artist": "Artist",
            "cover_path": None,
        }
    }
    library_state.update(
        file_cache=file_cache,
        cover_generation=3,
        scan_generation=4,
        covers_in_progress=True,
        covers_completed=0,
    )
    cache_lock = threading.Lock()
    persistence_started = [False]
    final_check_reached = threading.Event()
    invalidation_attempted = threading.Event()
    invalidation_finished = threading.Event()
    events = []

    def get_state():
        if persistence_started[0] and not final_check_reached.is_set():
            final_check_reached.set()
        return library_state

    def invalidate_progress():
        assert final_check_reached.wait(timeout=2)
        invalidation_attempted.set()
        with cache_lock:
            library_state["cover_generation"] = 4
            events.append("invalidation")
        invalidation_finished.set()

    invalidator = threading.Thread(target=invalidate_progress)
    invalidator.start()

    class Repository:
        def __init__(self, _config):
            pass

    class Publisher:
        def __init__(self, _repository, **_kwargs):
            pass

        def begin_candidate_generation(self):
            return None

        def complete(self):
            return True

    def persist_selection(*_args, commit_guard=None, **_kwargs):
        if commit_guard is not None:
            persistence_started[0] = True
            commit_guard(lambda: events.append("commit"))
        return {"album_rows_updated": 1}

    def ensure_best_cover_for_folder(**kwargs):
        def write_action():
            assert invalidation_attempted.wait(timeout=2)
            invalidation_finished.wait(timeout=2)
            events.append("write")
            selected_cover.write_bytes(b"current-cover")
            return selected_cover

        write_action.provisional_cover_revision = "candidate-revision"
        written = kwargs["automatic_write_guard"](
            write_action,
            cover_selection_origin="automatic",
        )
        return Path(written), True, {"reason": "cover_written"}

    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidateSnapshotRepository",
        Repository,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidatePublisher",
        Publisher,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "persist_cover_selection_in_shared_transaction",
        persist_selection,
    )
    monkeypatch.setattr(
        cover_refresh_execution.cover_refresh_provider,
        "ensure_best_cover_for_folder",
        ensure_best_cover_for_folder,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "log_job_event",
        lambda *_args, **_kwargs: None,
    )

    try:
        cover_refresh_execution.run_cover_jobs(
            get_state=get_state,
            config={**config, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://covers"},
            logger=logger,
            cache_lock=cache_lock,
            jobs=[{
                "album_id": 101,
                "album_key": "artist::album",
                "folder": track_path.parent,
                "artist": "Artist",
                "album": "Album",
                "track_paths": [str(track_path)],
                "cover_selection_origin": None,
            }],
            file_cache=file_cache,
            separate_release_keys=set(),
            image_extensions={".jpg"},
            user_agent="Album Haven Test",
            cover_cache=SimpleNamespace(save=lambda: None),
            scan_generation=4,
            cover_generation=3,
            job_workers=1,
        )
    finally:
        final_check_reached.set()
        invalidator.join(timeout=3)

    assert not invalidator.is_alive()
    assert events == ["write", "commit", "invalidation"]
    assert library_state["cover_generation"] == 4
    assert selected_cover.read_bytes() == b"current-cover"


@pytest.mark.parametrize("workers", [1, 2], ids=["serial", "parallel"])
def test_cover_runner_supplies_live_write_guard_to_every_worker(
    recovered_cover_case,
    monkeypatch,
    workers,
):
    case = recovered_cover_case
    observed = []
    jobs = [case.job]
    if workers > 1:
        jobs.append(dict(case.job))

    # Every album is in flight before any of them makes the run stale.
    started = threading.Barrier(len(jobs), timeout=10)

    def execute_cover_job(**kwargs):
        started.wait()
        case.state["scan_generation"] = 99
        observed.append((
            kwargs["automatic_write_is_current"](),
            kwargs["expected_inventory_mutation_revision"],
        ))
        return None, False, {"reason": "no_match"}

    monkeypatch.setattr(
        cover_refresh_execution,
        "execute_cover_job",
        execute_cover_job,
    )
    case.state.update(scan_generation=4, cover_generation=2)
    case.kwargs.update(
        jobs=jobs,
        job_workers=workers,
        scan_generation=4,
        cover_generation=2,
        expected_inventory_mutation_revision=13,
    )

    cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert observed == [(False, 13)] * len(jobs)


@pytest.mark.parametrize("same_path", [False, True])
def test_recovered_cover_selection_commits_before_memory_and_survives_interruption(
    recovered_cover_case, monkeypatch, same_path,
):
    case = recovered_cover_case
    if same_path:
        for entry in case.entries.values():
            entry["cover_path"] = str(case.cover)
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    committed = {}

    def persist(_config, track_paths, selected_cover_path, **options):
        assert case.entries == baseline
        assert track_paths == set(case.tracks)
        assert selected_cover_path == case.cover
        assert options["reject_if_user_controlled"] is True
        assert options["cover_selection_origin"] == "automatic"
        assert options["cover_revision"] == cover_refresh_execution.cover_revision_for_path(case.cover)
        def commit():
            committed.update({path: {"cover_path": str(selected_cover_path),
                                     "cover_revision": options["cover_revision"]}
                              for path in track_paths})
            return {"updated": True}
        guard = options.get("commit_guard")
        return guard(commit) if guard else commit()

    calls = []
    def execute(**_kwargs):
        if calls:
            raise KeyboardInterrupt()
        calls.append(True)
        return case.cover, False, {"reason": "satisfactory_local_cover_present"}

    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    case.kwargs["jobs"] = [case.job, dict(case.job)]
    with pytest.raises(KeyboardInterrupt):
        cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert set(committed) == set(case.tracks)
    for path in case.tracks:
        assert case.entries[path]["cover_path"] == committed[path]["cover_path"]
        assert case.entries[path]["cover_revision"] == committed[path]["cover_revision"]
    assert case.state["covers_downloaded"] == 0
    assert case.cover.read_bytes() == b"recovered-cover-bytes"


def test_recovering_a_cover_for_loose_tracks_fails_only_that_folder(recovered_cover_case, monkeypatch):
    from music_app.services.scan_cache_persistence import CoverSelectionWithoutAlbum

    case = recovered_cover_case
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    attempts = []
    case.kwargs["jobs"] = [case.job, dict(case.job)]

    def no_album(*_args, **_kwargs):
        attempts.append(True)
        raise CoverSelectionWithoutAlbum("Targeted cover persistence did not update the complete selected album inventory.")

    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", no_album)

    cover_refresh_execution.run_cover_jobs(**case.kwargs)

    # Both queued folders were tried: the first failure did not end the pass.
    assert len(attempts) == 2
    assert case.entries == baseline
    assert case.cover.read_bytes() == b"recovered-cover-bytes"


def test_recovered_cover_persistence_failure_leaves_memory_unchanged(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    private_values = (
        str(case.cover), *case.tracks,
        "https://private.example/cover.jpg?token=private-token",
        "postgresql://private-user:private-password@example/private-library",
        "private-cover-hash",
    )
    failure = RuntimeError("isolated recovery commit failed " + " ".join(private_values))
    attempts = []
    events = []
    case.kwargs["jobs"] = [case.job, dict(case.job)]

    def fail_persistence(*_args, **_kwargs):
        private_local = "private-frame-local"
        attempts.append(private_local)
        raise failure

    private_source = str(case.cover.parent / "private-source-directory" / "recovery_probe.py")
    fail_persistence.__code__ = fail_persistence.__code__.replace(co_filename=private_source)

    monkeypatch.setattr(
        cover_refresh_execution, "persist_cover_selection_in_shared_transaction", fail_persistence,
    )
    monkeypatch.setattr(
        cover_refresh_execution, "log_job_event",
        lambda _config, _logger, action, **fields: events.append((action, fields)),
    )
    # A recovery failure is one failed job and the refresh goes on to the next (eea310882).
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert [(item["reason"], item["error_type"]) for item in result["job_results"]] == [
        ("cover_selection_recovery_failed", "RuntimeError"),
    ] * 2
    assert (result["failed"], result["changed"]) == (2, False)
    assert attempts == ["private-frame-local"] * 2
    assert case.entries == baseline
    assert case.state["file_cache"] == baseline
    assert case.cover.read_bytes() == b"recovered-cover-bytes"
    origin = failure.__traceback__
    while origin.tb_next is not None:
        origin = origin.tb_next
    assert origin.tb_frame.f_code is fail_persistence.__code__
    diagnostics = [fields for action, fields in events if action == "Cover selection recovery failed"]
    assert diagnostics == [{
        "level": "error",
        "stage": "recover_existing_cover_selection",
        "queue_index": queue_index,
        "queue_total": 2,
        "error_type": "RuntimeError",
        "origin_frame": {
            "module": "recovery_probe.py",
            "function": "fail_persistence",
            "line": origin.tb_lineno,
        },
    } for queue_index in (1, 2)]
    assert origin.tb_lineno > 0
    outcomes = [fields for action, fields in events if action == "Cover fetch outcome"]
    assert [fields["terminal_category"] for fields in outcomes] == ["failed", "failed"]
    for private_value in (*private_values, private_source, "private-source-directory",
                          "private-frame-local", "raise failure"):
        assert private_value not in repr(diagnostics)
    for private_value in (*private_values[-3:], private_source, "private-frame-local", "raise failure"):
        assert private_value not in repr(outcomes)
        assert private_value not in repr([item.get("error_type") for item in result["job_results"]])


@pytest.mark.parametrize("blocked_flag", ["blocked_by_user_selection", "blocked_by_expected_cover_state"])
def test_recovered_cover_respects_persistence_selection_guard(recovered_cover_case, monkeypatch, blocked_flag):
    case = recovered_cover_case
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    attempts = []

    def block_persistence(*_args, **options):
        attempts.append(options)
        return {blocked_flag: True, "updated": False}

    monkeypatch.setattr(
        cover_refresh_execution, "persist_cover_selection_in_shared_transaction", block_persistence,
    )
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert len(attempts) == 1
    assert attempts[0]["reject_if_user_controlled"] is True
    assert result["changed"] is False
    assert case.entries == baseline
    assert case.state["file_cache"] == baseline
    assert case.cover.read_bytes() == b"recovered-cover-bytes"


@pytest.mark.parametrize("downloaded,has_cover,reason,category", [
    (True, True, "downloaded", "downloaded"),
    (False, False, "remote_search_failed", "failed"),
    (False, False, "remote_search_timed_out", "failed"),
    (False, True, "satisfactory_local_cover_present", "skipped"),
    (False, False, "remote_provider_group_disabled", "skipped"),
])
def test_run_cover_jobs_logs_fast_terminal_outcome(recovered_cover_case, monkeypatch, downloaded, has_cover, reason, category):
    case = recovered_cover_case
    case.job["track_paths"] = []
    trace = [{"resolver": "_search_apple", "status": "failed", "elapsed_ms": 1.5}]
    events = []
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", lambda **_kwargs: (
        case.cover if has_cover else None, downloaded,
        {"reason": reason, "elapsed_ms": 2.5, "resolver_trace": trace},
    ))
    monkeypatch.setattr(cover_refresh_execution, "_recover_existing_cover_selection", lambda **_kwargs: (False, False))
    monkeypatch.setattr(cover_refresh_execution, "log_job_event", lambda _config, _logger, action, **fields: events.append((action, fields)))

    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    outcomes = [fields for action, fields in events if action == "Cover fetch outcome"]
    assert len(outcomes) == 1
    assert outcomes[0] == {
        "level": "info", "album_id": None, "artist": "Artist", "album": "Recovered",
        "folder": str(case.cover.parent), "reason": reason, "terminal_category": category,
        "downloaded": downloaded, "has_cover": has_cover, "force_search": False,
        "elapsed_ms": 2.5, "resolver_trace": trace,
        "provider_outcome_persistence_uncertain": False,
    }
    assert result[category] == 1
    assert result["processed"] == 1
    assert case.state["covers_completed"] == 1
    assert not any(action == "Cover fetch slow" for action, _fields in events)


def test_cover_completed_results_follow_completion_not_queue_order(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    case.job["track_paths"] = []
    case.kwargs.update(jobs=[case.job, {**case.job, "album": "Second"}], job_workers=2)
    case.state.update(covers_processed=0, covers_completed=0, covers_total=2)
    release_first = threading.Event()
    completed = []

    def execute(**kwargs):
        if kwargs["job"]["album"] == "Recovered":
            assert release_first.wait(timeout=3), "Second job must settle before the first"
        return None, False, {"reason": "remote_search_failed"}

    def record_event(_config, _logger, action, **fields):
        if action == "Cover fetch outcome":
            completed.append((fields["album"], case.state.get("covers_completed", 0)))
            if fields["album"] == "Second":
                release_first.set()

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(cover_refresh_execution, "log_job_event", record_event)
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert completed == [("Second", 1), ("Recovered", 2)]
    assert result["processed"] == result["failed"] == 2
    assert case.state["covers_completed"] == case.state["covers_processed"] == 2


@pytest.mark.parametrize("invalidation", ["cover_generation", "scan_generation", "identity"])
@pytest.mark.parametrize("workers", [1, 2])
def test_stale_cover_result_cannot_publish_completed_count(recovered_cover_case, monkeypatch, invalidation, workers):
    case = recovered_cover_case
    case.job["track_paths"] = []
    case.kwargs.update(cover_generation=3, scan_generation=4, job_workers=workers)
    if workers == 2:
        case.kwargs["jobs"] = [case.job, {**case.job, "album": "Second"}]
    case.state.update(cover_generation=3, scan_generation=4, covers_completed=0)
    current = [case.state]
    case.kwargs["get_state"] = lambda: current[0]
    newer_progress = {"covers_completed": 17, "covers_processed": 22,
                      "covers_spotify_quota_exceeded": True,
                      "covers_total": 99, "covers_downloaded": 8,
                      "covers_current_folder": "Newer/Album", "covers_in_progress": True}

    def execute(**_kwargs):
        if invalidation == "identity":
            current[0] = dict(case.state)
        else:
            current[0][invalidation] += 1
        current[0].update(newer_progress)
        return None, False, {"reason": "remote_search_failed"}

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert {key: current[0][key] for key in newer_progress} == newer_progress


@pytest.mark.parametrize("transition", ["cancel", "new_run", "scan_generation"])
@pytest.mark.parametrize("downloaded", [False, True])
def test_background_dispatch_rejects_late_result_after_ownership_change(
    recovered_cover_case, monkeypatch, transition, downloaded,
):
    from music_app.services import cover_refresh_runtime

    case = recovered_cover_case
    case.state.update(cover_generation=3, scan_generation=4, covers_completed=0)
    worker_entries = {path: dict(entry) for path, entry in case.entries.items()}
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    context = cover_refresh_runtime.CoverRefreshContext(
        library_state=case.state, file_cache=worker_entries,
        separate_release_keys=set(), cover_cache=case.kwargs["cover_cache"],
        image_extensions={".jpg"}, user_agent="AlbumHavenTests/1.0",
        scan_generation=4, cover_generation=3,
    )
    commits = []
    expected_progress = {}
    progress_fields = (
        "covers_completed", "covers_processed", "covers_total", "covers_downloaded",
        "covers_spotify_quota_exceeded",
        "covers_current_folder", "covers_in_progress", "covers_outcome",
    )

    def execute(**_kwargs):
        if transition == "scan_generation":
            case.state["scan_generation"] += 1
        else:
            assert cover_refresh_runtime.cancel_cover_refresh(
                lambda: case.state, cache_lock=case.kwargs["cache_lock"],
            )
        if transition == "new_run":
            cover_refresh_runtime.start_background_cover_refresh(
                get_state=lambda: case.state,
                submit_cover_job=lambda _worker: None,
                refresh_cover_artwork_worker=lambda: None,
            )
            case.state.update(covers_total=7, covers_current_folder="Newer/Album")
        expected_progress.update({key: case.state.get(key) for key in progress_fields})
        return case.cover, downloaded, {"reason": "downloaded" if downloaded else "satisfactory_local_cover_present"}

    def persist(_config, _paths, _selected, **options):
        options["commit_guard"](lambda: commits.append(True))
        return {"album_rows_updated": 1, "track_file_rows_updated": 2}

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)
    cover_refresh_runtime.execute_cover_refresh_request(
        context=context, cache_lock=case.kwargs["cache_lock"], jobs=[case.job],
        run_cover_jobs=cover_refresh_execution.run_cover_jobs,
        log_cover_refresh_completion=lambda **_kwargs: None,
        config=case.kwargs["config"], logger=case.kwargs["logger"],
        log_app_event=lambda *_args, **_kwargs: None, mode="background",
        allow_apple_web_fallback=False, allow_apple_web_fallback_when_has_cover=False,
    )

    assert {key: case.state.get(key) for key in progress_fields} == expected_progress
    assert commits == []
    assert case.state["file_cache"] == baseline
    assert case.cover.read_bytes() == b"recovered-cover-bytes"


@pytest.mark.parametrize("workers", [1, 2])
def test_cover_jobs_share_quota_state_and_never_queue_spotify_retries(recovered_cover_case, monkeypatch, workers):
    case = recovered_cover_case
    case.job["track_paths"] = []
    case.kwargs["jobs"] = [case.job, {**case.job, "album": "Second"}]
    case.kwargs["job_workers"] = workers
    contexts, outcomes = [], []
    def execute(**kwargs):
        run = kwargs["search_run"]
        contexts.append(run)
        first = run.disable_spotify()
        trace = [{"resolver": "_search_spotify", "status": "failed", "reason": "spotify_quota_exceeded"}] if first else []
        return None, False, {"reason": "remote_search_failed" if first else "remote_search_returned_no_candidate", "resolver_trace": trace}
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(cover_refresh_execution, "log_job_event", lambda _config, _logger, action, **fields: outcomes.append(fields) if action == "Cover fetch outcome" else None)
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert len(contexts) == 2 and contexts[0] is contexts[1]
    assert case.state["covers_completed"] == 2
    assert case.state["covers_spotify_quota_exceeded"] is True
    assert result["processed"] == 2
    assert "spotify_deferred" not in result
    assert len(outcomes) == 2


@pytest.mark.parametrize("origin", ["user", "automatic"])
def test_retained_authoritative_cover_does_not_recover_physical_metadata(recovered_cover_case, monkeypatch, origin):
    case = recovered_cover_case
    selected = case.cover.parent.parent / "selected.jpg"
    selected.write_bytes(case.cover.read_bytes())
    case.job.update(selected_cover_path=str(selected), album_id=12, cover_selection_origin=origin)
    for entry in case.entries.values():
        entry.update(selected_cover_path=str(selected), album_id=12, cover_selection_origin=origin)
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", lambda **_kwargs: (selected, False, {"reason": "remote_search_failed"}))
    monkeypatch.setattr(cover_refresh_execution, "_recover_existing_cover_selection", lambda **_kwargs: pytest.fail("Canonical selection is not folder recovery"))
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert result["skipped"] == 1
    assert result["failed"] == 0
    assert result["changed"] is False
    assert case.entries == baseline


@pytest.mark.parametrize("change", ["valid_selection", "missing_selection", "generation", "before_execution", "provenance_only"])
def test_retained_selection_rechecks_current_authority(recovered_cover_case, monkeypatch, change):
    case = recovered_cover_case
    case.job.update(selected_cover_path=str(case.cover), album_id=12, cover_selection_origin="user")
    case.kwargs["cover_generation"] = 1
    case.state["cover_generation"] = 1
    for entry in case.entries.values():
        entry.update(selected_cover_path=str(case.cover), album_id=12, cover_selection_origin="user")
    new_cover = case.cover.parent.parent / "new-selection.png"
    if change == "provenance_only":
        pytest.importorskip("PIL.Image").new("RGB", (400, 400), "green").save(case.cover)
        for entry in case.entries.values():
            entry["cover_path"] = str(case.cover)
    original_cover_bytes = case.cover.read_bytes()
    if change in {"valid_selection", "before_execution"}:
        pytest.importorskip("PIL.Image").new("RGB", (400, 400), "blue").save(new_cover)
    case.kwargs["file_cache"] = {path: dict(entry) for path, entry in case.entries.items()}
    if change == "before_execution":
        for entry in case.entries.values():
            entry.update(cover_path=str(new_cover), cover_revision="new-revision")
    changed_entries = {}

    def execute(**_kwargs):
        if change == "generation":
            case.state["cover_generation"] = 2
        elif change == "provenance_only":
            for entry in case.entries.values():
                entry["cover_selection_provenance"] = "explicit"
        else:
            for entry in case.entries.values():
                entry.update(cover_path=str(new_cover), cover_revision="new-revision")
        changed_entries.update({path: dict(entry) for path, entry in case.entries.items()})
        return case.cover, False, {"reason": "remote_search_failed"}

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(cover_refresh_execution, "_recover_existing_cover_selection", lambda **_kwargs: pytest.fail("Do not recover a concurrent selection"))
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert result["changed"] is False
    assert case.entries == changed_entries
    assert result["job_results"][0]["reason"] == "selected_cover_changed_during_fetch"
    valid = change in {"valid_selection", "before_execution", "provenance_only"}
    expected_cover = case.cover if change == "provenance_only" else new_cover
    assert result["job_results"][0]["cover_path"] == (str(expected_cover) if valid else None)
    assert result["failed"] == int(not valid)
    assert result["skipped"] == int(valid)
    if change == "provenance_only":
        assert case.cover.read_bytes() == original_cover_bytes
        assert all(entry["cover_selection_origin"] == "user"
                   and entry["cover_revision"] == "old-revision"
                   and entry["cover_selection_provenance"] == "explicit"
                   for entry in case.entries.values())


@pytest.mark.parametrize("album_ids", [(12, 13), (12, 12)], ids=["mixed", "same"])
@pytest.mark.parametrize("workers", [1, 2], ids=["serial", "parallel"])
def test_planned_cover_folder_checks_identity_before_provider_search(
    config, logger, library_state, tmp_path, monkeypatch, album_ids, workers,
):
    from music_app.services import cover_refresh_planning

    entries = {
        str(tmp_path / "Album" / f"{number}.mp3"): {
            "album_id": album_id, "album_artist": "Artist", "artist": "Artist",
            "album": "Album", "title": f"Track {number}", "cover_path": None,
            "cover_selection_origin": "automatic",
        }
        for number, album_id in enumerate(album_ids, start=1)
    }
    entries[str(tmp_path / "Following" / "01.mp3")] = {
        **next(iter(entries.values())), "album_id": 25, "album": "Following",
    }
    baseline = {path: dict(entry) for path, entry in entries.items()}
    library_state.update(file_cache=entries, covers_in_progress=True)
    jobs = cover_refresh_planning.build_cover_refresh_jobs(entries)
    searches = []
    writes = []

    def search(**kwargs):
        searches.append(kwargs["folder"])
        if album_ids == (12, 13) and kwargs["folder"] == tmp_path / "Album":
            def write():
                writes.append("file")

            write.provisional_cover_revision = "candidate-revision"
            assert kwargs["automatic_write_guard"](write, cover_selection_origin="automatic") is False
            return None, False, {"reason": write.blocked_reason}
        return None, False, {"reason": "remote_search_returned_no_candidate"}

    def persist(_config, paths, *_args, **options):
        if album_ids == (12, 13) and {Path(path).parent for path in paths} == {tmp_path / "Album"}:
            # Postgres knows the folder holds two albums, so it refuses before any write (5518b3ed6).
            assert options["reject_if_mixed_album_folder"] is True
            return {"blocked_by_mixed_album_folder": True}
        writes.append("selection")

    monkeypatch.setattr(
        cover_refresh_execution.cover_refresh_provider, "ensure_best_cover_for_folder", search,
    )
    monkeypatch.setattr(
        cover_refresh_execution, "AlbumCoverCandidateSnapshotRepository", lambda _config: None,
    )
    monkeypatch.setattr(
        cover_refresh_execution, "AlbumCoverCandidatePublisher",
        lambda *_args, **_kwargs: SimpleNamespace(
            begin_candidate_generation=lambda: None, fail=lambda: None, complete=lambda: None,
        ),
    )
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state, config=config, logger=logger,
        cache_lock=threading.Lock(), jobs=jobs, file_cache=entries,
        separate_release_keys=set(), image_extensions={".jpg"}, user_agent="AlbumHavenTests/1.0",
        cover_cache=SimpleNamespace(save=lambda: None), job_workers=workers,
    )

    expected_searches = {tmp_path / "Following"}
    if album_ids == (12, 12):
        expected_searches.add(tmp_path / "Album")
    assert set(searches) == expected_searches
    assert len(searches) == len(expected_searches)
    assert writes == []
    assert entries == baseline
    # A folder holding several albums is left out at planning, so it is neither
    # searched nor counted; the other folder is still searched.
    assert len(jobs) == len(expected_searches)
    assert result["processed"] == len(expected_searches)
    assert result["downloaded"] == 0
    assert all(item["reason"] == "remote_search_returned_no_candidate" for item in result["job_results"])


@pytest.mark.parametrize("album_ids", [(12, 13), (12, 12), (None, None)], ids=["mixed", "same", "missing"])
def test_recovered_cover_planned_folder_recovers_only_outside_a_folder_of_several_albums(
    recovered_cover_case, monkeypatch, album_ids,
):
    """Each album keeps its own search (eea310882: the suggestion it shows). A folder of several partial albums
    is no real multi-album folder (the owner's strict rule, 2026-11-24), so recovery writes nothing there."""
    from music_app.services import cover_refresh_planning

    case = recovered_cover_case
    mixed = album_ids == (12, 13)
    for path, album_id in zip(case.tracks, album_ids, strict=True):
        case.entries[path].update(album_id=album_id, selected_cover_path=str(case.cover.parent / "old-cover.jpg"))
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    next_folder = case.cover.parent.parent / "Following"
    next_folder.mkdir()
    next_cover = next_folder / "cover.jpg"
    next_cover.write_bytes(b"independent-cover-bytes")
    next_track = str(next_folder / "01.mp3")
    case.entries[next_track] = {
        **baseline[case.tracks[0]], "path": next_track, "album": "Following", "album_id": 25, "selected_cover_path": None,
    }
    monkeypatch.setattr(cover_refresh_planning, "_local_cover_edge", lambda *_args: 10_000)
    jobs = cover_refresh_planning.build_cover_refresh_jobs(case.entries)
    # A folder holding several albums is left out at planning, never searched or counted.
    assert len(jobs) == (1 if mixed else 2)
    if not mixed:
        (recovered_job,) = [job for job in jobs if job["folder"] == case.cover.parent]
        assert recovered_job["track_paths"] == case.tracks
        assert recovered_job["selected_cover_path"] == (
            str(case.cover.parent / "old-cover.jpg") if album_ids == (12, 12) else None
        )
    case.kwargs["jobs"] = jobs
    monkeypatch.setattr(
        cover_refresh_execution, "AlbumCoverCandidatePublisher",
        lambda *_args, **_kwargs: SimpleNamespace(begin_candidate_generation=lambda: None),
    )
    processed, persisted, events = [], [], []

    def execute(**kwargs):
        processed.append(kwargs["job"]["folder"])
        return kwargs["job"]["folder"] / "cover.jpg", False, {"reason": "satisfactory_local_cover_present"}

    def persist(_config, paths, selected, **options):
        persisted.append((set(paths), selected))
        options["commit_guard"](lambda: None)
        return {"album_rows_updated": 1, "track_file_rows_updated": len(paths)}

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)
    monkeypatch.setattr(cover_refresh_execution, "log_job_event", lambda _config, _logger, action, **fields: events.append((action, fields)))
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    # Queue order (worst cover first) is covered by the planning tests; here each folder runs once.
    assert sorted(processed) == sorted([next_folder] if mixed else [case.cover.parent, next_folder])
    assert result["processed"] == (1 if mixed else 2)
    assert result["downloaded"] == 0
    assert case.state["covers_downloaded"] == 0
    assert sorted(persisted, key=lambda item: str(item[1])) == sorted(
        ([] if mixed else [(set(case.tracks), case.cover)]) + [({next_track}, next_cover)],
        key=lambda item: str(item[1]),
    )
    assert case.entries[next_track]["cover_path"] == str(next_cover)
    assert case.cover.read_bytes() == b"recovered-cover-bytes"
    outcomes = [fields for action, fields in events if action == "Cover fetch outcome"]
    assert len(outcomes) == (1 if mixed else 2)
    assert all(outcome["downloaded"] is False for outcome in outcomes)
    if mixed:
        assert {path: case.entries[path] for path in case.tracks} == baseline
        assert {path: case.state["file_cache"][path] for path in case.tracks} == baseline
        assert all(outcome["folder"] == str(next_folder) for outcome in outcomes)
    else:
        (recovered,) = [outcome for outcome in outcomes if outcome["folder"] == str(case.cover.parent)]
        assert recovered["terminal_category"] == "skipped"
        assert not any(item.get("recovery_conflict", False) for item in result["job_results"])
        assert all(case.entries[path]["cover_path"] == str(case.cover) for path in case.tracks)
        assert recovered["reason"] == "satisfactory_local_cover_present"


def test_mixed_cover_folder_does_not_suppress_independent_missing_cover_report(recovered_cover_case, monkeypatch):
    from music_app.services import cover_refresh_planning

    case = recovered_cover_case
    for path, album_id in zip(case.tracks, (12, 13), strict=True):
        case.entries[path].update(album_id=album_id, cover_path=str(case.cover))
    mixed_baseline = {path: dict(entry) for path, entry in case.entries.items()}
    independent_path = str(case.cover.parent.parent / "Independent" / "01.mp3")
    case.entries[independent_path] = {
        **case.entries[case.tracks[0]], "path": independent_path,
        "album_id": 25, "album": "Independent", "cover_path": "missing-cover.jpg",
    }
    worker_entries = {path: dict(entry) for path, entry in case.entries.items()}
    monkeypatch.setattr(cover_refresh_planning, "_local_cover_edge", lambda *_args: 100)
    case.kwargs.update(
        file_cache=worker_entries,
        jobs=cover_refresh_planning.build_cover_refresh_jobs(worker_entries),
    )
    monkeypatch.setattr(
        cover_refresh_execution, "execute_cover_job",
        lambda **_kwargs: (None, False, {"reason": "remote_search_returned_no_candidate"}),
    )
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", _never_persist)

    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert [item["reason"] for item in result["job_results"]] == [
        "selected_cover_file_missing",
    ], "the unrelated album still reports its missing file; the mixed folder is not queued"
    assert case.entries[independent_path]["cover_path"] == "missing-cover.jpg"
    assert {path: case.entries[path] for path in case.tracks} == {path: mixed_baseline[path] for path in case.tracks}
    assert case.cover.read_bytes() == b"recovered-cover-bytes"
    assert result["processed"] == 1


def test_recovered_cover_direct_guard_rejects_mixed_album_ids(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    for path, album_id in zip(case.tracks, (12, 13), strict=True):
        case.entries[path]["album_id"] = album_id
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    monkeypatch.setattr(
        cover_refresh_execution, "persist_cover_selection_in_shared_transaction",
        lambda *_args, **_kwargs: pytest.fail("Mixed identities must never reach recovery persistence"),
    )

    result = cover_refresh_execution._recover_existing_cover_selection(
        config=case.kwargs["config"], job=case.job, cover_path=case.cover,
        file_cache=case.entries, get_state=case.kwargs["get_state"], library_state=case.state,
        cache_lock=case.kwargs["cache_lock"], scan_generation=None, cover_generation=None,
    )

    assert result == (False, True)
    assert case.entries == baseline
    assert case.cover.read_bytes() == b"recovered-cover-bytes"


def test_recovered_cover_is_refused_when_the_folder_holds_another_album(recovered_cover_case, monkeypatch):
    # A targeted run (the rescan's missing-art pass) knows only its own album's files; the folder's other album
    # is read under the publication lock, and its artwork stays off this album (FTC-COVERS-025).
    case = recovered_cover_case
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    requested = []

    def persist(_config, _paths, _selected, **options):
        requested.append(options.get("reject_if_mixed_album_folder"))
        return {"album_rows_updated": 0, "track_file_rows_updated": 0, "blocked_by_mixed_album_folder": True}

    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)

    result = cover_refresh_execution._recover_existing_cover_selection(
        config=case.kwargs["config"], job=case.job, cover_path=case.cover,
        file_cache=case.entries, get_state=case.kwargs["get_state"], library_state=case.state,
        cache_lock=case.kwargs["cache_lock"], scan_generation=None, cover_generation=None,
    )

    assert requested == [True]
    assert result == (False, True)
    assert case.entries == baseline


def test_recovered_cover_heterogeneous_baseline_reports_conflict(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    # Distinct persisted revisions cannot share one exact expected-state guard.
    case.entries[case.tracks[1]]["cover_revision"] = "other-revision"
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    events = []
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", lambda *_args, **_kwargs: pytest.fail("Heterogeneous selection must not persist"))
    monkeypatch.setattr(cover_refresh_execution, "log_job_event", lambda _config, _logger, action, **kwargs: events.append({"action": action, **kwargs}))
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert result["changed"] is False
    assert case.entries == baseline
    assert result["job_results"][0]["recovery_conflict"] is True
    assert result["job_results"][0]["reason"] == "recovered_cover_selection_conflict"
    assert any(event.get("level") == "warning" and event.get("reason") == "recovered_cover_selection_conflict" for event in events)
    outcomes = [event for event in events if event["action"] == "Cover fetch outcome"]
    assert len(outcomes) == 1
    assert outcomes[0]["reason"] == "recovered_cover_selection_conflict"
    assert outcomes[0]["terminal_category"] == "skipped"


@pytest.mark.parametrize("escape", ["cover", "track", "resolved_cover"])
def test_recovered_cover_rejects_paths_outside_album(recovered_cover_case, monkeypatch, escape):
    case = recovered_cover_case
    outside = case.cover.parent.parent / "outside.jpg"
    outside.write_bytes(b"unrelated-art")
    returned_cover = case.cover
    if escape == "cover":
        returned_cover = outside
    elif escape == "track":
        external_track = str(outside.with_suffix(".mp3"))
        case.entries[external_track] = dict(case.entries[case.tracks[0]], path=external_track)
        case.job["track_paths"].append(external_track)
    else:
        original_resolve = Path.resolve
        def resolve_alias(path, *args, **kwargs):
            return outside if path == case.cover else original_resolve(path, *args, **kwargs)
        monkeypatch.setattr(Path, "resolve", resolve_alias)
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    monkeypatch.setattr(
        cover_refresh_execution, "execute_cover_job",
        lambda **_kwargs: (returned_cover, False, {"reason": "satisfactory_local_cover_present"}),
    )
    def reject_persistence(*_args, **_kwargs):
        pytest.fail("Out-of-album recovery must not call persistence")
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", reject_persistence)

    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert result["changed"] is False
    assert case.entries == baseline
    assert outside.read_bytes() == b"unrelated-art"


@pytest.mark.parametrize("mutation", ["image", "cover_generation", "scan_generation", "runtime_selection"])
def test_recovered_cover_rechecks_state_at_persistence_commit(recovered_cover_case, monkeypatch, mutation):
    case = recovered_cover_case
    case.state["cover_generation"] = 8
    case.state["scan_generation"] = 4
    case.kwargs.update(cover_generation=8, scan_generation=4)
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    committed = []
    attempts = []

    def persist(_config, paths, selected, **options):
        attempts.append(options)
        assert options["expected_cover_state"] == ("automatic", "old-revision")
        if mutation == "image":
            case.cover.write_bytes(b"newer-uncommitted-image")
        elif mutation == "cover_generation":
            case.state["cover_generation"] += 1
        elif mutation == "scan_generation":
            case.state["scan_generation"] += 1
        else:
            case.state["file_cache"][case.tracks[0]].update(
                cover_selection_origin="user", cover_revision="new-user-revision",
                remote_cover_url="https://images.example/user-choice.jpg",
            )
        def commit():
            committed.append(selected)
            return {"updated": True}
        with pytest.raises(RuntimeError, match="Recovered cover selection changed before commit") as refused:
            options["commit_guard"](commit)
        raise refused.value

    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert [(item["reason"], item["error_type"]) for item in result["job_results"]] == [
        ("cover_selection_recovery_failed", "RuntimeError"),
    ]
    assert (result["failed"], result["changed"]) == (1, False)
    assert len(attempts) == 1
    assert committed == []
    if mutation == "runtime_selection":
        baseline[case.tracks[0]].update(
            cover_selection_origin="user", cover_revision="new-user-revision",
            remote_cover_url="https://images.example/user-choice.jpg",
        )
    assert case.entries == baseline


@pytest.mark.parametrize("protected_mode", ["user_owned", "concurrent_user"])
@pytest.mark.parametrize("downloaded_success", [False, True])
def test_recovered_cover_stays_visible_when_later_selection_is_protected(
    recovered_cover_case, monkeypatch, protected_mode, downloaded_success,
):
    case = recovered_cover_case
    protected_folder = case.cover.parent.parent / "Protected"
    protected_folder.mkdir()
    protected_cover = protected_folder / "chosen.jpg"
    protected_cover.write_bytes(b"user-chosen-art")
    protected_track = str(protected_folder / "song.mp3")
    protected_entry = {
        "path": protected_track, "title": "Protected song", "artist": "Artist",
        "album_artist": "Artist", "album": "Protected", "cover_path": str(protected_cover),
        "cover_revision": "user-revision", "cover_selection_origin": "user",
        "remote_cover_url": "https://images.example/chosen.jpg",
    }
    case.entries[protected_track] = dict(protected_entry)
    worker_entries = {path: dict(entry) for path, entry in case.entries.items()}
    if protected_mode == "concurrent_user":
        worker_entries[protected_track].update(
            cover_path=None, cover_revision="previous-automatic", cover_selection_origin="automatic",
        )
        # The user change occurs after the detached worker snapshot was prepared.
    case.state["albums"] = build_albums_from_file_cache(case.entries, set())
    protected_job = {
        "folder": protected_folder, "artist": "Artist", "album": "Protected",
        "track_paths": [protected_track],
        "cover_selection_origin": worker_entries[protected_track]["cover_selection_origin"],
    }
    case.kwargs.update(jobs=[case.job, protected_job], file_cache=worker_entries)
    commits = []

    def persist(_config, paths, selected, **options):
        if paths == {protected_track}:
            return {"blocked_by_user_selection": True}
        def commit():
            commits.append(selected)
            return {"updated": True}
        return options["commit_guard"](commit)

    def execute(**kwargs):
        selected = protected_cover if kwargs["job"] is protected_job else case.cover
        if downloaded_success and kwargs["job"] is case.job:
            # The download executor returns only after its guarded image commit.
            commits.append(selected)
            return selected, True, {"reason": "cover_written", "written_path": str(selected)}
        return selected, False, {"reason": "satisfactory_local_cover_present"}

    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert commits == [case.cover]
    assert result["downloaded"] == int(downloaded_success)
    assert result["changed"] is True
    assert case.state["file_cache"][case.tracks[0]]["cover_path"] == str(case.cover)
    assert case.state["file_cache"][protected_track] == protected_entry
    albums = {album.name: album for album in case.state["albums"]}
    assert albums["Recovered"].cover_path == case.cover
    assert albums["Protected"].cover_path == protected_cover
    assert albums["Protected"].cover_selection_origin == "user"
    assert protected_cover.read_bytes() == b"user-chosen-art"


def test_recovered_cover_takes_database_lock_before_runtime_cache_lock(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    lock = case.kwargs["cache_lock"]
    commits = []

    def persist(_config, _paths, selected, **options):
        assert not lock.locked(), "Waiting for the database must not hold the runtime cache lock"
        def commit():
            assert lock.locked(), "The guarded commit must hold the runtime cache lock"
            commits.append(selected)
        # The real adapter discards the guard return and exits its transaction.
        options["commit_guard"](commit)
        return {"album_rows_updated": 1, "track_file_rows_updated": len(case.tracks)}

    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)
    cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert commits == [case.cover]


def test_recovered_cover_rechecks_resolved_containment_before_commit(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    outside = case.cover.parent.parent / "outside.jpg"
    outside.write_bytes(case.cover.read_bytes())
    baseline = {path: dict(entry) for path, entry in case.entries.items()}
    original_resolve = Path.resolve
    redirected = []
    commits = []

    def resolve_alias(path, *args, **kwargs):
        if redirected and path == case.cover:
            return outside
        return original_resolve(path, *args, **kwargs)

    def persist(_config, _paths, selected, **options):
        redirected.append(True)
        with pytest.raises(RuntimeError, match="Recovered cover selection changed before commit") as refused:
            options["commit_guard"](lambda: commits.append(selected))
        raise refused.value

    monkeypatch.setattr(Path, "resolve", resolve_alias)
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_selection_in_shared_transaction", persist)
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert redirected == [True]
    assert [(item["reason"], item["error_type"]) for item in result["job_results"]] == [
        ("cover_selection_recovery_failed", "RuntimeError"),
    ]
    assert commits == []
    assert case.entries == baseline


def test_recovered_cover_batch_does_not_publish_download_into_replacement_runtime(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    replacement_entries = {path: dict(entry) for path, entry in case.entries.items()}
    replacement = dict(case.state, file_cache=replacement_entries, albums=[])
    current = [case.state]
    case.kwargs["get_state"] = lambda: current[0]
    def execute(**_kwargs):
        current[0] = replacement
        return case.cover, True, {"reason": "cover_written", "written_path": str(case.cover)}

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    baseline = {path: dict(entry) for path, entry in replacement_entries.items()}
    cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert replacement_entries == baseline
    assert replacement["albums"] == []


@pytest.mark.parametrize("parallel", [False, True])
def test_recovered_cover_pre_result_progress_preserves_newer_request(recovered_cover_case, monkeypatch, parallel):
    case = recovered_cover_case
    case.state.update(cover_generation=2, covers_downloaded=0)
    case.kwargs["cover_generation"] = 2
    newer = {"cover_generation": 3, "covers_current_folder": "Newer/Album", "covers_in_progress": True, "covers_downloaded": 8, "covers_processed": 17, "covers_total": 99}
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", lambda **kw: (None, False, {"reason": "no_match"}))
    if parallel:
        case.kwargs.update(job_workers=2, jobs=[case.job, dict(case.job)])
    original_verbose = case.kwargs["logger"].verbose
    def verbose(message, *args, **kwargs):
        original_verbose(message, *args, **kwargs)
        if message.startswith("Cover fetch queue item"):
            case.state.update(newer)
    monkeypatch.setattr(case.kwargs["logger"], "verbose", verbose)
    cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert {key: case.state[key] for key in newer} == newer


def test_recovered_cover_completion_preserves_newer_request_progress(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    case.state.update(cover_generation=2, covers_downloaded=0)
    case.kwargs["cover_generation"] = 2
    newer = {"cover_generation": 3, "covers_current_folder": "Newer/Album", "covers_in_progress": True, "covers_downloaded": 8, "covers_processed": 17, "covers_total": 99}
    def complete_old_job(**_kwargs):
        case.state.update(newer)
        return None, False, {"reason": "no_match"}
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", complete_old_job)
    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)
    assert result["processed"] == 1
    assert result["downloaded"] == 0
    assert {key: case.state[key] for key in newer} == newer


def test_run_cover_jobs_checkpoints_lookup_cache_before_interrupted_batch(config, logger, monkeypatch):
    completed = []
    checkpoints = []
    runtime_state = {}

    def execute(**kwargs):
        if len(completed) == 25:
            raise KeyboardInterrupt()
        completed.append(kwargs["job"])
        return None, False, {"reason": "remote_search_returned_no_candidate"}

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidateSnapshotRepository",
        lambda _config: type("Repository", (), {"resolve_album_id_for_track_paths": lambda self, **kwargs: None})(),
    )
    cache = type("Cache", (), {"save": lambda self: checkpoints.append(len(completed))})()
    with pytest.raises(KeyboardInterrupt):
        cover_refresh_execution.run_cover_jobs(
            get_state=lambda: runtime_state,
            config=config,
            logger=logger,
            cache_lock=threading.Lock(),
            jobs=[{"folder": config["MUSIC_DIR"], "artist": "Artist", "album": "Album", "track_paths": []} for _ in range(26)],
            file_cache={},
            separate_release_keys=set(),
            image_extensions={".jpg"},
            user_agent="Album Haven Test",
            cover_cache=cache,
        )
    assert checkpoints == [25]


@pytest.mark.parametrize("reason", [
    "automatic_write_blocked_by_user_selection",
    "satisfactory_local_cover_present",
    "user_controlled_improvement_available",
])
def test_run_cover_jobs_preserves_user_controlled_linked_cover_fields_when_write_is_blocked(
    config,
    logger,
    library_state,
    monkeypatch,
    reason,
):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    cover_path = track_path.parent / "cover.jpg"
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    cover_path.write_bytes(b"user-controlled-cover")
    original_entry = {
        "path": str(track_path),
        "title": "Song",
        "album": "Album",
        "album_artist": "Artist",
        "cover_path": str(cover_path),
        "cover_selection_origin": "user",
        "remote_cover_url": "https://images.example/user-cover.jpg",
        "remote_cover_thumbnail_url": "https://images.example/user-thumb.jpg",
        "remote_cover_source": "spotify",
        "remote_cover_source_label": "Spotify",
        "remote_cover_album_url": "https://open.example/album",
        "remote_cover_width": 1200,
        "remote_cover_height": 1200,
    }
    file_cache = {str(track_path): dict(original_entry)}
    library_state.update(
        {
            "file_cache": file_cache,
            "covers_in_progress": True,
            "last_scan": 123.0,
        }
    )

    monkeypatch.setattr(
        cover_refresh_execution,
        "execute_cover_job",
        lambda **_kwargs: (
            cover_path,
            False,
            {
                "artist": "Artist",
                "album": "Album",
                "reason": reason,
            },
        ),
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "persist_cover_selection_in_shared_transaction",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("A blocked automatic write must not persist cover changes")
        ),
    )

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state,
        config=config,
        logger=logger,
        cache_lock=threading.Lock(),
        jobs=[
            {
                "folder": track_path.parent,
                "artist": "Artist",
                "album": "Album",
                "track_paths": [str(track_path)],
                "cover_selection_origin": "user",
            }
        ],
        file_cache=file_cache,
        separate_release_keys=set(),
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=type("CacheStub", (), {"save": lambda self: None})(),
    )

    assert result["changed"] is False
    assert file_cache[str(track_path)] == original_entry


def test_run_cover_jobs_stops_authority_writes_when_progress_is_superseded(
    config,
    logger,
    library_state,
    monkeypatch,
):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    file_cache = {
        str(track_path): {
            "path": str(track_path),
            "album_id": 101,
            "album": "Album",
            "album_artist": "Artist",
            "cover_path": None,
        }
    }
    library_state.update(
        file_cache=file_cache,
        cover_generation=3,
        scan_generation=4,
        covers_in_progress=True,
        covers_completed=0,
    )
    candidate_writes = []
    provider_writes = []

    class Repository:
        def __init__(self, _config):
            pass

    class Publisher:
        def __init__(self, _repository, *, album_id, **_kwargs):
            self.album_id = album_id

        def begin_candidate_generation(self):
            candidate_writes.append(("begin", self.album_id))

        def publish_candidates(self, candidates, **_kwargs):
            candidate_writes.append(
                ("publish", self.album_id, candidates[0]["url"])
            )
            library_state["cover_generation"] = 4
            return True

        def candidate_id_for(self, _candidate):
            return "candidate-1"

        def mark_automatic_improvement(self, candidate_id):
            candidate_writes.append(("improvement", self.album_id, candidate_id))
            return True

        def complete(self):
            candidate_writes.append(("complete", self.album_id))
            return True

        def fail(self):
            candidate_writes.append(("fail", self.album_id))
            return True

    def execute(**kwargs):
        callback = kwargs["candidate_callback"]
        callback(
            {
                "id": "candidate-1",
                "source": "cover_art_archive",
                "url": "https://images.example/first.jpg",
                "width": 1400,
                "height": 1400,
                "score": 0.95,
            },
            automatic_improvement=True,
        )
        callback(
            {
                "id": "candidate-2",
                "source": "apple",
                "url": "https://images.example/second.jpg",
                "width": 1500,
                "height": 1500,
                "score": 0.96,
            }
        )
        return None, False, {
            "reason": "remote_search_timed_out",
            "resolver_trace": [
                {
                    "resolver": "_search_spotify",
                    "status": "failed",
                    "reason": "timeout",
                }
            ],
        }

    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidateSnapshotRepository",
        Repository,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidatePublisher",
        Publisher,
    )
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(
        cover_refresh_execution,
        "persist_cover_provider_outcomes",
        lambda *_args, **kwargs: provider_writes.append(kwargs),
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "log_job_event",
        lambda *_args, **_kwargs: None,
    )

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state,
        config={**config, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://covers"},
        logger=logger,
        cache_lock=threading.Lock(),
        jobs=[
            {
                "album_id": 101,
                "album_key": "artist::album",
                "folder": track_path.parent,
                "artist": "Artist",
                "album": "Album",
                "track_paths": [str(track_path)],
                "cover_selection_origin": None,
            }
        ],
        file_cache=file_cache,
        separate_release_keys=set(),
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=SimpleNamespace(save=lambda: None),
        scan_generation=4,
        cover_generation=3,
        job_workers=1,
    )

    # Superseded progress makes no further authoritative write, but the run still ends the generation it began:
    # a snapshot left "running" forever otherwise (sandbox2, 11-28). Ending it is status housekeeping only.
    assert candidate_writes == [
        ("begin", 101),
        ("publish", 101, "https://images.example/first.jpg"),
        ("fail", 101),
    ]
    assert provider_writes == []
    assert result["processed"] == 1
    assert result["failed"] == 1
    assert library_state["cover_generation"] == 4
    assert library_state["covers_completed"] == 0


def test_run_cover_jobs_ends_the_generation_of_a_job_that_raised(config, logger, library_state, monkeypatch):
    """A job whose search raised still ends the snapshot generation it published into; the pass records the
    failure as that album's outcome and goes on (main's cover lookup, 0.11.64)."""
    track_path = (config["MUSIC_DIR"] / "Artist" / "Raised" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    file_cache = {str(track_path): {
        "path": str(track_path), "album_id": 102, "album": "Raised", "album_artist": "Artist", "cover_path": None,
    }}
    library_state.update(file_cache=file_cache, cover_generation=3, scan_generation=4, covers_in_progress=True,
                         covers_completed=0)
    writes = []

    class Publisher:
        def __init__(self, _repository, *, album_id, **_kwargs):
            self.album_id = album_id

        def begin_candidate_generation(self):
            return None

        def publish_candidates(self, _candidates, **_kwargs):
            writes.append(("publish", self.album_id))
            return True

        def complete(self):
            writes.append(("complete", self.album_id))
            return True

        def fail(self):
            writes.append(("fail", self.album_id))
            return True

    def execute(**kwargs):
        kwargs["candidate_callback"]({
            "id": "candidate-1", "source": "apple", "url": "https://images.example/raised.jpg",
            "width": 1500, "height": 1500, "score": 0.96,
        })
        raise RuntimeError("provider blew up")

    monkeypatch.setattr(cover_refresh_execution, "AlbumCoverCandidateSnapshotRepository", lambda _config: object())
    monkeypatch.setattr(cover_refresh_execution, "AlbumCoverCandidatePublisher", Publisher)
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(cover_refresh_execution, "log_job_event", lambda *_args, **_kwargs: None)

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state,
        config={**config, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://covers"},
        logger=logger,
        cache_lock=threading.Lock(),
        jobs=[{
            "album_id": 102, "album_key": "artist::raised", "folder": track_path.parent, "artist": "Artist",
            "album": "Raised", "track_paths": [str(track_path)], "cover_selection_origin": None,
        }],
        file_cache=file_cache,
        separate_release_keys=set(),
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=SimpleNamespace(save=lambda: None),
        scan_generation=4,
        cover_generation=3,
        job_workers=1,
    )

    assert [item["reason"] for item in result["job_results"]] == ["exception"]
    # The recorded outcome settles the generation once, as every finished album does.
    assert writes == [("publish", 102), ("complete", 102)]


@pytest.mark.parametrize(
    "authority_write",
    ["candidate", "terminal", "provider_outcome"],
)
def test_run_cover_jobs_serializes_authority_writes_with_progress_ownership(
    config,
    logger,
    library_state,
    monkeypatch,
    authority_write,
):
    from music_app.services import scan_cache_persistence

    # The cover run opens its one shared connection up front; this test's commits are stand-ins.
    monkeypatch.setattr(scan_cache_persistence, "_connect", lambda _url: SimpleNamespace(close=lambda: None))
    # Its library roots are configured nowhere; the reachability probe falls back to the drive.
    monkeypatch.setattr(cover_refresh_execution, "configured_library_root_paths_snapshot", lambda _config: ())
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    file_cache = {
        str(track_path): {
            "path": str(track_path),
            "album_id": 101,
            "album": "Album",
            "album_artist": "Artist",
            "cover_path": None,
        }
    }
    library_state.update(
        file_cache=file_cache,
        cover_generation=3,
        scan_generation=4,
        covers_in_progress=True,
        covers_completed=0,
    )
    cache_lock = threading.Lock()
    begin_invalidation = threading.Event()
    invalidation_finished = threading.Event()
    writes = []

    def invalidate_progress():
        assert begin_invalidation.wait(timeout=2)
        with cache_lock:
            library_state["cover_generation"] = 4
            writes.append("invalidation")
        invalidation_finished.set()

    invalidator = threading.Thread(target=invalidate_progress)
    invalidator.start()

    def race_authority_write(name):
        if name == authority_write:
            begin_invalidation.set()
            invalidation_finished.wait(timeout=2)
        writes.append(name)

    class Repository:
        def __init__(self, _config):
            pass

    class Publisher:
        def __init__(self, _repository, **_kwargs):
            pass

        def begin_candidate_generation(self):
            return None

        def publish_candidates(self, _candidates, **_kwargs):
            race_authority_write("candidate")
            return True

        def complete(self):
            race_authority_write("terminal")
            return True

    def execute(**kwargs):
        if authority_write == "candidate":
            kwargs["candidate_callback"]({
                "id": "candidate-1",
                "source": "apple",
                "url": "https://images.example/candidate.jpg",
                "width": 1500,
                "height": 1500,
                "score": 0.96,
            })
        return None, False, {
            "reason": "no_match",
            "resolver_trace": ([{
                "resolver": "_search_spotify",
                "status": "matched",
                "reason": "matched",
            }] if authority_write == "provider_outcome" else []),
        }

    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidateSnapshotRepository",
        Repository,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidatePublisher",
        Publisher,
    )
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(
        cover_refresh_execution,
        "persist_cover_provider_outcomes",
        lambda *_args, **_kwargs: race_authority_write("provider_outcome"),
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "log_job_event",
        lambda *_args, **_kwargs: None,
    )

    try:
        cover_refresh_execution.run_cover_jobs(
            get_state=lambda: library_state,
            config={**config, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://covers"},
            logger=logger,
            cache_lock=cache_lock,
            jobs=[{
                "album_id": 101,
                "album_key": "artist::album",
                "folder": track_path.parent,
                "artist": "Artist",
                "album": "Album",
                "track_paths": [str(track_path)],
                "cover_selection_origin": None,
            }],
            file_cache=file_cache,
            separate_release_keys=set(),
            image_extensions={".jpg"},
            user_agent="Album Haven Test",
            cover_cache=SimpleNamespace(save=lambda: None),
            scan_generation=4,
            cover_generation=3,
            job_workers=1,
        )
    finally:
        begin_invalidation.set()
        invalidator.join(timeout=3)

    assert not invalidator.is_alive()
    assert writes.index(authority_write) < writes.index("invalidation")


@pytest.mark.parametrize("failure_reason", [
    "candidate_download_failed", "remote_search_timed_out", "remote_search_failed",
])
def test_run_cover_jobs_owns_automatic_candidate_publishers_per_album(
    config,
    logger,
    library_state,
    monkeypatch,
    failure_reason,
):
    events: list[tuple[object, ...]] = []

    class Repository:
        def __init__(self, repository_config):
            assert repository_config["ALBUM_HAVEN_APP_DATABASE_URL"] == "postgresql://covers"
            events.append(("repository",))

    class Publisher:
        def __init__(
            self,
            repository,
            *,
            album_id,
            search_generation,
            search_kind,
        ):
            assert isinstance(repository, Repository)
            assert search_generation
            assert search_kind == "automatic"
            self.album_id = album_id
            events.append(("publisher", album_id, search_generation, search_kind))

        def begin_candidate_generation(self):
            events.append(("begin", self.album_id))

        def publish_candidates(self, candidates, *, automatic_improvement=False):
            events.append(
                (
                    "publish",
                    self.album_id,
                    [candidate["url"] for candidate in candidates],
                    automatic_improvement,
                )
            )
            return True

        def complete(self):
            events.append(("complete", self.album_id))
            return True

        def fail(self):
            events.append(("fail", self.album_id))
            return True

        def mark_automatic_improvement_seen(self):
            events.append(("seen", self.album_id))
            return {"album_id": self.album_id}

    configured = {
        **config,
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://covers",
    }
    jobs = []
    file_cache = {}
    for album_id, album, should_fail in (
        (101, "Completed Album", False),
        (102, "Failed Album", True),
    ):
        track_path = (configured["MUSIC_DIR"] / "Artist" / album / "song.mp3").resolve()
        track_path.parent.mkdir(parents=True)
        track_path.write_bytes(b"track")
        cover_path = track_path.parent / "cover.jpg"
        if not should_fail:
            cover_path.write_bytes(b"cover")
        file_cache[str(track_path)] = {
            "path": str(track_path),
            "album": album,
            "album_artist": "Artist",
            "cover_path": str(cover_path) if not should_fail else None,
            "cover_revision": cover_refresh_execution.cover_revision_for_path(cover_path) if not should_fail else None,
            "cover_selection_origin": "automatic" if not should_fail else None,
        }
        jobs.append(
            {
                "album_id": album_id,
                "folder": track_path.parent,
                "artist": "Artist",
                "album": album,
                "track_paths": [str(track_path)],
                "cover_selection_origin": "automatic" if not should_fail else None,
                "should_fail": should_fail,
            }
        )

    def execute(**kwargs):
        job = kwargs["job"]
        callback = kwargs["candidate_callback"]
        callback(
            {
                "source": "cover_art_archive",
                "url": f"https://images.example/{job['album_id']}.jpg",
                "width": 1200,
                "height": 1200,
                "score": 0.95,
            }
        )
        if job["should_fail"]:
            return None, False, {"reason": failure_reason}
        return Path(file_cache[job["track_paths"][0]]["cover_path"]), True, {
            "reason": "cover_written"
        }

    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidateSnapshotRepository",
        Repository,
        raising=False,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidatePublisher",
        Publisher,
        raising=False,
    )
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    library_state.update(
        {
            "file_cache": file_cache,
            "covers_in_progress": True,
            "last_scan": 123.0,
        }
    )

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state,
        config=configured,
        logger=logger,
        cache_lock=threading.Lock(),
        jobs=jobs,
        file_cache=file_cache,
        separate_release_keys=set(),
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=type("CacheStub", (), {"save": lambda self: None})(),
    )

    assert result["processed"] == 2
    assert [(event[0], event[1]) for event in events if event[0] == "publish"] == [
        ("publish", 101),
        ("publish", 102),
    ]
    assert ("complete", 101) in events
    assert ("fail", 102) in events
    assert ("seen", 101) in events
    assert ("seen", 102) not in events


def test_automatic_candidate_payload_preserves_provider_storage_policy_metadata():
    from music_app.services.cover_provider_candidates import CoverCandidate

    candidate = CoverCandidate(
        source="spotify",
        url="https://i.scdn.co/image/automatic-cover",
        width=1200,
        height=1200,
        score=0.95,
        debug_payload={
            "source_label": "Spotify",
            "thumbnail_url": "https://i.scdn.co/image/automatic-cover-thumb",
            "album_url": "https://open.spotify.com/album/automatic-album",
        },
    )

    payload = cover_refresh_execution._automatic_candidate_payload(candidate)

    assert payload["source"] == "spotify"
    assert payload["source_label"] == "Spotify"
    assert payload["thumbnail_url"] == "https://i.scdn.co/image/automatic-cover-thumb"
    assert payload["album_url"] == "https://open.spotify.com/album/automatic-album"
    assert payload["display_only"] is True


def test_run_cover_jobs_resolves_album_id_from_tracks_before_publishing_candidates(
    config,
    logger,
    library_state,
    monkeypatch,
):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    file_cache = {
        str(track_path): {
            "path": str(track_path),
            "album": "Album",
            "album_artist": "Artist",
            "cover_path": None,
        }
    }
    events: list[tuple[object, ...]] = []

    class Repository:
        def __init__(self, _config):
            return None

        def resolve_album_ids_for_track_path_sets(self, track_path_sets):
            # The jobs without an album id are resolved together, in one call.
            for track_paths in track_path_sets:
                events.append(("resolve", tuple(sorted(track_paths))))
            return [303 for _ in track_path_sets]

    class Publisher:
        def __init__(self, _repository, *, album_id, **_kwargs):
            events.append(("publisher", album_id))

        def begin_candidate_generation(self):
            return None

        def publish_candidates(self, candidates, **_kwargs):
            events.append(("publish", candidates[0]["url"]))
            return True

        def complete(self):
            return True

    def execute(**kwargs):
        kwargs["candidate_callback"](
            {
                "source": "apple",
                "url": "https://images.example/cover.jpg",
                "width": 1200,
                "height": 1200,
                "score": 0.95,
            }
        )
        return None, False, {"reason": "remote_not_better_than_local"}

    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidateSnapshotRepository",
        Repository,
        raising=False,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidatePublisher",
        Publisher,
        raising=False,
    )
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    library_state.update({"file_cache": file_cache, "covers_in_progress": True})

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state,
        config={**config, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://covers"},
        logger=logger,
        cache_lock=threading.Lock(),
        jobs=[
            {
                "folder": track_path.parent,
                "artist": "Artist",
                "album": "Album",
                "track_paths": [str(track_path)],
            }
        ],
        file_cache=file_cache,
        separate_release_keys=set(),
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=type("CacheStub", (), {"save": lambda self: None})(),
    )

    assert result["processed"] == 1
    assert ("resolve", (str(track_path),)) in events
    assert ("publisher", 303) in events
    assert ("publish", "https://images.example/cover.jpg") in events


@pytest.fixture
def provider_outcome_request(recovered_cover_case, monkeypatch):
    from music_app.services import cover_refresh_runtime

    case = recovered_cover_case
    case.job["album_id"] = 101
    case.state.update(cover_generation=3, scan_generation=4, covers_completed=0, covers_downloaded=0)
    outcomes = []
    cache_saves = []
    monkeypatch.setattr(
        cover_refresh_execution, "log_job_event",
        lambda _config, _logger, message, **event: outcomes.append(event)
        if message == "Cover fetch outcome" else None,
    )
    monkeypatch.setattr(case.kwargs["cover_cache"], "save", lambda: cache_saves.append(True))
    # Candidate snapshots are a separate, best-effort surface. This fixture
    # isolates the mandatory provider-outcome persistence boundary.
    monkeypatch.setattr(
        cover_refresh_execution, "AlbumCoverCandidatePublisher",
        lambda *_args, **_kwargs: SimpleNamespace(
            begin_candidate_generation=lambda: None,
            fail=lambda: None,
            complete=lambda: None,
        ),
    )
    context = cover_refresh_runtime.CoverRefreshContext(
        library_state=case.state, file_cache=case.entries,
        separate_release_keys=set(), cover_cache=case.kwargs["cover_cache"],
        image_extensions={".jpg"}, user_agent="AlbumHavenTests/1.0",
        scan_generation=4, cover_generation=3,
    )
    completions = []

    def run(*, jobs=None, workers=1):
        return cover_refresh_runtime.execute_cover_refresh_request(
            context=context, cache_lock=case.kwargs["cache_lock"],
            jobs=jobs or [case.job],
            run_cover_jobs=cover_refresh_execution.run_cover_jobs,
            log_cover_refresh_completion=lambda **event: completions.append(event),
            config=case.kwargs["config"], logger=case.kwargs["logger"],
            log_app_event=lambda *_args, **_kwargs: None, mode="background",
            allow_apple_web_fallback=False,
            allow_apple_web_fallback_when_has_cover=False, job_workers=workers,
        )

    return SimpleNamespace(
        case=case, run=run, completions=completions, outcomes=outcomes, cache_saves=cache_saves,
    )


@pytest.mark.parametrize("second_persistence_fails", [False, True])
def test_cover_request_provider_outcome_persistence_failure_waits_for_children(
    provider_outcome_request, monkeypatch, second_persistence_fails,
):
    request = provider_outcome_request
    second_started = threading.Event()
    persistence_attempted = threading.Event()
    second_settled = threading.Event()
    failure = RuntimeError("provider outcome commit acknowledgement lost")
    later_failure = RuntimeError("second provider outcome persistence failed")
    recorded = []
    recovery_calls = []
    baseline = {path: dict(entry) for path, entry in request.case.entries.items()}

    def execute(*, job, **_kwargs):
        if job["album_id"] == 101:
            assert second_started.wait(5), "second accepted worker never started"
        else:
            second_started.set()
            assert persistence_attempted.wait(5), "persistence boundary not reached"
            second_settled.set()
        return (None if job["album_id"] == 101 else request.case.cover), False, {
            "reason": "remote_search_timed_out",
            "resolver_trace": [{"resolver": "_search_spotify", "status": "failed",
                                "reason": "timeout"}],
        }

    def persist(_config, *, album_id, outcomes, **_kwargs):
        recorded.append((album_id, outcomes))
        if album_id == 101:
            persistence_attempted.set()
            raise failure
        if second_persistence_fails:
            raise later_failure

    def recover(**kwargs):
        recovery_calls.append(kwargs["job"]["album_id"])
        return True, False

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_provider_outcomes", persist)
    monkeypatch.setattr(cover_refresh_execution, "_recover_existing_cover_selection", recover)
    second_job = {**request.case.job, "album_id": 102, "track_paths": []}

    with pytest.raises(RuntimeError, match="provider outcome commit acknowledgement lost") as caught:
        request.run(jobs=[request.case.job, second_job], workers=2)

    assert caught.value is failure
    assert second_settled.is_set(), "failure escaped while an accepted worker remained active"
    assert [album_id for album_id, _outcomes in recorded] == [101, 102], (
        "every accepted worker result must attempt durable outcome publication"
    )
    assert recorded[0][1]["search_spotify"]["category"] == "timeout"
    assert [(event["album_id"], event["reason"], event["terminal_category"])
            for event in request.outcomes] == [
        (101, "remote_search_timed_out", "failed"),
        (102, "remote_search_timed_out", "skipped"),
    ]
    assert request.case.state["covers_completed"] == 2
    assert request.cache_saves == []
    assert recovery_calls == [], "draining outcomes must not start cover recovery"
    assert request.case.entries == baseline
    assert request.case.state["covers_outcome"] == "failed"
    assert request.case.state["covers_in_progress"] is False
    assert request.completions == []


def test_cover_request_quota_outcome_failure_settles_all_accepted_results(
    provider_outcome_request, monkeypatch,
):
    request = provider_outcome_request
    executed = []
    recorded = []

    def execute(*, job, **_kwargs):
        executed.append(job["album_id"])
        return None, False, {
            "reason": "remote_search_failed",
            "resolver_trace": [{"resolver": "_search_spotify", "status": "failed",
                                "reason": "spotify_quota_exceeded", "retry_at": 10**12}],
        }

    def persist(_config, *, album_id, **_kwargs):
        recorded.append(album_id)
        if album_id == 101:
            raise RuntimeError("provider outcome commit acknowledgement lost")

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_provider_outcomes", persist)
    second_job = {**request.case.job, "album_id": 102, "track_paths": []}

    with pytest.raises(RuntimeError, match="provider outcome commit acknowledgement lost"):
        request.run(jobs=[request.case.job, second_job], workers=2)

    assert sorted(executed) == [101, 102], "ordinary searches must not be replayed during cooldown"
    assert sorted(recorded) == [101, 102], "accepted results must not disappear after a sibling failure"
    assert sorted((event["album_id"], event["reason"], event["terminal_category"])
            for event in request.outcomes) == [
        (101, "remote_search_failed", "failed"),
        (102, "remote_search_failed", "failed"),
    ]
    assert request.case.state["covers_completed"] == 2
    assert request.cache_saves == []
    assert request.case.state["covers_outcome"] == "failed"
    assert request.completions == []


def test_cover_request_sequential_persistence_failure_stops_new_admission(
    provider_outcome_request, monkeypatch,
):
    request = provider_outcome_request
    executed = []

    def execute(*, job, **_kwargs):
        executed.append(job["album_id"])
        return None, False, {
            "reason": "remote_search_timed_out",
            "resolver_trace": [{"resolver": "_search_spotify", "status": "failed",
                                "reason": "timeout"}],
        }

    def persist(*_args, **_kwargs):
        raise RuntimeError("provider outcome commit acknowledgement lost")

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    monkeypatch.setattr(cover_refresh_execution, "persist_cover_provider_outcomes", persist)
    second_job = {**request.case.job, "album_id": 102, "track_paths": []}

    with pytest.raises(RuntimeError, match="provider outcome commit acknowledgement lost"):
        request.run(jobs=[request.case.job, second_job])

    assert executed == [101], "persistence uncertainty must stop new sequential work"
    assert [(event["album_id"], event["reason"], event["terminal_category"])
            for event in request.outcomes] == [(101, "remote_search_timed_out", "failed")]
    assert request.case.state["covers_completed"] == 1
    assert request.cache_saves == []
    assert request.case.state["covers_outcome"] == "failed"
    assert request.completions == []


@pytest.mark.parametrize("superseded", [False, True])
def test_cover_request_downloaded_persistence_failure_records_guarded_statistics(
    provider_outcome_request, monkeypatch, superseded,
):
    request = provider_outcome_request
    failure = RuntimeError("provider outcome commit acknowledgement lost")
    baseline = {path: dict(entry) for path, entry in request.case.entries.items()}
    writes = []
    monkeypatch.setattr(
        cover_refresh_execution, "execute_cover_job",
        lambda **_kwargs: (request.case.cover, True, {
            "reason": "downloaded", "written_path": str(request.case.cover),
            "resolver_trace": [{"resolver": "_search_spotify", "status": "matched"}],
        }),
    )

    def persist(*_args, **_kwargs):
        if superseded:
            request.case.state.update(cover_generation=4, covers_completed=7, covers_downloaded=5)
        raise failure

    monkeypatch.setattr(cover_refresh_execution, "persist_cover_provider_outcomes", persist)
    monkeypatch.setattr(
        cover_refresh_execution, "_recover_existing_cover_selection",
        lambda **_kwargs: writes.append("recovery"),
    )

    with pytest.raises(RuntimeError, match="provider outcome commit acknowledgement lost") as caught:
        request.run()

    assert caught.value is failure
    assert [(event["album_id"], event["reason"], event["terminal_category"], event["downloaded"])
            for event in request.outcomes] == [(101, "downloaded", "downloaded", True)]
    assert request.case.state["covers_completed"] == (7 if superseded else 1)
    assert request.case.state["covers_downloaded"] == (5 if superseded else 1)
    assert request.case.entries == baseline
    assert writes == []
    assert request.cache_saves == []
    assert request.completions == []
    if not superseded:
        assert request.case.state["covers_outcome"] == "failed"


def test_cover_request_persisted_no_candidate_is_completed(provider_outcome_request, monkeypatch):
    request = provider_outcome_request
    recorded = []
    monkeypatch.setattr(
        cover_refresh_execution, "execute_cover_job",
        lambda **_kwargs: (None, False, {
            "reason": "remote_search_returned_no_candidate",
            "resolver_trace": [{"resolver": "_search_spotify", "status": "no_candidate"}],
        }),
    )
    monkeypatch.setattr(
        cover_refresh_execution, "persist_cover_provider_outcomes",
        lambda _config, **outcome: recorded.append(outcome),
    )

    result = request.run()

    assert recorded[0]["outcomes"]["search_spotify"]["category"] == "no_candidate"
    assert result["job_results"][0]["reason"] == "remote_search_returned_no_candidate"
    assert [(event["album_id"], event["reason"]) for event in request.outcomes] == [
        (101, "remote_search_returned_no_candidate"),
    ]
    assert request.case.state["covers_completed"] == 1
    assert request.case.state["covers_outcome"] == "completed"
    assert len(request.completions) == 1


def test_run_cover_jobs_logs_publisher_failure_and_continues_cover_processing(
    config,
    logger,
    library_state,
    monkeypatch,
):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    file_cache = {
        str(track_path): {
            "path": str(track_path),
            "album": "Album",
            "album_artist": "Artist",
            "cover_path": None,
            "cover_selection_origin": None,
        }
    }
    processing_finished = []

    class Repository:
        def __init__(self, _config):
            return None

    class Publisher:
        def __init__(self, _repository, **_kwargs):
            return None

        def begin_candidate_generation(self):
            return None

        def publish_candidates(self, _candidates, **_kwargs):
            raise RuntimeError("candidate snapshot unavailable")

        def fail(self):
            return False

    def execute(**kwargs):
        kwargs["candidate_callback"](
            {
                "source": "cover_art_archive",
                "url": "https://images.example/cover.jpg",
            }
        )
        processing_finished.append(True)
        return None, False, {"reason": "candidate_download_failed"}

    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidateSnapshotRepository",
        Repository,
        raising=False,
    )
    monkeypatch.setattr(
        cover_refresh_execution,
        "AlbumCoverCandidatePublisher",
        Publisher,
        raising=False,
    )
    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute)
    library_state.update({"file_cache": file_cache, "covers_in_progress": True})

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state,
        config={**config, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://covers"},
        logger=logger,
        cache_lock=threading.Lock(),
        jobs=[
            {
                "album_id": 101,
                "folder": track_path.parent,
                "artist": "Artist",
                "album": "Album",
                "track_paths": [str(track_path)],
                "cover_selection_origin": None,
            }
        ],
        file_cache=file_cache,
        separate_release_keys=set(),
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=type("CacheStub", (), {"save": lambda self: None})(),
    )

    assert processing_finished == [True]
    assert result["processed"] == 1
    assert any(
        "candidate" in message.casefold() and "snapshot" in message.casefold()
        for message, _args in logger.warning_messages
    )


def test_run_cover_jobs_uses_explicit_dependencies_without_request_context(config, logger, monkeypatch):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "outside.mp3").resolve()
    cover_path = track_path.parent / "cover.jpg"
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    cover_path.write_bytes(b"cover")

    library_state = {
        "file_cache": {
            str(track_path): {
                "path": str(track_path),
                "album": "Album",
                "album_artist": "Artist",
                "cover_path": str(cover_path),
                "cover_revision": "stale-cover-revision",
            }
        },
        "covers_in_progress": True,
        "last_scan": 456.0,
    }

    monkeypatch.setattr(
        cover_refresh_execution,
        "execute_cover_job",
        lambda **kwargs: (
            cover_path,
            True,
            {"artist": "Artist", "album": "Album", "written_path": str(cover_path), "elapsed_ms": 5},
        ),
    )
    monkeypatch.setattr(
        edit_state,
        "build_albums_from_file_cache",
        lambda file_cache, separate_release_keys: [{"key": "album-1", "cover_path": file_cache[str(track_path)]["cover_path"]}],
    )

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state,
        config=config,
        logger=logger,
        cache_lock=threading.Lock(),
        jobs=[
            {
                "folder": track_path.parent,
                "artist": "Artist",
                "album": "Album",
                "track_paths": [str(track_path)],
            }
        ],
        file_cache=dict(library_state["file_cache"]),
        separate_release_keys=set(),
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=type("CacheStub", (), {"save": lambda self: None})(),
    )

    assert result["changed"] is True
    assert result["downloaded"] == 1
    assert library_state["file_cache"][str(track_path)]["cover_path"] == str(cover_path)
    assert library_state["file_cache"][str(track_path)]["cover_revision"] == hashlib.sha256(
        cover_path.read_bytes()
    ).hexdigest()
    assert library_state["albums"] == [{"key": "album-1", "cover_path": str(cover_path)}]
    assert library_state["covers_in_progress"] is False
    assert logger.verbose_messages


def test_run_cover_jobs_counts_disabled_remote_provider_group_as_skipped(config, logger, tmp_path, monkeypatch):
    folder = tmp_path / "Artist" / "Album"
    folder.mkdir(parents=True)
    provider_calls = []

    def fail_provider(*args, **kwargs):
        provider_calls.append((args, kwargs))
        raise AssertionError("disabled remote provider group must not call providers")

    monkeypatch.setattr(cover_refresh_execution.cover_refresh_provider, "_search_apple", fail_provider)
    monkeypatch.setattr(cover_refresh_execution.cover_refresh_provider, "_search_deezer", fail_provider)
    monkeypatch.setattr(cover_refresh_execution.cover_refresh_provider, "_search_spotify", fail_provider)
    config["COVER_PROVIDER_GROUPS"] = "offline"
    library_state = {"covers_downloaded": 0, "covers_in_progress": True}

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state,
        config=config,
        logger=logger,
        cache_lock=threading.Lock(),
        jobs=[{"folder": folder, "artist": "Artist", "album": "Album", "track_paths": []}],
        file_cache={},
        separate_release_keys=set(),
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=type("CacheStub", (), {"save": lambda self: None})(),
    )

    assert provider_calls == []
    assert result["processed"] == 1
    assert result["downloaded"] == 0
    assert result["failed"] == 0
    assert result["skipped"] == 1
    assert result["job_results"][0]["reason"] == "remote_provider_group_disabled"


def test_run_cover_jobs_aborts_when_cover_generation_changes(config, logger, library_state, monkeypatch):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    library_state["file_cache"] = {str(track_path): {"cover_path": None}}
    library_state["cover_generation"] = 8
    library_state["covers_in_progress"] = True

    called = []
    monkeypatch.setattr(
        cover_refresh_execution,
        "execute_cover_job",
        lambda **kwargs: called.append(True) or (None, False, {"reason": "should_not_run"}),
    )

    result = cover_refresh_execution.run_cover_jobs(
        get_state=lambda: library_state,
        config=config,
        logger=logger,
        cache_lock=threading.Lock(),
        jobs=[
            {
                "folder": track_path.parent,
                "artist": "Artist",
                "album": "Album",
                "track_paths": [str(track_path)],
            }
        ],
        file_cache=dict(library_state["file_cache"]),
        separate_release_keys=set(),
        image_extensions={".jpg"},
        user_agent="Album Haven Test",
        cover_cache=type("CacheStub", (), {"save": lambda self: None})(),
        cover_generation=7,
    )

    assert called == []
    assert result["changed"] is False
    assert result["processed"] == 0
    assert library_state["covers_in_progress"] is True
    assert library_state["cover_generation"] == 8

def test_scan_relation_callback_forwards_inventory_revision_to_publication(config, logger, library_state, monkeypatch):
    published = []
    monkeypatch.setattr(state_module, "library_root_cache_identity", lambda _config: "test-root")
    monkeypatch.setattr(state_module, 'refresh_relation_views_in_state', lambda *_args: {})
    monkeypatch.setattr(state_module, 'save_cache_to_disk_for_config',
                        lambda *_args, **kwargs: published.append(kwargs) or {'relation_views': {}})

    def finish_scan(current_state, **kwargs):
        kwargs['refresh_relation_views'](
            expected_scan_generation=7,
            expected_cover_mutation_revision=3,
            expected_inventory_mutation_revision=0,
            publication_state=dict(current_state),
        )

    monkeypatch.setattr(state_module, 'refresh_library_state', finish_scan)
    state_module.refresh_library_for_state(library_state, config, logger)
    assert len(published) == 1
    assert published[0]['expected_inventory_mutation_revision'] == 0
    assert published[0]['expected_cover_mutation_revision'] == 3


def test_startup_persistence_recovery_preserves_journal_and_exclusion_migration_without_hydration(monkeypatch, config, logger):
    runtime = SimpleNamespace(config=config, logger=logger)
    calls = []
    monkeypatch.setattr("music_app.services.tag_edit_recovery.reconcile_unfinished_tag_edit_intents_on_startup", lambda app: calls.append(("recover", app)))
    monkeypatch.setattr(state_module, "migrate_legacy_album_exclusions", lambda selected_config: calls.append(("migrate", selected_config)) or {"migrated_album_count": 0, "removed_legacy_rule_count": 0, "created_album_rule_count": 0})
    monkeypatch.setattr(state_module, "_call_hydrate_library_state_from_disk", lambda *_args, **_kwargs: pytest.fail("Recovery must not hydrate the whole library"))
    state_module.recover_runtime_library_persistence_on_startup(runtime)
    assert calls == [("recover", runtime), ("migrate", config)]


def _replay_journal(monkeypatch, replay):
    """The queued relation work replays the journal by key; it never runs the whole-library readiness."""
    from music_app.services import scoped_relation_projection

    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready", replay)
    monkeypatch.setattr(state_module, "ensure_relation_projection_ready",
                        lambda *_args, **_kwargs: pytest.fail("a save ran the whole-library readiness"))


def test_relation_projection_rebuild_scheduler_is_bounded_and_non_blocking(monkeypatch):
    submitted: list[tuple[object, tuple[object, ...]]] = []
    rebuilt: list[dict[str, object]] = []

    class DeferredExecutor:
        def submit(self, callback, *args):
            submitted.append((callback, args))
            return object()

    monkeypatch.setattr(state_module, "_HYDRATE_EXECUTOR", DeferredExecutor())
    _replay_journal(monkeypatch, lambda config, **_kwargs: rebuilt.append(config) or {"initialized": True})
    monkeypatch.setattr(
        state_module,
        "_RELATION_REBUILD_PENDING",
        False,
        raising=False,
    )
    monkeypatch.setattr(
        state_module,
        "_RELATION_REBUILD_REQUEST_GENERATION",
        0,
        raising=False,
    )

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app"}
    state_module.schedule_relation_projection_rebuild(
        config,
        reason="structural_tag_edit_requires_full_projection",
    )
    state_module.schedule_relation_projection_rebuild(config, reason="duplicate")

    assert len(submitted) == 1
    callback, args = submitted[0]
    callback(*args)
    assert rebuilt == [config]

    state_module.schedule_relation_projection_rebuild(config, reason="later")
    assert len(submitted) == 2


def test_relation_projection_rebuild_scheduler_repeats_for_request_arriving_during_build(monkeypatch):
    submitted: list[tuple[object, tuple[object, ...]]] = []
    rebuilt: list[str] = []

    class DeferredExecutor:
        def submit(self, callback, *args):
            submitted.append((callback, args))
            return object()

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app"}

    def rebuild(_config, **_kwargs):
        rebuilt.append("rebuild")
        if len(rebuilt) == 1:
            state_module.schedule_relation_projection_rebuild(
                config,
                reason="edit_committed_during_rebuild",
            )
        return {"initialized": True}

    monkeypatch.setattr(state_module, "_HYDRATE_EXECUTOR", DeferredExecutor())
    _replay_journal(monkeypatch, rebuild)
    monkeypatch.setattr(state_module, "_RELATION_REBUILD_PENDING", False, raising=False)
    monkeypatch.setattr(
        state_module,
        "_RELATION_REBUILD_REQUEST_GENERATION",
        0,
        raising=False,
    )

    state_module.schedule_relation_projection_rebuild(config, reason="first")

    callback, args = submitted[0]
    callback(*args)

    assert rebuilt == ["rebuild", "rebuild"]
    assert len(submitted) == 1


def test_cover_commit_gives_up_on_a_runtime_lock_held_elsewhere_without_committing(monkeypatch):
    # The committing thread already holds the album's database and folder locks; waiting
    # forever here kept Cover Look Up on "Saving" (owner 2026-11-18).
    monkeypatch.setattr(state_module, "COVER_COMMIT_RUNTIME_LOCK_WAIT_SECONDS", 0.05)
    library_state = {"scan_generation": 4, "scan_in_progress": True}
    committed = []
    with state_module._CACHE_LOCK:
        with pytest.raises(state_module.RuntimeStateBusy):
            state_module.run_authoritative_cover_commit_for_state(
                library_state, lambda: committed.append(True),
            )
    assert committed == []
    assert library_state == {"scan_generation": 4, "scan_in_progress": True}
    assert state_module._CACHE_LOCK.acquire(blocking=False)
    state_module._CACHE_LOCK.release()


def test_bounded_projection_invalidation_gives_up_on_a_held_runtime_lock(config):
    library_state = {"inventory_mutation_revision": 3}
    with state_module._CACHE_LOCK:
        with pytest.raises(state_module.RuntimeStateBusy):
            state_module.invalidate_targeted_library_projections(
                library_state, config, revision=9, affected_album_keys=("album",),
                lock_timeout_seconds=0.05,
            )
    assert library_state == {"inventory_mutation_revision": 3}


@pytest.mark.parametrize("outcome", ["not initialized", "refused", "database error"])
def test_queued_relation_replay_leaves_albums_journaled_or_hands_failures_to_the_owner(monkeypatch, outcome):
    """A save never initializes the index; a replay that fails goes to the reconciliation owner's backoff."""
    from music_app.services import relation_projection_postgres as relations
    from music_app.services import relation_reconciliation

    def replay(_config, **_kwargs):
        if outcome == "refused":
            raise relations.RelationReconciliationRequired("Relation compatibility preparation is required before editing tags.")
        if outcome == "database error":
            raise RuntimeError("connection lost")
        return {"initialized": False}

    _replay_journal(monkeypatch, replay)
    handed_over = []
    monkeypatch.setattr(relation_reconciliation, "request_relation_reconciliation",
                        lambda config: handed_over.append(config) or True)
    monkeypatch.setattr(state_module, "_RELATION_REBUILD_PENDING", True, raising=False)
    monkeypatch.setattr(state_module, "_RELATION_REBUILD_REQUEST_GENERATION", 0, raising=False)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app"}

    import logging

    state_module._run_scheduled_relation_projection_rebuild(config, logging.getLogger("test"), "structural_tag_edit")

    assert handed_over == ([] if outcome == "not initialized" else [config])
    assert state_module._RELATION_REBUILD_PENDING is False


def test_a_handed_over_replay_reaches_the_registered_owner_and_restarts_after_it_finished():
    from music_app.services import relation_reconciliation

    runs = []
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://owner-registry"}
    owner = relation_reconciliation.RelationReconciliationOwner(config, reconciled=lambda: None)
    owner.run_once = lambda: runs.append(True)
    try:
        assert relation_reconciliation.request_relation_reconciliation(config) is True
        owner._thread.join(5)
        assert relation_reconciliation.request_relation_reconciliation(config) is True, "a finished owner runs again"
        owner._thread.join(5)
        assert runs == [True, True]
    finally:
        owner.stop()
    assert relation_reconciliation.request_relation_reconciliation(config) is False, "a stopped owner is unregistered"


@pytest.mark.parametrize("setting", [None, "0", "1"])
def test_startup_metadata_repair_is_an_explicit_operator_opt_in(monkeypatch, setting):
    from types import SimpleNamespace

    checked = []
    monkeypatch.delenv("ALBUM_HAVEN_STARTUP_METADATA_REPAIR", raising=False)
    if setting is not None:
        monkeypatch.setenv("ALBUM_HAVEN_STARTUP_METADATA_REPAIR", setting)
    adapter = SimpleNamespace(has_outdated_file_metadata=lambda: checked.append(True) or True)
    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: adapter)

    required = state_module.file_metadata_repair_required_on_startup(SimpleNamespace(config={}))

    assert required is (setting == "1")
    assert checked == ([True] if setting == "1" else [])


@pytest.mark.parametrize(
    ("discovered_n", "unreachable"),
    [
        pytest.param(0, {"n-root"}, id="empty-walk-is-unreachable"),
        pytest.param(30, set(), id="sharp-drop-publishes-deletions"),
    ],
)
def test_a_root_that_lists_no_files_is_marked_unreachable_and_any_drop_publishes(monkeypatch, discovered_n, unreachable):
    # Owner 2026-11-08: no "under half" guard; missing albums are marked, never removed,
    # and a root that answers with nothing is treated as unreachable rather than deleted.
    events = []
    monkeypatch.setattr(
        state_module, "select_scan_cache_adapter",
        lambda _cfg: SimpleNamespace(count_published_files_by_root=lambda: {"n-root": 100, "d-root": 2}),
    )
    monkeypatch.setattr(
        state_module, "log_app_event",
        lambda _cfg, _logger, action, **fields: events.append((action, fields)),
    )
    publication_state = {
        "observed_library_root_ids": {"n-root", "d-root"},
        "unreachable_library_root_ids": {"gone-root"},
    }
    file_cache = {f"n{index}": {"library_root_id": "n-root"} for index in range(discovered_n)}
    file_cache.update({"d0": {"library_root_id": "d-root"}})

    state_module._mark_empty_walk_roots_unreachable({}, None, publication_state, file_cache, {"d-root"})

    assert publication_state["observed_library_root_ids"] == {"n-root", "d-root"} - unreachable
    assert publication_state["unreachable_library_root_ids"] == {"gone-root"} | unreachable
    # Unreachable roots and roots with an unreadable folder stay pending for the next repair.
    assert publication_state["scan_incomplete_root_ids"] == {"gone-root", "d-root"} | unreachable
    assert [fields["root_id"] for _action, fields in events] == sorted(unreachable)


class _ScanCoverIndex:
    """The 0311 index of albums whose art is missing or poor, and the keyed row read, as a scan's lookup sees them."""

    def __init__(self, albums: dict[str, set[str]]):
        self.albums = dict(albums)
        self.page_reads: list[tuple[int, tuple[int, int], int]] = []
        self.row_reads: list[set[str]] = []

    def repository(self, _config):
        return self

    def albums_with_poor_art_page(self, *, minimum_edge, after, limit):
        self.page_reads.append((minimum_edge, after, limit))
        ordered = [((0, index), key, set(paths)) for index, (key, paths) in enumerate(self.albums.items())]
        return [entry for entry in ordered if entry[0] > after][:limit]

    def build_track_file_entries_by_paths(self, track_paths):
        self.row_reads.append(set(track_paths))
        return {path: {"path": path} for path in track_paths}


class _UnreadableLibrary(dict):
    """The in-memory library: a scan's cover lookup never reads it, whatever its size."""

    def _refuse(self, *_args, **_kwargs):
        raise AssertionError("the scan's cover lookup read the whole in-memory library")

    __iter__ = keys = items = values = get = __getitem__ = __len__ = _refuse


def _album(key: str) -> SimpleNamespace:
    return SimpleNamespace(key=key, tracks=[SimpleNamespace(path=f"{key}/01.flac"), SimpleNamespace(path=f"{key}/02.flac")])


def _album_paths(*keys: str) -> dict[str, set[str]]:
    return {key: {f"{key}/01.flac", f"{key}/02.flac"} for key in keys}


def _start_scan_cover_lookup_case(monkeypatch, config, logger, library_state, index, *, user_requested=False):
    """A scan of generation 2 starts its cover lookup; the provider work is the cover refresh each page runs."""
    submissions, plans, refreshes = [], [], []
    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", SimpleNamespace(submit=submissions.append))
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", index.repository)

    def select(*, file_cache, **_kwargs):
        plans.append(set(file_cache))
        return [{"folder": next(iter(file_cache)).split("/")[0]}]

    def refresh(**kwargs):
        state = kwargs["get_state"]()
        jobs = kwargs["select_background_cover_refresh_jobs"](
            file_cache=state["file_cache"], user_owned_track_paths=set(), cover_cache=None,
            build_cover_jobs=None, logger=logger, scan_generation=state["scan_generation"],
        )
        refreshes.append((kwargs["force_search"], kwargs["bulk_negative_cache_ttl_seconds"]))
        return {"changed": False, "processed": len(jobs), "downloaded": 0, "failed": 0}

    monkeypatch.setattr(state_module, "select_background_cover_refresh_jobs", select)
    monkeypatch.setattr(state_module, "refresh_cover_artwork_request", refresh)
    library_state.update({
        "scan_generation": 2, "scan_in_progress": True, "cover_generation": 0, "covers_in_progress": False,
        "file_cache": _UnreadableLibrary(), "albums": _UnreadableLibrary(),
    })
    if user_requested:
        library_state["user_requested_cover_retry"] = True
    state_module._start_scan_cover_lookup(library_state, config, logger, 2)
    assert len(submissions) == 1 and library_state["covers_in_progress"] is True
    return submissions[0], plans, refreshes


@pytest.mark.parametrize("user_requested", [False, True], ids=["automatic-scan", "user-rescan"])
def test_scan_cover_lookup_plans_each_album_once_from_its_own_files_including_what_the_scan_adds(
    config, logger, library_state, monkeypatch, user_requested,
):
    """Owner (2026-12-04): one cover lookup per scan. It starts with the scan from the indexed missing-art read
    (also poor art on a user-started rescan), searches the albums the scan adds in the same scan, and, once the
    scan closes it, the albums the scan left without art. Each album is planned once, from its own files alone;
    the in-memory library is never read."""
    index = _ScanCoverIndex(_album_paths("a", "b"))
    run, plans, refreshes = _start_scan_cover_lookup_case(
        monkeypatch, config, logger, library_state, index, user_requested=user_requested,
    )
    assert "user_requested_cover_retry" not in library_state, "read once, by the lookup of the scan it asked for"

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    deadline = time.monotonic() + 5
    while len(plans) < 2 and time.monotonic() < deadline:
        worker.join(0.05)
    assert worker.is_alive() and len(plans) == 2, "a and b are searched while the scan runs"
    index.albums.update(_album_paths("c"))  # the scan republishes c without its cover file
    # The scan ends: it hands its added album d to its lookup (a, already planned, is not planned again).
    state_module.close_scan_cover_lookup(library_state, [_album("d"), _album("a")])
    worker.join(5)
    assert not worker.is_alive()

    paths = _album_paths("a", "b", "c", "d")
    assert plans == [paths["a"], paths["b"], paths["d"], paths["c"]], "each album once, from its own files"
    assert index.row_reads == [paths["a"] | paths["b"], paths["d"], paths["c"]], "only the page's own rows"
    edge = state_module.automatic_cover_repair_minimum_edge() if user_requested else 1
    assert {read[0] for read in index.page_reads} == {edge}
    assert [read[1] for read in index.page_reads] == [(-1, 0), (0, 1), (-1, 0), (0, 2)], "keyset pages, then once more"
    bulk_ttl = float(state_module._BULK_NEGATIVE_CACHE_TTL_SECONDS)
    assert set(refreshes) == ({(True, 0.0)} if user_requested else {(False, bulk_ttl)})
    assert library_state["covers_in_progress"] is False and library_state["covers_outcome"] == "completed"
    assert (library_state["covers_total"], library_state["covers_completed"]) == (4, 4)


@pytest.mark.parametrize("user_requested, readable, searched", [(True, True, "ae"), (False, True, "a"), (True, False, "a")])
def test_a_rescan_also_searches_albums_that_show_a_marked_cover(
    config, logger, library_state, monkeypatch, user_requested, readable, searched,
):
    """A cover with edition words, shown for want of a clean one, keeps its search open however large it is. Failing
    to read those albums stops nothing else."""
    marked = _album_paths("e")["e"]
    index = _ScanCoverIndex(_album_paths("a"))
    run, plans, _refreshes = _start_scan_cover_lookup_case(
        monkeypatch, config, logger, library_state, index, user_requested=user_requested,
    )

    def page(_config, *, after, limit):
        if not readable:
            raise RuntimeError("not readable")
        return [(1, "e", marked)] if after == 0 else []

    monkeypatch.setattr(state_module, "open_cover_searches_page", page)
    state_module.close_scan_cover_lookup(library_state, [])
    run()

    assert plans == [_album_paths(name)[name] for name in searched]
    assert library_state["covers_outcome"] == "completed"


@pytest.mark.parametrize("user_requested", [False, True], ids=["automatic-scan", "user-rescan"])
def test_a_scan_started_during_fetch_covers_searches_its_albums_once_when_that_run_ends(
    config, logger, library_state, monkeypatch, user_requested,
):
    """A scan that starts while Utilities > Fetch covers runs cannot take the cover run, and that run never takes
    the scan's request up. Its end runs the scan's lookup: the index albums (poor art too on a user-started rescan)
    and the albums the scan added are each searched once, not left until the next scan."""
    index = _ScanCoverIndex(_album_paths("a"))
    run, plans, refreshes = _start_scan_cover_lookup_case(
        monkeypatch, config, logger, library_state, index, user_requested=user_requested,
    )
    submissions = []
    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", SimpleNamespace(submit=submissions.append))
    # Fetch covers was running as the scan began: the scan's start only asked for its lookup.
    library_state.update({"covers_in_progress": True, "covers_run_mode": "manual-bulk", "cover_generation": 5})
    library_state["user_requested_cover_retry"] = user_requested
    state_module._start_scan_cover_lookup(library_state, config, logger, 2)
    assert submissions == [] and library_state["background_cover_refresh_requested"] is True

    library_state["scan_in_progress"] = False
    state_module.close_scan_cover_lookup(library_state, [_album("d")])  # the scan added d

    def fetch_covers(**_kwargs):
        library_state["covers_in_progress"] = False  # Fetch covers ends and frees the cover run
        return {"changed": False}

    monkeypatch.setattr(state_module, "refresh_unsuccessful_cover_artwork_request", fetch_covers)
    state_module.refresh_unsuccessful_cover_artwork_for_state(
        library_state, config, logger, force_search=False, prepared=(SimpleNamespace(), []),
    )
    assert len(submissions) == 1 and library_state["covers_run_mode"] == "background"
    submissions.pop()()
    state_module.refresh_unsuccessful_cover_artwork_for_state(
        library_state, config, logger, force_search=False, prepared=(SimpleNamespace(), []),
    )

    paths = _album_paths("a", "d")
    assert plans == [paths["a"], paths["d"]], "each album once, from its own files"
    assert submissions == [], "a later Fetch covers does not run the scan's lookup again"
    edge = state_module.automatic_cover_repair_minimum_edge() if user_requested else 1
    assert {read[0] for read in index.page_reads} == {edge}
    bulk_ttl = float(state_module._BULK_NEGATIVE_CACHE_TTL_SECONDS)
    assert set(refreshes) == ({(True, 0.0)} if user_requested else {(False, bulk_ttl)})
    assert library_state["covers_in_progress"] is False and library_state["covers_outcome"] == "completed"


def test_scan_cover_lookup_leaves_albums_the_watcher_queued_to_the_watcher(config, logger, library_state, monkeypatch):
    index = _ScanCoverIndex(_album_paths("a", "w"))
    run, plans, _refreshes = _start_scan_cover_lookup_case(monkeypatch, config, logger, library_state, index)
    library_state["_watcher_cover_refresh_token_by_track_path"] = {"w/01.flac": 1, "v/01.flac": 1}
    state_module.close_scan_cover_lookup(library_state, [_album("v"), _album("e")])
    run()

    assert plans == [_album_paths("a")["a"], _album_paths("e")["e"]], "the watcher's own lookup searches w and v"


def test_scan_cover_lookup_waits_for_its_scan_without_showing_as_cover_work_then_searches_what_it_added(
    config, logger, library_state, monkeypatch,
):
    """While the scan runs and the lookup has nothing to search, the Scan Page shows the scan's own phases, not cover
    work (FTC-OPS-003C). The scan's end hands over its added albums and the lookup shows as the cover run again from
    that moment, then searches them."""
    from music_app.services.cover_refresh_runtime import build_cover_progress_status

    index = _ScanCoverIndex({})
    run, plans, _refreshes = _start_scan_cover_lookup_case(monkeypatch, config, logger, library_state, index)
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    deadline = time.monotonic() + 5
    while library_state["covers_in_progress"] and time.monotonic() < deadline:
        worker.join(0.05)
    assert worker.is_alive(), "out of albums, the lookup waits for its scan to end"
    assert build_cover_progress_status(library_state)["covers_in_progress"] is False, "no cover work shown meanwhile"

    resumed = []
    select = state_module.select_background_cover_refresh_jobs
    monkeypatch.setattr(state_module, "select_background_cover_refresh_jobs", lambda **kwargs: (
        resumed.append(library_state["covers_in_progress"]), select(**kwargs),
    )[1])
    state_module.close_scan_cover_lookup(library_state, [_album("d")])
    assert library_state["covers_in_progress"] is True, "shown as the cover run again as the scan hands over"
    worker.join(5)

    assert not worker.is_alive()
    assert plans == [_album_paths("d")["d"]] and resumed == [True]
    assert build_cover_progress_status(library_state)["covers_in_progress"] is False


@pytest.mark.parametrize("stop", ["cancel-scan", "newer-scan"])
def test_a_waiting_scan_cover_lookup_ends_with_its_scan_cancelled_or_superseded(
    config, logger, library_state, monkeypatch, stop,
):
    index = _ScanCoverIndex({})
    run, plans, _refreshes = _start_scan_cover_lookup_case(monkeypatch, config, logger, library_state, index)
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(0.2)
    if stop == "newer-scan":
        library_state["scan_generation"] = 3
    else:
        assert state_module.cancel_background_refresh_for_state(library_state)
    worker.join(5)

    assert not worker.is_alive(), "the lookup does not wait for a scan it no longer serves"
    state_module.close_scan_cover_lookup(library_state, [_album("d")])
    assert plans == []
    assert library_state["covers_in_progress"] is False and library_state["covers_outcome"] == "cancelled"


def test_watcher_cover_lookup_reads_and_searches_only_the_album_it_added(config, logger, library_state, monkeypatch):
    """Owner (2026-12-04): albums the watcher picks up get a cover lookup of their own, for those albums only."""
    submissions, reads, searched = [], [], []

    class Repository:
        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, track_paths):
            reads.append(("albums", set(track_paths)))
            return [{"key": "w", "tracks": [{"path": "w/01.flac"}, {"path": "w/02.flac"}]}]

        def build_track_file_entries_by_paths(self, track_paths):
            reads.append(("rows", set(track_paths)))
            return {path: {"path": path} for path in track_paths}

    def refresh(**kwargs):
        searched.append(set(kwargs["get_state"]()["file_cache"]))
        return {"changed": False, "failed": 0}

    monkeypatch.setattr(state_module, "_COVER_EXECUTOR", SimpleNamespace(submit=submissions.append))
    monkeypatch.setattr(state_module, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(state_module, "refresh_cover_artwork_request", refresh)
    library_state.update({"scan_in_progress": False, "file_cache": _UnreadableLibrary(), "albums": _UnreadableLibrary()})

    state_module.queue_watcher_cover_refresh_for_track_paths_for_state(
        library_state, config, logger, {"w/01.flac"}, affected_album_keys=("w",),
    )
    submissions.pop()()

    assert reads == [("albums", {"w/01.flac"}), ("rows", {"w/01.flac", "w/02.flac"})]
    assert searched == [{"w/01.flac", "w/02.flac"}]
    assert submissions == [] and not library_state["_watcher_cover_refresh_pending_track_paths"]


def test_cover_lookup_keeps_going_while_a_scan_runs_and_stops_for_a_newer_scan(recovered_cover_case, monkeypatch):
    case = recovered_cover_case
    searched = []

    def execute_cover_job(**kwargs):
        searched.append(kwargs["job"]["folder"])
        if len(searched) == 2:
            case.state["scan_generation"] = 5  # A newer scan starts.
        return None, False, {"reason": "no_match"}

    monkeypatch.setattr(cover_refresh_execution, "execute_cover_job", execute_cover_job)
    case.state.update(scan_generation=4, scan_in_progress=True, cover_generation=2)
    case.kwargs.update(
        jobs=[case.job, dict(case.job), dict(case.job)], job_workers=1,
        scan_generation=4, cover_generation=2,
    )

    result = cover_refresh_execution.run_cover_jobs(**case.kwargs)

    assert len(searched) == 2, "the running scan did not stop it; the newer scan did, before the third album"
    assert result["changed"] is False


@pytest.mark.parametrize(
    ("covers_run_mode", "lookup_cancelled"),
    [("background", True), ("manual", False)],
)
def test_cancelling_a_scan_stops_only_the_automatic_lookup(covers_run_mode, lookup_cancelled):
    library_state = {
        "scan_in_progress": True,
        "scan_generation": 4,
        "covers_in_progress": True,
        "covers_run_mode": covers_run_mode,
        "cover_generation": 7,
    }

    assert state_module.cancel_background_refresh_for_state(library_state)

    assert library_state["scan_in_progress"] is False
    # The app reads as idle at once, so Full Rescan is offered right after a cancel.
    assert library_state["covers_in_progress"] is (not lookup_cancelled)
    assert library_state["cover_generation"] == (8 if lookup_cancelled else 7)


def test_a_quick_scans_end_publishes_the_cue_sources_its_walk_found(config, monkeypatch):
    """A forced startup scan with a stored cache ends as a quick scan: the CUE sheets its walk found (a sheet
    beside an unchanged .wav) are published as a full scan publishes them, before the gallery scopes."""
    from music_app.services import gallery_projection_postgres

    events = []
    candidate = SimpleNamespace(root_id="new-arrivals")

    class Adapter:
        def finish_quick_scan(self, **_options):
            events.append("finish")
            return {"artist_count": 1}

        def reconcile_cue_sources(self, **kwargs):
            events.append(("cue", kwargs["root_id"], kwargs["candidates"]))

    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: Adapter())
    monkeypatch.setattr(gallery_projection_postgres, "refresh_gallery_after_quick_scan",
                        lambda _config: events.append("gallery"))

    state_module.finish_quick_scan_for_state(
        {"scan_generation": 7}, config, expected_scan_generation=7,
        publication_state={"file_cache": {}, "scan_root_identity": "root", "_cue_source_candidates": (candidate,)},
        previous_file_cache={},
    )

    assert events == ["finish", ("cue", "new-arrivals", (candidate,)), "gallery"]


def test_startup_republishes_only_the_albums_whose_stored_credits_lost_their_characters(config, monkeypatch):
    """A "??" credit stored by reader 6 is re-derived from the stored text, never by a file read or a scan, and only
    its files are republished through the targeted (journaled, per-album) publication, each root once."""
    def stored(path, root_id, credit, title="Song"):
        return {"path": path, "library_root_id": root_id, "album": "Album", "album_artist": "Album Artist",
                "artist": credit, "artists": [credit], "title": title, "metadata_schema_version": 6,
                "release_date": None, "compilation_tag": None}

    candidates = {
        "C:/main/lost.mp3": stored("C:/main/lost.mp3", "main", "??"),
        "C:/new/lost.mp3": stored("C:/new/lost.mp3", "new", "??; Guest"),
        # Flagged by its title only: the upgrade changes no credit, so it is not republished.
        "C:/main/title.mp3": stored("C:/main/title.mp3", "main", "Album Artist", title="??"),
    }
    published = []

    class Adapter:
        def load_lost_text_candidate_entries(self):
            return dict(candidates)

        def persist_targeted_inventory_mutation(self, *, root_id, active_file_entries, rebase_under_lock, caller):
            # Under the inventory lock the latest stored entries are re-derived, so a newer write is never undone.
            latest = {path: candidates[path] for path in active_file_entries}
            published.append((root_id, rebase_under_lock(latest)))
            return {"inventory_mutation_revision": len(published), "affected_album_keys": ["album artist::album"]}

    logs = []
    runtime = SimpleNamespace(config=config, logger=SimpleNamespace(info=lambda *args: logs.append(args)))
    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: Adapter())

    assert state_module.repair_lost_text_credits_on_startup(runtime) == 2

    assert [(root_id, sorted(entries)) for root_id, entries in published] == [
        ("main", ["C:/main/lost.mp3"]), ("new", ["C:/new/lost.mp3"]),
    ]
    assert published[0][1]["C:/main/lost.mp3"]["artists"] == ["Album Artist"]
    assert published[1][1]["C:/new/lost.mp3"]["artists"] == ["Guest"]
    assert all(entry["metadata_schema_version"] == 9 for _root, entries in published for entry in entries.values())
    assert logs and "2" in " ".join(str(part) for part in logs[-1])


def test_startup_credit_repair_does_nothing_once_the_stored_credits_are_readable(config, monkeypatch):
    class Adapter:
        def load_lost_text_candidate_entries(self):
            return {}

        def persist_targeted_inventory_mutation(self, **_kwargs):
            raise AssertionError("nothing to republish")

    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: Adapter())
    runtime = SimpleNamespace(config=config, logger=SimpleNamespace(info=lambda *args: None))

    assert state_module.repair_lost_text_credits_on_startup(runtime) == 0


def test_startup_persistence_recovery_runs_the_credit_repair_and_survives_its_failure(monkeypatch, config):
    logged = []
    runtime = SimpleNamespace(config=config, logger=SimpleNamespace(exception=logged.append, info=lambda *a: None))
    monkeypatch.setattr("music_app.services.tag_edit_recovery.reconcile_unfinished_tag_edit_intents_on_startup",
                        lambda _app: None)
    monkeypatch.setattr(state_module, "_migrate_startup_album_exclusions", lambda _app: None)

    def failing_repair(app, _seen=None):
        assert app is runtime
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(state_module, "repair_lost_text_credits_on_startup", failing_repair)

    state_module.recover_runtime_library_persistence_on_startup(runtime)

    assert logged == ["Repairing stored credits with lost characters failed."]
