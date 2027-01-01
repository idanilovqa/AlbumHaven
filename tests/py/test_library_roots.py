from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from music_app.services import library_roots


def test_library_root_settings_uses_postgres_adapter_when_selected(tmp_path, monkeypatch):
    sentinel_path = tmp_path / "library_roots.json"
    sentinel_payload = '{"version": 1, "main_library_roots": []}'
    sentinel_path.write_text(sentinel_payload, encoding="utf-8")
    class FakePsycopg:
        def connect(self):
            raise AssertionError("availability should not open a database connection")

    monkeypatch.setattr("music_app.services.library_roots_postgres.psycopg", FakePsycopg())

    class FakePostgresStore:
        saved_payload = None

        def __init__(self, config):
            self.config = config

        def load_settings(self):
            return {
                "version": 1,
                "main_library_roots": [
                    {
                        "id": "pg-main",
                        "path": str((tmp_path / "Postgres Main").resolve(strict=False)),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
                "move_policy": {},
            }

        def save_settings(self, raw_payload):
            FakePostgresStore.saved_payload = raw_payload
            return {
                "version": 1,
                "main_library_roots": [
                    {
                        "id": "pg-main",
                        "path": str((tmp_path / "Postgres Main").resolve(strict=False)),
                        "layout_mode": "artist",
                    }
                ],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
                "move_policy": {},
            }

    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresStore,
    )
    config = {
        "MUSIC_DIR": tmp_path / "Music",
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }

    loaded = library_roots.load_library_root_settings(config)
    saved = library_roots.save_library_root_settings(
        config,
        {"main_library_roots": [{"id": "ignored", "path": str(tmp_path / "Ignored")}]},
    )

    assert loaded["main_library_roots"][0]["id"] == "pg-main"
    assert saved["main_library_roots"][0]["id"] == "pg-main"
    assert FakePostgresStore.saved_payload == {
        "main_library_roots": [{"id": "ignored", "path": str(tmp_path / "Ignored")}]
    }
    assert sentinel_path.read_text(encoding="utf-8") == sentinel_payload


def test_library_root_settings_raises_when_postgres_adapter_is_unavailable(tmp_path):
    config = {
        "MUSIC_DIR": tmp_path / "Music",
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }

    with pytest.raises(ValueError, match="Postgres runtime persistence adapter"):
        library_roots.load_library_root_settings(config)

    with pytest.raises(ValueError, match="Postgres runtime persistence adapter"):
        library_roots.save_library_root_settings(
            config,
            {"main_library_roots": [{"id": "main", "path": str(tmp_path / "Music")}]},
        )


def test_library_root_settings_rejects_non_postgres_selection_without_json_fallback(
    tmp_path,
    monkeypatch,
):
    def select_file_backend(seam_id, config):
        assert seam_id == "library_roots"
        return SimpleNamespace(effective_backend="file")

    monkeypatch.setattr(
        "music_app.services.persistence_selection.select_runtime_persistence_adapter",
        select_file_backend,
    )

    config = {
        "MUSIC_DIR": tmp_path / "Music",
    }

    with pytest.raises(ValueError, match="Postgres runtime persistence adapter"):
        library_roots.load_library_root_settings(config)

    with pytest.raises(ValueError, match="Postgres runtime persistence adapter"):
        library_roots.save_library_root_settings(
            config,
            {
                "main_library_roots": [{
                    "id": "main-1",
                    "path": str(tmp_path / "Music"),
                    "layout_mode": "artist",
                }],
            },
        )


def test_runtime_library_root_helpers_use_postgres_settings_without_reading_json(tmp_path, monkeypatch):
    postgres_root = (tmp_path / "Postgres Music").resolve()
    sentinel_path = tmp_path / "library_roots.json"
    sentinel_payload = '{"main_library_roots": [{"id": "legacy-main"}]}'
    sentinel_path.write_text(sentinel_payload, encoding="utf-8")
    load_count = 0

    class FakePostgresStore:
        def __init__(self, _config):
            pass

        def load_settings(self):
            nonlocal load_count
            load_count += 1
            return {
                "version": 1,
                "main_library_roots": [{
                    "id": "postgres-main",
                    "path": str(postgres_root),
                    "layout_mode": "artist",
                }],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
                "move_policy": {},
            }

    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresStore,
    )
    config = {
        "MUSIC_DIR": tmp_path / "Music",
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }

    roots = library_roots.get_library_roots(config)
    root_identity = library_roots.library_root_cache_identity(config)
    primary_root = library_roots.get_primary_music_root(config)

    assert roots == [{
        "id": "postgres-main",
        "path": str(postgres_root),
        "layout_mode": "artist",
        "category": "main_library_roots",
    }]
    assert primary_root == postgres_root
    assert isinstance(root_identity, str)
    assert len(root_identity) == 64
    assert load_count == 3
    assert sentinel_path.read_text(encoding="utf-8") == sentinel_payload


def test_configured_library_root_paths_snapshot_reuses_durable_settings_loaded_for_authorization(
    tmp_path,
    monkeypatch,
):
    postgres_root = (tmp_path / "Postgres Music").resolve()
    load_count = 0

    class FakePostgresStore:
        def __init__(self, _config):
            pass

        def load_settings(self):
            nonlocal load_count
            load_count += 1
            return {
                "version": 1,
                "main_library_roots": [{
                    "id": "postgres-main",
                    "path": str(postgres_root),
                    "layout_mode": "artist",
                }],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
                "move_policy": {},
            }

    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresStore,
    )
    config = {
        "MUSIC_DIR": tmp_path / "Music",
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }

    library_roots.load_library_root_settings(config)
    root_paths = library_roots.configured_library_root_paths_snapshot(config)

    assert root_paths == (postgres_root,)
    assert load_count == 1


def _blocking_roots_store(monkeypatch, read_root, saved_root):
    """A roots store whose reads wait for `release`, counting the reads in progress."""
    import threading

    state = SimpleNamespace(reading=0, most_reading=0, release=threading.Event(), entered=threading.Condition())

    def settings(root):
        return {"version": 1, "main_library_roots": [{"id": "main", "path": str(root)}],
                "hoarding_library_roots": [], "new_arrivals_roots": [], "move_policy": {}}

    class Store:
        def __init__(self, _config):
            pass

        def load_settings(self):
            with state.entered:
                state.reading += 1
                state.most_reading = max(state.most_reading, state.reading)
                state.entered.notify_all()
            assert state.release.wait(5), "the read was never released"
            with state.entered:
                state.reading -= 1
            return settings(read_root)

        def save_settings(self, _raw_payload):
            return settings(saved_root)

    monkeypatch.setattr("music_app.services.library_roots.PostgresLibraryRootSettingsStore", Store)
    return state


def _roots_config(tmp_path):
    return {"MUSIC_DIR": tmp_path / "Music", "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
            "PERSISTENCE_BACKENDS": {"library_roots": "postgres"}}


def test_a_roots_snapshot_miss_reads_outside_the_lock_so_readers_never_queue_behind_one_read(tmp_path, monkeypatch):
    """FTC-GALLERY-NAV-036: several cover workers missed the snapshot together and all waited behind one Postgres
    read held under the snapshot lock. Each now reads on its own, and all get the roots."""
    from concurrent.futures import ThreadPoolExecutor

    root = (tmp_path / "Music").resolve()
    state = _blocking_roots_store(monkeypatch, root, root)
    config = _roots_config(tmp_path)
    with ThreadPoolExecutor(max_workers=3) as executor:
        readers = [executor.submit(library_roots.configured_library_root_paths_snapshot, config) for _ in range(3)]
        with state.entered:
            all_reading = state.entered.wait_for(lambda: state.reading == 3, timeout=2)
        state.release.set()
        assert all_reading, f"readers queued behind one read: {state.most_reading} of 3 were reading at once"
        assert [reader.result(timeout=5) for reader in readers] == [(root,)] * 3
    assert config[library_roots._CONFIGURED_ROOT_PATHS_SNAPSHOT_KEY] == (root,)


def test_a_roots_save_during_a_snapshot_read_is_never_overwritten_by_that_read(tmp_path, monkeypatch):
    """A read that started before a save returns the saved roots and never publishes its older ones over them."""
    import threading

    read_root = (tmp_path / "Before").resolve()
    saved_root = (tmp_path / "Saved").resolve()
    state = _blocking_roots_store(monkeypatch, read_root, saved_root)
    config = _roots_config(tmp_path)
    result = []
    reader = threading.Thread(target=lambda: result.append(library_roots.configured_library_root_paths_snapshot(config)))
    reader.start()
    with state.entered:
        assert state.entered.wait_for(lambda: state.reading == 1, timeout=2)
    saver = threading.Thread(target=library_roots.save_library_root_settings,
                             args=(config, {"main_library_roots": [{"id": "main", "path": str(saved_root)}]}))
    saver.start()
    saver.join(2)
    saved_during_the_read = not saver.is_alive()
    state.release.set()
    saver.join(5)
    reader.join(5)
    assert saved_during_the_read, "the save waited for the read"
    assert result == [(saved_root,)], "the reader gets the roots the save published"
    assert library_roots.configured_library_root_paths_snapshot(config) == (saved_root,)


def test_a_scoped_roots_save_during_a_snapshot_read_leaves_the_snapshot_for_the_next_reader(tmp_path, monkeypatch):
    """A scoped save drops the shared snapshot; a read that started before it does not put its result back."""
    import threading

    root = (tmp_path / "Music").resolve()
    state = _blocking_roots_store(monkeypatch, root, root)
    monkeypatch.setattr("music_app.services.scoped_library_roots.save_scoped_roots", lambda *_args, **_kwargs: {})
    config = _roots_config(tmp_path)
    reader = threading.Thread(target=library_roots.configured_library_root_paths_snapshot, args=(config,))
    reader.start()
    with state.entered:
        assert state.entered.wait_for(lambda: state.reading == 1, timeout=2)
    library_roots.save_library_root_settings(config, {"main_library_roots": []}, library_id=7)
    state.release.set()
    reader.join(5)
    assert library_roots._CONFIGURED_ROOT_PATHS_SNAPSHOT_KEY not in config


def test_save_library_root_settings_refreshes_authorization_snapshot(tmp_path, monkeypatch):
    original_root = (tmp_path / "Original").resolve()
    saved_root = (tmp_path / "Saved").resolve()

    class FakePostgresStore:
        def __init__(self, _config):
            pass

        def load_settings(self):
            return {
                "version": 1,
                "main_library_roots": [{"id": "main", "path": str(original_root)}],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
                "move_policy": {},
            }

        def save_settings(self, _raw_payload):
            return {
                "version": 1,
                "main_library_roots": [{"id": "main", "path": str(saved_root)}],
                "hoarding_library_roots": [],
                "new_arrivals_roots": [],
                "move_policy": {},
            }

    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FakePostgresStore,
    )
    config = {
        "MUSIC_DIR": tmp_path / "Music",
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }

    library_roots.load_library_root_settings(config)
    library_roots.save_library_root_settings(
        config,
        {"main_library_roots": [{"id": "main", "path": str(saved_root)}]},
    )

    assert library_roots.configured_library_root_paths_snapshot(config) == (saved_root,)


@pytest.mark.parametrize(
    "helper",
    [
        library_roots.get_library_roots,
        library_roots.get_primary_music_root,
        library_roots.library_root_cache_identity,
    ],
)
def test_runtime_library_root_helpers_fail_loudly_when_postgres_selection_is_unavailable(
    helper,
    tmp_path,
):
    config = {
        "MUSIC_DIR": tmp_path / "Music",
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }

    with pytest.raises(ValueError, match="Postgres runtime persistence adapter"):
        helper(config)


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionError("library roots database unavailable"),
        ValueError("Invalid Postgres library root settings shape"),
    ],
    ids=["connection", "shape"],
)
def test_runtime_library_root_helpers_propagate_postgres_store_failures(
    failure,
    tmp_path,
    monkeypatch,
):
    class FailingPostgresStore:
        def __init__(self, _config):
            pass

        def load_settings(self):
            raise failure

    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        FailingPostgresStore,
    )
    config = {
        "MUSIC_DIR": tmp_path / "Music",
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }

    for helper in (
        library_roots.get_library_roots,
        library_roots.get_primary_music_root,
        library_roots.library_root_cache_identity,
    ):
        with pytest.raises(type(failure), match=str(failure)):
            helper(config)


def test_runtime_library_root_helpers_preserve_uninitialized_postgres_shape(tmp_path, monkeypatch):
    class EmptyPostgresStore:
        def __init__(self, _config):
            pass

        def load_settings(self):
            return library_roots.empty_library_root_settings()

    monkeypatch.setattr(
        "music_app.services.library_roots.PostgresLibraryRootSettingsStore",
        EmptyPostgresStore,
    )
    config = {
        "MUSIC_DIR": tmp_path / "must-not-become-a-root",
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }

    assert library_roots.get_library_roots(config) == []
    assert len(library_roots.library_root_cache_identity(config)) == 64
    with pytest.raises(ValueError, match="not initialized"):
        library_roots.get_primary_music_root(config)


def test_library_root_runtime_never_reads_legacy_json_settings():
    runtime_source = (
        Path(__file__).resolve().parents[2] / "music_app" / "services" / "library_roots.py"
    ).read_text(encoding="utf-8")

    assert "library_roots.json" not in runtime_source
    assert "library_roots_settings_path" not in runtime_source


def test_library_root_settings_normalizes_move_policy_path_references(tmp_path):
    main_root = tmp_path / "Main"
    hoard_root = tmp_path / "Hoard"

    settings = library_roots.normalize_library_root_settings(
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(main_root),
                "layout_mode": "artist",
            }],
            "hoarding_library_roots": [{
                "id": "hoard-1",
                "path": str(hoard_root),
            }],
            "move_policy": {
                "preferred_main_write_root": str(main_root),
                "move_new_arrivals_to": str(hoard_root),
            },
        },
        fallback_main_root=tmp_path / "Fallback",
    )

    assert settings["move_policy"] == {
        "preferred_main_write_root": "main-1",
        "move_new_arrivals_to": "hoard-1",
    }


@pytest.mark.parametrize(
    "secondary_keys",
    [
        ("hoarding_library_roots",),
        ("new_arrivals_roots",),
        ("hoarding_library_roots", "new_arrivals_roots"),
    ],
    ids=["hoard-only", "arrivals-only", "both-secondary-only"],
)
def test_persisted_library_root_normalizer_requires_a_main_root(tmp_path, secondary_keys):
    payload = {
        key: [{"id": f"{key}-1", "path": str(tmp_path / key)}]
        for key in secondary_keys
    }

    with pytest.raises(ValueError, match="At least one Main Library root"):
        library_roots.normalize_persisted_library_root_settings(payload)


def test_persisted_library_root_normalizer_accepts_an_explicit_main_root(tmp_path):
    normalized = library_roots.normalize_persisted_library_root_settings(
        {"main_library_roots": [{"id": "main", "path": str(tmp_path / "Main")}]}
    )

    assert normalized["main_library_roots"][0]["id"] == "main"


def test_saving_root_settings_resolves_paths_and_reading_them_never_resolves(tmp_path, monkeypatch):
    main_spelling = tmp_path / "Main" / ".." / "Main"
    hoard_spelling = tmp_path / "Hoard" / "." / ""
    main_root, hoard_root = (tmp_path / "Main").resolve(), (tmp_path / "Hoard").resolve()

    saved = library_roots.normalize_persisted_library_root_settings({
        "main_library_roots": [{"id": "main-1", "path": str(main_spelling)}],
        "hoarding_library_roots": [str(hoard_spelling)],
        "move_policy": {
            "preferred_main_write_root": "main-1",
            "move_new_arrivals_to": str(hoard_spelling),
        },
    })

    assert [root["path"] for root in saved["main_library_roots"]] == [str(main_root)]
    assert [root["path"] for root in saved["hoarding_library_roots"]] == [str(hoard_root)]
    assert saved["move_policy"] == {
        "preferred_main_write_root": "main-1",
        "move_new_arrivals_to": "hoarding_library_roots-1",
    }

    def no_filesystem(*_args, **_kwargs):
        raise AssertionError("reading stored root settings must not resolve paths")

    monkeypatch.setattr(Path, "resolve", no_filesystem)
    monkeypatch.setattr(library_roots.os.path, "realpath", no_filesystem)
    read = library_roots.read_persisted_library_root_settings(saved)
    assert read == saved
    assert library_roots._root_paths_from_settings(read) == (main_root, hoard_root)


def test_resolve_candidate_under_root_skips_permission_denied_paths(monkeypatch):
    root = Path(r"X:\SyntheticMusic")
    candidate = Path(r"X:\SyntheticMusic\Blocked\track.mp3")

    def fake_exists(self):
        raise PermissionError("access denied")

    monkeypatch.setattr(Path, "exists", fake_exists)

    resolved = library_roots._resolve_candidate_under_root(
        root=root,
        candidate=candidate,
        require_file=True,
        require_exists=True,
    )

    assert resolved is None


def test_resolve_candidate_under_root_skips_access_denied_oserror_paths(monkeypatch):
    root = Path(r"X:\SyntheticMusic")
    candidate = Path(r"X:\SyntheticMusic\Blocked\track.mp3")

    def fake_exists(self):
        raise OSError(5, "Access is denied")

    monkeypatch.setattr(Path, "exists", fake_exists)

    resolved = library_roots._resolve_candidate_under_root(
        root=root,
        candidate=candidate,
        require_file=True,
        require_exists=True,
    )

    assert resolved is None


def test_absolute_media_path_is_canonicalized_once_across_configured_roots(
    tmp_path,
    monkeypatch,
):
    first_root = (tmp_path / "First").resolve()
    selected_root = (tmp_path / "Selected").resolve()
    third_root = (tmp_path / "Third").resolve()
    candidate = selected_root / "Artist" / "Album" / "cover.jpg"
    candidate.parent.mkdir(parents=True)
    candidate.write_bytes(b"cover")
    original_resolve = Path.resolve
    candidate_resolves = []

    def counted_resolve(self, *args, **kwargs):
        if self == candidate:
            candidate_resolves.append(self)
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counted_resolve)

    resolved = library_roots.resolve_configured_media_path(
        {},
        str(candidate),
        configured_root_paths=(first_root, selected_root, third_root),
    )

    assert resolved == candidate
    assert candidate_resolves == [candidate]


def test_absolute_media_path_rejects_resolution_runtime_errors(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    candidate = root / "loop" / "cover.jpg"
    original_resolve = Path.resolve

    def failed_resolve(self, *args, **kwargs):
        if self == candidate:
            raise RuntimeError("symlink loop")
        return original_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", failed_resolve)

    assert library_roots.resolve_configured_media_path(
        {},
        str(candidate),
        configured_root_paths=(root,),
    ) is None


def test_library_data_corrections_default_to_display_only_and_reject_unknown_modes():
    payload = {"main_library_roots": [{"id": "main-1", "path": "/music/main"}]}
    assert library_roots.normalize_persisted_library_root_settings(payload)["metadata_corrections"] == "display_only"
    assert library_roots.normalize_persisted_library_root_settings(
        {**payload, "metadata_corrections": "write_tags"})["metadata_corrections"] == "write_tags"
    with pytest.raises(ValueError, match="Library Data Corrections"):
        library_roots.normalize_persisted_library_root_settings({**payload, "metadata_corrections": "always"})


def test_rare_lossless_formats_convert_to_flac_by_default_or_mp3_and_nothing_else():
    payload = {"main_library_roots": [{"id": "main-1", "path": "/music/main"}]}
    normalize = library_roots.normalize_persisted_library_root_settings
    assert library_roots.empty_library_root_settings()["rare_lossless_format"] == "flac"
    assert normalize(payload)["rare_lossless_format"] == "flac"
    assert normalize({**payload, "rare_lossless_format": "mp3"})["rare_lossless_format"] == "mp3"
    with pytest.raises(ValueError, match="Convert rare lossless formats to"):
        normalize({**payload, "rare_lossless_format": "wavpack"})

def test_certain_cover_problems_are_fixed_automatically_by_default_or_not_at_all_and_nothing_else():
    payload = {"main_library_roots": [{"id": "main-1", "path": "/music/main"}]}
    normalize = library_roots.normalize_persisted_library_root_settings
    assert library_roots.empty_library_root_settings()["cover_fixes"] == "automatic"
    assert normalize(payload)["cover_fixes"] == "automatic"
    assert normalize({**payload, "cover_fixes": "off"})["cover_fixes"] == "off"
    with pytest.raises(ValueError, match="Fix certain cover problems automatically"):
        normalize({**payload, "cover_fixes": "always"})


@pytest.mark.parametrize(("key", "mode"), [("metadata_corrections", "display_only"), ("metadata_corrections", "write_tags"),
                                         ("rare_lossless_format", "flac"), ("rare_lossless_format", "mp3"),
                                         ("cover_fixes", "automatic"), ("cover_fixes", "off")])
def test_library_data_corrections_mode_leaves_the_scan_cache_identity_unchanged(key, mode, tmp_path, monkeypatch):
    # Stored snapshots carry this hash; switching the mode must not invalidate them.
    roots = {"version": 1, "main_library_roots": [{"id": "main", "path": str(tmp_path), "layout_mode": "artist"}],
             "hoarding_library_roots": [], "new_arrivals_roots": [], "move_policy": {}}
    stored = {}

    class FakePostgresStore:
        def __init__(self, _config):
            pass

        def load_settings(self):
            return stored["settings"]

    monkeypatch.setattr("music_app.services.library_roots.PostgresLibraryRootSettingsStore", FakePostgresStore)
    config = {
        "MUSIC_DIR": tmp_path,
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }
    stored["settings"] = roots
    without_setting = library_roots.library_root_cache_identity(config)
    stored["settings"] = {**roots, key: mode}

    assert library_roots.library_root_cache_identity(config) == without_setting
    # A slot on an older build still hashes the setting and publishes that form;
    # browse slots must accept it or they find no snapshot and cannot start.
    import hashlib
    import json
    legacy = hashlib.sha256(json.dumps(library_roots.load_library_root_settings(config), sort_keys=True,
                                       separators=(",", ":")).encode("utf-8")).hexdigest()
    assert library_roots.library_root_cache_identities(config) == {without_setting, legacy}


def _count_root_settings_loads(monkeypatch, root: Path) -> list[object]:
    loads: list[object] = []
    settings = {
        "version": 1,
        "main_library_roots": [{"id": "main", "path": str(root.resolve()), "layout_mode": "artist"}],
        "hoarding_library_roots": [],
        "new_arrivals_roots": [],
        "move_policy": {},
    }
    monkeypatch.setattr(
        library_roots,
        "load_library_root_settings",
        lambda config, **_kwargs: loads.append(config) or settings,
    )
    return loads


def test_relative_parts_within_given_roots_does_not_reload_root_settings(tmp_path, monkeypatch):
    track = tmp_path / "Artist" / "Loose" / "Track.flac"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"")
    loads = _count_root_settings_loads(monkeypatch, tmp_path)

    parts = library_roots.relative_parts_within_roots(str(track), (tmp_path.resolve(),))

    assert parts == ("Artist", "Loose", "Track.flac")
    assert loads == []


def _pathlib_relative_parts_within_roots(raw_path, configured_root_paths):
    """The pathlib ``relative_to`` reading RootRelativeParts must reproduce exactly."""
    import re
    from pathlib import PurePosixPath, PureWindowsPath

    raw_path = str(raw_path or "").strip()
    if not raw_path:
        return None
    path_type = PureWindowsPath if re.match(r"^[A-Za-z]:[\\/]", raw_path) or "\\" in raw_path else PurePosixPath
    candidate = path_type(raw_path)
    for configured_root in configured_root_paths:
        try:
            relative = candidate.relative_to(path_type(str(configured_root)))
        except ValueError:
            continue
        if relative.parts and all(part not in {"", ".", ".."} for part in relative.parts):
            return tuple(relative.parts)
    return None


_ROOT_SNAPSHOTS = (
    (),
    ("C:/Music",),
    ("c:\\music\\",),  # another case and separator than the paths below
    ("C:/Music", "C:/Music/Hoard"),  # nested roots: the first holding root wins
    ("C:/Music/Hoard", "C:/Music"),
    ("C:/",),
    ("C:",),
    ("D:/Other", "\\\\Server\\Share\\Lib"),
    ("/srv/music", "/srv/music/new"),
    ("/",),
    ("relative/root", ""),
)
_PATHS = (
    "", "   ", "C:/Music/Artist/Track.flac", "c:\\MUSIC\\Artist\\Loose\\Track.mp3", "C:\\Music",
    "C:\\Music\\", "C:\\Musician\\Artist\\Track.mp3", "C:/Music/Hoard/Artist/Album/01.flac",
    "C:/music/hoard/a.mp3", "C:Music\\drive-relative.mp3", "C:/Music/./Artist/../Track.mp3",
    "C:/Music/Artist/X:odd.mp3", "\\\\server\\share\\lib\\Artist\\Track.mp3", "\\\\Server\\Share\\Lib",
    "D:/Other/Artist/Track.mp3", "/srv/music/Artist/Track.mp3", "/srv/Music/Artist/Track.mp3",
    "/srv/music/new/Artist/Album/Track.mp3", "/srv/music", "/srv/music/../x.mp3", "//srv/music/a.mp3",
    "relative/root/Artist/Track.mp3", "Artist/Track.mp3", "Track.mp3",
)


@pytest.mark.parametrize("roots", _ROOT_SNAPSHOTS)
def test_root_relative_parts_match_pathlib_relative_to(roots):
    """One RootRelativeParts per snapshot gives what pathlib's relative_to gives for every path: case-insensitive
    Windows roots, nested roots in either order, UNC, drive-relative, POSIX and unanchored paths."""
    configured = tuple(Path(root) for root in roots) + tuple(roots)  # Path and str forms, as callers pass them
    matcher = library_roots.RootRelativeParts(configured)

    for raw_path in _PATHS:
        expected = _pathlib_relative_parts_within_roots(raw_path, configured)
        assert matcher(raw_path) == expected, raw_path
        assert library_roots.relative_parts_within_roots(raw_path, configured) == expected, raw_path


@pytest.mark.parametrize("tracks", [20, 2_000])
def test_root_relative_parts_build_two_path_objects_per_track_at_most(monkeypatch, tracks):
    """Each root is parsed once per path flavour, and a track builds only its own path object (plus one only when
    a Windows part reads as a drive), however many tracks share the snapshot."""
    built = []

    class CountedWindowsPath(library_roots.PureWindowsPath):
        def __new__(cls, *args):
            built.append(args)
            return super().__new__(cls, *args)

    class CountedPosixPath(library_roots.PurePosixPath):
        def __new__(cls, *args):
            built.append(args)
            return super().__new__(cls, *args)

    monkeypatch.setattr(library_roots, "PureWindowsPath", CountedWindowsPath)
    monkeypatch.setattr(library_roots, "PurePosixPath", CountedPosixPath)
    roots = ("C:/Music/Hoard", "C:/Music", "/srv/music")
    matcher = library_roots.RootRelativeParts(roots)

    for index in range(tracks):
        assert matcher(f"C:/Music/Hoard/Artist {index}/Track.mp3") == (f"Artist {index}", "Track.mp3")
        assert matcher(f"/srv/music/Artist {index}/Track.mp3") == (f"Artist {index}", "Track.mp3")

    root_builds = [args for args in built if args and args[0] in roots]
    assert len(root_builds) == 2 * len(roots), "each root once per flavour"
    assert len(built) - len(root_builds) == 2 * tracks, "one path object per looked-up track"


def test_album_open_directories_load_root_settings_once_per_album(tmp_path, monkeypatch):
    album_dir = tmp_path / "Artist" / "Album"
    album_dir.mkdir(parents=True)
    tracks = []
    for number in range(1, 6):
        track = album_dir / f"{number:02d}.flac"
        track.write_bytes(b"")
        tracks.append({"path": str(track)})
    loads = _count_root_settings_loads(monkeypatch, tmp_path)

    directories = library_roots.resolve_album_open_directories({}, {"name": "Album", "tracks": tracks})

    assert directories == [album_dir.resolve()]
    assert len(loads) == 1


import re  # noqa: E402

# The folder line a dialog shows: the root's name and the path below it, never the disk path.

def test_a_folder_reads_as_its_roots_name_and_the_path_below_it():
    from music_app.services.library_roots import library_folder_line

    roots = [{"path": "C:\\Library", "category": "main_library_roots"},
             {"path": "E:\\Incoming", "category": "new_arrivals"}]
    kept = library_folder_line("C:\\Library\\Lena Sample\\Amber Coast", roots)
    other = library_folder_line("E:\\Incoming\\Amber Coast", roots)
    assert (kept, other) == ("Main Library\\Lena Sample\\Amber Coast", "New Arrivals\\Amber Coast"), (
        "two copies with the same folder name read the same")
    assert not any(re.search(r"[A-Za-z]:|^[\\/]", line) for line in (kept, other)), "a disk path reached the line"


def test_the_longest_root_holding_the_folder_names_it_and_a_folder_outside_every_root_its_own_name():
    from music_app.services.library_roots import library_folder_line

    roots = [{"path": "/srv/music", "category": "main_library_roots"},
             {"path": "/srv/music/hoard", "category": "hoarding_library_roots"}]
    assert library_folder_line("/srv/music/hoard/Band/Album", roots) == "Hoard/Band/Album"
    assert library_folder_line("/mnt/elsewhere/Album", roots) == "Album"
    assert library_folder_line("/srv/music", roots) == "music"
    assert library_folder_line("", roots) == ""
