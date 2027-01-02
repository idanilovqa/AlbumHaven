from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from copy import deepcopy
import functools
import logging
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

from config import Config
from music_app.services.library_roots import library_root_cache_identity, save_library_root_settings
from music_app.services import foreground_requests, library_indexing, scan_state, state as state_module
from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION
from tests.py.runtime_testing import configure_test_app_paths

import pytest


class FakePsycopg:
    def connect(self):
        raise AssertionError("availability should not open a database connection")


class FakePostgresLibraryRootSettingsStore:
    _settings_by_config_id: dict[int, dict[str, object]] = {}

    def __init__(self, config):
        self.config = config

    @classmethod
    def reset(cls) -> None:
        cls._settings_by_config_id = {}

    def load_settings(self) -> dict[str, object]:
        return deepcopy(self._current_settings())

    def save_settings(self, raw_payload) -> dict[str, object]:
        from music_app.services.library_roots import normalize_library_root_settings

        settings = normalize_library_root_settings(
            raw_payload,
            fallback_main_root=Path(self.config["MUSIC_DIR"]).resolve(strict=False),
        )
        self._settings_by_config_id[id(self.config)] = settings
        return deepcopy(settings)

    def _current_settings(self) -> dict[str, object]:
        config_id = id(self.config)
        if config_id not in self._settings_by_config_id:
            self._settings_by_config_id[config_id] = {
                "version": 1,
                "main_library_roots": [{
                    "id": "main-library-root-1",
                    "path": str(Path(self.config["MUSIC_DIR"]).resolve(strict=False)),
                    "layout_mode": "artist",
                }],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
                "move_policy": {},
            }
        return self._settings_by_config_id[config_id]


class FakeScanCacheAdapter:
    backend = "postgres"

    def __init__(
        self,
        *,
        file_cache: dict[str, dict[str, object]] | None = None,
        last_scan: float = 0.0,
        relation_views: dict[str, object] | None = None,
        relations_last_built: float = 0.0,
        root_identity: str | None = None,
        error: str | None = None,
    ):
        self.file_cache = deepcopy(file_cache or {})
        self.last_scan = last_scan
        self.relation_views = deepcopy(relation_views or {})
        self.relations_last_built = relations_last_built
        self.root_identity = root_identity
        self.error = error
        self.calls: list[tuple[str, object]] = []

    def load_snapshot(self, root_identity):
        self.calls.append(("load", root_identity))
        if self.root_identity is not None and self.root_identity != root_identity:
            return {}, 0.0, {}, 0.0, None
        return (
            deepcopy(self.file_cache),
            self.last_scan,
            deepcopy(self.relation_views),
            self.relations_last_built,
            self.error,
        )

    def save_snapshot(self, file_cache, root_identity, last_scan, **kwargs):
        self.calls.append(("save", deepcopy(file_cache), root_identity, last_scan, kwargs))
        self.file_cache = deepcopy(file_cache)
        self.last_scan = last_scan
        self.root_identity = root_identity


@pytest.fixture
def runtime_config(tmp_path, monkeypatch):
    paths = configure_test_app_paths(tmp_path, monkeypatch)
    paths["data_dir"].mkdir(parents=True, exist_ok=True)
    paths["music_dir"].mkdir(parents=True, exist_ok=True)
    config = {
        name: getattr(Config, name)
        for name in dir(Config)
        if name.isupper()
    }
    config.update({
        "DATA_DIR": paths["data_dir"],
        "MUSIC_DIR": paths["music_dir"],
        "TESTING": True,
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "PERSISTENCE_BACKENDS": {
            **dict(config.get("PERSISTENCE_BACKENDS") or {}),
            "library_roots": "postgres",
            "scan_cache": "postgres",
        },
    })
    return config


@pytest.fixture
def runtime_logger():
    return logging.getLogger("tests.scan_state")


@pytest.fixture
def library_state(runtime_config, runtime_logger):
    carrier = SimpleNamespace(config=runtime_config, logger=runtime_logger)
    state_module.init_state(carrier)
    return carrier.library_state


@pytest.fixture(autouse=True)
def postgres_runtime_fakes(runtime_config, monkeypatch):
    FakePostgresLibraryRootSettingsStore.reset()
    runtime_config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    runtime_config["PERSISTENCE_BACKENDS"] = {
        **dict(runtime_config.get("PERSISTENCE_BACKENDS") or {}),
        "library_roots": "postgres",
        "scan_cache": "postgres",
    }
    monkeypatch.setattr("music_app.services.library_roots_postgres.psycopg", FakePsycopg())
    monkeypatch.setattr("music_app.services.scan_cache_persistence.psycopg", FakePsycopg())
    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresLibraryRootSettingsStore,
    )


def test_scan_state_tests_do_not_depend_on_flask_runtime_helpers():
    source = Path(__file__).read_text(encoding="utf-8")
    forbidden_terms = [
        "tests.py." "flask_" "fixtures",
        "from " "fl" "ask",
        "has_" "app_" "context",
        ".app_" "context(",
        "app." "config",
        "app." "logger",
        "app." "library_state",
        "cli" "ent",
    ]

    assert not [term for term in forbidden_terms if term in source]


def _install_scan_cache_adapter(monkeypatch, adapter: FakeScanCacheAdapter | None = None) -> FakeScanCacheAdapter:
    adapter = adapter or FakeScanCacheAdapter()
    monkeypatch.setattr(scan_state, "_scan_cache_adapter", lambda cfg: adapter)
    return adapter


def test_finalize_post_scan_actions_prefers_pending_manual_refresh(monkeypatch):
    manual_calls = []
    background_calls = []
    logged = []
    config = {"LOG_EVENTS": True}
    logger = SimpleNamespace(name="explicit-scan-logger")
    library_state = {
        "pending_cover_refresh_after_scan": True,
        "pending_cover_refresh_force_search": True,
        "albums": [SimpleNamespace(key="album-1")],
    }

    monkeypatch.setattr(scan_state, "log_app_event", lambda *args, **kwargs: logged.append((args, kwargs)))

    scan_state.finalize_post_scan_actions(
        library_state,
        config=config,
        logger=logger,
        previous_album_keys=set(),
        start_manual_cover_refresh=lambda *, force_search=False: manual_calls.append(force_search) or {"started": True},
        start_background_cover_refresh=lambda **_: background_calls.append(True),
    )

    assert manual_calls == [True]
    assert background_calls == []
    assert library_state["pending_cover_refresh_after_scan"] is False
    assert library_state["pending_cover_refresh_force_search"] is False
    assert logged == [(
        (config, logger, "Cover art refresh queued after indexing"),
        {"level": "info", "reason": "pending_manual_cover_refresh", "force_search": True},
    )]


def test_finalize_post_scan_actions_looks_up_covers_for_the_added_albums_only(monkeypatch):
    """Owner (relayed 2026-11-22): albums a scan adds get the automatic cover lookup, as albums the watcher
    adds do; the whole library never does."""
    background_calls = []
    looked_up = []
    logged = []
    config = {"LOG_EVENTS": True}
    logger = SimpleNamespace(name="explicit-scan-logger")
    added = SimpleNamespace(key="album-2")
    library_state = {
        "pending_cover_refresh_after_scan": False,
        "pending_cover_refresh_force_search": False,
        "albums": [SimpleNamespace(key="album-1"), added],
    }

    monkeypatch.setattr(scan_state, "log_app_event", lambda *args, **kwargs: logged.append((args, kwargs)))

    scan_state.finalize_post_scan_actions(
        library_state,
        config=config,
        logger=logger,
        previous_album_keys={"album-1"},
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: background_calls.append(True),
        finish_scan_cover_lookup=lambda albums: looked_up.append(list(albums)),
    )

    assert looked_up == [[added]], "only the added album is looked up"
    assert background_calls == [], "no library-wide provider crawl"
    assert logged == [(
        (config, logger, "Cover art refresh queued after indexing"),
        {"level": "info", "added_album_count": 1},
    )]


def test_finalize_post_scan_actions_does_not_crawl_existing_albums(monkeypatch):
    logged = []
    background_calls = []
    config = {"LOG_EVENTS": True}
    logger = SimpleNamespace(name="explicit-scan-logger")
    library_state = {
        "pending_cover_refresh_after_scan": False,
        "pending_cover_refresh_force_search": False,
        "albums": [SimpleNamespace(key="album-1")],
    }

    monkeypatch.setattr(scan_state, "log_app_event", lambda *args, **kwargs: logged.append((args, kwargs)))

    scan_state.finalize_post_scan_actions(
        library_state,
        config=config,
        logger=logger,
        previous_album_keys={"album-1"},
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: background_calls.append(True),
    )

    assert background_calls == []
    assert logged == []


def _finish_scan(library_state, previous_album_keys, monkeypatch):
    added = []
    monkeypatch.setattr(scan_state, "log_app_event", lambda *args, **kwargs: None)
    scan_state.finalize_post_scan_actions(
        library_state,
        config={},
        logger=SimpleNamespace(name="scan-logger"),
        previous_album_keys=previous_album_keys,
        start_manual_cover_refresh=lambda *, force_search=False: pytest.fail("no manual refresh"),
        start_background_cover_refresh=lambda **_: pytest.fail("no library-wide cover crawl"),
        finish_scan_cover_lookup=lambda albums: added.append([album.key for album in albums]),
    )
    return added


@pytest.mark.parametrize("user_started", [False, True], ids=["automatic-scan", "user-rescan"])
def test_a_scans_added_albums_join_the_cover_lookup_it_started_with(monkeypatch, user_started):
    """Owner (2026-12-04): one cover lookup per scan. The albums a scan adds join the lookup the scan started
    with; the scan's end starts no second pass, a user-started rescan included."""
    library_state = {
        **({"user_requested_cover_retry": True} if user_started else {}),
        "albums": [SimpleNamespace(key="album-1"), SimpleNamespace(key="album-2")],
    }

    assert _finish_scan(library_state, {"album-1"}, monkeypatch) == [["album-2"]]


def test_a_first_scan_hands_every_album_to_its_cover_lookup_as_added(monkeypatch):
    library_state = {"albums": [SimpleNamespace(key="album-1")]}

    assert _finish_scan(library_state, set(), monkeypatch) == [["album-1"]]


def test_forced_scan_after_restart_does_not_treat_hydrated_albums_as_new(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    album = SimpleNamespace(key="artist::existing-album")
    disk_file_cache = {
        "existing-track": {
            "path": "existing-track",
            "album": "Existing Album",
            "album_artist": "Artist",
        },
    }
    _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache=disk_file_cache,
            last_scan=1.0,
            root_identity=library_root_cache_identity(runtime_config),
        ),
    )
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
    })
    background_calls = []
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda _file_cache, _separate_release_keys: [album],
    )

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **_kwargs: (disk_file_cache, 2.0),
        refresh_relation_views=lambda **_kwargs: None,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: background_calls.append(True),
    )

    assert library_state["albums"] == [album]
    assert background_calls == [True], "only the cover lookup that starts with the scan (owner, 2026-12-02)"


def test_refresh_library_state_skips_scan_for_fresh_cache_and_repairs_relations(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    relation_calls = []
    scan_calls = []
    logged = []

    library_state.update({
        "file_cache": {"track-1": {"album": "Album"}},
        "albums": [SimpleNamespace(key="album-1")],
        "last_scan": scan_state.time.time(),
        "relation_views": {"artists": []},
    })

    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: {"separate"})
    monkeypatch.setattr(scan_state, "log_app_event", lambda *args, **kwargs: logged.append(kwargs))

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: scan_calls.append(kwargs) or ({}, 0.0),
        refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None, publication_state=None: relation_calls.append(True),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert scan_calls == []
    assert relation_calls == [True]
    assert library_state["scan_in_progress"] is False
    assert library_state["scan_outcome"] == "completed"
    assert library_state["separate_release_keys"] == {"separate"}
    assert logged == [
        {"level": "info", "force": False},
        {"level": "info", "reason": "cache_fresh"},
    ]


def test_refresh_library_state_skip_path_uses_explicit_dependencies_without_flask_context(runtime_config, monkeypatch):
    scan_calls = []
    logged = []
    logger = SimpleNamespace(name="explicit-scan-logger")
    library_state = {
        "file_cache": {"track-1": {"album": "Album"}},
        "albums": [SimpleNamespace(key="album-1")],
        "last_scan": scan_state.time.time(),
        "relation_views": {"artists": ["Artist"]},
        "scan_generation": 0,
        "scan_in_progress": True,
        "scan_mode": "background",
    }

    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: {"separate"})
    monkeypatch.setattr(scan_state, "log_app_event", lambda *args, **kwargs: logged.append((args, kwargs)))

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: scan_calls.append(kwargs) or ({}, 0.0),
        refresh_relation_views=lambda *, final_scan_publication=False: None,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert scan_calls == []
    assert library_state["scan_in_progress"] is False
    assert library_state["scan_outcome"] == "completed"
    assert library_state["separate_release_keys"] == {"separate"}
    assert logged == [
        ((runtime_config, logger, "Library indexing started"), {"level": "info", "force": False}),
        ((runtime_config, logger, "Library indexing skipped"), {"level": "info", "reason": "cache_fresh"}),
    ]


def test_refresh_library_state_skips_scan_for_fresh_disk_cache_after_restart(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    relation_calls = []
    scan_calls = []
    logged = []
    prewarm_calls = []
    rebuilt_albums = [SimpleNamespace(key="album-from-disk")]
    disk_last_scan = scan_state.time.time()

    track_path = runtime_config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3"
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"song-bytes")
    disk_file_cache = {
        str(track_path): {
            "path": str(track_path),
            "mtime": float(track_path.stat().st_mtime),
            "size": int(track_path.stat().st_size),
            "album": "Album",
            "album_artist": "Artist",
            "title": "Song",
            "track_number": 1,
            "disc_number": 1,
            "disc_number_raw": "1",
            "artist": "Artist",
            "duration_seconds": 60,
            "cover_path": None,
            "local_cover_width": None,
            "local_cover_height": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "year": 1999,
            "edition": "",
            "album_rating": 0,
            "library_root_id": None,
            "library_root_category": None,
            "exception_type": None,
        }
    }
    _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache=disk_file_cache,
            last_scan=disk_last_scan,
            root_identity=library_root_cache_identity(runtime_config),
        ),
    )
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
        "scan_in_progress": True,
        "scan_mode": "background",
    })

    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: {"separate"})
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda file_cache, separate_keys: rebuilt_albums)
    monkeypatch.setattr(scan_state, "log_app_event", lambda *args, **kwargs: logged.append(kwargs))

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: scan_calls.append(kwargs) or ({}, 0.0),
        refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None, publication_state=None: relation_calls.append(True),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
        queue_problematic_albums_prewarm=lambda: prewarm_calls.append(True),
    )

    assert scan_calls == []
    assert relation_calls == [True]
    assert prewarm_calls == [True]
    assert library_state["file_cache"] == disk_file_cache
    assert library_state["albums"] == rebuilt_albums
    assert library_state["last_scan"] == disk_last_scan
    assert library_state["scan_in_progress"] is False
    assert library_state["scan_mode"] == "idle"
    assert library_state["scan_outcome"] == "completed"
    assert logged == [
        {"level": "info", "force": False},
        {"level": "info", "reason": "cache_fresh_on_disk"},
    ]


def test_refresh_library_state_reuses_persisted_relation_views_after_restart(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    relation_calls = []
    scan_calls = []
    rebuilt_albums = [SimpleNamespace(key="album-from-disk")]
    disk_last_scan = scan_state.time.time()
    persisted_relation_views = {
        "artists": ["Artist"],
        "artists_sidebar": [{"artist": "Artist", "count": 1}],
        "family_to_artists": {"Family": {"Artist", "Guest"}},
        "folder_related": {"Artist": {"Guest"}},
        "sidebar_families": [{"family": "Family", "artists": ["Artist", "Guest"], "count": 2}],
        "alias_to_canonical": {"Artist": "Artist"},
        "canonical_to_aliases": {"Artist": ["Artist"]},
    }

    track_path = runtime_config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3"
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"song-bytes")
    disk_file_cache = {
        str(track_path): {
            "path": str(track_path),
            "mtime": float(track_path.stat().st_mtime),
            "size": int(track_path.stat().st_size),
            "album": "Album",
            "album_artist": "Artist",
            "title": "Song",
            "track_number": 1,
            "disc_number": 1,
            "disc_number_raw": "1",
            "artist": "Artist",
            "duration_seconds": 60,
            "cover_path": None,
            "local_cover_width": None,
            "local_cover_height": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "year": 1999,
            "edition": "",
            "album_rating": 0,
            "library_root_id": None,
            "library_root_category": None,
            "exception_type": None,
        }
    }
    _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache=disk_file_cache,
            last_scan=disk_last_scan,
            relation_views=persisted_relation_views,
            relations_last_built=21.0,
            root_identity=library_root_cache_identity(runtime_config),
        ),
    )
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
        "scan_in_progress": True,
        "scan_mode": "background",
    })

    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: {"separate"})
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda file_cache, separate_keys: rebuilt_albums)

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: scan_calls.append(kwargs) or ({}, 0.0),
        refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None, publication_state=None: relation_calls.append(True),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert scan_calls == []
    assert relation_calls == []
    assert library_state["relation_views"] == persisted_relation_views
    assert library_state["relations_last_built"] == 21.0
    assert library_state["albums"] == rebuilt_albums
    assert library_state["scan_in_progress"] is False
    assert library_state["scan_mode"] == "idle"


def test_refresh_library_state_skips_old_disk_cache_when_ttl_is_disabled(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    relation_calls = []
    scan_calls = []
    rebuilt_albums = [SimpleNamespace(key="album-from-disk")]

    track_path = runtime_config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3"
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"song-bytes")
    disk_file_cache = {
        str(track_path): {
            "path": str(track_path),
            "mtime": float(track_path.stat().st_mtime),
            "size": int(track_path.stat().st_size),
            "album": "Album",
            "album_artist": "Artist",
            "title": "Song",
            "track_number": 1,
            "disc_number": 1,
            "disc_number_raw": "1",
            "artist": "Artist",
            "duration_seconds": 60,
            "cover_path": None,
            "local_cover_width": None,
            "local_cover_height": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "year": 1999,
            "edition": "",
            "album_rating": 0,
            "library_root_id": None,
            "library_root_category": None,
            "exception_type": None,
        }
    }
    stale_scan_time = scan_state.time.time() - 86_400
    _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache=disk_file_cache,
            last_scan=stale_scan_time,
            root_identity=library_root_cache_identity(runtime_config),
        ),
    )
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
        "scan_in_progress": True,
        "scan_mode": "background",
    })
    monkeypatch.setitem(runtime_config, "CACHE_MAX_AGE_SECONDS", 0)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: {"separate"})
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda file_cache, separate_keys: rebuilt_albums)

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: scan_calls.append(kwargs) or ({}, 0.0),
        refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None: relation_calls.append(True),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert scan_calls == []
    assert relation_calls == [True]
    assert library_state["file_cache"] == disk_file_cache
    assert library_state["albums"] == rebuilt_albums
    assert library_state["scan_in_progress"] is False
    assert library_state["scan_mode"] == "idle"


def test_refresh_library_state_rescans_old_disk_cache_when_ttl_is_positive(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    relation_calls = []
    scan_calls = []
    rebuilt_albums = [SimpleNamespace(key="album-from-rescan")]

    track_path = runtime_config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3"
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"song-bytes")
    stale_scan_time = scan_state.time.time() - 86_400
    _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache={
                str(track_path): {
                    "path": str(track_path),
                    "mtime": float(track_path.stat().st_mtime),
                    "size": int(track_path.stat().st_size),
                    "album": "Album",
                    "album_artist": "Artist",
                    "title": "Song",
                    "track_number": 1,
                    "disc_number": 1,
                    "disc_number_raw": "1",
                    "artist": "Artist",
                    "duration_seconds": 60,
                    "cover_path": None,
                    "local_cover_width": None,
                    "local_cover_height": None,
                    "remote_cover_url": None,
                    "remote_cover_thumbnail_url": None,
                    "remote_cover_source": None,
                    "remote_cover_source_label": None,
                    "remote_cover_album_url": None,
                    "remote_cover_width": None,
                    "remote_cover_height": None,
                    "year": 1999,
                    "edition": "",
                    "album_rating": 0,
                    "library_root_id": None,
                    "library_root_category": None,
                    "exception_type": None,
                }
            },
            last_scan=stale_scan_time,
            root_identity=library_root_cache_identity(runtime_config),
        ),
    )
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
    })
    monkeypatch.setitem(runtime_config, "CACHE_MAX_AGE_SECONDS", 300)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda file_cache, separate_keys: rebuilt_albums)

    new_file_cache = {
        str(track_path): {
            "path": str(track_path),
            "mtime": float(track_path.stat().st_mtime),
            "size": int(track_path.stat().st_size),
            "album": "Album",
            "album_artist": "Artist",
            "title": "Song",
            "track_number": 1,
            "disc_number": 1,
            "disc_number_raw": "1",
            "artist": "Artist",
            "duration_seconds": 60,
            "cover_path": None,
            "local_cover_width": None,
            "local_cover_height": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "year": 2000,
            "edition": "",
            "album_rating": 0,
            "library_root_id": None,
            "library_root_category": None,
            "exception_type": None,
        }
    }

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: scan_calls.append(kwargs) or (new_file_cache, 55.0),
        refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None, publication_state=None: relation_calls.append(True),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert len(scan_calls) == 1
    assert set(scan_calls[0]) == {
        "use_existing_cache",
        "expected_scan_generation",
        "publication_state",
        "publish_partial_snapshot",
    }
    assert scan_calls[0]["use_existing_cache"] is True
    assert scan_calls[0]["expected_scan_generation"] == 1
    assert callable(scan_calls[0]["publish_partial_snapshot"])
    assert relation_calls == [True, True]
    assert library_state["file_cache"] == new_file_cache
    assert library_state["albums"] == rebuilt_albums
    assert library_state["last_scan"] == 55.0


def test_forced_scan_preview_uses_newer_hydrated_disk_snapshot_not_pre_hydration_albums(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    pre_hydration_album = SimpleNamespace(key="artist::pre-hydration")
    hydrated_album = SimpleNamespace(key="artist::hydrated-disk")
    final_album = SimpleNamespace(key="artist::final-scan")
    hydrated_albums = [hydrated_album]
    final_albums = [final_album]
    disk_file_cache = {
        "disk-track": {"path": "disk-track", "album": "Hydrated Disk Album"},
    }
    final_file_cache = {
        "final-track": {"path": "final-track", "album": "Final Scan Album"},
    }
    disk_relation_views = {"artists": ["Hydrated Artist"]}
    separate_release_keys = {"current-release"}
    follow_up_previous_albums = []
    build_calls = []
    library_state.update({
        "file_cache": {},
        "albums": [pre_hydration_album],
        "last_scan": 1.0,
        "relation_views": {"artists": []},
    })
    _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache=disk_file_cache,
            last_scan=50.0,
            relation_views=disk_relation_views,
            relations_last_built=51.0,
            root_identity=library_root_cache_identity(runtime_config),
        ),
    )
    monkeypatch.setattr(
        scan_state,
        "load_separate_release_keys",
        lambda _cfg: separate_release_keys,
    )

    def build_albums(file_cache, _separate_release_keys):
        build_calls.append(file_cache)
        if file_cache == disk_file_cache:
            return hydrated_albums
        assert file_cache is final_file_cache
        return final_albums

    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", build_albums)

    def scan_after_hydration(**kwargs):
        publication_state = kwargs["publication_state"]
        preview = library_state["active_scan_preview_state"]
        browse_snapshot = preview["browse_snapshot"]
        assert preview["publication_state"] is publication_state
        assert browse_snapshot["file_cache"] is publication_state["file_cache"]
        assert browse_snapshot["file_cache"] == disk_file_cache
        assert browse_snapshot["albums"] is hydrated_albums
        assert browse_snapshot["separate_release_keys"] is separate_release_keys
        assert browse_snapshot["albums"] != [pre_hydration_album]
        assert library_state["file_cache"] == disk_file_cache
        assert library_state["albums"] is hydrated_albums
        assert library_state["relation_views"] == disk_relation_views
        return final_file_cache, 55.0

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=scan_after_hydration,
        refresh_relation_views=lambda **_kwargs: None,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
        queue_mbid_assertion_follow_up=lambda _state, *, previous_albums: (
            follow_up_previous_albums.append(previous_albums)
        ),
    )

    assert build_calls[0] == disk_file_cache
    assert build_calls[-1] is final_file_cache
    assert follow_up_previous_albums == [[pre_hydration_album]]
    assert library_state["file_cache"] is final_file_cache
    assert library_state["albums"] is final_albums
    assert "active_scan_preview_state" not in library_state


def test_refresh_library_state_defers_atomic_save_to_relation_refresh(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    relation_calls = []
    scan_calls = []
    adapter_calls = []
    rebuilt_albums = [SimpleNamespace(key="album-from-rescan")]

    class FakeScanCacheAdapter:
        backend = "fake"

        def load_snapshot(self, root_identity):
            adapter_calls.append(("load", root_identity))
            return {}, 0.0, {}, 0.0, None

        def save_snapshot(self, file_cache, root_identity, last_scan, **kwargs):
            adapter_calls.append(("save", dict(file_cache), root_identity, last_scan, kwargs))

    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
    })
    monkeypatch.setattr(scan_state, "_scan_cache_adapter", lambda cfg: FakeScanCacheAdapter())
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda file_cache, separate_keys: rebuilt_albums)

    new_file_cache = {"track-1": {"path": "track-1", "album": "Album"}}
    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: scan_calls.append(kwargs) or (new_file_cache, 55.0),
        refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None, publication_state=None: relation_calls.append(True),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert len(scan_calls) == 1
    assert set(scan_calls[0]) == {
        "use_existing_cache",
        "expected_scan_generation",
        "publication_state",
        "publish_partial_snapshot",
    }
    assert scan_calls[0]["use_existing_cache"] is True
    assert scan_calls[0]["expected_scan_generation"] == 1
    assert callable(scan_calls[0]["publish_partial_snapshot"])
    assert relation_calls == [True]
    assert [call[0] for call in adapter_calls] == ["load"]
    assert library_state["file_cache"] == new_file_cache
    assert library_state["albums"] == rebuilt_albums


@pytest.mark.parametrize(("meanwhile", "reads", "starts_from"), (
    (None, 0, "loaded"), ("inventory", 1, "published"), ("cover", 1, "published"), ("roots", 1, "loaded"),
))
def test_a_library_loaded_for_the_scan_is_read_again_only_when_something_was_published_since(
    runtime_config, runtime_logger, library_state, monkeypatch, meanwhile, reads, starts_from,
):
    """By the revisions of that load, never by time: the publication here keeps the scan time."""
    adapter = _install_scan_cache_adapter(monkeypatch, FakeScanCacheAdapter(
        file_cache={"published": {"path": "published"}}, last_scan=1.0, relation_views={"artists": ["Artist"]},
        root_identity=library_root_cache_identity(runtime_config)))
    at = {"cover": 5, "inventory": 7}
    adapter.load_cover_mutation_revision = lambda: at["cover"]
    adapter.load_inventory_mutation_revision = lambda: at["inventory"]
    library_state.update({
        "file_cache": {"loaded": {"path": "loaded"}}, "albums": [SimpleNamespace(key="loaded")], "last_scan": 1.0,
        "relation_views": {"artists": ["Artist"]},
        scan_state.LOADED_REVISIONS_KEY: scan_state.stored_library_revisions(runtime_config),
    })
    if meanwhile == "roots":
        settings = FakePostgresLibraryRootSettingsStore(runtime_config).load_settings()
        settings["main_library_roots"].append({"id": "added", "path": str(Path(runtime_config["MUSIC_DIR"]).parent / "added")})
        FakePostgresLibraryRootSettingsStore(runtime_config).save_settings(settings)
    elif meanwhile:
        at[meanwhile] += 1
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda *_args: [])
    walked = []

    def walk(**options):
        walked.append(set(options["publication_state"]["file_cache"]))
        raise scan_state.ScanCancelled()

    scan_state.refresh_library_state(
        library_state, config=runtime_config, logger=runtime_logger, force=True, cache_lock=scan_state.Lock(),
        scan_music_incremental=walk, refresh_relation_views=lambda **_kwargs: None,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert [call[0] for call in adapter.calls] == ["load"] * reads
    assert walked == [{starts_from}]
    assert scan_state.LOADED_REVISIONS_KEY not in library_state, "it speaks for one scan"


def test_a_scan_cancelled_during_its_cache_read_leaves_the_read_and_never_walks(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    """The scan's own whole read of the scan cache asks, at each pause point, whether its scan was cancelled."""
    from music_app.services import foreground_requests
    from music_app.services.scan_cache_persistence import ScanCacheReadStopped

    asked = []

    class CancelledDuringRead:
        backend = "fake"

        def load_snapshot(self, _root_identity):
            foreground_requests.pause()  # before the cancel: the read goes on
            asked.append("went on")
            library_state["scan_generation"] += 1  # the Cancel, or the stopping worker
            with pytest.raises(ScanCacheReadStopped) as stopped:
                foreground_requests.pause()
            asked.append("stopped")
            raise stopped.value

    library_state.update({"file_cache": {}, "albums": [], "last_scan": 0.0, "relation_views": {"artists": []}})
    monkeypatch.setattr(scan_state, "_scan_cache_adapter", lambda cfg: CancelledDuringRead())
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **_kwargs: pytest.fail("a cancelled scan walks nothing"),
        refresh_relation_views=lambda **_kwargs: pytest.fail("a cancelled scan publishes nothing"),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert asked == ["went on", "stopped"]
    foreground_requests.pause()  # the question is asked only during that read


def test_no_full_collector_pass_runs_while_a_scan_loads_and_groups_the_stored_library(
    runtime_config, runtime_logger, library_state, monkeypatch,
):
    """Such a pass walks everything loaded so far and stops every request for that long."""
    import gc

    usual, during = gc.get_threshold()[2], {}

    class StoredLibrary:
        backend = "fake"

        def load_snapshot(self, _root_identity):
            during["load"] = gc.get_threshold()[2]
            return {"/music/a.mp3": {"path": "/music/a.mp3"}}, 1.0, {}, 0.0, None

    def grouped(_file_cache, _separate_release_keys):
        during["grouping"] = gc.get_threshold()[2]
        during["lets others have the interpreter"] = foreground_requests._gives_up.get()
        library_state["scan_generation"] += 1  # cancelled here: the rest of the scan is not this test's
        return []

    library_state.update({"file_cache": {}, "albums": [], "last_scan": 0.0, "relation_views": {"artists": []}})
    monkeypatch.setattr(scan_state, "_scan_cache_adapter", lambda cfg: StoredLibrary())
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", grouped)
    try:
        scan_state.refresh_library_state(
            library_state, config=runtime_config, logger=runtime_logger, force=False, cache_lock=scan_state.Lock(),
            scan_music_incremental=lambda **_kwargs: pytest.fail("a cancelled scan walks nothing"),
            refresh_relation_views=lambda **_kwargs: None,
            start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
            start_background_cover_refresh=lambda **_: None,
        )
    finally:
        gc.unfreeze()

    assert during["load"] > 1_000 * usual and during["grouping"] > 1_000 * usual, during
    assert gc.get_threshold()[2] == usual
    assert during["lets others have the interpreter"] and not foreground_requests._gives_up.get()


def _entry(path, title, mtime):
    return {"path": path, "title": title, "artist": "Artist", "album_artist": "Artist", "album": "Album",
            "mtime": mtime, "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION}


@pytest.mark.parametrize("in_memory", [False, True], ids=["empty memory", "library in memory"])
def test_the_stored_library_is_indexed_before_the_lock_and_keeps_what_was_saved_meanwhile(
    runtime_config, runtime_logger, library_state, monkeypatch, in_memory,
):
    """Requests take that lock: 14,673 albums held it for about 0.3 s. A tag save between the stored library's read
    and its publication stays."""
    from music_app.services.library_album_index import LibraryAlbumIndex, library_album_index, merge_file_cache_entries

    paths = [str(Path(f"/music/Artist/Album/{number:02}.flac")) for number in range(1, 4)]
    stored = {path: _entry(path, "Stored", 1.0) for path in paths}
    lock, reads, indexed = scan_state.Lock(), [], []

    class StoredLibrary:
        backend = "fake"

        def load_snapshot(self, _root_identity):
            return deepcopy(stored), 2.0, {"artists": ["Artist"]}, 1.0, None

    class Index(LibraryAlbumIndex):
        def __init__(self, albums, **options):
            if not indexed:
                def read():
                    reads.append(lock.acquire(timeout=1))
                    if reads[-1]:
                        lock.release()

                reader = Thread(target=read)
                reader.start()
                reader.join()
                merge_file_cache_entries(library_state, {paths[1]: _entry(paths[1], "Saved meanwhile", 5.0)})
            indexed.append(len(albums))
            super().__init__(albums, **options)

    library_state.update({
        "file_cache": deepcopy(stored) if in_memory else {}, "albums": [], "last_scan": 0.0,
        "relation_views": {"artists": []},
    })
    monkeypatch.setattr(scan_state, "_scan_cache_adapter", lambda cfg: StoredLibrary())
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())
    monkeypatch.setattr("music_app.services.library_album_index.LibraryAlbumIndex", Index)
    monkeypatch.setattr(scan_state, "LibraryAlbumIndex", Index, raising=False)
    at_the_walk = {}

    def walk(**_kwargs):
        at_the_walk.update({
            path: (library_state["file_cache"][path]["title"],
                   [track.title for album in library_album_index(library_state).albums_with_any_track([path])
                    for track in album.tracks if str(track.path) == path])
            for path in paths
        })
        raise scan_state.ScanCancelled("the walk is not this test's")

    scan_state.refresh_library_state(
        library_state, config=runtime_config, logger=runtime_logger, force=True, cache_lock=lock,
        scan_music_incremental=walk, refresh_relation_views=lambda **_kwargs: None,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert reads == [True], "a request could not take the lock while the albums were indexed"
    assert at_the_walk == {
        paths[0]: ("Stored", ["Stored"]),
        paths[1]: ("Saved meanwhile", ["Saved meanwhile"]),
        paths[2]: ("Stored", ["Stored"]),
    }


def test_scan_cache_adapter_selects_postgres_when_adapter_is_available(runtime_config, monkeypatch):
    class FakePsycopg:
        def connect(self):
            raise AssertionError("availability should not open a database connection")

    monkeypatch.setattr("music_app.services.scan_cache_persistence.psycopg", FakePsycopg())

    runtime_config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    runtime_config["PERSISTENCE_BACKENDS"] = {"scan_cache": "postgres"}
    adapter = scan_state._scan_cache_adapter(runtime_config)

    assert adapter.backend == "postgres"


def test_scan_cache_adapter_fails_fast_when_postgres_requested_without_driver(runtime_config, monkeypatch):
    monkeypatch.setattr("music_app.services.scan_cache_persistence.psycopg", None)

    runtime_config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    runtime_config["PERSISTENCE_BACKENDS"] = {"scan_cache": "postgres"}

    try:
        scan_state._scan_cache_adapter(runtime_config)
    except ValueError as exc:
        message = str(exc)
    else:
        raise AssertionError("Postgres scan_cache selection should fail until the adapter exists")

    assert "Postgres runtime persistence adapter is unavailable for scan_cache" in message


def test_refresh_library_state_validates_scan_cache_adapter_before_in_memory_skip(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    scan_calls = []
    monkeypatch.setattr("music_app.services.scan_cache_persistence.psycopg", None)

    runtime_config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/app"
    runtime_config["PERSISTENCE_BACKENDS"] = {"scan_cache": "postgres"}
    library_state.update({
        "file_cache": {"track-1": {"album": "Album"}},
        "albums": [SimpleNamespace(key="album-1")],
        "last_scan": scan_state.time.time(),
        "relation_views": {"artists": ["Artist"]},
    })
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())

    try:
        scan_state.refresh_library_state(
            library_state,
            config=runtime_config,
            logger=runtime_logger,
            force=False,
            cache_lock=scan_state.Lock(),
            scan_music_incremental=lambda **kwargs: scan_calls.append(kwargs) or ({}, 0.0),
            refresh_relation_views=lambda *, final_scan_publication=False: None,
            start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
            start_background_cover_refresh=lambda **_: None,
        )
    except ValueError as exc:
        message = str(exc)
    else:
        raise AssertionError("Postgres scan_cache selection should be validated before warm-cache skip")

    assert scan_calls == []
    assert "Postgres runtime persistence adapter is unavailable for scan_cache" in message


def test_scan_music_incremental_uses_explicit_configured_library_roots_without_flask_context(
    runtime_config,
    runtime_logger,
    monkeypatch,
):
    secondary_root = (Path(runtime_config["DATA_DIR"]) / "secondary-library").resolve()
    secondary_root.mkdir(parents=True, exist_ok=True)
    library_state = {"file_cache": {}}
    captured_states = []
    captured_roots = []
    captured_configs = []
    captured_partial_publishers = []

    def publish_partial_snapshot():
        return None

    save_library_root_settings(
        runtime_config,
        {
            "main_library_roots": [{"id": "secondary", "path": str(secondary_root), "layout_mode": "artist"}],
        },
    )
    monkeypatch.setattr(
        state_module,
        "scan_library_file_cache",
        lambda library_state_arg, **kwargs: (
            captured_states.append(library_state_arg),
            captured_roots.append(kwargs["roots"]),
            captured_partial_publishers.append(kwargs["publish_partial_snapshot"]),
            ({}, 0.0),
        )[-1],
    )
    monkeypatch.setattr(
        state_module,
        "load_exception_overrides",
        lambda cfg: captured_configs.append(cfg) or {},
    )

    state_module.scan_music_incremental(
        config=runtime_config,
        logger=runtime_logger,
        library_state=library_state,
        publish_partial_snapshot=publish_partial_snapshot,
    )

    assert captured_states == [library_state]
    assert captured_roots == [[secondary_root]]
    assert captured_configs == [runtime_config]
    assert captured_partial_publishers == [publish_partial_snapshot]


@pytest.mark.parametrize("read_whole", [True, False])
def test_a_scan_stores_the_file_counts_of_every_folder_its_discovery_listed(
    runtime_config, runtime_logger, monkeypatch, read_whole,
):
    """Migration 0362: a scan keeps the folder file counts the duplicate-copy Delete dialog reads, from the
    listing its discovery already makes. A root it could not read whole only updates the folders it listed."""
    root = (Path(runtime_config["DATA_DIR"]) / "counted-library").resolve()
    album = root / "Artist" / "Album"
    album.mkdir(parents=True)
    for name in ("01.flac", "cover.jpg", "rip.log"):
        (album / name).write_bytes(b"x")
    save_library_root_settings(
        runtime_config, {"main_library_roots": [{"id": "counted", "path": str(root), "layout_mode": "artist"}]},
    )
    recorded = []
    monkeypatch.setattr(state_module, "load_exception_overrides", lambda _cfg: {})
    monkeypatch.setattr(state_module, "record_scan_folder_counts",
                        lambda _cfg, readings, **roots: recorded.append((readings, roots)))
    if not read_whole:
        real_read = state_module.scan_library_file_cache

        def failing_scan(library_state_arg, **kwargs):
            kwargs["record_file_error"]("Library directory read failed", path=str(album / "Scans"), error=OSError("denied"))
            return real_read(library_state_arg, **kwargs)

        monkeypatch.setattr(state_module, "scan_library_file_cache", failing_scan)

    state_module.scan_music_incremental(
        config=runtime_config, logger=runtime_logger, library_state={"file_cache": {}},
    )

    [(readings, roots)] = recorded
    assert {path: value[:2] for path, value in readings[str(root)].counts.items()} == {
        str(root): (0, 0), str(root / "Artist"): (0, 0), str(album): (1, 2),
    }
    assert roots == {"all_roots": [str(root)], "complete_roots": [str(root)] if read_whole else []}


@pytest.mark.parametrize("mode_change", [("display_only", "write_tags"), ("write_tags", "display_only")])
def test_changing_library_data_corrections_keeps_reusing_unchanged_files(
    mode_change,
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    # A forced scan right after startup (empty in-memory cache) must still
    # reuse the stored entries: the corrections mode doesn't change what is read.
    before, after = mode_change
    root = runtime_config["MUSIC_DIR"]
    track_path = root / "Artist" / "Album" / "song.mp3"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"generated-test-track")
    stat = track_path.stat()
    stored_entry = {
        "path": str(track_path), "title": "Song", "album": "Album", "artist": "Artist",
        "album_artist": "Artist", "album_rating": 0, "mtime": stat.st_mtime, "size": stat.st_size,
        "cover_path": None, "release_date": None, "compilation_tag": None,
        "embedded_cue": None, "codec": None, "bitrate": None, "sample_rate": None, "bit_depth": None,
        "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
    }
    settings = {"main_library_roots": [{"id": "main", "path": str(root), "layout_mode": "artist"}]}
    save_library_root_settings(runtime_config, {**settings, "metadata_corrections": before})
    _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache={str(track_path): stored_entry},
            last_scan=5.0,
            relation_views={"artists": ["Artist"]},
            root_identity=library_root_cache_identity(runtime_config),
        ),
    )
    save_library_root_settings(runtime_config, {**settings, "metadata_corrections": after})
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(library_indexing, "find_cover_for_track_folder", lambda *_args, **_kwargs: None)
    opened = []
    monkeypatch.setattr(library_indexing, "read_metadata_for_file", lambda path: opened.append(path) or dict(stored_entry))

    def scan_incrementally(**kwargs):
        return library_indexing.scan_library_file_cache(
            library_state,
            roots=[root],
            supported_extensions={".mp3"},
            image_extensions={".jpg"},
            exception_overrides={},
            use_existing_cache=kwargs["use_existing_cache"],
            expected_scan_generation=kwargs["expected_scan_generation"],
            publication_state=kwargs["publication_state"],
            publish_partial_snapshot=kwargs["publish_partial_snapshot"],
        )

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=scan_incrementally,
        refresh_relation_views=lambda **_kwargs: None,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert opened == []
    assert library_state["file_cache"][str(track_path)]["album"] == "Album"


def test_refresh_library_state_rescans_when_library_root_identity_changes(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    first_root = (Path(runtime_config["DATA_DIR"]) / "first-root").resolve()
    second_root = (Path(runtime_config["DATA_DIR"]) / "second-root").resolve()
    first_root.mkdir(parents=True, exist_ok=True)
    second_root.mkdir(parents=True, exist_ok=True)
    old_track = first_root / "Artist" / "Old Album" / "song.mp3"
    new_track = second_root / "Artist" / "New Album" / "song.mp3"
    old_track.parent.mkdir(parents=True, exist_ok=True)
    new_track.parent.mkdir(parents=True, exist_ok=True)
    old_track.write_bytes(b"old")
    new_track.write_bytes(b"new")

    relation_calls = []
    scan_calls = []
    rebuilt_albums = [SimpleNamespace(key="album-from-rescan")]

    save_library_root_settings(
        runtime_config,
        {
            "main_library_roots": [{"id": "first", "path": str(first_root), "layout_mode": "artist"}],
        },
    )
    _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache={
                str(old_track): {
                    "path": str(old_track),
                    "mtime": float(old_track.stat().st_mtime),
                    "size": int(old_track.stat().st_size),
                    "album": "Old Album",
                    "album_artist": "Artist",
                    "title": "Song",
                    "track_number": 1,
                    "disc_number": 1,
                    "disc_number_raw": "1",
                    "artist": "Artist",
                    "duration_seconds": 60,
                    "cover_path": None,
                    "remote_cover_url": None,
                    "remote_cover_thumbnail_url": None,
                    "remote_cover_source": None,
                    "remote_cover_source_label": None,
                    "remote_cover_album_url": None,
                    "remote_cover_width": None,
                    "remote_cover_height": None,
                    "year": 1999,
                    "edition": "",
                    "album_rating": 0,
                    "exception_type": None,
                }
            },
            last_scan=25.0,
            root_identity=library_root_cache_identity(runtime_config),
        ),
    )
    save_library_root_settings(
        runtime_config,
        {
            "main_library_roots": [{"id": "second", "path": str(second_root), "layout_mode": "artist"}],
        },
    )

    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
    })

    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda file_cache, separate_keys: rebuilt_albums)

    new_file_cache = {
        str(new_track): {
            "path": str(new_track),
            "mtime": float(new_track.stat().st_mtime),
            "size": int(new_track.stat().st_size),
            "album": "New Album",
            "album_artist": "Artist",
            "title": "Song",
            "track_number": 1,
            "disc_number": 1,
            "disc_number_raw": "1",
            "artist": "Artist",
            "duration_seconds": 60,
            "cover_path": None,
            "local_cover_width": None,
            "local_cover_height": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "year": 2000,
            "edition": "",
            "album_rating": 0,
            "exception_type": None,
        }
    }

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: scan_calls.append(kwargs) or (new_file_cache, 55.0),
        refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None, publication_state=None: relation_calls.append(True),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert len(scan_calls) == 1
    assert set(scan_calls[0]) == {
        "use_existing_cache",
        "expected_scan_generation",
        "publication_state",
        "publish_partial_snapshot",
    }
    assert scan_calls[0]["use_existing_cache"] is True
    assert scan_calls[0]["expected_scan_generation"] == 1
    assert callable(scan_calls[0]["publish_partial_snapshot"])
    assert relation_calls == [True]
    assert library_state["file_cache"] == new_file_cache
    assert library_state["albums"] == rebuilt_albums
    assert library_state["last_scan"] == 55.0


def test_refresh_library_state_runs_mbid_follow_up_after_successful_publish(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    hook_calls = []
    order = []
    rebuilt_albums = [SimpleNamespace(key="new-album", album_artist="Stereolab", artists=["Stereolab"])]

    library_state.update({
        "file_cache": {},
        "albums": [SimpleNamespace(key="old-album", album_artist="Broadcast", artists=["Broadcast"])],
        "last_scan": 0.0,
        "relation_views": {"artists": ["Broadcast"]},
    })
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda file_cache, separate_keys: rebuilt_albums)
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "log_app_event", lambda *args, **kwargs: None)

    def refresh_relations(*, final_scan_publication=False, expected_scan_generation=None, publication_state=None) -> None:
        order.append("relations")

    def queue_mbid_follow_up(library_state_arg, *, previous_albums):
        hook_calls.append({
            "previous": previous_albums,
            "current": list(library_state_arg.get("albums") or []),
            "scan_in_progress": library_state_arg.get("scan_in_progress"),
        })
        order.append("mbid")

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: ({"new": {"album": "New"}}, 55.0),
        refresh_relation_views=refresh_relations,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: order.append("cover lookup with the scan"),
        finish_scan_cover_lookup=lambda albums: order.append("covers"),
        queue_mbid_assertion_follow_up=queue_mbid_follow_up,
    )

    # The cover lookup starts with the scan (owner, 2026-12-02: main's lookup during the scan); the added
    # album's own lookup runs between the publish and the MBID follow-up.
    assert order == ["cover lookup with the scan", "relations", "covers", "mbid"]
    assert len(hook_calls) == 1
    assert hook_calls[0]["previous"][0].key == "old-album"
    assert hook_calls[0]["current"] == rebuilt_albums
    assert hook_calls[0]["scan_in_progress"] is False


def test_refresh_library_state_does_not_run_mbid_follow_up_for_skip_failure_or_cancel(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    hook_calls = []

    library_state.update({
        "file_cache": {"track-1": {"album": "Album"}},
        "albums": [SimpleNamespace(key="album-1")],
        "last_scan": scan_state.time.time(),
        "relation_views": {"artists": ["Artist"]},
    })
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())
    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: ({}, 0.0),
        refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None, publication_state=None: None,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
        queue_mbid_assertion_follow_up=lambda *args, **kwargs: hook_calls.append("skip"),
    )

    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "last_error": None,
        "relation_views": {"artists": []},
    })
    with pytest.raises(RuntimeError, match="scan failed"):
        scan_state.refresh_library_state(
            library_state,
            config=runtime_config,
            logger=runtime_logger,
            force=True,
            cache_lock=scan_state.Lock(),
            scan_music_incremental=lambda **kwargs: (_ for _ in ()).throw(RuntimeError("scan failed")),
            refresh_relation_views=lambda *, final_scan_publication=False: None,
            start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
            start_background_cover_refresh=lambda **_: None,
            queue_mbid_assertion_follow_up=lambda *args, **kwargs: hook_calls.append("failure"),
        )

    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "last_error": None,
        "relation_views": {"artists": []},
    })
    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: (_ for _ in ()).throw(scan_state.ScanCancelled()),
        refresh_relation_views=lambda *, final_scan_publication=False: None,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
        queue_mbid_assertion_follow_up=lambda *args, **kwargs: hook_calls.append("cancel"),
    )

    assert hook_calls == []


def test_refresh_library_state_mbid_follow_up_exception_does_not_block_scan_completion(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    rebuilt_albums = [SimpleNamespace(key="new-album", album_artist="Stereolab", artists=["Stereolab"])]
    logged = []

    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "last_error": None,
        "relation_views": {"artists": []},
    })
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda file_cache, separate_keys: rebuilt_albums)
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "log_app_event", lambda *args, **kwargs: logged.append((args, kwargs)))

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: ({"new": {"album": "New"}}, 55.0),
        refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None, publication_state=None: None,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
        queue_mbid_assertion_follow_up=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("hook failed")),
    )

    assert library_state["scan_in_progress"] is False
    assert library_state["scan_phase"] == "idle"
    assert library_state["scan_mode"] == "idle"
    assert library_state["scan_outcome"] == "completed"
    assert library_state["last_error"] is None
    assert any(kwargs.get("reason") == "post_scan_mbid_assertion_hook_failed" for _args, kwargs in logged)


def test_refresh_library_state_marks_indexing_finalizing_before_relation_publication(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    observed = []
    library_state.update(
        {
            "file_cache": {},
            "albums": [],
            "last_scan": 0.0,
            "relation_views": {"artists": []},
        }
    )
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda cfg: set())
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda file_cache, separate_keys: [SimpleNamespace(key="album")],
    )
    _install_scan_cache_adapter(monkeypatch)

    def refresh_relations(**kwargs):
        observed.append(
            {
                "scan_in_progress": library_state["scan_in_progress"],
                "scan_phase": library_state["scan_phase"],
            }
        )

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: (
            {"track": {"album": "Album"}},
            55.0,
        ),
        refresh_relation_views=refresh_relations,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert observed == [
        {"scan_in_progress": True, "scan_phase": "finalizing"},
    ]
    assert library_state["scan_in_progress"] is False
    assert library_state["scan_phase"] == "idle"
    assert library_state["scan_outcome"] == "completed"


def test_successful_current_generation_scan_is_published_with_rating_seed_intent(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    publication_intents = []
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
    })
    adapter = _install_scan_cache_adapter(monkeypatch)
    adapter.load_cover_mutation_revision = lambda: 41
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda _file_cache, _separate_keys: [SimpleNamespace(key="artist::new album")],
    )

    def refresh_relations(
        *,
        final_scan_publication=False,
        expected_scan_generation=None,
        expected_cover_mutation_revision=None,
        publication_state=None,
    ):
        publication_intents.append(
            (final_scan_publication, expected_cover_mutation_revision)
        )

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **_kwargs: (
            {"track": {"path": "track", "album": "New Album"}},
            55.0,
        ),
        refresh_relation_views=refresh_relations,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert publication_intents == [(True, 41)]


@pytest.mark.parametrize(("interleaved", "expected_final_revision"), [(False, 9), (True, 8)])
def test_scan_publishes_finished_album_folders_before_its_final_publication(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
    interleaved,
    expected_final_revision,
):
    library_state.update({"file_cache": {}, "albums": [], "last_scan": 0.0, "relation_views": {"artists": []}})
    adapter = _install_scan_cache_adapter(monkeypatch)
    adapter.load_inventory_mutation_revision = lambda: 7
    adapter.load_cover_mutation_revision = lambda: 4
    published = []
    revisions = iter([8, 10] if interleaved else [8, 9])

    def persist_targeted_inventory_mutation(
        *, root_id, active_file_entries, rebase_under_lock, expected_cover_mutation_revision, caller,
    ):
        # Covers saved after the scan began win over its batches (P9-CI-033): each batch carries its start.
        assert expected_cover_mutation_revision == 4 and caller == "scan_batch"
        published.append((root_id, sorted(rebase_under_lock({}))))
        return {"inventory_mutation_revision": next(revisions)}

    adapter.persist_targeted_inventory_mutation = persist_targeted_inventory_mutation
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda _cache, _keys: [SimpleNamespace(key="a")])
    final_publications = []
    entries = {
        "first": {"C:/m/A/01.flac": {"path": "C:/m/A/01.flac"}},
        "second": {"C:/m/B/01.flac": {"path": "C:/m/B/01.flac"}},
    }

    def scan_music_incremental(*, on_entries_ready, **_kwargs):
        for folder, folder_entries in entries.items():
            on_entries_ready("root-1", {folder: folder_entries}, folder == "second", frozenset(folder_entries))
        return {path: entry for folder_entries in entries.values() for path, entry in folder_entries.items()}, 55.0

    def refresh_relations(**kwargs):
        final_publications.append((list(published), kwargs.get("expected_inventory_mutation_revision")))
        # FTC-OPS-014: status carries each batch's revision while the scan still runs, so open pages refresh.
        live_revisions.append((library_state["scan_in_progress"], library_state["inventory_mutation_revision"]))

    live_revisions = []
    monkeypatch.setattr(
        "music_app.services.scan_state.ProgressiveScanPublisher",
        functools.partial(scan_state.ProgressiveScanPublisher, max_albums=1),
    )
    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=scan_music_incremental,
        refresh_relation_views=refresh_relations,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert final_publications == [(
        [("root-1", ["C:/m/A/01.flac"]), ("root-1", ["C:/m/B/01.flac"])],
        expected_final_revision,
    )]
    assert live_revisions == [(True, 10 if interleaved else 9)]
    assert library_state["scan_progressive_publication"]["batches"] == 2


@pytest.mark.parametrize("retry_fails", [False, True])
def test_a_failed_progressive_batch_is_published_again_and_a_second_failure_fails_the_scan(
    runtime_config, runtime_logger, library_state, monkeypatch, retry_fails,
):
    # FTC-OPS-003G: a batch that could not write (a revoked privilege) was only logged, and the final publication,
    # which writes what differs from the stored rows, wrote nothing for unchanged files: the scan said completed.
    library_state.update({"file_cache": {}, "albums": [], "last_scan": 0.0, "relation_views": {"artists": []}})
    adapter = _install_scan_cache_adapter(monkeypatch)
    adapter.load_inventory_mutation_revision = lambda: 7
    attempts = []

    def persist_targeted_inventory_mutation(*, root_id, active_file_entries, rebase_under_lock, **_guards):
        attempts.append(sorted(active_file_entries))
        if len(attempts) == 1 or retry_fails:
            raise RuntimeError("permission denied for table local_track_files")
        return {"inventory_mutation_revision": 8}

    adapter.persist_targeted_inventory_mutation = persist_targeted_inventory_mutation
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda _cache, _keys: [SimpleNamespace(key="a")])
    entries = {"C:/m/A/01.flac": {"path": "C:/m/A/01.flac"}}
    final_publications = []

    def scan_music_incremental(*, on_entries_ready, **_kwargs):
        on_entries_ready("root-1", {"A": entries}, True, frozenset(entries))
        return dict(entries), 55.0

    def run():
        scan_state.refresh_library_state(
            library_state, config=runtime_config, logger=runtime_logger, force=True, cache_lock=scan_state.Lock(),
            scan_music_incremental=scan_music_incremental,
            refresh_relation_views=lambda **kwargs: final_publications.append(kwargs.get("expected_inventory_mutation_revision")),
            start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
            start_background_cover_refresh=lambda **_: None,
        )

    if retry_fails:
        with pytest.raises(RuntimeError, match="permission denied"):
            run()
        assert library_state["scan_outcome"] == "failed"
        assert "local_track_files" in library_state["last_error"]
        assert final_publications == []
    else:
        run()
        assert final_publications == [8], "the retried batch's revision is the scan's own"
    assert attempts == [["C:/m/A/01.flac"], ["C:/m/A/01.flac"]]


@pytest.mark.parametrize("full_rescan", [False, True])
def test_a_quick_scan_publishes_only_what_changed_and_a_full_rescan_publishes_everything(
    runtime_config, runtime_logger, library_state, monkeypatch, full_rescan,
):
    # Owner, 2026-12-01: the status button's quick scan publishes only the albums whose files changed and marks the
    # files it no longer found; only the user's Full Rescan runs the whole-library publication.
    unchanged = {"path": "C:/m/Kept/01.flac", "title": "Kept", "library_root_id": "root-1"}
    retitled = {"path": "C:/m/Changed/01.flac", "title": "Old", "library_root_id": "root-1"}
    cover_rule = {"path": "C:/m/Cover/01.flac", "cover_path": "C:/m/Cover/front.jpg", "library_root_id": "root-1"}
    gone = {"path": "C:/m/Gone/01.flac", "library_root_id": "root-1"}
    previous = {entry["path"]: entry for entry in (unchanged, retitled, cover_rule, gone)}
    library_state.update({"file_cache": deepcopy(previous), "albums": [], "last_scan": 50.0,
                          "relation_views": {"artists": ["Owner"]}, "rescan_ignore_existing_cache": full_rescan,
                          "scan_mode": "manual_full_rescan" if full_rescan else "background"})
    adapter = _install_scan_cache_adapter(monkeypatch)
    published = []

    def persist_targeted_inventory_mutation(*, root_id, active_file_entries, rebase_under_lock, **_guards):
        published.append(sorted(rebase_under_lock({})))
        return {"inventory_mutation_revision": 0}

    adapter.persist_targeted_inventory_mutation = persist_targeted_inventory_mutation
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda _cache, _keys: [])
    changed = {**retitled, "title": "New"}
    scanned = {path: dict(entry) for path, entry in previous.items() if path != gone["path"]}
    scanned[changed["path"]] = changed

    def scan_music_incremental(*, on_entries_ready, **_kwargs):
        on_entries_ready("root-1", {"Changed": {changed["path"]: changed}}, False, frozenset({changed["path"]}))
        # The folder cover rule runs after the walk: the walk reports the file it changed without a disk change.
        scanned[cover_rule["path"]] = {**cover_rule, "cover_path": None}
        on_entries_ready("root-1", {"Cover": {cover_rule["path"]: scanned[cover_rule["path"]]}}, False,
                         frozenset({cover_rule["path"]}))
        return scanned, 60.0

    full_publications, quick_finishes = [], []
    scan_state.refresh_library_state(
        library_state, config=runtime_config, logger=runtime_logger, force=True, cache_lock=scan_state.Lock(),
        scan_music_incremental=scan_music_incremental,
        refresh_relation_views=lambda **kwargs: full_publications.append(kwargs),
        finish_quick_scan=lambda **kwargs: quick_finishes.append(kwargs),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert library_state["scan_outcome"] == "completed"
    # Only the reported files are written, in both modes; the unchanged ones never.
    assert sorted(path for batch in published for path in batch) == sorted([changed["path"], cover_rule["path"]])
    if full_rescan:
        assert quick_finishes == [] and len(full_publications) == 1
        return
    assert full_publications == [], "no whole-library publication"
    (quick,) = quick_finishes
    assert quick["previous_file_cache"] == previous
    assert set(quick["previous_file_cache"]) - set(quick["publication_state"]["file_cache"]) == {gone["path"]}


_ONE_SONG = {"/m/A/01.flac": {"path": "/m/A/01.flac", "library_root_id": "root-1"}}


@pytest.mark.parametrize("case, ends", [
    ("new library", ["short"]),
    # An interrupted first scan begun again, and a scan after a change of the library's folders, find an empty scan
    # cache too; files are stored that only the whole publication settles.
    ("files stored", ["whole"]),
    ("could not ask", ["whole"]),
    ("full rescan", ["whole"]),
    ("folders changed during the scan", ["whole"]),
    ("relations stale", ["whole"]),
    ("a batch fails once", ["short"]),
    ("a batch fails for good", []),
])
def test_only_a_new_librarys_first_scan_ends_without_publishing_the_whole_library(
    runtime_config, runtime_logger, library_state, monkeypatch, case, ends,
):
    library_state.update({"file_cache": {}, "albums": [], "last_scan": 0.0, "relation_views": {"artists": []},
                          "scan_mode": "background"})
    if case == "full rescan":
        library_state.update(rescan_ignore_existing_cache=True, scan_mode="manual_full_rescan")
    if case == "relations stale":
        library_state.update(relation_projection_ready=False, relation_projection_rebuild_reason="startup_rebuild_failed")
    adapter = _install_scan_cache_adapter(monkeypatch)
    steps, finished = [], []

    def stores_any_file():
        steps.append("asked")
        if case == "could not ask":
            raise RuntimeError("no connection")
        return case == "files stored" or "stored" in steps

    def persist_targeted_inventory_mutation(**_options):
        steps.append("batch")
        if case == "a batch fails for good" or (case == "a batch fails once" and steps.count("batch") == 1):
            raise RuntimeError("permission denied for table local_track_files")
        steps.append("stored")
        return {"inventory_mutation_revision": 0}

    adapter.stores_any_file = stores_any_file
    adapter.persist_targeted_inventory_mutation = persist_targeted_inventory_mutation
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda _cache, _keys: [])

    def walk(*, on_entries_ready, **_options):
        if case == "folders changed during the scan":
            library_state[scan_state.QUEUED_ROOT_CHANGE_KEY] = "other folders"
        on_entries_ready("root-1", {"A": dict(_ONE_SONG)}, True, frozenset(_ONE_SONG))
        return dict(_ONE_SONG), 60.0

    def short_end(**options):
        steps.append("short")
        finished.append(options)

    def scan():
        scan_state.refresh_library_state(
            library_state, config=runtime_config, logger=runtime_logger, force=True, cache_lock=scan_state.Lock(),
            scan_music_incremental=walk, refresh_relation_views=lambda **_options: steps.append("whole"),
            finish_quick_scan=short_end, start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
            start_background_cover_refresh=lambda **_: None, request_relation_catch_up=lambda: None,
        )

    if ends:
        scan()
    else:
        with pytest.raises(RuntimeError, match="permission denied"):
            scan()
    assert [step for step in steps if step in ("short", "whole")] == ends
    assert library_state["scan_outcome"] == ("completed" if ends else "failed")
    # Asked once and before its own batches store files: asked at the end, no scan would be a first one.
    assert steps.count("asked") == (0 if case == "full rescan" else 1)
    assert case == "full rescan" or steps[0] == "asked"
    for options in finished:
        assert options["first_scan"] is True and options["previous_file_cache"] == {}


@pytest.mark.parametrize("when", ["while it read", "while it ended", "never"])
def test_a_first_scan_keeps_in_memory_what_was_saved_while_it_ran(
    runtime_config, runtime_logger, library_state, monkeypatch, when,
):
    """The batches leave a newer save alone in the database; the scan's own copy then becomes the app's library."""
    path, = _ONE_SONG
    library_state.update({"file_cache": {}, "albums": [], "last_scan": 0.0, "relation_views": {"artists": []},
                          "scan_mode": "background"})
    adapter = _install_scan_cache_adapter(monkeypatch)
    revision = {"inventory": 4, "cover": 2}
    saved = {path: {**_ONE_SONG[path], "title": "Saved", "mtime": 20.0}}
    adapter.stores_any_file = lambda: False
    adapter.persist_targeted_inventory_mutation = lambda **_options: {"inventory_mutation_revision": 5}
    adapter.load_inventory_mutation_revision = lambda: revision["inventory"]
    adapter.load_cover_mutation_revision = lambda: revision["cover"]
    adapter.load_inventory_published_since = lambda _since: pytest.fail("read for nothing") if when == "never" else (saved, set())
    adapter.load_cover_changes_since = lambda _revision: (3, {path: {"cover_path": "/m/A/chosen.jpg"}})
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda _cache, _keys: [])

    def walk(*, on_entries_ready, **_options):
        read = {path: {**_ONE_SONG[path], "title": "Read", "mtime": 10.0}}
        on_entries_ready("root-1", {"A": read}, True, frozenset(read))
        revision["inventory"] += 1  # the batch
        if when == "while it read":
            a_user_saves()
        return read, 60.0

    def a_user_saves():
        revision["inventory"] += 1
        revision["cover"] += 1

    def short_end(**_options):
        revision["inventory"] += 1
        if when == "while it ended":
            a_user_saves()

    scan_state.refresh_library_state(
        library_state, config=runtime_config, logger=runtime_logger, force=True, cache_lock=scan_state.Lock(),
        scan_music_incremental=walk, refresh_relation_views=lambda **_options: pytest.fail("published as a whole"),
        finish_quick_scan=short_end,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None, request_relation_catch_up=lambda: None,
    )

    kept = library_state["file_cache"][path]
    assert (kept["title"], kept.get("cover_path")) == (
        ("Read", None) if when == "never" else ("Saved", "/m/A/chosen.jpg"))


@pytest.mark.parametrize("full_rescan", [False, True])
def test_a_scan_hands_stale_relations_to_their_owner_and_publishes_only_what_changed(
    runtime_config, runtime_logger, library_state, monkeypatch, full_rescan,
):
    # U6.3a (owner, 12-04): with the relations stale, a quick scan used to fall back to the whole-library
    # publication, which rebuilt every relation inline. It now finishes quickly and hands the relations to their
    # owner; only the user's Full Rescan still publishes everything.
    kept = {"path": "C:/m/Kept/01.flac", "title": "Kept", "library_root_id": "root-1"}
    retitled = {"path": "C:/m/Changed/01.flac", "title": "Old", "library_root_id": "root-1"}
    previous = {entry["path"]: entry for entry in (kept, retitled)}
    library_state.update({"file_cache": deepcopy(previous), "albums": [], "last_scan": 50.0, "relation_views": {},
                          "relation_projection_ready": False, "relation_projection_rebuild_reason": "startup_rebuild_failed",
                          "rescan_ignore_existing_cache": full_rescan,
                          "scan_mode": "manual_full_rescan" if full_rescan else "background"})
    adapter = _install_scan_cache_adapter(monkeypatch)
    adapter.persist_targeted_inventory_mutation = lambda **_kwargs: {"inventory_mutation_revision": 0}
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda _cache, _keys: [])
    changed = {**retitled, "title": "New"}

    def scan_music_incremental(*, on_entries_ready, **_kwargs):
        on_entries_ready("root-1", {"Changed": {changed["path"]: changed}}, False, frozenset({changed["path"]}))
        return {**previous, changed["path"]: changed}, 60.0

    full_publications, quick_finishes, catch_ups = [], [], []
    scan_state.refresh_library_state(
        library_state, config=runtime_config, logger=runtime_logger, force=True, cache_lock=scan_state.Lock(),
        scan_music_incremental=scan_music_incremental,
        refresh_relation_views=lambda **kwargs: full_publications.append(kwargs),
        finish_quick_scan=lambda **kwargs: quick_finishes.append(kwargs),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
        request_relation_catch_up=lambda: catch_ups.append(True),
    )

    assert library_state["scan_outcome"] == "completed"
    if full_rescan:
        assert (len(full_publications), quick_finishes, catch_ups) == (1, [], [])
        return
    assert full_publications == [], "no inline relation rebuild"
    assert len(quick_finishes) == 1 and catch_ups == [True]


def test_a_scan_without_a_relation_owner_still_publishes_stale_relations_in_full(
    runtime_config, runtime_logger, library_state, monkeypatch,
):
    # Without the Postgres runtime there is no owner to hand them to: the scan's own publication builds them.
    entry = {"path": "C:/m/Kept/01.flac", "title": "Kept", "library_root_id": "root-1"}
    library_state.update({"file_cache": {entry["path"]: entry}, "albums": [], "last_scan": 50.0, "relation_views": {}})
    adapter = _install_scan_cache_adapter(monkeypatch)
    adapter.persist_targeted_inventory_mutation = lambda **_kwargs: {"inventory_mutation_revision": 0}
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda _cache, _keys: [])
    full_publications, quick_finishes = [], []
    scan_state.refresh_library_state(
        library_state, config=runtime_config, logger=runtime_logger, force=True, cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **_kwargs: ({entry["path"]: entry}, 60.0),
        refresh_relation_views=lambda **kwargs: full_publications.append(kwargs),
        finish_quick_scan=lambda **kwargs: quick_finishes.append(kwargs),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )
    assert (len(full_publications), quick_finishes) == (1, [])


def test_a_scan_hands_stale_relations_to_their_owner_once(runtime_config, runtime_logger, library_state, monkeypatch):
    # FTC-RELATIONS-RETRY-001 (run 47695589556): a scan that found a newer disk snapshot handed the relations over,
    # then its quick end handed them again; by then the retry had rebuilt them, so the second hand-off went
    # nowhere and relabelled the first in /status.
    entry = {"path": "C:/m/Kept/01.flac", "title": "Kept", "library_root_id": "root-1"}
    library_state.update({"file_cache": {entry["path"]: entry}, "albums": [], "last_scan": 50.0, "relation_views": {},
                          "relation_projection_ready": False,
                          "relation_projection_rebuild_reason": "startup_rebuild_failed"})
    adapter = _install_scan_cache_adapter(monkeypatch, FakeScanCacheAdapter(file_cache={entry["path"]: entry}, last_scan=55.0))
    adapter.persist_targeted_inventory_mutation = lambda **_kwargs: {"inventory_mutation_revision": 0}
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda _cache, _keys: [])
    catch_ups, quick_finishes = [], []
    scan_state.refresh_library_state(
        library_state, config=runtime_config, logger=runtime_logger, force=True, cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **_kwargs: ({entry["path"]: entry}, 60.0),
        refresh_relation_views=lambda **kwargs: pytest.fail("no inline rebuild"),
        finish_quick_scan=lambda **kwargs: quick_finishes.append(kwargs),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
        request_relation_catch_up=lambda: catch_ups.append(True),
    )
    assert library_state["scan_outcome"] == "completed"
    assert (catch_ups, len(quick_finishes)) == ([True], 1)


def test_a_skipped_scan_hands_stale_relations_to_their_owner_instead_of_rebuilding_them(
    runtime_config, runtime_logger, library_state, monkeypatch,
):
    # U6.3a: a scan skipped for a fresh cache rebuilt every relation inline when they were stale.
    entry = {"path": "C:/m/Kept/01.flac", "title": "Kept", "library_root_id": "root-1"}
    library_state.update({"file_cache": {entry["path"]: entry}, "albums": [], "last_scan": scan_state.time.time(),
                          "relation_views": {}, "relation_projection_ready": False,
                          "relation_projection_rebuild_reason": "reconciliation_required"})
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    rebuilds, catch_ups = [], []
    scan_state.refresh_library_state(
        library_state, config={**runtime_config, "CACHE_MAX_AGE_SECONDS": 3600}, logger=runtime_logger,
        force=False, cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **_kwargs: pytest.fail("a fresh cache is not walked"),
        refresh_relation_views=lambda **kwargs: rebuilds.append(kwargs),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
        request_relation_catch_up=lambda: catch_ups.append(True),
    )
    assert (rebuilds, catch_ups) == ([], [True])
    assert library_state["scan_outcome"] == "completed"


def test_progressive_batch_keeps_a_tag_edit_saved_after_the_scan_read_the_folder():
    # FTC-TAGS-061 (owner, INT-018): a batch publishes a folder seconds after reading it. A save in between wrote
    # newer tags and a later mtime; under the inventory lock the batch keeps the save and publishes the rest.
    scanned = {
        "C:/m/A/01.mp3": {"path": "C:/m/A/01.mp3", "album": "Harbor Room", "mtime": 100.0},
        "C:/m/A/02.mp3": {"path": "C:/m/A/02.mp3", "album": "Harbor Room", "mtime": 100.0},
    }
    latest = {
        "C:/m/A/01.mp3": {"path": "C:/m/A/01.mp3", "album": "Harbor Room Renamed", "mtime": 105.0},
        "C:/m/A/02.mp3": {"path": "C:/m/A/02.mp3", "album": "Harbor Room", "mtime": 100.0},
    }

    assert scan_state._without_newer_publications(scanned, latest) == {"C:/m/A/02.mp3": scanned["C:/m/A/02.mp3"]}
    assert scan_state._without_newer_publications(scanned, {}) == scanned


@pytest.mark.parametrize(("stored", "at_start", "stored_wins"), [
    ({"album": "New"}, {"album": "Old"}, True),
    ({"album": "Old", "exception_type": "Rarity"}, {"album": "Old"}, True),
    # Nobody changed the record since the scan began: the scan's reading of the file repairs it.
    ({"album": "Wrong"}, {"album": "Wrong"}, False),
    # The scan published this reading itself, or a save wrote what the scan read.
    ({"album": "Old"}, {"album": "Before"}, False),
    # A year the record holds as a number and the scan as text is the same year.
    ({"album": "Old", "year": 2026}, {"album": "Old", "year": "2026"}, False),
    # Not known at the scan's start, so nothing shows that a save changed it.
    ({"album": "New"}, None, False),
    # An older reader's record still gives way to a fresh reading.
    ({"album": "New", "metadata_schema_version": 5}, {"album": "Old", "metadata_schema_version": 5}, False),
])
def test_at_equal_file_times_a_tag_saved_since_the_scan_began_wins(stored, at_start, stored_wins):
    common = {"mtime": 100.0, "size": 20}
    scanned = {**common, "metadata_schema_version": 6, "album": "Old"}
    stored = {**common, "metadata_schema_version": 6, **stored}
    started = {} if at_start is None else {"song": {**common, "metadata_schema_version": 6, **at_start}}

    kept = scan_state._without_newer_publications({"song": scanned}, {"song": stored}, started)

    assert kept == ({} if stored_wins else {"song": scanned})


def test_force_scan_repairs_legacy_rating_metadata_before_guarded_seed_publication(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    track_path = runtime_config["MUSIC_DIR"] / "Artist" / "Rated Album" / "song.mp3"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"generated-test-track")
    stat = track_path.stat()
    legacy_entry = {
        "path": str(track_path),
        "title": "Song",
        "album": "Rated Album",
        "artist": "Artist",
        "album_artist": "Artist",
        "album_rating": None,
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "cover_path": None,
    }
    library_state.update(
        {
            "file_cache": {str(track_path): legacy_entry},
            "albums": [],
            "last_scan": 5.0,
            "relation_views": {"artists": ["Artist"]},
        }
    )
    adapter = _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache={str(track_path): legacy_entry},
            last_scan=5.0,
            relation_views={"artists": ["Artist"]},
        ),
    )
    adapter.load_cover_mutation_revision = lambda: 11
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(library_indexing, "find_cover_for_track_folder", lambda *_args, **_kwargs: None)

    metadata_calls = []

    def read_metadata(path: Path):
        metadata_calls.append(path)
        return {
            **legacy_entry,
            "album_rating": 9,
            "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
        }

    monkeypatch.setattr(library_indexing, "read_metadata_for_file", read_metadata)
    publication_calls = []

    def scan_incrementally(**kwargs):
        return library_indexing.scan_library_file_cache(
            library_state,
            roots=[runtime_config["MUSIC_DIR"]],
            supported_extensions={".mp3"},
            image_extensions={".jpg"},
            exception_overrides={},
            use_existing_cache=kwargs["use_existing_cache"],
            expected_scan_generation=kwargs["expected_scan_generation"],
            publication_state=kwargs["publication_state"],
            publish_partial_snapshot=kwargs["publish_partial_snapshot"],
        )

    def publish_relations(
        *,
        final_scan_publication=False,
        expected_scan_generation=None,
        expected_cover_mutation_revision=None,
        publication_state=None,
    ):
        album = publication_state["albums"][0]
        publication_calls.append(
            {
                "seed": final_scan_publication,
                "generation": expected_scan_generation,
                "cover_revision": expected_cover_mutation_revision,
                "album_key": album.key,
                "tag_album_rating": album.album_rating,
            }
        )

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=scan_incrementally,
        refresh_relation_views=publish_relations,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert metadata_calls == [track_path]
    assert publication_calls == [
        {
            "seed": True,
            "generation": 1,
            "cover_revision": 11,
            "album_key": "artist::rated album",
            "tag_album_rating": 9,
        }
    ]
    assert library_state["file_cache"][str(track_path)]["album_rating"] == 9


def test_current_scan_generation_registers_detached_preview_until_atomic_final_publish(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    old_album = SimpleNamespace(key="artist::old album")
    partial_album = SimpleNamespace(key="artist::partial album")
    partial_albums = [partial_album]
    final_album = SimpleNamespace(key="artist::final album")
    old_file_cache = {"old": {"path": "old", "album": "Old Album"}}
    partial_file_cache = {"partial": {"path": "partial", "album": "Partial Album"}}
    final_file_cache = {"final": {"path": "final", "album": "Final Album"}}
    old_relation_views = {"artists": ["Old Artist"]}
    old_album_ratings = {"artist::old album": 7}
    library_state.update({
        "file_cache": old_file_cache,
        "albums": [old_album],
        "last_scan": 10.0,
        "last_error": None,
        "scan_metadata_repair_required": True,
        "separate_release_keys": {"old-release"},
        "relation_views": old_relation_views,
        "album_ratings": old_album_ratings,
    })
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: {"new-release"})
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda file_cache, _separate_keys: (
            [final_album] if file_cache is final_file_cache else [partial_album]
        ),
    )

    def scan_and_publish_partial(**kwargs):
        publication_state = kwargs["publication_state"]
        preview = library_state["active_scan_preview_state"]
        assert preview["scan_generation"] == 1
        assert preview["publication_state"] is publication_state
        initial_browse_snapshot = preview["browse_snapshot"]
        assert initial_browse_snapshot["file_cache"] == old_file_cache
        assert initial_browse_snapshot["albums"] == [old_album]
        assert initial_browse_snapshot["separate_release_keys"] == {"new-release"}
        publication_state.update({
            "file_cache": partial_file_cache,
            "albums": partial_albums,
        })
        kwargs["publish_partial_snapshot"]()
        assert preview["browse_snapshot"] is not initial_browse_snapshot
        assert preview["browse_snapshot"] == {
            "file_cache": partial_file_cache,
            "albums": partial_albums,
            "separate_release_keys": {"new-release"},
        }
        assert library_state["file_cache"] is old_file_cache
        assert library_state["albums"] == [old_album]
        assert library_state["relation_views"] is old_relation_views
        assert library_state["album_ratings"] is old_album_ratings
        assert library_state["last_scan"] == 10.0
        return final_file_cache, 55.0

    def publish_final_relations(
        *,
        final_scan_publication=False,
        expected_scan_generation=None,
        publication_state=None,
    ):
        assert final_scan_publication is True
        assert expected_scan_generation == 1
        assert library_state["file_cache"] is old_file_cache
        assert library_state["albums"] == [old_album]
        publication_state["relation_views"] = {"artists": ["Final Artist"]}
        publication_state["album_ratings"] = {"artist::final album": 10}

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=scan_and_publish_partial,
        refresh_relation_views=publish_final_relations,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert "active_scan_preview_state" not in library_state
    assert library_state["file_cache"] is final_file_cache
    assert library_state["albums"] == [final_album]
    assert library_state["relation_views"] == {"artists": ["Final Artist"]}
    assert library_state["album_ratings"] == {"artist::final album": 10}
    assert library_state["last_scan"] == 55.0
    assert library_state["scan_metadata_repair_required"] is False


def test_active_scan_preview_resolver_never_observes_half_staged_publication(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
    unreachable_postgres_pool,
):
    old_album = SimpleNamespace(key="artist::old album")
    partial_albums = [SimpleNamespace(key="artist::partial album")]
    old_file_cache = {"old": {"path": "old", "album": "Old Album"}}
    partial_file_cache = {"partial": {"path": "partial", "album": "Partial Album"}}
    partial_release_keys = {"partial-release"}
    file_cache_staged = Event()
    allow_remaining_stage = Event()
    partial_published = Event()
    allow_scan_finish = Event()
    worker_errors = []
    library_state.update({
        "file_cache": old_file_cache,
        "albums": [old_album],
        "last_scan": 10.0,
        "separate_release_keys": {"old-release"},
        "relation_views": {"artists": ["Old Artist"]},
    })
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(
        scan_state,
        "load_separate_release_keys",
        lambda _cfg: {"initial-scan-release"},
    )
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda _file_cache, _separate_keys: partial_albums,
    )

    def stage_with_deterministic_pause(**kwargs):
        publication_state = kwargs["publication_state"]
        publication_state["file_cache"] = partial_file_cache
        file_cache_staged.set()
        assert allow_remaining_stage.wait(timeout=3.0)
        publication_state["albums"] = partial_albums
        publication_state["separate_release_keys"] = partial_release_keys
        kwargs["publish_partial_snapshot"]()
        partial_published.set()
        assert allow_scan_finish.wait(timeout=3.0)
        return partial_file_cache, 55.0

    def run_scan():
        try:
            scan_state.refresh_library_state(
                library_state,
                config=runtime_config,
                logger=runtime_logger,
                force=True,
                cache_lock=scan_state.Lock(),
                scan_music_incremental=stage_with_deterministic_pause,
                refresh_relation_views=lambda **_kwargs: None,
                start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
                start_background_cover_refresh=lambda **_: None,
            )
        except Exception as exc:
            worker_errors.append(exc)

    worker = Thread(target=run_scan, daemon=True)
    worker.start()
    try:
        assert file_cache_staged.wait(timeout=3.0)
        preview = library_state["active_scan_preview_state"]
        initial_browse_snapshot = preview["browse_snapshot"]
        resolved_before_publish = scan_state.resolve_active_scan_browse_state(library_state)
        assert resolved_before_publish["file_cache"] == old_file_cache
        assert resolved_before_publish["albums"] == [old_album]
        assert resolved_before_publish["separate_release_keys"] == {"initial-scan-release"}
        assert preview["browse_snapshot"] is initial_browse_snapshot

        allow_remaining_stage.set()
        assert partial_published.wait(timeout=3.0)
        resolved_after_publish = scan_state.resolve_active_scan_browse_state(library_state)
        assert preview["browse_snapshot"] is not initial_browse_snapshot
        assert resolved_after_publish["file_cache"] is partial_file_cache
        assert resolved_after_publish["albums"] is partial_albums
        assert resolved_after_publish["separate_release_keys"] is partial_release_keys
    finally:
        allow_remaining_stage.set()
        allow_scan_finish.set()
        worker.join(timeout=3.0)

    assert not worker.is_alive()
    assert worker_errors == []
    assert "active_scan_preview_state" not in library_state
    assert library_state["file_cache"] is partial_file_cache
    assert library_state["albums"] is partial_albums


def test_cancelled_current_scan_rejects_and_clears_its_preview(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    rejection_types = []
    library_state["scan_metadata_repair_required"] = True
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())

    def cancel_then_publish(**kwargs):
        preview = library_state["active_scan_preview_state"]
        assert preview["scan_generation"] == 1
        assert preview["publication_state"] is kwargs["publication_state"]
        assert set(preview["browse_snapshot"]) == {
            "file_cache",
            "albums",
            "separate_release_keys",
        }
        library_state["scan_in_progress"] = False
        try:
            kwargs["publish_partial_snapshot"]()
        except Exception as exc:
            rejection_types.append(type(exc))
            raise
        raise AssertionError("a cancelled scan must reject partial publication")

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=cancel_then_publish,
        refresh_relation_views=lambda **_kwargs: pytest.fail("cancelled scan published relations"),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert rejection_types == [scan_state.ScanCancelled]
    assert "active_scan_preview_state" not in library_state
    assert library_state["scan_metadata_repair_required"] is True
    assert library_state["scan_outcome"] == "cancelled"


def test_obsolete_scan_rejects_partial_publish_without_clearing_newer_generation_preview(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    rejection_types = []
    library_state["scan_metadata_repair_required"] = True
    newer_publication_state = {"file_cache": {"newer": {}}, "albums": []}
    newer_preview = {
        "scan_generation": 2,
        "publication_state": newer_publication_state,
        "browse_snapshot": {
            "file_cache": newer_publication_state["file_cache"],
            "albums": newer_publication_state["albums"],
            "separate_release_keys": set(),
        },
    }
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())

    def supersede_then_publish(**kwargs):
        assert library_state["active_scan_preview_state"]["publication_state"] is kwargs["publication_state"]
        library_state["scan_generation"] = 2
        library_state["active_scan_preview_state"] = newer_preview
        try:
            kwargs["publish_partial_snapshot"]()
        except Exception as exc:
            rejection_types.append(type(exc))
            raise
        raise AssertionError("an obsolete scan must reject partial publication")

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=supersede_then_publish,
        refresh_relation_views=lambda **_kwargs: pytest.fail("obsolete scan published relations"),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert rejection_types == [scan_state.ScanCancelled]
    assert library_state["active_scan_preview_state"] is newer_preview
    assert library_state["scan_metadata_repair_required"] is True


def test_failed_relation_publication_keeps_prior_live_scan_state(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    old_album = SimpleNamespace(key="artist::old album")
    old_file_cache = {"old": {"path": "old", "album": "Old Album"}}
    partial_album = SimpleNamespace(key="artist::partial album")
    partial_file_cache = {
        "partial": {"path": "partial", "album": "Partial Album"},
    }
    new_file_cache = {"new": {"path": "new", "album": "New Album"}}
    rebuilt_albums = [SimpleNamespace(key="artist::new album")]
    library_state.update({
        "file_cache": old_file_cache,
        "albums": [old_album],
        "last_scan": 10.0,
        "scan_metadata_repair_required": True,
        "separate_release_keys": {"old-release"},
        "relation_views": {"artists": ["Old Artist"]},
        "scan_in_progress": True,
        "scan_mode": "background",
    })
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: {"new-release"})
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda _file_cache, _separate_keys: rebuilt_albums,
    )
    failed_history_events = []

    def capture_log_event(_config, _logger, action, **fields):
        if action == "Library indexing failed":
            failed_history_events.append({
                "last_error_when_recorded": library_state.get("last_error"),
                "action": action,
                **fields,
            })

    monkeypatch.setattr(scan_state, "log_app_event", capture_log_event)

    def reject_publication(
        *,
        final_scan_publication=False,
        expected_scan_generation=None,
        publication_state=None,
    ):
        assert final_scan_publication is True
        assert expected_scan_generation == 1
        assert library_state["file_cache"] is old_file_cache
        assert library_state["albums"] == [old_album]
        assert library_state["last_scan"] == 10.0
        assert publication_state["file_cache"] is new_file_cache
        assert publication_state["albums"] is rebuilt_albums
        assert publication_state["last_scan"] == 55.0
        preview = library_state["active_scan_preview_state"]
        assert preview["scan_generation"] == 1
        assert preview["publication_state"] is publication_state
        assert preview["browse_snapshot"] == {
            "file_cache": new_file_cache,
            "albums": rebuilt_albums,
            "separate_release_keys": {"new-release"},
        }
        raise RuntimeError("database publication failed")

    def scan_with_partial_publication(**kwargs):
        publication_state = kwargs["publication_state"]
        preview = library_state["active_scan_preview_state"]
        assert preview["scan_generation"] == 1
        assert preview["publication_state"] is publication_state
        initial_browse_snapshot = preview["browse_snapshot"]
        publication_state.update({
            "file_cache": partial_file_cache,
            "albums": [partial_album],
        })
        kwargs["publish_partial_snapshot"]()
        assert preview["browse_snapshot"] is not initial_browse_snapshot
        assert preview["browse_snapshot"]["file_cache"] is partial_file_cache
        assert preview["browse_snapshot"]["albums"] == [partial_album]
        assert library_state["file_cache"] is old_file_cache
        assert library_state["albums"] == [old_album]
        return new_file_cache, 55.0

    with pytest.raises(RuntimeError, match="database publication failed"):
        scan_state.refresh_library_state(
            library_state,
            config=runtime_config,
            logger=runtime_logger,
            force=True,
            cache_lock=scan_state.Lock(),
            scan_music_incremental=scan_with_partial_publication,
            refresh_relation_views=reject_publication,
            start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
            start_background_cover_refresh=lambda **_: None,
        )

    assert library_state["file_cache"] is old_file_cache
    assert library_state["albums"] == [old_album]
    assert library_state["last_scan"] == 10.0
    assert library_state["separate_release_keys"] == {"old-release"}
    assert library_state["last_error"] == "database publication failed"
    assert failed_history_events == [{
        "last_error_when_recorded": None,
        "action": "Library indexing failed",
        "level": "error",
        "history": True,
        "id": "library-status-error:1",
        "error": "database publication failed",
        "scan_generation": 1,
        "scan_phase": "finalizing",
        "scan_outcome": "failed",
        "history_scope": None,
    }]
    assert library_state["scan_in_progress"] is False
    assert "active_scan_preview_state" not in library_state
    assert library_state["scan_metadata_repair_required"] is True


def test_post_commit_logging_rejects_cancellation_until_scan_finally_completes(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    cache_lock = scan_state.Lock()
    cancellation_results = []
    completed_event_state = []
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
    })
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(state_module, "_CACHE_LOCK", cache_lock)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda _file_cache, _separate_keys: [SimpleNamespace(key="artist::new album")],
    )

    def mark_publication_committed(
        *,
        final_scan_publication=False,
        expected_scan_generation=None,
        publication_state=None,
    ):
        assert final_scan_publication is True
        assert expected_scan_generation == 1
        library_state["scan_committed_generation"] = expected_scan_generation

    def capture_log_event(_config, _logger, message, **_kwargs):
        if message != "Library indexing completed":
            return
        completed_event_state.append({
            "scan_generation": library_state["scan_generation"],
            "scan_in_progress": library_state["scan_in_progress"],
            "scan_committed_generation": library_state.get("scan_committed_generation"),
        })
        cancellation_results.append(
            state_module.cancel_background_refresh_for_state(library_state)
        )

    monkeypatch.setattr(scan_state, "log_app_event", capture_log_event)

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=cache_lock,
        scan_music_incremental=lambda **_kwargs: (
            {"new": {"path": "new", "album": "New Album"}},
            55.0,
        ),
        refresh_relation_views=mark_publication_committed,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert cancellation_results == [False]
    assert completed_event_state == [{
        "scan_generation": 1,
        "scan_in_progress": True,
        "scan_committed_generation": 1,
    }]
    assert library_state["scan_generation"] == 1
    assert library_state["scan_in_progress"] is False
    assert "scan_committed_generation" not in library_state


def test_obsolete_scan_exception_does_not_overwrite_newer_generation_error(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "last_error": None,
        "relation_views": {"artists": []},
    })
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())

    def fail_after_new_generation_starts(**_kwargs):
        library_state["scan_generation"] = 2
        library_state["last_error"] = "newer scan failed"
        raise RuntimeError("obsolete scan failed")

    with pytest.raises(RuntimeError, match="obsolete scan failed"):
        scan_state.refresh_library_state(
            library_state,
            config=runtime_config,
            logger=runtime_logger,
            force=True,
            cache_lock=scan_state.Lock(),
            scan_music_incremental=fail_after_new_generation_starts,
            refresh_relation_views=lambda **_kwargs: None,
            start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
            start_background_cover_refresh=lambda **_: None,
        )

    assert library_state["scan_generation"] == 2
    assert library_state["last_error"] == "newer scan failed"


def test_obsolete_scan_skips_disk_relation_repair_and_incremental_scan(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    relation_calls = []
    scan_calls = []
    disk_file_cache = {"cached": {"path": "cached", "album": "Cached Album"}}
    _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache=disk_file_cache,
            last_scan=10.0,
            relation_views={},
            root_identity=library_root_cache_identity(runtime_config),
        ),
    )
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
    })
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())

    def supersede_generation_while_rebuilding(_file_cache, _separate_keys):
        library_state["scan_generation"] = 2
        return [SimpleNamespace(key="artist::cached album")]

    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        supersede_generation_while_rebuilding,
    )

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **kwargs: scan_calls.append(kwargs) or ({}, 0.0),
        refresh_relation_views=lambda **kwargs: relation_calls.append(kwargs),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert library_state["scan_generation"] == 2
    assert relation_calls == []
    assert scan_calls == []


@pytest.mark.parametrize(
    "scan_result",
    [
        pytest.param(RuntimeError("scan failed"), id="failed"),
        pytest.param(scan_state.ScanCancelled(), id="cancelled"),
    ],
)
def test_unsuccessful_scan_never_publishes_rating_seed_intent(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
    scan_result,
):
    publication_intents = []
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
    })
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())

    def fail_scan(**_kwargs):
        raise scan_result

    with pytest.raises(RuntimeError, match="scan failed") if type(scan_result) is RuntimeError else nullcontext():
        scan_state.refresh_library_state(
            library_state,
            config=runtime_config,
            logger=runtime_logger,
            force=True,
            cache_lock=scan_state.Lock(),
            scan_music_incremental=fail_scan,
            refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None: (
                publication_intents.append(final_scan_publication)
            ),
            start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
            start_background_cover_refresh=lambda **_: None,
        )

    assert publication_intents == []


def test_full_scan_carries_inventory_revision_captured_before_filesystem_scan(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    observed: dict[str, object] = {}

    class RevisionAdapter(FakeScanCacheAdapter):
        def load_cover_mutation_revision(self):
            return 11

        def load_inventory_mutation_revision(self):
            observed["inventory_revision_loaded"] = True
            return 23

    _install_scan_cache_adapter(monkeypatch, RevisionAdapter())
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda _file_cache, _separate_keys: [SimpleNamespace(key="artist::album")],
    )
    library_state.update(
        {
            "file_cache": {},
            "albums": [],
            "last_scan": 0.0,
            "relation_views": {"artists": []},
        }
    )

    def scan(**_kwargs):
        assert observed.get("inventory_revision_loaded") is True
        return {"track": {"path": "track", "album": "Album"}}, 55.0

    def refresh(**kwargs):
        observed["refresh_kwargs"] = kwargs

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=scan,
        refresh_relation_views=refresh,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert observed["refresh_kwargs"]["expected_inventory_mutation_revision"] == 23


def test_superseded_full_scan_republishes_with_newer_published_files(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    # sandbox2 2026-11-05: a 4 h repair scan was discarded because watcher
    # publications bumped the inventory revision while it ran.
    revisions = iter([23, 24])
    attempts = []

    class RevisionAdapter(FakeScanCacheAdapter):
        def load_cover_mutation_revision(self):
            return 11

        def load_inventory_mutation_revision(self):
            return next(revisions)

        def load_inventory_published_since(self, since_epoch):
            assert since_epoch > 0
            return {
                # A watcher re-read the file after a later edit: adopted.
                "edited": {"path": "edited", "album": "Watcher Album", "mtime": 20.0, "metadata_schema_version": 6},
                # A whole-library save rewrote the stored v2 row (sandbox2
                # 2026-11-05): older than the scan's fresh read, never adopted.
                "kept": {"path": "kept", "album": "Stale Album", "mtime": 10.0, "metadata_schema_version": 2},
                # Same file, newer mtime but an older reader: never adopted.
                "reread": {"path": "reread", "album": "Old Reader", "mtime": 30.0, "metadata_schema_version": 5},
                # A file this scan never saw: adopted.
                "added": {"path": "added", "album": "Watcher Added", "mtime": 1.0, "metadata_schema_version": 6},
            }, {"deleted"}

    _install_scan_cache_adapter(monkeypatch, RevisionAdapter())
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda file_cache, _keys: [SimpleNamespace(key=f"albums-of-{len(file_cache)}")],
    )
    library_state.update({"file_cache": {}, "albums": [], "last_scan": 0.0, "relation_views": {"artists": []}})

    fresh = {"metadata_schema_version": 6, "mtime": 10.0}

    def scan(**_kwargs):
        return {
            "kept": {"path": "kept", "album": "Scan Album", **fresh},
            "edited": {"path": "edited", "album": "Old Album", **fresh},
            "reread": {"path": "reread", "album": "Scan Album", **fresh},
            "deleted": {"path": "deleted", "album": "Scan Album", **fresh},
        }, 55.0

    def refresh(**kwargs):
        attempts.append((kwargs["expected_inventory_mutation_revision"], dict(kwargs["publication_state"]["file_cache"])))
        if len(attempts) == 1:
            raise scan_state.ScanCacheInventorySuperseded("newer watcher publication")

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=scan,
        refresh_relation_views=refresh,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert [revision for revision, _cache in attempts] == [23, 24]
    assert attempts[1][1] == {
        "kept": {"path": "kept", "album": "Scan Album", **fresh},
        "edited": {"path": "edited", "album": "Watcher Album", "mtime": 20.0, "metadata_schema_version": 6},
        "reread": {"path": "reread", "album": "Scan Album", **fresh},
        "added": {"path": "added", "album": "Watcher Added", "mtime": 1.0, "metadata_schema_version": 6},
    }
    assert library_state["scan_outcome"] == "completed"
    assert library_state["albums"][0].key == "albums-of-4"


def _songs_of_one_file_time(**albums):
    return {path: {"path": path, "album": album, "mtime": 100.0, "size": 20, "metadata_schema_version": 6}
            for path, album in albums.items()}


def test_a_save_during_the_scans_load_stays_in_the_live_library_at_equal_file_times():
    at_start = _songs_of_one_file_time(saved="Old", untouched="Old", reloaded="Old")
    live = {**at_start, **_songs_of_one_file_time(saved="New", reloaded="Old")}
    loaded = _songs_of_one_file_time(saved="Old", untouched="Old", reloaded="Old")

    assert scan_state._entries_saved_since(live, at_start, loaded) == {"saved": live["saved"]}


def test_a_catch_up_keeps_a_tag_saved_since_its_reading_at_equal_file_times():
    from music_app.services.targeted_library_reconciliation import _without_later_publications

    stored = _songs_of_one_file_time(saved="Old", wrong="Wrong", reread="Before")
    latest = _songs_of_one_file_time(saved="New", wrong="Wrong", reread="Old")
    read = _songs_of_one_file_time(saved="Old", wrong="Old", reread="Old")

    # A record nobody changed since is repaired; one that already holds this reading is written as before.
    assert _without_later_publications(read, stored, latest) == {path: read[path] for path in ("wrong", "reread")}


@pytest.mark.parametrize("loaded_by_the_scan", [True, False], ids=["loaded-by-the-scan", "already-in-memory"])
def test_a_save_into_the_live_library_wins_over_the_scan_at_equal_file_times(
    runtime_config, runtime_logger, library_state, monkeypatch, loaded_by_the_scan,
):
    """A save replaces entries inside the live library, which a scan that loaded it shares: the scan must still know
    the tags it began with."""
    from music_app.services.library_album_index import merge_file_cache_entries

    started = {"path": "song", "album": "Old", "mtime": 100.0, "size": 20, "metadata_schema_version": 6}
    saved = {**started, "album": "New"}
    published = []

    class SavingAdapter(FakeScanCacheAdapter):
        def load_cover_mutation_revision(self):
            return 11

        def load_inventory_mutation_revision(self):
            return 23

        def load_inventory_published_since(self, _since_epoch):
            return {"song": dict(saved)}, set()

        def persist_targeted_inventory_mutation(self, *, rebase_under_lock, **_options):
            published.append(rebase_under_lock({"song": dict(saved)}))
            return {"inventory_mutation_revision": 24}

    adapter = SavingAdapter(file_cache={"song": started}, last_scan=1.0, relation_views={"artists": [{"name": "A"}]})
    _install_scan_cache_adapter(monkeypatch, adapter)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda _cache, _keys: [])
    library_state.update({
        "file_cache": {} if loaded_by_the_scan else {"song": dict(started)}, "albums": [], "last_scan": 1.0,
        "relation_views": {"artists": [{"name": "A"}]},
    })
    attempts = []

    def scan(**options):
        read = dict(started)
        merge_file_cache_entries(library_state, {"song": dict(saved)})
        options["on_entries_ready"]("root", {"folder": {"song": read}}, True, frozenset({"song"}))
        return {"song": read}, 55.0

    def refresh(**options):
        attempts.append(options["publication_state"]["file_cache"]["song"]["album"])
        if len(attempts) == 1:
            raise scan_state.ScanCacheInventorySuperseded("a tag edit was saved")

    scan_state.refresh_library_state(
        library_state, config=runtime_config, logger=runtime_logger, force=True, cache_lock=scan_state.Lock(),
        scan_music_incremental=scan, refresh_relation_views=refresh,
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert published == [{}], "the batch put the scan's older tags back"
    assert attempts == ["Old", "New"], "the final publication did not take the saved tags"


def test_stale_scan_generation_does_not_publish_rating_seed_intent(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    publication_intents = []
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
    })
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda _file_cache, _separate_keys: [SimpleNamespace(key="artist::stale album")],
    )

    def finish_after_generation_changes(**_kwargs):
        library_state["scan_generation"] = int(library_state["scan_generation"]) + 1
        return {"track": {"path": "track", "album": "Stale Album"}}, 55.0

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=True,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=finish_after_generation_changes,
        refresh_relation_views=lambda *, final_scan_publication=False: (
            publication_intents.append(final_scan_publication)
        ),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert publication_intents == []


def test_fresh_snapshot_hydration_rebuilds_relations_without_rating_seed_intent(
    runtime_config,
    runtime_logger,
    library_state,
    monkeypatch,
):
    publication_intents = []
    _install_scan_cache_adapter(
        monkeypatch,
        FakeScanCacheAdapter(
            file_cache={"track": {"path": "track", "album": "Cached Album"}},
            last_scan=scan_state.time.time(),
            relation_views={},
            root_identity=library_root_cache_identity(runtime_config),
        ),
    )
    library_state.update({
        "file_cache": {},
        "albums": [],
        "last_scan": 0.0,
        "relation_views": {"artists": []},
    })
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(
        scan_state,
        "build_albums_from_file_cache",
        lambda _file_cache, _separate_keys: [SimpleNamespace(key="artist::cached album")],
    )

    scan_state.refresh_library_state(
        library_state,
        config=runtime_config,
        logger=runtime_logger,
        force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **_kwargs: pytest.fail("fresh hydration must not scan"),
        refresh_relation_views=lambda *, final_scan_publication=False, expected_scan_generation=None: (
            publication_intents.append(final_scan_publication)
        ),
        start_manual_cover_refresh=lambda *, force_search=False: {"started": True},
        start_background_cover_refresh=lambda **_: None,
    )

    assert publication_intents == [False]



@pytest.mark.parametrize("failure_stage", ["scan", "relation"])
@pytest.mark.parametrize("superseded", [False, True], ids=["current", "superseded"])
def test_scan_future_propagates_failure_without_overwriting_newer_state(
    runtime_config, runtime_logger, library_state, monkeypatch, failure_stage, superseded,
):
    failure = RuntimeError("scan operation persistence failed")
    followups = []
    newer_state = {}
    library_state.update(file_cache={}, albums=[], last_scan=0.0, scan_generation=0)
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda *_args: [])
    monkeypatch.setattr(scan_state, "log_app_event", lambda *_args, **_kwargs: None)

    def fail():
        if superseded:
            library_state.update(
                scan_generation=2, scan_in_progress=True, scan_phase="discovering",
                scan_mode="manual_full_rescan", scan_outcome="running",
                scan_current_path="Newer/Album", last_error="newer status",
                scan_committed_generation=2,
                active_scan_preview_state={"scan_generation": 2, "publication_state": {}},
            )
            newer_state.update(library_state)
        raise failure

    def scan(**_kwargs):
        if failure_stage == "scan":
            fail()
        return {}, 55.0

    def publish(**_kwargs):
        assert failure_stage == "relation"
        fail()

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            scan_state.refresh_library_state, library_state,
            config=runtime_config, logger=runtime_logger, force=True,
            cache_lock=scan_state.Lock(), scan_music_incremental=scan,
            refresh_relation_views=publish,
            start_manual_cover_refresh=lambda **_kwargs: followups.append("manual"),
            start_background_cover_refresh=lambda **_: followups.append("background"),
            queue_mbid_assertion_follow_up=lambda *_args, **_kwargs: followups.append("mbid"),
        )
        with pytest.raises(RuntimeError, match="scan operation persistence failed") as caught:
            future.result(timeout=5)
    assert caught.value is failure
    assert future.exception() is failure
    # Only the cover lookup that starts with the scan; nothing after a failed save.
    assert followups == ["background"]
    if superseded:
        assert library_state == newer_state
        assert library_state["active_scan_preview_state"] is newer_state["active_scan_preview_state"]
    else:
        assert library_state["last_error"] == str(failure)
        assert library_state["scan_outcome"] == "failed"
        assert library_state["scan_in_progress"] is False
        assert library_state["scan_phase"] == "idle"
        assert library_state["scan_mode"] == "idle"
        assert library_state["scan_current_path"] == ""
        assert "active_scan_preview_state" not in library_state
        assert "scan_committed_generation" not in library_state


@pytest.mark.parametrize("cancellation", [scan_state.ScanCancelled, scan_state.ScanCachePublicationSuperseded])
def test_scan_future_cancellation_remains_normal(
    runtime_config, runtime_logger, library_state, monkeypatch, cancellation,
):
    followups = []
    library_state.update(file_cache={}, albums=[], last_scan=0.0)
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    events = []
    monkeypatch.setattr(scan_state, "log_app_event", lambda _cfg, _logger, action, **fields: events.append((action, fields)))

    def cancel(**_kwargs):
        raise cancellation("cancelled")

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            scan_state.refresh_library_state, library_state,
            config=runtime_config, logger=runtime_logger, force=True,
            cache_lock=scan_state.Lock(), scan_music_incremental=cancel,
            refresh_relation_views=lambda **_kwargs: followups.append("relations"),
            start_manual_cover_refresh=lambda **_kwargs: followups.append("manual"),
            start_background_cover_refresh=lambda **_: followups.append("background"),
            queue_mbid_assertion_follow_up=lambda *_args, **_kwargs: followups.append("mbid"),
        )
        assert future.result(timeout=5) is None
    assert future.exception() is None
    # Only the cover lookup that starts with the scan; nothing after a failed save.
    assert followups == ["background"]
    assert ("Library indexing cancelled", {"level": "info", "reason": cancellation.__name__, "detail": "cancelled"}) in events
    assert library_state["scan_outcome"] == "cancelled"
    assert library_state["scan_in_progress"] is False
    assert "active_scan_preview_state" not in library_state


def test_scan_watcher_health_failure_remains_best_effort(
    runtime_config, runtime_logger, library_state, monkeypatch,
):
    followups = []
    library_state.update(file_cache={}, albums=[], last_scan=0.0, scan_mode="manual_full_rescan")
    _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda *_args: [])
    monkeypatch.setattr(scan_state, "log_app_event", lambda *_args, **_kwargs: None)

    def fail_health(**_kwargs):
        followups.append("health")
        raise RuntimeError("watcher health failed")

    def start_background_cover_refresh(**_):
        if not library_state.get("post_scan_cover_refresh_pending"):
            followups.append("background-with-scan")
            return
        followups.append("background")
        library_state["scan_generation"] += 1

    scan_state.refresh_library_state(
        library_state, config=runtime_config, logger=runtime_logger, force=True,
        cache_lock=scan_state.Lock(), scan_music_incremental=lambda **_kwargs: ({}, 55.0),
        refresh_relation_views=lambda **_kwargs: None,
        start_manual_cover_refresh=lambda **_kwargs: followups.append("manual"),
        start_background_cover_refresh=start_background_cover_refresh,
        finish_scan_cover_lookup=lambda _albums: followups.append("added covers"),
        queue_mbid_assertion_follow_up=lambda *_args, **_kwargs: followups.append("mbid"),
        recover_library_watch_health=fail_health,
    )
    # The cover lookup starts with the scan (owner, 2026-12-02); a scan that adds no album starts no other cover
    # work after its save: its end only hands the lookup no added albums (owner, 2026-12-04).
    assert followups == ["background-with-scan", "health", "added covers", "mbid"]
    assert library_state["scan_outcome"] == "completed"
    assert library_state["scan_in_progress"] is False
    assert library_state["post_scan_cover_refresh_pending"] is False
    assert library_state["last_error"] is None

@pytest.mark.parametrize("projection_ready", [False, True])
@pytest.mark.parametrize("from_disk", [False, True])
def test_cache_fresh_scan_repairs_explicitly_stale_populated_projection(
    runtime_config, runtime_logger, monkeypatch, projection_ready, from_disk,
):
    now = scan_state.time.time()
    files = {"track-1": {"album": "Album"}}
    views = {"artists": ["Artist"]}
    state = {"file_cache": {} if from_disk else files, "albums": [],
             "last_scan": 0.0 if from_disk else now, "relation_views": views,
             "relation_projection_ready": projection_ready, "scan_generation": 0,
             "scan_in_progress": True, "scan_mode": "background"}
    _install_scan_cache_adapter(monkeypatch, FakeScanCacheAdapter(
        file_cache=files, last_scan=now, relation_views=views,
    ))
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda *_args: [])
    calls = []
    def refresh(**kwargs):
        calls.append(kwargs)
        state["relation_projection_ready"] = True
    scan_state.refresh_library_state(
        state, config=runtime_config, logger=runtime_logger, force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **_kwargs: pytest.fail("fresh cache must not rescan media"),
        refresh_relation_views=refresh,
        start_manual_cover_refresh=lambda **_kwargs: None,
        start_background_cover_refresh=lambda **_: None,
    )
    assert len(calls) == (0 if projection_ready else 1)
    assert state["relation_projection_ready"] is True
    assert state["scan_outcome"] == "completed"


@pytest.mark.parametrize("from_disk", [False, True])
def test_cache_fresh_projection_repair_cannot_publish_after_new_scan(
    runtime_config, runtime_logger, monkeypatch, from_disk,
):
    now = scan_state.time.time()
    files = {"track-1": {"album": "Album"}}
    albums = [SimpleNamespace(key="album")]
    views = {"artists": ["Artist"]}
    state = {"file_cache": {} if from_disk else files, "albums": albums,
             "last_scan": 0.0 if from_disk else now, "relation_views": views,
             "relation_projection_ready": False, "scan_generation": 0,
             "scan_in_progress": True, "scan_mode": "background"}
    _install_scan_cache_adapter(monkeypatch, FakeScanCacheAdapter(
        file_cache=files, last_scan=now, relation_views=views,
    ))
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _cfg: set())
    monkeypatch.setattr(scan_state, "build_albums_from_file_cache", lambda *_args: albums)
    calls = []
    def refresh(**kwargs):
        assert kwargs == {"expected_scan_generation": 1}
        calls.append(kwargs)
        state.update(scan_generation=2, scan_in_progress=True, scan_outcome="running")
        raise scan_state.ScanCancelled("New scan superseded projection repair")
    scan_state.refresh_library_state(
        state, config=runtime_config, logger=runtime_logger, force=False,
        cache_lock=scan_state.Lock(),
        scan_music_incremental=lambda **_kwargs: pytest.fail("fresh cache must not rescan media"),
        refresh_relation_views=refresh,
        start_manual_cover_refresh=lambda **_kwargs: None,
        start_background_cover_refresh=lambda **_: None,
        queue_problematic_albums_prewarm=lambda: pytest.fail("superseded repair must stop"),
        queue_utility_rules_prewarm=lambda: pytest.fail("superseded repair must stop"),
    )
    assert len(calls) == 1
    assert state["scan_generation"] == 2
    assert state["scan_in_progress"] is True
    assert state["scan_outcome"] == "running"
    assert state["relation_projection_ready"] is False


def test_scan_publishes_under_the_roots_it_walked_when_they_change_midway(
    runtime_config, runtime_logger, library_state, tmp_path, monkeypatch,
):
    from music_app.services import gallery_projection_postgres

    walked = []
    published = []
    adapter = _install_scan_cache_adapter(monkeypatch)
    batches = []
    adapter.persist_targeted_inventory_mutation = lambda **options: batches.append(options) or {}
    walked_root = Path(runtime_config["MUSIC_DIR"]).resolve()
    walked_identity = library_root_cache_identity(runtime_config)
    new_root = (tmp_path / "moved-library").resolve()
    new_root.mkdir()

    def walk(_state, **options):
        walked.extend(options["roots"])
        save_library_root_settings(runtime_config, {
            "main_library_roots": [{"id": "main-library-root-1", "path": str(new_root), "layout_mode": "artist"}],
        })
        assert state_module.queue_root_change_scan_for_state(
            library_state, runtime_config, runtime_logger, library_root_cache_identity(runtime_config),
        )
        options["on_entries_ready"]("main-library-root-1", {"Album": {"track.mp3": {}}}, False, frozenset({"track.mp3"}))
        return {}, 55.0

    def publish(_config, _cache, root_identity, *_args, **_options):
        published.append(root_identity)
        return {"relation_views": {"artists": []}}

    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: adapter)
    monkeypatch.setattr(state_module, "scan_library_file_cache", walk)
    monkeypatch.setattr(state_module, "load_exception_overrides", lambda _config: {})
    monkeypatch.setattr(state_module, "resolve_media_host_history_scope", lambda _config: None)
    monkeypatch.setattr(state_module, "save_cache_to_disk_for_config", publish)
    monkeypatch.setattr(state_module, "_queue_problematic_albums_prewarm_for_state", lambda *_args: None)
    monkeypatch.setattr(state_module, "_queue_utility_rules_prewarm_for_state", lambda *_args: None)
    monkeypatch.setattr(gallery_projection_postgres, "ensure_gallery_projection_ready", lambda _config: None)
    monkeypatch.setattr(scan_state, "resolve_media_host_history_scope", lambda _config: None)
    monkeypatch.setattr(scan_state, "load_separate_release_keys", lambda _config: set())
    monkeypatch.setattr(scan_state, "log_app_event", lambda *_args, **_options: None)
    library_state["scan_in_progress"] = True

    state_module.refresh_library_for_state(library_state, runtime_config, runtime_logger, force=True)

    assert walked == [walked_root]
    assert library_root_cache_identity(runtime_config) != walked_identity
    assert published == [walked_identity], "old-root results must never look current under the new roots"
    assert batches == [], "no batch of the old roots is published once the roots changed"


@pytest.mark.parametrize("ended", ["completed", "failed", "cancelled"])
def test_roots_changed_during_a_scan_start_one_scan_when_it_ends(
    runtime_config, runtime_logger, library_state, monkeypatch, ended,
):
    marked = []
    submitted = []
    adapter = _install_scan_cache_adapter(monkeypatch)
    adapter.mark_root_change_pending = marked.append
    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: adapter)
    monkeypatch.setattr(state_module, "_SCAN_EXECUTOR", SimpleNamespace(submit=lambda *args: submitted.append(args)))
    library_state["scan_in_progress"] = True
    for identity in ("roots-second", "roots-third"):
        assert state_module.queue_root_change_scan_for_state(library_state, runtime_config, runtime_logger, identity)
    assert marked == ["roots-second", "roots-third"]
    assert submitted == []

    def end_scan(state, *_args, **_options):
        state.update(scan_in_progress=False, scan_outcome=ended)
        if ended == "failed":
            raise RuntimeError("scan failed")

    monkeypatch.setattr(state_module, "refresh_library_for_state", end_scan)
    with pytest.raises(RuntimeError, match="scan failed") if ended == "failed" else nullcontext():
        state_module._refresh_library_worker(library_state, runtime_config, runtime_logger, False)

    assert len(submitted) == 1, "two root changes coalesce into one scan"
    assert submitted[0][-1] is True, "the queued scan is forced"
    assert library_state["scan_mode"] == "library_settings_update"
    # Case 65 (6.5): the queued scan looks up covers only for the albums it adds, never the whole library.
    assert not library_state.get("pending_cover_refresh_after_scan")


def test_a_scan_that_already_published_the_queued_roots_starts_no_second_one(
    runtime_config, runtime_logger, library_state, monkeypatch,
):
    submitted = []
    adapter = _install_scan_cache_adapter(monkeypatch)
    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: adapter)
    monkeypatch.setattr(state_module, "_SCAN_EXECUTOR", SimpleNamespace(submit=lambda *args: submitted.append(args)))
    library_state["scan_in_progress"] = True
    assert state_module.queue_root_change_scan_for_state(library_state, runtime_config, runtime_logger, "roots-after")

    def end_scan(state, *_args, **_options):
        state.update(scan_in_progress=False, published_root_identity="roots-after")

    monkeypatch.setattr(state_module, "refresh_library_for_state", end_scan)
    state_module._refresh_library_worker(library_state, runtime_config, runtime_logger, False)

    assert submitted == []


@pytest.mark.parametrize(("flag", "expected_scans"), [(None, 0), ("current", 1), ("superseded", 0)])
def test_restarts_resume_only_a_queued_root_change_and_only_until_it_publishes(
    runtime_config, runtime_logger, monkeypatch, flag, expected_scans,
):
    import music_app

    current = library_root_cache_identity(runtime_config)
    saved = {"pending": current if flag == "current" else flag}
    adapter = _install_scan_cache_adapter(monkeypatch, FakeScanCacheAdapter(root_identity="roots-before"))
    adapter.load_pending_root_change = lambda: saved["pending"]
    monkeypatch.setattr(state_module, "select_scan_cache_adapter", lambda _config: adapter)
    monkeypatch.setattr(music_app, "_POSTGRES_RELATION_WARMUP_DELAY_SECONDS", 0)
    monkeypatch.delenv(state_module._STARTUP_METADATA_REPAIR_ENV, raising=False)
    runtime_config.pop(state_module._STARTUP_METADATA_REPAIR_ENV, None)
    scans = []

    def scan_and_publish(*_args, **options):
        scans.append(options)
        saved["pending"] = None

    for _restart in range(2):
        runtime = SimpleNamespace(config=runtime_config, logger=runtime_logger, library_state={})
        warmup = music_app._start_library_warmup(
            runtime, lambda _runtime: True, lambda *_args, **_options: None, scan_and_publish,
            lambda _url: None, metadata_repair_required=state_module.file_metadata_repair_required_on_startup,
        )
        warmup._worker.join(5)
        assert not warmup._worker.is_alive()

    assert len(scans) == expected_scans
    assert all(options["force"] is True for options in scans)
