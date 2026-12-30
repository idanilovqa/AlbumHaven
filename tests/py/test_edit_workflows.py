from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import pytest
from mutagen import MutagenError

from music_app.services import edit_workflows as edit_workflows_module
from music_app.services.edit_tag_timings import file_write_step
from music_app.services.edit_workflows import handle_edit_tags_request, handle_repair_album_request
from music_app.services.metadata import TagVerificationError
from music_app.services.scan_cache_persistence import (
    StructuralTagEditDestinationConflict,
)
from tests.py.made_up_song_files import use_made_up_song_files
from tests.py.runtime_testing import configure_test_app_paths


@pytest.fixture(autouse=True)
def _made_up_song_files(monkeypatch):
    use_made_up_song_files(monkeypatch)


@pytest.fixture
def config(tmp_path, monkeypatch):
    paths = configure_test_app_paths(tmp_path, monkeypatch)
    return {
        "DATA_DIR": paths["data_dir"],
        "MUSIC_DIR": paths["music_dir"],
        "TESTING": True,
    }


def _logger_stub():
    return SimpleNamespace(
        debug=lambda *args, **kwargs: None,
        info=lambda *args, **kwargs: None,
        warning=lambda *args, **kwargs: None,
        error=lambda *args, **kwargs: None,
        exception=lambda *args, **kwargs: None,
    )


def _refused_write(path, step):
    """A refused open as the writer reports it: mutagen wraps the OS error in its own without "from"."""
    try:
        try:
            with file_write_step(step):
                try:
                    raise PermissionError(13, "Permission denied", path)
                except OSError as error:
                    raise MutagenError(error)  # noqa: B904 - as mutagen does
        except MutagenError as error:
            raise RuntimeError(f"Could not save tags for {path}: {error}") from error
    except RuntimeError as error:
        return error


def test_edit_workflows_tests_do_not_use_flask_fixture_or_app_context():
    source = Path(__file__).read_text(encoding="utf-8")

    assert "tests.py." + "flask_fixtures" not in source
    assert "app." + "app_context(" not in source


def test_handle_repair_album_request_queues_explicit_config_logger_without_app(config):
    logger = _logger_stub()
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve())
    state_payload = {
        "file_cache": {
            track_path: {
                "path": track_path,
                "title": "Mojibake Song",
                "album": "Album",
                "album_artist": "Artist",
            },
        },
        "relation_views": {"alias_to_canonical": {}},
        "separate_release_keys": set(),
    }
    queued_payloads: list[dict[str, object]] = []

    payload = handle_repair_album_request(
        payload={
            "selected_rows": [f"{track_path}::title"],
            "ignored_rows": [],
            "separate_release_keys": [],
        },
        album={
            "name": "Album",
            "album_artist": "Artist",
            "tracks": [{"path": track_path}],
        },
        requested_track_paths={track_path},
        config=config,
        logger=logger,
        get_state=lambda: state_payload,
        create_save_task=lambda kind: f"task-{kind}",
        queue_finalize_save_task=lambda **kwargs: queued_payloads.append(dict(kwargs)),
        build_text_repairs_for_entry=lambda _entry: {"title": "Fixed Song"},
        build_artist_alias_repairs_for_entry=lambda _entry, _aliases: {},
        build_disc_marker_repairs_for_entry=lambda _entry: {},
        apply_repairs_worker=lambda raw_path, repairs: (raw_path, True, list(repairs)),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs, "path": str(path)},
        build_affected_album_dicts=lambda *args, **kwargs: [{"key": "album-1"}],
        find_problematic_album_by_track_paths=lambda track_paths: None,
        find_albums_by_track_paths=lambda track_paths: [{"key": "album-1"}],
        rebuild_affected_albums_in_state=lambda *args, **kwargs: None,
        load_ignored_repair_keys=lambda config: set(),
        save_ignored_repair_keys=lambda config, values: None,
        load_separate_release_keys=lambda config: set(),
        save_separate_release_keys=lambda config, values: None,
        append_log_history=lambda config, entry: None,
        log_app_event=lambda *args, **kwargs: None,
        structural_edit_fields={"title"},
        edit_write_workers=1,
    )

    assert payload["ok"] is True
    assert queued_payloads
    assert queued_payloads[0]["config"] is config
    assert queued_payloads[0]["logger"] is logger
    assert "app" not in queued_payloads[0]
    assert "app" not in queued_payloads[0]


def test_handle_repair_album_request_rejects_ignored_only_problem_exclusion(config):
    durable_album_key = "product artist::studio records"
    projected_album_key = f"{durable_album_key}::year::1988"
    selected_row_key = (
        f"{projected_album_key}::problem-album::undecoded-characters"
    )
    unselected_row_key = (
        f"{projected_album_key}::problem-album::missing-year"
    )
    track_paths = [
        "C:/Music/Product Artist/Studio Records/01.flac",
        "C:/Music/Product Artist/Studio Records/02.flac",
    ]
    album = {
        "key": projected_album_key,
        "name": "?",
        "album_artist": "Product Artist",
        "tracks": [{"path": path} for path in track_paths],
        "album_problem_rows": [
            {
                "row_key": selected_row_key,
                "album_key": durable_album_key,
                "reason": "Undecoded characters",
            },
            {
                "row_key": unselected_row_key,
                "album_key": durable_album_key,
                "reason": "Missing year",
            },
        ],
    }
    saved: list[tuple[set[str], dict[str, str]]] = []

    def save_ignored_repair_keys(
        _config,
        values,
        *,
        album_keys_by_repair_key=None,
    ):
        saved.append(
            (
                set(values),
                dict(album_keys_by_repair_key or {}),
            )
        )

    result = handle_repair_album_request(
        payload={
            "confirmed": True,
            "album": album,
            "selected_rows": [],
            "ignored_rows": [selected_row_key],
            "separate_release_keys": [],
        },
        album=album,
        requested_track_paths=set(track_paths),
        config=config,
        logger=_logger_stub(),
        get_state=lambda: {},
        create_save_task=lambda _kind: (_ for _ in ()).throw(
            AssertionError("album exclusion must not create a save task")
        ),
        queue_finalize_save_task=lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("album exclusion must not queue a finalizer")
        ),
        build_text_repairs_for_entry=lambda _entry: {},
        build_artist_alias_repairs_for_entry=lambda _entry, _aliases: {},
        build_disc_marker_repairs_for_entry=lambda _entry: {},
        apply_repairs_worker=lambda *_args: (_ for _ in ()).throw(
            AssertionError("album exclusion must not write media")
        ),
        update_cache_entry_after_repairs=lambda *_args: {},
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        find_problematic_album_by_track_paths=lambda _paths: None,
        find_albums_by_track_paths=lambda _paths: [],
        rebuild_affected_albums_in_state=lambda *_args, **_kwargs: None,
        load_ignored_repair_keys=lambda _config: {
            "existing::problem-file::missing-year",
            *(f"{path}::album" for path in track_paths),
        },
        save_ignored_repair_keys=save_ignored_repair_keys,
        load_separate_release_keys=lambda _config: set(),
        save_separate_release_keys=lambda _config, _values: None,
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields=set(),
        edit_write_workers=1,
    )

    response, status_code = result
    assert status_code == 400
    assert response["ok"] is False
    assert "exclusion" in str(response.get("error") or "").casefold()
    assert saved == []


def test_separate_release_only_repair_path_still_succeeds_and_invalidates_projection(config, monkeypatch):
    from music_app.services import ignored_repairs as ignored_repairs_module
    from music_app.services import library_browse_postgres as library_browse_postgres_module
    from music_app.services import separate_releases as separate_releases_module

    database_url = "postgresql://album_haven_app@localhost/rule-only-repairs"
    config["ALBUM_HAVEN_APP_DATABASE_URL"] = database_url
    invalidations: list[dict[str, object]] = []
    saved_ignored: list[set[str]] = []
    saved_separate: list[set[str]] = []

    class FakeIgnoredAdapter:
        def __init__(self, _config):
            pass

        def save_ignored_repair_keys(self, values):
            saved_ignored.append(set(values))

    class FakeSeparateAdapter:
        def __init__(self, _config):
            pass

        def save_separate_release_keys(self, values):
            saved_separate.append(set(values))

    monkeypatch.setattr(ignored_repairs_module, "select_runtime_persistence_adapter", lambda *_args: None)
    monkeypatch.setattr(ignored_repairs_module, "RuleStatePostgresAdapter", FakeIgnoredAdapter)
    monkeypatch.setattr(separate_releases_module, "select_runtime_persistence_adapter", lambda *_args: None)
    monkeypatch.setattr(separate_releases_module, "RuleStatePostgresAdapter", FakeSeparateAdapter)
    monkeypatch.setattr(
        library_browse_postgres_module,
        "invalidate_postgres_utility_projection_cache",
        lambda **kwargs: invalidations.append(dict(kwargs)),
    )

    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve())
    state_payload = {
        "file_cache": {
            track_path: {
                "path": track_path,
                "title": "Song",
                "album": "Album",
                "album_artist": "Artist",
            },
        },
        "relation_views": {"alias_to_canonical": {}},
        "separate_release_keys": set(),
    }

    def run(payload):
        return handle_repair_album_request(
            payload=payload,
            album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": track_path}]},
            requested_track_paths={track_path},
            config=config,
            logger=_logger_stub(),
            get_state=lambda: state_payload,
            create_save_task=lambda _kind: (_ for _ in ()).throw(AssertionError("no save task expected")),
            queue_finalize_save_task=lambda **_kwargs: (_ for _ in ()).throw(AssertionError("no finalizer expected")),
            build_text_repairs_for_entry=lambda _entry: {},
            build_artist_alias_repairs_for_entry=lambda _entry, _aliases: {},
            build_disc_marker_repairs_for_entry=lambda _entry: {},
            apply_repairs_worker=lambda *_args: (_ for _ in ()).throw(AssertionError("no file write expected")),
            update_cache_entry_after_repairs=lambda *_args: {},
            build_affected_album_dicts=lambda *_args, **_kwargs: [{"key": "album"}],
            find_problematic_album_by_track_paths=lambda _paths: None,
            find_albums_by_track_paths=lambda _paths: [{"key": "album"}],
            rebuild_affected_albums_in_state=lambda *_args, **_kwargs: None,
            load_ignored_repair_keys=lambda _config: set(),
            save_ignored_repair_keys=ignored_repairs_module.save_ignored_repair_keys,
            load_separate_release_keys=lambda _config: set(),
            save_separate_release_keys=separate_releases_module.save_separate_release_keys,
            append_log_history=lambda *_args, **_kwargs: None,
            log_app_event=lambda *_args, **_kwargs: None,
            structural_edit_fields={"title"},
            edit_write_workers=1,
        )

    no_selected_result = run({
        "selected_rows": [],
        "ignored_rows": [],
        "separate_release_keys": ["artist::album"],
    })
    zero_changed_result = run({
        "selected_rows": [f"{track_path}::title"],
        "ignored_rows": [],
        "separate_release_keys": ["artist::album::deluxe"],
    })

    nothing_repaired, status = run({
        "selected_rows": [f"{track_path}::title"], "ignored_rows": [], "separate_release_keys": [],
    })

    assert (status, nothing_repaired["ok"]) == (409, False) and nothing_repaired["error"]
    assert no_selected_result["ok"] is True
    assert no_selected_result["changed_count"] == 0
    assert zero_changed_result["ok"] is True
    assert zero_changed_result["changed_count"] == 0
    assert saved_ignored == []
    assert saved_separate == [
        {"artist::album"},
        {"artist::album", "artist::album::deluxe"},
    ]
    # Separate releases mark their albums for the Problematic Files index (0188); no cache is dropped.
    assert invalidations == []


def test_handle_edit_tags_request_exception_only_uses_override_and_queues_save(config):
    logger = _logger_stub()
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve())
    state_payload = {
        "file_cache": {
            track_path: {
                "path": track_path,
                "title": "Song",
                "exception_type": "",
            },
        },
        "separate_release_keys": set(),
    }
    saved_overrides: list[tuple[str, str]] = []
    queued_payloads: list[dict[str, object]] = []

    payload = handle_edit_tags_request(
        album={
            "name": "Test Album",
            "album_artist": "Test Artist",
            "tracks": [{"path": track_path}],
        },
        updates={track_path: {"exception_type": "Non-album rarity"}},
        requested_track_paths={track_path},
        config=config,
        logger=logger,
        get_state=lambda: state_payload,
        create_save_task=lambda kind: f"task-{kind}",
        queue_finalize_save_task=lambda **kwargs: queued_payloads.append(dict(kwargs)),
        apply_repairs_worker=lambda raw_path, repairs: (_ for _ in ()).throw(
            AssertionError("exception-only edits should not call the file repair worker")
        ),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs},
        build_affected_album_dicts=lambda *args, **kwargs: [{"key": "album-1"}],
        load_separate_release_keys=lambda config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda config, entry: None,
        log_app_event=lambda *args, **kwargs: None,
        structural_edit_fields={"exception_type"},
        edit_write_workers=1,
        save_track_exception_override=lambda config, raw_path, value: saved_overrides.append((str(raw_path), str(value)))
        or str(value),
    )

    assert payload["ok"] is True
    assert payload["changed_count"] == 1
    assert payload["requires_view_refresh"] is True
    assert payload["updated_album"] == {"key": "album-1"}
    assert payload["save_task_id"] == "task-edit-tags"
    assert payload["committed_values"] == {
        track_path: {"exception_type": "Non-album rarity"}
    }
    assert saved_overrides == [(track_path, "Non-album rarity")]
    assert queued_payloads and queued_payloads[0]["changed_paths"] == {track_path}
    assert queued_payloads[0]["config"] is config
    assert queued_payloads[0]["logger"] is logger


def test_custom_collection_requires_a_name_before_any_write(config):
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve())
    state_payload = {
        "file_cache": {
            track_path: {
                "path": track_path,
                "title": "Song",
                "exception_type": "",
                "custom_collection_name": "",
            },
        },
        "separate_release_keys": set(),
    }

    result = handle_edit_tags_request(
        album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": track_path}]},
        updates={track_path: {
            "exception_type": "Custom Collection",
            "custom_collection_name": "   ",
        }},
        requested_track_paths={track_path},
        config=config,
        logger=_logger_stub(),
        get_state=lambda: state_payload,
        create_save_task=lambda *_args: pytest.fail("invalid collection created save task"),
        queue_finalize_save_task=lambda **_kwargs: pytest.fail("invalid collection queued save"),
        apply_repairs_worker=lambda *_args: pytest.fail("invalid collection wrote media"),
        update_cache_entry_after_repairs=lambda *_args: pytest.fail("invalid collection updated cache"),
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"exception_type", "custom_collection_name"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: pytest.fail("invalid collection saved override"),
    )

    assert result == ({"ok": False, "error": "Custom Collection name is required."}, 400)


def test_handle_edit_tags_request_does_not_require_flask_context(config):
    logger = _logger_stub()
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve())
    state_payload = {
        "file_cache": {
            track_path: {
                "path": track_path,
                "title": "Song",
                "exception_type": "",
            },
        },
        "separate_release_keys": set(),
    }
    queued_payloads: list[dict[str, object]] = []

    payload = handle_edit_tags_request(
        album={
            "name": "Test Album",
            "album_artist": "Test Artist",
            "tracks": [{"path": track_path}],
        },
        updates={track_path: {"exception_type": "Live cut"}},
        requested_track_paths={track_path},
        config=config,
        logger=logger,
        get_state=lambda: state_payload,
        create_save_task=lambda kind: f"task-{kind}",
        queue_finalize_save_task=lambda **kwargs: queued_payloads.append(dict(kwargs)),
        apply_repairs_worker=lambda raw_path, repairs: (_ for _ in ()).throw(
            AssertionError("exception-only edits should not call the file repair worker")
        ),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs},
        build_affected_album_dicts=lambda *args, **kwargs: [{"key": "album-1"}],
        load_separate_release_keys=lambda config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda config, entry: None,
        log_app_event=lambda *args, **kwargs: None,
        structural_edit_fields={"exception_type"},
        edit_write_workers=1,
        save_track_exception_override=lambda config, raw_path, value: str(value),
    )

    assert payload["ok"] is True
    assert queued_payloads and queued_payloads[0]["config"] is config


def test_handle_edit_tags_request_writes_separate_disc_total_and_title(config):
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve())
    requested = {"disc_number": "2", "total_discs": "2", "disc_subtitle": "Bonus"}
    media_writes = []

    result = handle_edit_tags_request(
        album={
            "name": "Album",
            "album_artist": "Artist",
            "tracks": [{"path": track_path}],
        },
        updates={track_path: requested},
        requested_track_paths={track_path},
        config=config,
        logger=_logger_stub(),
        get_state=lambda: {
            "file_cache": {
                track_path: {
                    "path": track_path,
                    "album": "Album",
                    "album_artist": "Artist",
                    "disc_number": 1,
                    "total_discs": 1,
                    "disc_subtitle": "",
                }
            },
            "separate_release_keys": set(),
        },
        create_save_task=lambda _kind: "task-edit-tags",
        queue_finalize_save_task=lambda **_kwargs: None,
        apply_repairs_worker=lambda raw_path, repairs: (
            media_writes.append((raw_path, dict(repairs))) or (raw_path, True, list(repairs))
        ),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {
            **entry,
            **repairs,
            "path": str(path),
        },
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields=set(),
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: None,
    )

    assert result["ok"] is True
    assert media_writes == [(track_path, requested)]


def test_mixed_media_and_exception_failure_compensates_media_before_returning(
    config,
):
    track_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    )
    media_title = {track_path: "Old Title"}
    media_writes: list[dict[str, str]] = []
    queued_payloads: list[dict[str, object]] = []

    def apply_repairs(raw_path, repairs):
        normalized = dict(repairs)
        media_writes.append(normalized)
        media_title[raw_path] = normalized["title"]
        return raw_path, True, list(normalized)

    result = handle_edit_tags_request(
        album={
            "name": "Album",
            "album_artist": "Artist",
            "tracks": [{"path": track_path}],
        },
        updates={
            track_path: {
                "title": "New Title",
                "exception_type": "",
            }
        },
        requested_track_paths={track_path},
        config=config,
        logger=_logger_stub(),
        get_state=lambda: {
            "file_cache": {
                track_path: {
                    "path": track_path,
                    "title": "Old Title",
                    "album": "Album",
                    "album_artist": "Artist",
                    "exception_type": "Non-album rarity",
                }
            },
            "separate_release_keys": set(),
        },
        create_save_task=lambda _kind: "must-not-create",
        queue_finalize_save_task=lambda **kwargs: queued_payloads.append(dict(kwargs)),
        apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda path, entry, repairs: {
            **entry,
            **repairs,
            "path": str(path),
        },
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"exception_type"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: pytest.fail(
            "batch exception saver should be used"
        ),
        save_track_exception_overrides=lambda *_args: (_ for _ in ()).throw(
            RuntimeError("exception persistence failed")
        ),
    )

    payload, status_code = result
    assert status_code == 500
    assert payload["ok"] is False
    assert "exception persistence failed" in payload["error"]
    assert payload["edit_outcome"] == "failed_rolled_back"
    assert payload.get("failure_stage") != "media_write"
    assert media_title[track_path] == "Old Title"
    assert media_writes == [
        {"title": "New Title"},
        {"title": "Old Title"},
    ]
    assert queued_payloads == []


def test_album_rename_prevalidation_rejects_conflict_before_media_write(config):
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Old Album" / "song.mp3").resolve())
    state_payload = {
        "file_cache": {
            track_path: {
                "path": track_path,
                "album": "Old Album",
                "album_artist": "Artist",
                "title": "Song",
            }
        },
        "separate_release_keys": set(),
    }
    media_writes: list[str] = []

    result = handle_edit_tags_request(
        album={
            "name": "Old Album",
            "album_artist": "Artist",
            "tracks": [{"path": track_path}],
        },
        updates={track_path: {"album": "Existing Album"}},
        requested_track_paths={track_path},
        config=config,
        logger=_logger_stub(),
        get_state=lambda: state_payload,
        create_save_task=lambda _kind: "must-not-create",
        queue_finalize_save_task=lambda **_kwargs: None,
        apply_repairs_worker=lambda raw_path, repairs: media_writes.append(raw_path)
        or (raw_path, True, list(repairs)),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {
            **entry,
            **repairs,
            "path": str(path),
        },
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"album"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: "",
        prevalidate_structural_tag_edit=lambda **_kwargs: (_ for _ in ()).throw(
            StructuralTagEditDestinationConflict(
                "Structural tag persistence rejected the edit because the destination album already exists."
            )
        ),
    )

    payload, status_code = result
    expected_error = (
        "Structural tag persistence rejected the edit because the destination album "
        "already exists."
    )
    assert status_code == 409
    assert payload["ok"] is False
    assert payload["error"] == expected_error
    assert payload["log_entry"]["action"] == "Tag edit failed"
    assert payload["log_entry"]["artist"] == "Artist"
    assert payload["log_entry"]["album"] == "Old Album"
    assert payload["log_entry"]["file_count"] == 1
    assert payload["log_entry"]["files"] == [track_path]
    assert payload["log_entry"]["error"] == expected_error
    assert media_writes == []


def test_edit_of_a_track_without_a_current_file_row_is_refused_by_name_before_media_write(config):
    """The prevalidation's refusal for a track the library no longer holds reads as the request's own check
    does: 409, the code the failed-save alert shows the text for, the track by title and never by path, and no
    file written."""
    from music_app.services.scan_cache_persistence import StructuralTagEditTracksNotCurrent

    folder = config["MUSIC_DIR"] / "Artist" / "Old Album"
    kept_path, lost_path = (str((folder / name).resolve()) for name in ("kept.mp3", "lost.mp3"))
    entries = {path: {"path": path, "album": "Old Album", "album_artist": "Artist", "title": title}
               for path, title in ((kept_path, "Kept Song"), (lost_path, "Lost Song"))}
    media_writes: list[str] = []
    history: list[dict[str, object]] = []

    payload, status_code = handle_edit_tags_request(
        album={"name": "Old Album", "album_artist": "Artist",
               "tracks": [{"path": path, "title": entry["title"]} for path, entry in entries.items()]},
        updates={path: {"album": "New Album"} for path in entries},
        requested_track_paths=set(entries),
        config=config,
        logger=_logger_stub(),
        get_state=lambda: {"file_cache": entries, "separate_release_keys": set()},
        create_save_task=lambda _kind: "must-not-create",
        queue_finalize_save_task=lambda **_kwargs: None,
        apply_repairs_worker=lambda raw_path, repairs: media_writes.append(raw_path)
        or (raw_path, True, list(repairs)),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs, "path": str(path)},
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda _config, entry, **_kwargs: history.append(entry),
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"album"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: "",
        prevalidate_structural_tag_edit=lambda **_kwargs: (_ for _ in ()).throw(
            StructuralTagEditTracksNotCurrent([lost_path])),
    )

    expected_error = "These tracks are no longer in the library: Lost Song. Reload the album and try again."
    assert status_code == 409
    assert (payload["ok"], payload["code"], payload["error"]) == (False, "tracks_not_in_library", expected_error)
    assert "lost.mp3" not in payload["error"]
    assert payload["log_entry"]["action"] == "Tag edit failed"
    assert payload["log_entry"]["error"] == expected_error
    assert history == [payload["log_entry"]]
    assert media_writes == []


def test_album_rename_prevalidation_database_failure_is_server_error_before_media_write(
    config,
):
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Old Album" / "song.mp3").resolve())
    state_payload = {
        "file_cache": {
            track_path: {
                "path": track_path,
                "album": "Old Album",
                "album_artist": "Artist",
                "title": "Song",
            }
        },
        "separate_release_keys": set(),
    }
    media_writes: list[str] = []
    history_entries: list[dict[str, object]] = []
    app_events: list[tuple[tuple[object, ...], dict[str, object]]] = []

    result = handle_edit_tags_request(
        album={
            "name": "Old Album",
            "album_artist": "Artist",
            "tracks": [{"path": track_path}],
        },
        updates={track_path: {"album": "New Album"}},
        requested_track_paths={track_path},
        config=config,
        logger=_logger_stub(),
        get_state=lambda: state_payload,
        create_save_task=lambda _kind: "must-not-create",
        queue_finalize_save_task=lambda **_kwargs: None,
        apply_repairs_worker=lambda raw_path, repairs: media_writes.append(raw_path)
        or (raw_path, True, list(repairs)),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {
            **entry,
            **repairs,
            "path": str(path),
        },
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda _config, entry: history_entries.append(dict(entry)),
        log_app_event=lambda *args, **kwargs: app_events.append((args, kwargs)),
        structural_edit_fields={"album"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: "",
        prevalidate_structural_tag_edit=lambda **_kwargs: (_ for _ in ()).throw(
            PermissionError("database permission denied")
        ),
    )

    payload, status = result
    assert status == 500
    assert payload["ok"] is False
    assert payload["error"] == "database permission denied"
    failure_entry = payload["log_entry"]
    assert failure_entry["action"] == "Tag edit failed"
    assert failure_entry["artist"] == "Artist"
    assert failure_entry["album"] == "Old Album"
    assert failure_entry["files"] == [track_path]
    assert failure_entry["error"] == "database permission denied"
    assert history_entries == [failure_entry]
    assert len(app_events) == 1
    assert app_events[0][0][2] == "Tag edit failed"
    assert app_events[0][1]["level"] == "error"
    assert media_writes == []


def test_concurrent_album_rename_failure_compensates_every_successful_media_write(
    config,
):
    first_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Old Album" / "01 first.mp3").resolve()
    )
    second_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Old Album" / "02 second.mp3").resolve()
    )
    file_cache = {
        path: {
            "path": path,
            "album": "Old Album",
            "album_artist": "Artist",
            "title": title,
        }
        for path, title in ((first_path, "First"), (second_path, "Second"))
    }
    media_albums = {first_path: "Old Album", second_path: "Old Album"}
    first_write_completed = Event()
    queued_save_tasks: list[dict[str, object]] = []

    def apply_repairs(raw_path, repairs):
        destination = str(repairs.get("album") or "")
        if raw_path == second_path and destination == "New Album":
            assert first_write_completed.wait(timeout=1.0)
            raise RuntimeError("second write failed")
        media_albums[raw_path] = destination
        if raw_path == first_path and destination == "New Album":
            first_write_completed.set()
        return raw_path, True, list(repairs)

    result = handle_edit_tags_request(
        album={
            "name": "Old Album",
            "album_artist": "Artist",
            "tracks": [{"path": first_path}, {"path": second_path}],
        },
        updates={
            first_path: {"album": "New Album"},
            second_path: {"album": "New Album"},
        },
        requested_track_paths={first_path, second_path},
        config=config,
        logger=_logger_stub(),
        get_state=lambda: {
            "file_cache": file_cache,
            "separate_release_keys": set(),
        },
        create_save_task=lambda _kind: "must-not-create",
        queue_finalize_save_task=lambda **kwargs: queued_save_tasks.append(dict(kwargs)),
        apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda path, entry, repairs: {
            **entry,
            **repairs,
            "path": str(path),
        },
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"album"},
        edit_write_workers=2,
        save_track_exception_override=lambda *_args: "",
        prevalidate_structural_tag_edit=lambda **_kwargs: None,
    )

    payload, status_code = result
    expected_error = f"Failed to edit tags for {second_path}: second write failed"
    assert status_code == 500
    assert payload["ok"] is False
    assert payload["error"] == expected_error
    assert payload["log_entry"]["action"] == "Tag edit failed"
    assert payload["log_entry"]["file_count"] == 1
    assert payload["log_entry"]["files"] == [second_path]
    assert payload["log_entry"]["error"] == expected_error
    assert media_albums == {
        first_path: "Old Album",
        second_path: "Old Album",
    }
    assert queued_save_tasks == []


def test_partial_year_write_failure_compensates_with_precise_previous_release_date(
    config,
):
    first_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Album" / "01 first.mp3").resolve()
    )
    second_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Album" / "02 second.mp3").resolve()
    )
    previous_release_date = "2004-07-16"
    media_release_dates = {
        first_path: previous_release_date,
        second_path: previous_release_date,
    }
    media_writes: list[tuple[str, dict[str, str]]] = []

    def apply_repairs(raw_path, repairs):
        normalized_repairs = dict(repairs)
        media_writes.append((raw_path, normalized_repairs))
        if raw_path == second_path and normalized_repairs == {"year": "2014"}:
            raise RuntimeError("second year write failed")
        media_release_dates[raw_path] = normalized_repairs["year"]
        return raw_path, True, list(normalized_repairs)

    changed_files, skipped_files, failure = edit_workflows_module._run_edit_jobs(
        album={
            "name": "Album",
            "album_artist": "Artist",
            "tracks": [{"path": first_path}, {"path": second_path}],
        },
        repair_jobs=[
            (
                first_path,
                {
                    "path": first_path,
                    "year": 2004,
                    "release_date": previous_release_date,
                },
                {"year": "2014"},
            ),
            (
                second_path,
                {
                    "path": second_path,
                    "year": 2004,
                    "release_date": previous_release_date,
                },
                {"year": "2014"},
            ),
        ],
        config=config,
        logger=_logger_stub(),
        apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda *_args: {},
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        updated_file_cache={},
        action_name="Edit tags",
        failure_prefix="Failed to edit tags for",
        edit_write_workers=1,
    )

    assert changed_files == []
    assert skipped_files == []
    assert failure is not None
    assert failure["error"] == (
        f"Failed to edit tags for {second_path}: second year write failed"
    )
    assert media_writes == [
        (first_path, {"year": "2014"}),
        (second_path, {"year": "2014"}),
        (first_path, {"year": previous_release_date}),
    ]
    assert media_release_dates == {
        first_path: previous_release_date,
        second_path: previous_release_date,
    }


def test_year_that_does_not_verify_is_put_back_and_never_called_read_only(config):
    """2026-12-06, sandbox1: year 2000 -> 200 on MP3s saved "0200" and failed its read-back. The files kept
    "0200" and the page said "Read-only files"; the files are put back and the stage says what happened."""
    from music_app.services.metadata import TagVerificationError

    paths = [
        str((config["MUSIC_DIR"] / "Artist" / "Album" / name).resolve())
        for name in ("03 first.mp3", "04 second.mp3")
    ]
    media_years = dict.fromkeys(paths, "2000")
    media_writes: list[tuple[str, dict[str, str]]] = []

    def apply_repairs(raw_path, repairs):
        media_writes.append((raw_path, dict(repairs)))
        media_years[raw_path] = repairs["year"].zfill(4)
        if media_years[raw_path] != repairs["year"]:
            raise TagVerificationError(
                f"Tag verification failed for {raw_path}: year expected {repairs['year']!r}, "
                f"got {media_years[raw_path]!r}"
            )
        return raw_path, True, list(repairs)

    changed_files, _skipped, failure = edit_workflows_module._run_edit_jobs(
        album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": path} for path in paths]},
        repair_jobs=[(path, {"path": path, "year": 2000}, {"year": "200"}) for path in paths],
        config=config,
        logger=_logger_stub(),
        apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda *_args: {},
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        updated_file_cache={},
        action_name="Edit tags",
        failure_prefix="Failed to edit tags for",
        edit_write_workers=1,
    )

    assert changed_files == []
    assert failure["failure_stage"] == "media_verification"
    assert failure["edit_outcome"] == "failed_rolled_back"
    assert media_years == dict.fromkeys(paths, "2000")
    assert media_writes[2:] == [(path, {"year": "2000"}) for path in paths]


def test_file_that_cannot_be_written_keeps_the_read_only_stage(config):
    path = str((config["MUSIC_DIR"] / "Artist" / "Album" / "01 locked.mp3").resolve())
    media_writes: list[str] = []

    def apply_repairs(raw_path, repairs):
        media_writes.append(raw_path)
        raise _refused_write(raw_path, "save")

    _changed, _skipped, failure = edit_workflows_module._run_edit_jobs(
        album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": path}]},
        repair_jobs=[(path, {"path": path, "year": 2000}, {"year": "2001"})],
        config=config,
        logger=_logger_stub(),
        apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda *_args: {},
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        updated_file_cache={},
        action_name="Edit tags",
        failure_prefix="Failed to edit tags for",
        edit_write_workers=1,
    )

    assert failure["failure_stage"] == "media_write"
    assert failure["edit_outcome"] == "failed_rolled_back"
    # Windows does not say another program holds it, so there is one try; a file never written is not restored.
    assert media_writes == [path]


def _missing_file_error(path):
    return FileNotFoundError(2, "No such file or directory", path)


def _mutagen_missing_file_error(path):
    from mutagen import MutagenError

    try:
        raise _missing_file_error(path)
    except FileNotFoundError as error:
        try:
            raise MutagenError(error)
        except MutagenError as wrapped:
            error = RuntimeError(f"Could not save tags for {path}: {wrapped}")
            error.__cause__ = wrapped  # as metadata.py raises it: "from exc"
            return error


@pytest.mark.parametrize("missing_error", [_missing_file_error, _mutagen_missing_file_error], ids=["os", "mutagen"])
def test_a_missing_file_is_named_and_counted_and_never_called_read_only(config, missing_error):
    """EDIT-TAGS-MISSING-FILE (owner, 2026-12-07, sandbox1): one of three files was cut before Apply. The page
    said "Read-only files"; the save names the missing file by its name in Log History and counts it. A missing
    file is not a passing lock, so it is not retried. The batch rule (2026-08-13) still puts the others back."""
    album_dir = config["MUSIC_DIR"] / "Artist" / "Album"
    paths = [str((album_dir / name).resolve()) for name in ("01 kept.mp3", "02 cut.mp3", "03 kept.mp3")]
    media_years = dict.fromkeys(paths, "2000")
    media_writes: list[tuple[str, dict[str, str]]] = []
    history: list[dict] = []

    def apply_repairs(raw_path, repairs):
        media_writes.append((raw_path, dict(repairs)))
        if raw_path == paths[1]:
            raise missing_error(raw_path)
        media_years[raw_path] = repairs["year"]
        return raw_path, True, list(repairs)

    changed_files, _skipped, failure = edit_workflows_module._run_edit_jobs(
        album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": path} for path in paths]},
        repair_jobs=[(path, {"path": path, "year": 2000}, {"year": "2001"}) for path in paths],
        config=config,
        logger=_logger_stub(),
        apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda *_args: {},
        append_log_history=lambda _config, entry: history.append(entry),
        log_app_event=lambda *_args, **_kwargs: None,
        updated_file_cache={},
        action_name="Edit tags",
        failure_prefix="Failed to edit tags for",
        edit_write_workers=1,
    )

    assert changed_files == []
    assert failure["failure_stage"] == "media_missing"
    assert failure["failed_file_count"] == 1
    assert failure["edit_outcome"] == "failed_rolled_back"
    assert [write for write in media_writes if write[0] == paths[1]] == [(paths[1], {"year": "2001"})]
    assert media_years == dict.fromkeys(paths, "2000")
    assert history[0]["file_names"] == ["02 cut.mp3"]
    assert history[0]["failed_files"] == [{"name": "02 cut.mp3", "reason": "the file is missing"}]


def _three_track_edit(config, *, edits, failing_error, failing_index=(1,), put_back_fails=False, **overrides):
    """Three tracks of one album, edited with ``edits``; the files at ``failing_index`` fail with
    ``failing_error(path)``. Returns the handler's result and what it touched."""
    album_dir = config["MUSIC_DIR"] / "Artist" / "Album"
    paths = [str((album_dir / name).resolve()) for name in ("01 kept.mp3", "02 cut.mp3", "03 kept.mp3")]
    entries = {
        path: {
            "path": path, "title": f"Song {index}", "album": "Album", "album_artist": "Artist",
            "artist": "Artist", "genre": "Rock", "year": 2000,
        }
        for index, path in enumerate(paths, start=1)
    }
    media = {path: {"genre": "Rock", "year": "2000", "title": entries[path]["title"]} for path in paths}
    touched: dict[str, list] = {"writes": [], "history": [], "queued": [], "verified": [], "prepared": []}
    media_edits = {field: value for field, value in edits.items() if field not in {"exception_type", "custom_collection_name"}}

    def apply_repairs(raw_path, repairs):
        touched["writes"].append((raw_path, dict(repairs)))
        if raw_path in {paths[index] for index in failing_index} and (put_back_fails or media_edits.items() <= repairs.items()):
            error = failing_error(raw_path)
            if isinstance(error, TagVerificationError):
                media[raw_path].update(repairs)  # written, then read back wrong
            raise error
        media[raw_path].update(repairs)
        return raw_path, True, list(repairs)

    options = dict(
        album={"name": "Album", "album_artist": "Artist", "tracks": list(entries.values())},
        updates={path: dict(edits) for path in paths},
        requested_track_paths=set(paths),
        config=config,
        logger=_logger_stub(),
        get_state=lambda: {"file_cache": dict(entries), "separate_release_keys": set()},
        create_save_task=lambda _kind: "save-1",
        queue_finalize_save_task=lambda **kwargs: touched["queued"].append(dict(kwargs)),
        apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs, "path": str(path)},
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda _config, entry: touched["history"].append(entry),
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"album", "album_artist", "year", "edition", "exception_type"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: "",
        prevalidate_structural_tag_edit=lambda **_kwargs: None,
        prepare_tag_edit_intent=lambda *, changes: touched["prepared"].append(changes) or "intent-1",
        mark_tag_edit_files_verified=lambda intent_id: touched["verified"].append(("verified", intent_id)),
        narrow_tag_edit_intent=lambda intent_id, unsaved_paths: touched["verified"].append(
            ("narrowed", intent_id, list(unsaved_paths)),
        ),
    )
    options.update(overrides)
    return handle_edit_tags_request(**options), paths, media, touched


@pytest.mark.parametrize("missing_error", [_missing_file_error, _mutagen_missing_file_error], ids=["os", "mutagen"])
def test_a_missing_file_among_three_saves_the_other_two_and_names_the_one_not_saved(config, missing_error):
    """EDIT-TAGS-PARTIAL-SAVE (owner decision, 2026-12-08): one of three files was cut before Apply. The two that
    can be saved are saved and kept; the cut one is reported by its track, with why, and named by its file name in
    Log History. Only the saved files reach the library and the durable intent."""
    result, paths, media, touched = _three_track_edit(config, edits={"genre": "Jazz"}, failing_error=missing_error)

    assert not isinstance(result, tuple), result
    assert result["ok"] is True
    assert sorted(item["path"] for item in result["changed_files"]) == [paths[0], paths[2]]
    assert set(result["committed_values"]) == {paths[0], paths[2]}
    assert result["unsaved_tracks"] == [
        {"path": paths[1], "title": "Song 2", "file_name": "02 cut.mp3", "reason": "the file is missing"},
    ]
    # Kept, never put back; the missing file was tried once.
    assert media[paths[0]]["genre"] == media[paths[2]]["genre"] == "Jazz"
    assert [write for write in touched["writes"] if write[1] != {"genre": "Jazz"}] == []
    assert [write[0] for write in touched["writes"]].count(paths[1]) == 1
    # Log History: one "Tag edit failed" entry naming the file and why; the page links to it.
    assert len(touched["history"]) == 1
    entry = touched["history"][0]
    assert entry["action"] == "Tag edit failed"
    assert entry["file_names"] == ["02 cut.mp3"]
    assert entry["failed_files"] == [{"name": "02 cut.mp3", "reason": "the file is missing"}]
    assert result["unsaved_log_entry"]["id"] == entry["id"]
    # Only the saved files are finalized, and the intent keeps only them.
    assert touched["queued"][0]["changed_paths"] == {paths[0], paths[2]}
    # The record drops the unsaved file before the step that marks the files verified, and the finalizer is
    # told which files were not saved, so no later write puts them back in the record.
    assert touched["verified"] == [("narrowed", "intent-1", [paths[1]]), ("verified", "intent-1")]
    assert touched["queued"][0]["tag_edit_unsaved_paths"] == [paths[1]]


def test_the_record_names_the_files_own_tags_before_the_first_write_and_the_put_back_uses_the_same(
    config, monkeypatch,
):
    from music_app.services.held_tags import HeldTags

    own = {"album": ["Old", "Second name"]}
    put_back = []

    def read_held_tags(jobs, _workers, _looks):
        return edit_workflows_module.HeldTagsByPath(
            {path: HeldTags(own, dict(repairs)) for path, _entry, repairs in jobs})

    def prepare(*, changes):
        assert not writes, "the record is written first"
        prepared.append(changes)
        return "intent-1"

    def write(path, repairs):
        writes.append((path, dict(repairs)))
        if path.endswith("02 cut.mp3"):
            raise RuntimeError("not written")
        return path, True, list(repairs)

    prepared, writes = [], []
    monkeypatch.setattr(edit_workflows_module, "read_held_tags", read_held_tags)
    monkeypatch.setattr(
        edit_workflows_module, "put_back_tags_worker", lambda path, held: put_back.append((path, held.tags)))
    result, paths, _media, _touched = _three_track_edit(
        config, edits={"album": "Other"}, failing_error=None, apply_repairs_worker=write,
        prepare_tag_edit_intent=prepare,
    )

    assert isinstance(result, tuple) and result[1] == 500
    assert [change["held_tags"] for change in prepared[0]] == [own] * 3
    assert put_back == [(paths[0], own), (paths[2], own)]
    assert writes == [(path, {"album": "Other"}) for path in paths], "nothing of the library's reading"


def _replaced_file_error(_path):
    from music_app.services.media_write_reservations import MediaFileChanged
    from music_app.services.tag_edit_left_alone import ANOTHER_FILE_IN_ITS_PLACE

    return MediaFileChanged(ANOTHER_FILE_IN_ITS_PLACE)


@pytest.mark.parametrize("edits", [{"genre": "Jazz"}, {"album": "Other"}], ids=["genre", "album"])
def test_a_file_exchanged_in_the_middle_of_a_save_is_left_out_and_named(config, edits):
    """The save checked its files and wrote the first; then another file took the second's place. As with a missing
    file, the others stay saved: the edited song is not at that path any more."""
    result, paths, media, touched = _three_track_edit(config, edits=edits, failing_error=_replaced_file_error)

    assert not isinstance(result, tuple), result
    assert result["ok"] is True
    assert result["unsaved_tracks"] == [{
        "path": paths[1], "title": "Song 2", "file_name": "02 cut.mp3", "reason": "another file has taken its place"}]
    assert [write for write in touched["writes"] if write[1] != edits] == [], "nothing is put back"
    assert [write[0] for write in touched["writes"]] == paths, "the exchanged file is not tried again"
    assert touched["history"][0]["failed_files"] == [
        {"name": "02 cut.mp3", "reason": "another file has taken its place"}]
    assert touched["queued"][0]["tag_edit_unsaved_paths"] == [paths[1]]


def test_a_save_whose_every_file_was_exchanged_tells_the_page_that_nothing_was_saved(config):
    result, _paths, _media, _touched = _three_track_edit(
        config, edits={"genre": "Jazz"}, failing_error=_replaced_file_error, failing_index=(0, 1, 2))

    payload, _status = result
    assert payload["code"] == "file_replaced"
    assert payload["error"] == "Another file has taken this song's place, so nothing was saved."
    assert "failure_stage" not in payload


def _fail(message):
    def raise_error(*_args, **_kwargs):
        raise RuntimeError(message)
    return raise_error


@pytest.mark.parametrize("failing_step", ["narrow_tag_edit_intent", "mark_tag_edit_files_verified"])
def test_a_partial_save_whose_record_step_fails_still_saves_and_tells_the_finalizer_the_unsaved_files(
    config, failing_step,
):
    """Owner (2026-12-08): a fault at either record step does not undo the save; the finalizer still drops the
    unsaved files from the record when it finishes it, and the other step still runs."""
    steps: list[str] = []
    options = {
        "narrow_tag_edit_intent": lambda *_args: steps.append("narrowed"),
        "mark_tag_edit_files_verified": lambda *_args: steps.append("verified"),
    }
    options[failing_step] = _fail(f"{failing_step} unavailable")
    result, paths, media, touched = _three_track_edit(
        config, edits={"genre": "Jazz"}, failing_error=_missing_file_error, **options,
    )

    assert not isinstance(result, tuple), result
    assert media[paths[0]]["genre"] == media[paths[2]]["genre"] == "Jazz"
    assert steps == (["verified"] if failing_step == "narrow_tag_edit_intent" else ["narrowed"])
    assert touched["queued"][0]["tag_edit_unsaved_paths"] == [paths[1]]


def test_a_save_that_kept_every_file_neither_narrows_its_record_nor_names_unsaved_files(config):
    result, _paths, _media, touched = _three_track_edit(
        config, edits={"genre": "Jazz"}, failing_error=_missing_file_error, failing_index=(),
    )

    assert result["ok"] is True
    assert touched["verified"] == [("verified", "intent-1")]
    assert "tag_edit_unsaved_paths" not in touched["queued"][0]


def test_a_file_that_cannot_be_written_is_not_saved_while_the_others_are(config):
    result, paths, media, touched = _three_track_edit(config, edits={"title": "New"}, failing_error=_read_only_error)

    assert result["ok"] is True
    assert [track["reason"] for track in result["unsaved_tracks"]] == ["the file could not be written"]
    assert [media[path]["title"] for path in paths] == ["New", "Song 2", "New"]
    assert touched["history"][0]["failed_files"] == [{"name": "02 cut.mp3", "reason": "the file could not be written"}]


def test_a_file_that_does_not_keep_the_value_is_put_back_while_the_others_are_saved(config):
    result, paths, media, touched = _three_track_edit(
        config, edits={"genre": "Jazz"}, failing_error=lambda path: TagVerificationError(f"{path}: genre"),
    )

    assert result["ok"] is True
    assert [track["path"] for track in result["unsaved_tracks"]] == [paths[1]]
    assert result["unsaved_tracks"][0]["reason"] == "the file could not keep these values"
    # The writer may have saved before it read back, so that one file is put back; the saved ones are not.
    restores = [write for write in touched["writes"] if write[1] != {"genre": "Jazz"}]
    assert restores == [(paths[1], {"genre": "Rock"})]
    assert [media[path]["genre"] for path in paths] == ["Jazz", "Rock", "Jazz"]


def test_an_unsaved_file_that_cannot_be_put_back_fails_the_whole_save_as_before(config):
    result, paths, media, touched = _three_track_edit(
        config, edits={"genre": "Jazz"}, failing_error=lambda path: TagVerificationError(f"{path}: genre"),
        put_back_fails=True,
    )

    payload, status = result
    assert status == 500
    assert payload["edit_outcome"] == "recovery_pending"
    assert media[paths[0]]["genre"] == media[paths[2]]["genre"] == "Rock"
    assert touched["queued"] == []


_IDENTITY_EDITS = [{"year": "2001"}, {"album": "Renamed"}, {"album_artist": "Other"}, {"edition": "Deluxe"}]


def _read_only_error(path):
    """A file whose permissions refuse the write, as the writer reports it."""
    return _refused_write(path, "save")


@pytest.mark.parametrize("edits", _IDENTITY_EDITS)
def test_an_edit_that_moves_tracks_between_albums_saves_partly_when_every_failed_file_is_missing(config, edits):
    """Owner (2026-12-08): an album, album artist, year or edition edit is saved partly when every file that
    failed is missing from disk (it has left the album, so nothing stays behind), with the same alert and Log
    History as any partial save."""
    result, paths, media, touched = _three_track_edit(config, edits=edits, failing_error=_missing_file_error)

    assert not isinstance(result, tuple), result
    (field, value), = edits.items()
    assert sorted(item["path"] for item in result["changed_files"]) == [paths[0], paths[2]]
    assert [track["reason"] for track in result["unsaved_tracks"]] == ["the file is missing"]
    assert media[paths[0]][field] == media[paths[2]][field] == value
    assert touched["history"][0]["failed_files"] == [{"name": "02 cut.mp3", "reason": "the file is missing"}]
    assert touched["queued"][0]["changed_paths"] == {paths[0], paths[2]}
    # The record drops the unsaved file before the step that marks the files verified, and the finalizer is
    # told which files were not saved, so no later write puts them back in the record.
    assert touched["verified"] == [("narrowed", "intent-1", [paths[1]]), ("verified", "intent-1")]
    assert touched["queued"][0]["tag_edit_unsaved_paths"] == [paths[1]]


@pytest.mark.parametrize("edits", _IDENTITY_EDITS)
@pytest.mark.parametrize("failing", ["read_only", "missing_and_read_only"])
def test_an_edit_that_moves_tracks_between_albums_fails_whole_when_a_present_file_fails(
    config, edits, failing,
):
    """Owner (2026-12-08): any failure other than a missing file still fails an album-moving save as a whole: a
    file that is there but not saved would stay behind as a second album."""
    if failing == "read_only":
        failing_error, failing_index = _read_only_error, (1,)
    else:
        failing_error = lambda path: (_missing_file_error if path.endswith("02 cut.mp3") else _read_only_error)(path)
        failing_index = (1, 2)
    result, paths, media, touched = _three_track_edit(
        config, edits=edits, failing_error=failing_error, failing_index=failing_index,
    )

    payload, status = result
    assert status == 500
    assert payload["edit_outcome"] == "failed_rolled_back"
    assert "unsaved_tracks" not in payload
    assert touched["queued"] == [] and touched["verified"] == []
    (field,) = edits
    old_value = {"year": "2000", "album": "Album", "album_artist": "Artist", "edition": ""}[field]
    assert media[paths[0]][field] == old_value


@pytest.mark.parametrize("failing_error", [_missing_file_error, _read_only_error], ids=["missing", "read_only"])
def test_a_save_asked_for_whole_puts_every_file_back_when_one_fails(config, failing_error):
    result, paths, media, touched = _three_track_edit(
        config, edits={"title": "Night Tide"}, failing_error=failing_error, all_or_nothing=True)

    payload, status = result
    assert status == 500 and payload["edit_outcome"] == "failed_rolled_back" and "unsaved_tracks" not in payload
    assert [media[path]["title"] for path in paths] == ["Song 1", "Song 2", "Song 3"]
    assert touched["queued"] == [] and touched["verified"] == []


def test_an_exception_edit_saves_partly_and_drops_the_unsaved_tracks_exception(config):
    """Owner (2026-12-08): an exception edit with a missing file saves the other tracks; the missing track's
    exception is not saved, and the intent keeps only the saved tracks."""
    result, paths, media, touched = _three_track_edit(
        config, edits={"genre": "Jazz", "exception_type": "Live"}, failing_error=_missing_file_error,
    )

    assert not isinstance(result, tuple), result
    assert [track["path"] for track in result["unsaved_tracks"]] == [paths[1]]
    assert sorted(item["path"] for item in result["changed_files"]) == [paths[0], paths[2]]
    assert set(result["committed_values"]) == {paths[0], paths[2]}
    assert touched["queued"][0]["exception_updates"] == {paths[0]: "Live", paths[2]: "Live"}
    assert touched["queued"][0]["changed_paths"] == {paths[0], paths[2]}
    # The record drops the unsaved file before the step that marks the files verified, and the finalizer is
    # told which files were not saved, so no later write puts them back in the record.
    assert touched["verified"] == [("narrowed", "intent-1", [paths[1]]), ("verified", "intent-1")]
    assert touched["queued"][0]["tag_edit_unsaved_paths"] == [paths[1]]


def test_when_no_file_can_be_saved_the_save_fails_as_before(config):
    result, _paths, _media, touched = _three_track_edit(
        config, edits={"genre": "Jazz"}, failing_error=_missing_file_error, failing_index=(0, 1, 2),
    )

    payload, status = result
    assert status == 500
    assert payload["failure_stage"] == "media_missing"
    assert payload["failed_file_count"] == 3
    assert payload["edit_outcome"] == "failed_rolled_back"
    assert touched["queued"] == []
    assert [item["reason"] for item in touched["history"][0]["failed_files"]] == ["the file is missing"] * 3


def test_a_suggestion_batch_keeps_the_all_or_nothing_rule(config):
    """Problem suggestions report one outcome for the whole batch, so a batch of them is never partly saved."""
    result, _paths, _media, touched = _three_track_edit(
        config, edits={"genre": "Jazz"}, failing_error=_missing_file_error,
        validate_proposals=lambda _state, updates: updates,
    )

    payload, status = result
    assert status == 500
    assert payload["edit_outcome"] == "failed_rolled_back"
    assert touched["queued"] == []


def test_a_file_held_open_for_a_moment_after_a_save_is_written_once_it_is_free(config, tmp_path, monkeypatch):
    """2026-12-06, sandbox1: 32 s after a save, the next save of the same MP3 met "[Errno 13] Permission denied"
    (another program held the just-saved file) and the page said "Read-only files". The writer meets the lock as
    mutagen reports it until the holder lets go 0.3 s later; the write waits for it and the save succeeds."""
    import threading

    path = tmp_path / "03 held.mp3"
    path.write_bytes(b"old")
    released = threading.Event()
    attempts: list[int] = []
    monkeypatch.setattr(
        edit_workflows_module, "windows_open_error", lambda _path, writing: 0 if released.is_set() else 32,
    )

    def apply_repairs(raw_path, repairs):
        attempts.append(1)
        if not released.is_set():
            raise _refused_write(raw_path, "save")
        Path(raw_path).write_bytes(repairs["year"].encode())
        return raw_path, True, list(repairs)

    holder = threading.Timer(0.3, released.set)
    holder.start()
    try:
        changed_files, _skipped, failure = edit_workflows_module._run_edit_jobs(
            album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": str(path)}]},
            repair_jobs=[(str(path), {"path": str(path), "year": 2005}, {"year": "2000"})],
            config=config,
            logger=_logger_stub(),
            apply_repairs_worker=apply_repairs,
            update_cache_entry_after_repairs=lambda *_args: {},
            append_log_history=lambda *_args, **_kwargs: pytest.fail("a passing lock is not a failure"),
            log_app_event=lambda *_args, **_kwargs: None,
            updated_file_cache={},
            action_name="Edit tags",
            failure_prefix="Failed to edit tags for",
            edit_write_workers=1,
        )
    finally:
        holder.cancel()

    assert failure is None
    assert [item["path"] for item in changed_files] == [str(path)]
    assert path.read_bytes() == b"2000"
    assert len(attempts) > 1


def test_three_file_edit_rejects_field_mismatch_and_compensates_all_completed_writes(
    config,
):
    paths = [
        str((config["MUSIC_DIR"] / "Artist" / "Album" / f"0{i} song.mp3").resolve())
        for i in range(1, 4)
    ]
    media_values = {
        path: {"title": f"Old {index}", "album": "Old Album"}
        for index, path in enumerate(paths, start=1)
    }

    def apply_repairs(raw_path, repairs):
        requested = dict(repairs)
        if raw_path == paths[1] and requested.get("album") == "New Album":
            requested.pop("album")
        media_values[raw_path].update(requested)
        return raw_path, bool(requested), list(requested)

    repair_jobs = [
        (
            path,
            {"path": path, **media_values[path]},
            {"title": f"New {index}", "album": "New Album"},
        )
        for index, path in enumerate(paths, start=1)
    ]

    changed_files, skipped_files, failure = edit_workflows_module._run_edit_jobs(
        album={"name": "Old Album", "album_artist": "Artist"},
        repair_jobs=repair_jobs,
        config=config,
        logger=_logger_stub(),
        apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda *_args: {},
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        updated_file_cache={},
        action_name="Edit tags",
        failure_prefix="Failed to edit tags for",
        edit_write_workers=1,
    )

    assert changed_files == []
    assert skipped_files == []
    assert failure is not None
    assert paths[1] in failure["error"]
    assert "album" in failure["error"]
    assert media_values == {
        path: {"title": f"Old {index}", "album": "Old Album"}
        for index, path in enumerate(paths, start=1)
    }


def test_edit_tags_prepares_durable_intent_before_media_and_marks_verified(config):
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve())
    file_before = [1234, 1790000000.25]
    events: list[object] = []
    queued: list[dict[str, object]] = []

    result = handle_edit_tags_request(
        album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": track_path}]},
        updates={track_path: {"album": "", "exception_type": ""}},
        requested_track_paths={track_path},
        config=config,
        logger=_logger_stub(),
        get_state=lambda: {
            "file_cache": {
                track_path: {
                    "path": track_path,
                    "size": 1234,
                    "mtime": 1790000000.25,
                    "album": "Album",
                    "album_artist": "Artist",
                    "exception_type": "Non-album rarity",
                }
            },
            "separate_release_keys": set(),
        },
        create_save_task=lambda _kind: "save-1",
        queue_finalize_save_task=lambda **kwargs: queued.append(dict(kwargs)),
        apply_repairs_worker=lambda path, repairs: events.append(("media", path, dict(repairs)))
        or (path, True, list(repairs)),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {
            **entry,
            **repairs,
            "path": str(path),
        },
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"album", "exception_type"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: pytest.fail("durable intent defers exceptions"),
        save_track_exception_overrides=lambda *_args: pytest.fail("durable intent defers exceptions"),
        prevalidate_structural_tag_edit=lambda **_kwargs: None,
        prepare_tag_edit_intent=lambda *, changes: events.append(("prepared", changes)) or "intent-1",
        mark_tag_edit_files_verified=lambda intent_id: events.append(("verified", intent_id)),
        check_rating_choice=lambda _updates: None,
    )

    assert result["ok"] is True
    assert events == [
        (
            "prepared",
            [
                {
                    "path": track_path,
                    "old_values": {"album": "Album", "exception_type": "Non-album rarity"},
                    "requested_values": {"album": "", "exception_type": ""},
                    "file_before": file_before,
                    "file_number": "",  # this save holds no reservation, so nobody looked
                }
            ],
        ),
        ("media", track_path, {"album": ""}),
        ("verified", "intent-1"),
    ]
    assert queued[0]["tag_edit_intent_id"] == "intent-1"
    timing_snapshot = queued[0]["timing_recorder"].snapshot()
    assert timing_snapshot["operation_id"] == "save-1"
    assert timing_snapshot["phase_timings_ms"]["reservation_wait"] == 0.0
    assert timing_snapshot["phase_timings_ms"]["edit_validation"] >= 0
    assert timing_snapshot["phase_timings_ms"]["rating_question"] >= 0
    assert timing_snapshot["phase_timings_ms"]["intent_prepare"] >= 0
    assert timing_snapshot["phase_timings_ms"]["media_writes"] >= 0
    assert timing_snapshot["phase_timings_ms"]["files_verified_checkpoint"] >= 0
    assert queued[0]["exception_updates"] == {track_path: ""}


def _rating_choice_save(config, check, *, missing_second=False):
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album Two" / "song.mp3").resolve())
    missing = str((config["MUSIC_DIR"] / "Artist" / "Album Two" / "gone.mp3").resolve())
    paths = [track_path, missing] if missing_second else [track_path]
    events: list[object] = []
    queued: list[dict[str, object]] = []

    def write(path, repairs):
        if path == missing:
            raise _missing_file_error(path)
        events.append(("media", path))
        return path, True, list(repairs)

    result = handle_edit_tags_request(
        album={"name": "Album Two", "album_artist": "Artist", "tracks": [{"path": path} for path in paths]},
        updates={path: {"album": "Album"} for path in paths},
        requested_track_paths=set(paths),
        config=config,
        logger=_logger_stub(),
        get_state=lambda: {"file_cache": {path: {"path": path, "album": "Album Two", "album_artist": "Artist"}
                                          for path in paths},
                           "separate_release_keys": set()},
        create_save_task=lambda _kind: "save-1",
        queue_finalize_save_task=lambda **kwargs: queued.append(dict(kwargs)),
        apply_repairs_worker=write,
        update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs, "path": str(path)},
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"album"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: None,
        prevalidate_structural_tag_edit=lambda **_kwargs: None,
        prepare_tag_edit_intent=lambda *, changes: events.append(("prepared",)) or "intent-1",
        mark_tag_edit_files_verified=lambda intent_id: events.append(("verified",)),
        check_rating_choice=lambda updates: events.append(("checked", sorted(updates))) or check(),
    )
    return track_path, result, events, queued


def test_edit_tags_asks_which_rating_to_keep_before_it_journals_or_writes_anything(config):
    from music_app.services.rating_choice import RatingChoiceRequired

    def refuse():
        raise RatingChoiceRequired({"error": "rating_choice_required", "ratings_ref": "rc1.1.x", "copies": []})

    track_path, result, events, queued = _rating_choice_save(config, refuse)

    assert result == ({"ok": False, "error": "rating_choice_required", "ratings_ref": "rc1.1.x", "copies": []}, 409)
    assert events == [("checked", [track_path])], "the save journaled or wrote before asking"
    assert queued == []


def test_a_partial_save_keeps_only_the_joins_whose_moved_files_were_all_saved(config):
    """A file not saved keeps its album a track: that join is not made, and carries no choice."""
    missing = str((config["MUSIC_DIR"] / "Artist" / "Album Two" / "gone.mp3").resolve())
    saved = str((config["MUSIC_DIR"] / "Artist" / "Album Two" / "song.mp3").resolve())
    broken, whole = {"rating": 8, "moved_paths": [saved, missing]}, {"rating": 5, "moved_paths": [saved]}

    _path, result, _events, queued = _rating_choice_save(
        config, lambda: {"account_id": 3, "library_id": 1, "joins": [broken, whole]}, missing_second=True)
    assert (result[0] if isinstance(result, tuple) else result).get("unsaved_tracks"), result
    assert queued[0]["rating_choice"]["joins"] == [whole]

    _path, _result, _events, queued = _rating_choice_save(
        config, lambda: {"account_id": 3, "library_id": 1, "joins": [broken]}, missing_second=True)
    assert "rating_choice" not in queued[0], "a partial save wrote a choice for a join it does not make"


def test_edit_tags_hands_the_checked_choice_to_the_save_task_and_none_when_nothing_was_asked(config):
    plan = {"account_id": 3, "library_id": 1, "joins": [{"rating": 8, "moved_paths": ["a"]}]}

    track_path, _result, events, queued = _rating_choice_save(config, lambda: plan)
    assert events[:2] == [("checked", [track_path]), ("prepared",)]
    assert queued[0]["rating_choice"] == plan

    _track_path, _result, _events, queued = _rating_choice_save(config, lambda: None)
    assert "rating_choice" not in queued[0]


def test_edit_tags_checkpoint_failure_after_media_write_still_queues_intent_finalization(
    config,
):
    track_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    )
    media_album = {"value": "Album"}
    queued: list[dict[str, object]] = []
    logging_attempts: list[str] = []
    logger = _logger_stub()

    def fail_fallback_log(*_args, **_kwargs):
        logging_attempts.append("fallback")
        raise RuntimeError("fallback logger unavailable")

    logger.exception = fail_fallback_log

    def fail_primary_log(*_args, **_kwargs):
        logging_attempts.append("primary")
        raise RuntimeError("primary logger unavailable")

    def apply_repairs(path, repairs):
        media_album["value"] = repairs["album"]
        return path, True, list(repairs)

    result = handle_edit_tags_request(
        album={
            "name": "Album",
            "album_artist": "Artist",
            "tracks": [{"path": track_path}],
        },
        updates={track_path: {"album": ""}},
        requested_track_paths={track_path},
        config=config,
        logger=logger,
        get_state=lambda: {
            "file_cache": {
                track_path: {
                    "path": track_path,
                    "album": "Album",
                    "album_artist": "Artist",
                }
            },
            "separate_release_keys": set(),
        },
        create_save_task=lambda _kind: "save-1",
        queue_finalize_save_task=lambda **kwargs: queued.append(dict(kwargs)),
        apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda path, entry, repairs: {
            **entry,
            **repairs,
            "path": str(path),
        },
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=fail_primary_log,
        structural_edit_fields={"album"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: "",
        prevalidate_structural_tag_edit=lambda **_kwargs: None,
        prepare_tag_edit_intent=lambda **_kwargs: "intent-1",
        mark_tag_edit_files_verified=lambda _intent_id: (_ for _ in ()).throw(
            RuntimeError("checkpoint unavailable")
        ),
    )

    assert not isinstance(result, tuple), result
    assert result["ok"] is True
    assert logging_attempts == ["primary", "fallback"]
    assert media_album["value"] == ""
    assert len(queued) == 1
    assert queued[0]["tag_edit_intent_id"] == "intent-1"


def test_edit_tags_intent_persistence_failure_does_not_touch_media_or_exception(config):
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve())
    media_writes: list[object] = []

    result = handle_edit_tags_request(
        album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": track_path}]},
        updates={track_path: {"title": "New Title", "exception_type": ""}},
        requested_track_paths={track_path},
        config=config,
        logger=_logger_stub(),
        get_state=lambda: {
            "file_cache": {
                track_path: {
                    "path": track_path,
                    "title": "Old Title",
                    "album": "Album",
                    "album_artist": "Artist",
                    "exception_type": "Non-album rarity",
                }
            },
            "separate_release_keys": set(),
        },
        create_save_task=lambda _kind: pytest.fail("failed intent created save task"),
        queue_finalize_save_task=lambda **_kwargs: pytest.fail("failed intent queued finalizer"),
        apply_repairs_worker=lambda *args: media_writes.append(args),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs, "path": str(path)},
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"album", "exception_type"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: pytest.fail("failed intent saved exception"),
        save_track_exception_overrides=lambda *_args: pytest.fail("failed intent saved exceptions"),
        prepare_tag_edit_intent=lambda **_kwargs: (_ for _ in ()).throw(
            RuntimeError("intent database unavailable")
        ),
        mark_tag_edit_files_verified=lambda _intent_id: None,
    )

    payload, status = result
    assert status == 500
    assert payload["ok"] is False
    assert "intent database unavailable" in payload["error"]
    assert media_writes == []


def _reservation_album_rename_kwargs(
    *,
    config,
    track_path: str,
    destination_album: str,
    get_state,
    apply_repairs_worker,
    queue_finalize_save_task,
    acquire_reservation,
    resource_keys: set[str],
):
    return {
        "album": {
            "key": "artist::old album",
            "name": "Old Album",
            "album_artist": "Artist",
            "tracks": [{"path": track_path}],
        },
        "updates": {track_path: {"album": destination_album}},
        "requested_track_paths": {track_path},
        "config": config,
        "logger": _logger_stub(),
        "get_state": get_state,
        "create_save_task": lambda _kind: f"task-{destination_album}",
        "queue_finalize_save_task": queue_finalize_save_task,
        "apply_repairs_worker": apply_repairs_worker,
        "update_cache_entry_after_repairs": (
            lambda path, entry, repairs: {
                **entry,
                **repairs,
                "path": str(path),
            }
        ),
        "build_affected_album_dicts": lambda *_args, **_kwargs: [],
        "load_separate_release_keys": lambda _config: set(),
        "normalize_exception_value": lambda value: str(value or "").strip(),
        "append_log_history": lambda *_args, **_kwargs: None,
        "log_app_event": lambda *_args, **_kwargs: None,
        "structural_edit_fields": {"album"},
        "edit_write_workers": 1,
        "save_track_exception_override": lambda *_args: "",
        "prevalidate_structural_tag_edit": lambda **_kwargs: None,
        "acquire_structural_tag_edit_reservation": acquire_reservation,
        "structural_tag_edit_resource_keys": set(resource_keys),
    }


def test_album_rename_acquires_reservation_before_state_read_and_media_write(
    config,
):
    track_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Old Album" / "song.mp3").resolve()
    )
    resource_keys = {"album:artist::old album", f"path:{track_path}"}
    acquired = Event()
    queued_payloads: list[dict[str, object]] = []

    class Lease:
        released = False

        def release(self):
            self.released = True

    lease = Lease()

    def acquire(keys):
        assert keys == resource_keys
        acquired.set()
        return lease

    def get_state():
        assert acquired.is_set()
        return {
            "file_cache": {
                track_path: {
                    "path": track_path,
                    "album": "Old Album",
                    "album_artist": "Artist",
                    "title": "Song",
                }
            },
            "separate_release_keys": set(),
        }

    def apply_repairs(raw_path, repairs):
        assert acquired.is_set()
        return raw_path, True, list(repairs)

    result = handle_edit_tags_request(
        **_reservation_album_rename_kwargs(
            config=config,
            track_path=track_path,
            destination_album="New Album",
            get_state=get_state,
            apply_repairs_worker=apply_repairs,
            queue_finalize_save_task=lambda **kwargs: queued_payloads.append(
                dict(kwargs)
            ),
            acquire_reservation=acquire,
            resource_keys=resource_keys,
        )
    )

    assert result["ok"] is True
    assert queued_payloads[0]["structural_tag_edit_reservation"] is lease
    assert lease.released is False
    lease.release()


def test_proposal_validation_rejects_stale_source_under_reservation_before_intent_or_io(config):
    import inspect

    assert 'validate_proposals' in inspect.signature(edit_workflows_module._handle_edit_tags_request_after_reservation).parameters
    events = []
    track_path = str(config['MUSIC_DIR'] / 'Artist' / 'Old Album' / 'track.flac')
    state = {'file_cache': {track_path: {'path': track_path, 'album': 'Old Album'}}}

    class Lease:
        def release(self):
            events.append('release')

    def acquire(keys):
        events.append('reserve')
        return Lease()

    def read_state():
        events.append('state')
        return state

    def validate(current_state, updates):
        assert current_state is state
        assert updates == {track_path: {'album': 'Client value'}}
        events.append('validate')
        raise ValueError('Proposal source changed')

    options = _reservation_album_rename_kwargs(
        config=config, track_path=track_path, destination_album='Client value', get_state=read_state,
        apply_repairs_worker=lambda *_args: pytest.fail('stale proposal cannot write media'),
        queue_finalize_save_task=lambda **_kwargs: pytest.fail('stale proposal cannot finalize'),
        acquire_reservation=acquire, resource_keys={f'path:{track_path}'},
    )
    options['prepare_tag_edit_intent'] = lambda **_kwargs: pytest.fail('stale proposal cannot prepare an intent')
    response, status = handle_edit_tags_request(**options, validate_proposals=validate)
    assert status == 409
    assert response['ok'] is False
    assert response['proposal_status'] == 'stale'
    assert events == ['reserve', 'state', 'validate', 'release']


def test_waiting_album_rename_rereads_latest_state_before_writing_later_intent(
    config,
):
    from music_app.services import save_tasks as save_tasks_module

    track_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Old Album" / "song.mp3").resolve()
    )
    resource_keys = save_tasks_module.structural_tag_edit_resource_keys(
        "artist::old album",
        {track_path},
    )
    state = {
        "file_cache": {
            track_path: {
                "path": track_path,
                "album": "Old Album",
                "album_artist": "Artist",
                "title": "Song",
            }
        },
        "separate_release_keys": set(),
    }
    first_queued = Event()
    second_started = Event()
    second_state_read = Event()
    second_completed = Event()
    first_queue_payload: dict[str, object] = {}
    second_queue_payload: dict[str, object] = {}
    physical_writes: list[str] = []

    def apply_repairs(raw_path, repairs):
        physical_writes.append(str(repairs["album"]))
        return raw_path, True, list(repairs)

    def first_queue(**kwargs):
        first_queue_payload.update(kwargs)
        first_queued.set()

    def second_get_state():
        second_state_read.set()
        return state

    def second_queue(**kwargs):
        second_queue_payload.update(kwargs)
        kwargs["structural_tag_edit_reservation"].release()

    first_result = handle_edit_tags_request(
        **_reservation_album_rename_kwargs(
            config=config,
            track_path=track_path,
            destination_album="First Rename",
            get_state=lambda: state,
            apply_repairs_worker=apply_repairs,
            queue_finalize_save_task=first_queue,
            acquire_reservation=(
                save_tasks_module.acquire_structural_tag_edit_reservation
            ),
            resource_keys=resource_keys,
        )
    )
    assert first_result["ok"] is True
    assert first_queued.is_set()

    def run_second_request():
        second_started.set()
        handle_edit_tags_request(
            **_reservation_album_rename_kwargs(
                config=config,
                track_path=track_path,
                destination_album="Second Rename",
                get_state=second_get_state,
                apply_repairs_worker=apply_repairs,
                queue_finalize_save_task=second_queue,
                acquire_reservation=(
                    save_tasks_module.acquire_structural_tag_edit_reservation
                ),
                resource_keys=resource_keys,
            )
        )
        second_completed.set()

    second_thread = Thread(target=run_second_request, daemon=True)
    second_thread.start()
    assert second_started.wait(timeout=1.0)
    assert second_state_read.wait(timeout=0.15) is False

    state["file_cache"][track_path] = {
        **state["file_cache"][track_path],
        "album": "First Rename",
    }
    first_queue_payload["structural_tag_edit_reservation"].release()

    assert second_completed.wait(timeout=1.0)
    second_thread.join(timeout=1.0)
    assert physical_writes == ["First Rename", "Second Rename"]
    assert second_queue_payload["previous_file_cache"][track_path]["album"] == (
        "First Rename"
    )


def test_album_rename_releases_reservation_when_physical_write_fails(config):
    track_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Old Album" / "song.mp3").resolve()
    )

    class Lease:
        released = False

        def release(self):
            self.released = True

    lease = Lease()
    result = handle_edit_tags_request(
        **_reservation_album_rename_kwargs(
            config=config,
            track_path=track_path,
            destination_album="New Album",
            get_state=lambda: {
                "file_cache": {
                    track_path: {
                        "path": track_path,
                        "album": "Old Album",
                        "album_artist": "Artist",
                        "title": "Song",
                    }
                },
                "separate_release_keys": set(),
            },
            apply_repairs_worker=lambda *_args, **_kwargs: (_ for _ in ()).throw(
                RuntimeError("media write failed")
            ),
            queue_finalize_save_task=lambda **_kwargs: None,
            acquire_reservation=lambda _keys: lease,
            resource_keys={"album:artist::old album", f"path:{track_path}"},
        )
    )

    assert result[1] == 500
    assert "media write failed" in result[0]["error"]
    assert lease.released is True


def test_album_rename_releases_reservation_when_finalizer_queue_raises(config):
    track_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Old Album" / "song.mp3").resolve()
    )

    class Lease:
        released = False

        def release(self):
            self.released = True

    lease = Lease()
    with pytest.raises(RuntimeError, match="queue unavailable"):
        handle_edit_tags_request(
            **_reservation_album_rename_kwargs(
                config=config,
                track_path=track_path,
                destination_album="New Album",
                get_state=lambda: {
                    "file_cache": {
                        track_path: {
                            "path": track_path,
                            "album": "Old Album",
                            "album_artist": "Artist",
                            "title": "Song",
                        }
                    },
                    "separate_release_keys": set(),
                },
                apply_repairs_worker=(
                    lambda raw_path, repairs: (
                        raw_path,
                        True,
                        list(repairs),
                    )
                ),
                queue_finalize_save_task=lambda **_kwargs: (
                    _ for _ in ()
                ).throw(RuntimeError("queue unavailable")),
                acquire_reservation=lambda _keys: lease,
                resource_keys={
                    "album:artist::old album",
                    f"path:{track_path}",
                },
            )
        )

    assert lease.released is True


@pytest.mark.parametrize(
    ("failure", "expected_status"),
    [
        (StructuralTagEditDestinationConflict("destination exists"), 409),
        (RuntimeError("prevalidation failed"), 500),
    ],
)
def test_album_rename_releases_reservation_when_prevalidation_fails(
    config,
    failure,
    expected_status,
):
    track_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Old Album" / "song.mp3").resolve()
    )

    class Lease:
        released = False

        def release(self):
            self.released = True

    lease = Lease()
    options = _reservation_album_rename_kwargs(
        config=config,
        track_path=track_path,
        destination_album="New Album",
        get_state=lambda: {
            "file_cache": {
                track_path: {
                    "path": track_path,
                    "album": "Old Album",
                    "album_artist": "Artist",
                    "title": "Song",
                }
            },
            "separate_release_keys": set(),
        },
        apply_repairs_worker=lambda *_args, **_kwargs: pytest.fail(
            "prevalidation must happen before physical writes"
        ),
        queue_finalize_save_task=lambda **_kwargs: pytest.fail(
            "prevalidation failure must not queue a finalizer"
        ),
        acquire_reservation=lambda _keys: lease,
        resource_keys={"album:artist::old album", f"path:{track_path}"},
    )
    options["prevalidate_structural_tag_edit"] = (
        lambda **_kwargs: (_ for _ in ()).throw(failure)
    )

    result = handle_edit_tags_request(**options)

    assert result[1] == expected_status
    assert lease.released is True


def test_album_rename_releases_reservation_when_no_changes_remain(config):
    track_path = str(
        (config["MUSIC_DIR"] / "Artist" / "Old Album" / "song.mp3").resolve()
    )

    class Lease:
        released = False

        def release(self):
            self.released = True

    lease = Lease()
    result = handle_edit_tags_request(
        **_reservation_album_rename_kwargs(
            config=config,
            track_path=track_path,
            destination_album="Old Album",
            get_state=lambda: {
                "file_cache": {
                    track_path: {
                        "path": track_path,
                        "album": "Old Album",
                        "album_artist": "Artist",
                        "title": "Song",
                    }
                },
                "separate_release_keys": set(),
            },
            apply_repairs_worker=lambda *_args, **_kwargs: pytest.fail(
                "no-op must not write media"
            ),
            queue_finalize_save_task=lambda **_kwargs: pytest.fail(
                "no-op must not queue a finalizer"
            ),
            acquire_reservation=lambda _keys: lease,
            resource_keys={"album:artist::old album", f"path:{track_path}"},
        )
    )

    assert result["changed_count"] == 0
    assert not result["save_task_id"]
    assert lease.released is True


def test_failed_edit_restores_a_file_another_process_holds_briefly(config, monkeypatch):
    monkeypatch.setattr(edit_workflows_module, "_RESTORE_RETRY_SECONDS", 0)
    monkeypatch.setattr(edit_workflows_module, "windows_open_error", lambda _path, writing: 32)
    first, second = (
        str((config["MUSIC_DIR"] / "ДДТ" / "Ремиксы" / f"{index:02} track.mp3").resolve())
        for index in (1, 2)
    )
    albums = {first: "Ремиксы", second: "Ремиксы"}
    held_restores = 2

    def apply_repairs(path, repairs):
        nonlocal held_restores
        if path == second:
            raise RuntimeError("second write failed")
        if repairs["album"] == "Ремиксы" and held_restores:
            held_restores -= 1
            raise _refused_write(path, "save")
        albums[path] = repairs["album"]
        return path, True, ["album"]

    _changed, _skipped, failure = edit_workflows_module._run_edit_jobs(
        album={"name": "Ремиксы", "album_artist": "ДДТ", "tracks": [{"path": first}, {"path": second}]},
        repair_jobs=[
            (path, {"path": path, "album": "Ремиксы"}, {"album": "Ремиксы 2"})
            for path in (first, second)
        ],
        config=config,
        logger=_logger_stub(),
        apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda *_args: {},
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        updated_file_cache={},
        action_name="Edit tags",
        failure_prefix="Failed to edit tags for",
        edit_write_workers=1,
    )

    assert albums == {first: "Ремиксы", second: "Ремиксы"}
    assert failure["edit_outcome"] == "failed_rolled_back"
    # FTC-TAGS-040: the page names a file that can't be written by this stage, never by the path or error.
    assert failure["failure_stage"] == "media_write"


def test_blank_album_edit_hands_the_finalizer_the_selected_albums_loaded_inventory(config):
    """FTC-NON-ALBUM-013 without a browser: clearing Album on one numbered track
    of an 18-track album whose folder names it keeps the track in that album.
    A Postgres edit request overlays the selected albums' inventory on the live
    cache; those 17 siblings are the inference evidence, so the finalizer must
    receive them. Handed only the edited entry, inference detaches the track and
    Album Details shows 17 rows instead of 18."""
    from collections import ChainMap

    from music_app.services.non_album_view_payloads import infer_blank_album_membership

    album_name = "Queued Album Rename Fixture"
    folder = config["MUSIC_DIR"] / "E2E Rarity Artist" / album_name
    selected_inventory = {
        str(folder / f"{number:02d} - Rename Track {number}.mp3"): {
            "path": str(folder / f"{number:02d} - Rename Track {number}.mp3"),
            "title": f"Rename Track {number}",
            "album": album_name,
            "album_artist": "E2E Rarity Artist",
            "artist": "E2E Rarity Artist",
            "track_number": number,
        }
        for number in range(1, 19)
    }
    target = str(folder / "02 - Rename Track 2.mp3")
    live_cache: dict[str, dict[str, object]] = {}
    state_payload = {
        # The request-scoped Postgres edit state: loaded inventory over the live cache.
        "file_cache": ChainMap({path: dict(entry) for path, entry in selected_inventory.items()}, live_cache),
        "separate_release_keys": set(),
    }
    queued: list[dict[str, object]] = []

    payload = handle_edit_tags_request(
        album={"name": album_name, "album_artist": "E2E Rarity Artist", "tracks": [{"path": path} for path in selected_inventory]},
        updates={target: {"album": ""}},
        requested_track_paths={target},
        config=config,
        logger=_logger_stub(),
        get_state=lambda: state_payload,
        create_save_task=lambda kind: f"task-{kind}",
        queue_finalize_save_task=lambda **kwargs: queued.append(dict(kwargs)),
        apply_repairs_worker=lambda raw_path, repairs: (raw_path, True, list(repairs)),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs, "path": str(path)},
        build_affected_album_dicts=lambda *_args, **_kwargs: [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"album"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: pytest.fail("no exception edit"),
    )

    assert payload["ok"] is True, payload
    (finalize,) = queued
    assert finalize["changed_paths"] == {target}
    snapshot = finalize["updated_file_cache"]
    assert snapshot[target]["album"] == ""
    assert {path for path in snapshot if path != target} == set(selected_inventory) - {target}
    assert all(snapshot[path]["album"] == album_name for path in snapshot if path != target)
    # The blank-Album persistence weighs the snapshot (plus the live cache's
    # container siblings, here none) and keeps the track: 18 rows.
    assert infer_blank_album_membership(snapshot[target], snapshot.values()) == album_name
    # The regression: the edited entry alone detaches the track, leaving 17.
    assert infer_blank_album_membership(snapshot[target], [snapshot[target]]) is None
    assert live_cache == {}, "the live cache is never copied or written by the request"


def test_an_exception_save_on_a_track_with_an_album_tag_clears_that_tag_in_the_file(config):
    """Owner rule (2026-11-29): the confirmed exception makes the track loose, in the file and the library."""
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve())
    state_payload = {
        "file_cache": {track_path: {"path": track_path, "title": "Song", "album": "Album", "exception_type": ""}},
        "separate_release_keys": set(),
    }
    written: list[dict[str, str]] = []
    saved_overrides: list[tuple[str, str]] = []

    def edit(updates):
        return handle_edit_tags_request(
            album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": track_path}]},
            updates=updates,
            requested_track_paths={track_path},
            config=config,
            logger=_logger_stub(),
            get_state=lambda: state_payload,
            create_save_task=lambda kind: f"task-{kind}",
            queue_finalize_save_task=lambda **kwargs: None,
            apply_repairs_worker=lambda raw_path, repairs: written.append(dict(repairs)) or (raw_path, True, list(repairs)),
            update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs},
            build_affected_album_dicts=lambda *args, **kwargs: [],
            load_separate_release_keys=lambda config: set(),
            normalize_exception_value=lambda value: str(value or "").strip(),
            append_log_history=lambda config, entry: None,
            log_app_event=lambda *args, **kwargs: None,
            structural_edit_fields={"album", "exception_type"},
            edit_write_workers=1,
            save_track_exception_override=lambda config, raw_path, value: saved_overrides.append((str(raw_path), str(value)))
            or str(value),
        )

    refused = edit({track_path: {"album": "Other Album", "exception_type": "Interview"}})
    assert refused[1] == 400 and "can't also have an exception" in refused[0]["error"]
    assert written == [] and saved_overrides == []

    payload = edit({track_path: {"exception_type": "Interview"}})
    assert not isinstance(payload, tuple), payload
    assert payload["ok"] is True
    assert written == [{"album": ""}]
    assert saved_overrides == [(track_path, "Interview")]


class _RatingWriter:
    """The route's album rating writer: this account's own app.album_ratings rows (edit_tags_album_rating)."""

    account_id = 3

    def __init__(self):
        self.written: list[dict[str, object]] = []

    def write(self, ratings, connection=None):
        self.written.append(dict(ratings))


def _album_rating_save(config, edits, *, writer=None, file_rating=6, cached=True):
    """An Edit Tags save of one track with ``edits``; its file carries the rating tag ``file_rating``."""
    track_path = str((config["MUSIC_DIR"] / "Artist" / "Album Two" / "song.mp3").resolve())
    events: list[object] = []
    queued: list[dict[str, object]] = []
    result = handle_edit_tags_request(
        album={"name": "Album Two", "album_artist": "Artist", "tracks": [{"path": track_path}]},
        updates={track_path: dict(edits)},
        requested_track_paths={track_path},
        config=config,
        logger=_logger_stub(),
        get_state=lambda: {"file_cache": {track_path: {"path": track_path, "album": "Album Two",
                                                        "album_artist": "Artist", "title": "Song",
                                                        "album_rating": file_rating}} if cached else {},
                           "separate_release_keys": set()},
        create_save_task=lambda _kind: "save-1",
        queue_finalize_save_task=lambda **kwargs: queued.append(dict(kwargs)),
        apply_repairs_worker=lambda path, repairs: events.append(("media", path, dict(repairs))) or (
            path, True, list(repairs)),
        update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs, "path": str(path)},
        build_affected_album_dicts=lambda *_args, **_kwargs: events.append(("albums",)) or [],
        load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=lambda value: str(value or "").strip(),
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        structural_edit_fields={"album"},
        edit_write_workers=1,
        save_track_exception_override=lambda *_args: None,
        prepare_tag_edit_intent=lambda *, changes: events.append(("prepared", changes)) or "intent-1",
        mark_tag_edit_files_verified=lambda intent_id: events.append(("verified",)),
        **({"album_rating_writer": writer} if writer is not None else {}),
    )
    return track_path, result, events, queued


@pytest.mark.parametrize("cached", [True, False], ids=["cached", "not-in-the-request-cache"])
@pytest.mark.parametrize(("typed", "written"), [("8", 8), ("", None)], ids=["set", "cleared"])
def test_a_save_changing_only_the_album_rating_writes_the_app_rating_and_touches_no_file(config, typed, written,
                                                                                        cached):
    writer = _RatingWriter()

    path, result, events, queued = _album_rating_save(config, {"album_rating": typed}, writer=writer, cached=cached)

    assert writer.written == [{path: written}]
    assert events == [], "a rating-only save read albums, journaled or wrote a file"
    assert result["skipped_files"] == []
    assert queued == [], "a rating-only save made a save task"
    assert result["ok"] is True and result["save_task_id"] == ""
    assert result["committed_values"] == {path: {"album_rating": typed}}


def test_a_save_with_other_fields_hands_the_rating_to_the_save_task_and_never_to_a_file(config):
    writer = _RatingWriter()

    path, result, events, queued = _album_rating_save(config, {"album_rating": "8", "title": "New Song"},
                                                      writer=writer)

    assert result["ok"] is True
    assert [event[2] for event in events if event[0] == "media"] == [{"title": "New Song"}]
    prepared = [event[1] for event in events if event[0] == "prepared"]
    assert prepared and all("album_rating" not in change["requested_values"] for change in prepared[0])
    assert writer.written == [], "the rating was written before the save's own transaction"
    assert queued[0]["album_ratings"] == {"account_id": 3, "ratings": {path: 8}}


@pytest.mark.parametrize("typed", ["11", "0", "eight", "7.5"])
def test_an_album_rating_outside_one_to_ten_is_refused_and_nothing_is_written(config, typed):
    writer = _RatingWriter()

    _path, result, events, queued = _album_rating_save(config, {"album_rating": typed}, writer=writer)

    assert result[1] == 400 and "rating" in result[0]["error"].lower()
    assert (writer.written, events, queued) == ([], [], [])


def test_an_album_rating_without_an_account_is_refused(config):
    _path, result, events, queued = _album_rating_save(config, {"album_rating": "8"})

    assert result[1] == 403
    assert (events, queued) == ([], [])


def test_a_rating_that_cannot_be_saved_fails_readably(config):
    class Failing(_RatingWriter):
        def write(self, ratings, connection=None):
            raise RuntimeError("database unavailable")

    _path, result, events, queued = _album_rating_save(config, {"album_rating": "8"}, writer=Failing())

    assert result[1] == 500 and result[0] == {"ok": False, "error": "The album rating could not be saved. Try again."}
    assert (events, queued) == ([], [])


def _approved_edit(config, tmp_path, monkeypatch, *, meanwhile, before_write=None, **options):
    """Two songs' titles saved over what the library read of them; ``meanwhile`` says what each real file holds now."""
    from mutagen.id3 import ID3, TIT2

    paths = [str(tmp_path / f"0{number} song.mp3") for number in (1, 2)]
    for path in paths:
        tags = ID3()
        tags.add(TIT2(encoding=3, text="Harbour Glass"))
        tags.save(path, padding=lambda _info: 200)
    read = {path: {"path": path, "title": "Harbour Glass", "album": "Album", "album_artist": "Artist", "artist": "Artist",
                   "size": Path(path).stat().st_size, "mtime": Path(path).stat().st_mtime} for path in paths}
    for path, title in meanwhile(paths).items():
        found = Path(path).stat()
        tags = ID3(path)
        tags["TIT2"].text = [title]
        tags.save(path, padding=lambda info: info.padding)
        os.utime(path, ns=(found.st_atime_ns, found.st_mtime_ns))
        assert Path(path).stat().st_size == found.st_size, "neither its size nor its time tells of the change"

    def titles():
        return [str(ID3(path)["TIT2"].text[0]) for path in paths]

    monkeypatch.setattr("music_app.services.metadata.read_metadata_for_file",
                        lambda path: {"title": str(ID3(str(path))["TIT2"].text[0]), "size": path.stat().st_size,
                                      "mtime": path.stat().st_mtime})
    asked_again, history = [], []

    @contextmanager
    def verified_media_write(path):
        if before_write is not None:
            before_write(path)
        yield

    def apply_repairs(path, repairs):
        tags = ID3(path)
        tags["TIT2"].text = [repairs["title"]]
        tags.save(path)
        return path, True, list(repairs)

    result = handle_edit_tags_request(
        structural_tag_edit_reservation=SimpleNamespace(
            stored_identity=lambda _path: None, read_again=lambda path, *, by_its_tags=False: asked_again.append((path, by_its_tags)), songs_checked=lambda _checked: None,
            verified_media_write=verified_media_write, release=lambda: None),
        album={"name": "Album", "album_artist": "Artist", "tracks": [{"path": path} for path in paths]},
        updates={path: {"title": "Harbor Glass"} for path in paths}, requested_track_paths=set(paths), config=config,
        logger=_logger_stub(), get_state=lambda: {"file_cache": read}, create_save_task=lambda _kind: "save-1",
        queue_finalize_save_task=lambda **_kwargs: None, apply_repairs_worker=apply_repairs,
        update_cache_entry_after_repairs=lambda path, entry, repairs: {**entry, **repairs},
        build_affected_album_dicts=lambda *_args, **_kwargs: [], load_separate_release_keys=lambda _config: set(),
        normalize_exception_value=str, append_log_history=lambda _config, entry: history.append(entry),
        log_app_event=lambda *_args, **_kwargs: None, structural_edit_fields=set(), edit_write_workers=1,
        save_track_exception_override=lambda *_args: "", approved_over=read, **options)
    return result, paths, titles(), asked_again, history


def test_a_tag_another_program_changed_is_not_written_over_though_the_files_size_and_time_say_nothing(
        config, tmp_path, monkeypatch):
    result, paths, titles, asked_again, history = _approved_edit(
        config, tmp_path, monkeypatch, meanwhile=lambda paths: {paths[1]: "Harbour Glass (Live)"})

    assert titles == ["Harbour Glass", "Harbour Glass (Live)"], "nothing of the save is written"
    payload, status = result
    assert (status, payload["code"], payload["changed_files"]) == (409, "tags_changed", [paths[1]])
    assert payload["error"] == "02 song.mp3 is no longer the file the library read, so nothing of this album was written."
    assert asked_again == [(paths[1], True)] and len(history) == 1


@pytest.mark.parametrize("whole", [False, True], ids=["partly", "all or nothing"])
def test_a_file_changed_between_the_check_and_its_own_write_is_left_alone(config, tmp_path, monkeypatch, whole):
    from mutagen.id3 import ID3

    def meanwhile(path):
        if path.endswith("02 song.mp3"):
            tags = ID3(path)
            tags["TIT2"].text = ["Harbour Glass (Live)"]
            tags.save(path)
            os.utime(path, (1_000_000, 1_000_000))

    result, paths, titles, _asked_again, _history = _approved_edit(
        config, tmp_path, monkeypatch, meanwhile=lambda _paths: {}, before_write=meanwhile, all_or_nothing=whole)

    if whole:  # the first file, written by then, gets its own title back though its size and time are the save's
        assert titles == ["Harbour Glass", "Harbour Glass (Live)"]
        return
    assert titles == ["Harbor Glass", "Harbour Glass (Live)"]
    assert [track["path"] for track in result["unsaved_tracks"]] == [paths[1]]


def test_files_that_hold_what_the_library_read_or_already_the_new_value_are_written(config, tmp_path, monkeypatch):
    result, _paths, titles, asked_again, _history = _approved_edit(
        config, tmp_path, monkeypatch, meanwhile=lambda paths: {paths[0]: "Harbor Glass"})

    assert result["ok"] is True and titles == ["Harbor Glass"] * 2 and asked_again == []
