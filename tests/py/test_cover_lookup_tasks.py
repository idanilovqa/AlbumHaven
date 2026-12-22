from __future__ import annotations

import json
import os
from datetime import datetime
from concurrent.futures import Future
from pathlib import Path
from threading import Event, Thread, current_thread

import pytest

import music_app.services.cover_lookup_tasks as task_service
from music_app.services.cover_lookup_jobs import build_cover_lookup_job_contract
from music_app.services.cover_lookup_tasks import (
    _merge_cover_lookup_task_with_notification,
    cancel_cover_lookup_task_payload,
    clear_completed_cover_lookup_tasks,
    create_cover_lookup_task,
    cover_lookup_result,
    finalize_cover_lookup_task_canceled,
    list_cover_lookup_tasks,
    mark_cover_lookup_task_notification_action_taken,
    reset_cover_lookup_runtime_state,
    update_cover_lookup_task,
)
from tests.py.runtime_testing import configure_test_app_paths


EXPECTED_ACTIVE_COVER_LOOKUP_MATCH_FIELDS = frozenset({
    "id",
    "source",
    "source_label",
    "lookup_group",
    "url",
    "thumbnail_url",
    "width",
    "height",
    "resolution",
    "area",
    "artist",
    "album",
    "year",
    "score",
    "album_url",
    "query_mode",
    "variant",
    "display_only",
    "art_kind",
    "art_label",
})
EXPECTED_MAX_ACTIVE_COVER_LOOKUP_STRING_CHARS = 2_048
EXPECTED_MAX_ACTIVE_COVER_LOOKUP_MATCHES_JSON_BYTES = 256 * 1_024


@pytest.fixture
def config(tmp_path, monkeypatch):
    paths = configure_test_app_paths(tmp_path, monkeypatch)
    paths["data_dir"].mkdir(parents=True, exist_ok=True)
    paths["music_dir"].mkdir(parents=True, exist_ok=True)
    return {
        "DATA_DIR": paths["data_dir"],
        "MUSIC_DIR": paths["music_dir"],
        "TESTING": True,
        "PERSISTENCE_BACKENDS": {"cover_lookup_tasks": "postgres"},
    }


@pytest.fixture(autouse=True)
def isolate_cover_lookup_runtime_state():
    reset_cover_lookup_runtime_state()
    yield
    reset_cover_lookup_runtime_state()


def test_cover_lookup_tasks_tests_do_not_use_flask_fixture_or_app_context():
    source = Path(__file__).read_text(encoding="utf-8")

    assert "tests.py." + "flask_fixtures" not in source
    assert "app." + "app_context(" not in source


def test_terminal_task_list_summary_preserves_actions_without_heavy_detail():
    from music_app.services import cover_lookup_tasks as task_service

    task = {
        "id": "completed-task",
        "status": "completed",
        "artist": "Artist",
        "album": "Album",
        "year": 2001,
        "progress": 100,
        "progress_label": "Completed",
        "message": "Found covers",
        "result_kind": "candidates-found",
        "notification_action_taken": False,
        "notification_completed_at": "2026-10-17T18:00:00+00:00",
        "track_paths": ["C:/Music/Artist/Album/01.flac"],
        "job_contract": {
            "job_kind": "save_remote_selection",
            "provider_state": "q" * 200_000,
        },
        "phase_timings_ms": {"lookup": 123},
        "possible_matches": [
            {"id": "front", "art_kind": "cover", "debug": "x" * 200_000},
            {"id": "booklet", "art_kind": "other", "debug": "y" * 200_000},
        ],
        "album_payload": {
            "album_id": 41,
            "key": "artist::album",
            "name": "Album",
            "album_artist": "Artist",
            "year": 2001,
            "cover_path": "C:/Music/Artist/Album/cover.jpg",
            "tracks": [
                {
                    "path": "C:/Music/Artist/Album/01.flac",
                    "title": "Track",
                    "embedded_art": "z" * 200_000,
                },
            ],
            "gallery_groups": ["unused-heavy-detail" * 10_000],
        },
    }

    summary = task_service.summarize_cover_lookup_task_for_list(task)

    assert summary["id"] == "completed-task"
    assert summary["status"] == "completed"
    assert summary["possible_match_count"] == 2
    assert "possible_matches" not in summary
    assert "track_paths" not in summary
    assert "job_contract" not in summary
    assert summary["job_kind"] == "save_remote_selection"
    assert "phase_timings_ms" not in summary
    assert summary["album_payload"] == {
        "album_id": 41,
        "key": "artist::album",
        "name": "Album",
        "album_artist": "Artist",
        "year": 2001,
        "cover_path": "C:/Music/Artist/Album/cover.jpg",
    }
    assert "tracks" not in summary["album_payload"]
    assert "01.flac" not in json.dumps(summary)
    assert len(json.dumps(summary).encode("utf-8")) < 4_096


def test_terminal_task_list_summaries_keep_album_identity_and_artwork_isolated():
    from music_app.services import cover_lookup_tasks as task_service

    tasks = [
        {
            "id": "angels-task",
            "status": "completed",
            "album_payload": {
                "album_id": 41,
                "key": "black-obelisk::angels::2005",
                "name": "Ангелы",
                "album_artist": "Чёрный Обелиск",
                "cover_path": "C:/Music/Black Obelisk/Angels/cover.jpg",
                "tracks": [{"path": "C:/Music/Black Obelisk/Angels/01.flac"}],
            },
        },
        {
            "id": "garip-task",
            "status": "completed",
            "album_payload": {
                "album_id": 84,
                "key": "altin-gun::garip::2026",
                "name": "Garip",
                "album_artist": "Altın Gün",
                "cover_path": "C:/Music/Altin Gun/Garip/cover.jpg",
                "tracks": [{"path": "C:/Music/Altin Gun/Garip/01.flac"}],
            },
        },
    ]

    summaries = [
        task_service.summarize_cover_lookup_task_for_list(task) for task in tasks
    ]

    assert [summary["id"] for summary in summaries] == ["angels-task", "garip-task"]
    assert [summary["album_payload"]["album_id"] for summary in summaries] == [41, 84]
    assert [summary["album_payload"]["key"] for summary in summaries] == [
        "black-obelisk::angels::2005",
        "altin-gun::garip::2026",
    ]
    assert [summary["album_payload"]["cover_path"] for summary in summaries] == [
        "C:/Music/Black Obelisk/Angels/cover.jpg",
        "C:/Music/Altin Gun/Garip/cover.jpg",
    ]
    assert all("tracks" not in summary["album_payload"] for summary in summaries)


def test_task_list_uses_compact_persisted_summaries(monkeypatch):
    from music_app.services import cover_lookup_tasks as task_service

    monkeypatch.setattr(
        task_service,
        "load_cover_lookup_notification_summaries",
        lambda config: [
            {
                "id": "compact-persisted-task",
                "status": "completed",
                "album": "Compact Album",
                "possible_match_count": 8,
                "notification_action_taken": False,
            }
        ],
        raising=False,
    )
    monkeypatch.setattr(
        task_service,
        "load_cover_lookup_notifications",
        lambda config: (_ for _ in ()).throw(
            AssertionError("task lists must not load full persisted notification payloads")
        ),
    )

    assert task_service.list_cover_lookup_task_summaries(config={}) == [
        {
            "id": "compact-persisted-task",
            "status": "completed",
            "album": "Compact Album",
            "possible_match_count": 8,
            "notification_action_taken": False,
        }
    ]


@pytest.fixture
def notification_store(monkeypatch):
    """The real Postgres notification adapter over an ops.cover_lookup_tasks double."""
    from contextlib import contextmanager

    from music_app.services import cover_lookup_notifications, cover_lookup_tasks_postgres

    database = _NotificationStoreDatabase()
    monkeypatch.setattr(cover_lookup_notifications, "select_runtime_persistence_adapter", lambda *_args: None)
    monkeypatch.setattr(cover_lookup_tasks_postgres, "Jsonb", None)

    @contextmanager
    def pooled_connection(_database_url, **_options):
        yield database

    monkeypatch.setattr(cover_lookup_tasks_postgres, "_pooled_connection", pooled_connection)
    reset_cover_lookup_runtime_state()
    return {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated.invalid/cover-lookup-store"}, database


def test_task_list_terminalizes_stale_persisted_running_task_and_keeps_its_stored_payload(notification_store):
    config, database = notification_store
    stale_task = {
        "id": "orphaned-task",
        "status": "running",
        "artist": "Perelandra",
        "album": "Eden",
        "progress": 45,
        "created_at": "2020-01-01T00:00:00+00:00",
        "updated_at": "2020-01-01T00:00:00+00:00",
        "album_payload": {"key": "perelandra::eden", "tracks": [{"path": "Perelandra/Eden/01.flac"}]},
        "track_paths": ["Perelandra/Eden/01.flac"],
        "possible_matches": [{"id": "caa-1", "art_kind": "cover", "url": "https://covers.example/1.jpg"}],
    }
    task_service.upsert_cover_lookup_notifications(config, [(stale_task, 1)])

    summaries = task_service.list_cover_lookup_task_summaries(config=config)

    assert summaries[0]["id"] == "orphaned-task"
    assert summaries[0]["status"] == "failed"
    assert summaries[0]["result_kind"] == "interrupted"
    assert summaries[0]["progress_label"] == "Interrupted"
    assert "stopped before it could finish" in summaries[0]["message"].casefold()
    stored = database.rows["orphaned-task"]
    assert stored["status"] == "failed"
    # Recovery changes only the status fields; the full task the summary omits survives.
    assert {key: stored["payload"][key] for key in ("album_payload", "track_paths", "possible_matches", "progress")} == {
        "album_payload": stale_task["album_payload"],
        "track_paths": stale_task["track_paths"],
        "possible_matches": stale_task["possible_matches"],
        "progress": 100,
    }
    assert stored["payload"]["result_kind"] == "interrupted"


def test_notification_count_reconciles_stale_persisted_tasks(monkeypatch):
    persisted = {"status": "running"}
    reconciliations = []

    def reconcile(_config, *, stale_before, completed_at):
        reconciliations.append((stale_before, completed_at))
        persisted["status"] = "failed"
        return {"orphaned-task"}

    monkeypatch.setattr(
        task_service,
        "interrupt_stale_cover_lookup_notifications",
        reconcile,
        raising=False,
    )
    monkeypatch.setattr(
        task_service,
        "count_cover_lookup_notifications",
        lambda _config: {
            "total_count": 1,
            "active_count": int(persisted["status"] == "running"),
            "finished_count": int(persisted["status"] == "failed"),
        },
    )

    assert task_service.count_cover_lookup_task_notifications(config={}) == {
        "total_count": 1,
        "active_count": 0,
        "finished_count": 1,
    }
    task_service.count_cover_lookup_task_notifications(config={})
    assert len(reconciliations) == 1


def test_notification_page_reconciles_stale_persisted_tasks(monkeypatch):
    persisted = {
        "id": "orphaned-task",
        "status": "running",
        "updated_at": "2020-01-01T00:00:00+00:00",
    }

    def reconcile(_config, *, stale_before, completed_at):
        persisted.update(
            status="failed",
            result_kind="interrupted",
            progress_label="Interrupted",
            finished_at=completed_at.isoformat(),
        )
        return {"orphaned-task"}

    monkeypatch.setattr(
        task_service,
        "interrupt_stale_cover_lookup_notifications",
        reconcile,
        raising=False,
    )
    monkeypatch.setattr(
        task_service,
        "load_cover_lookup_notification_summary_page",
        lambda _config, **_kwargs: {
            "items": [dict(persisted)],
            "next_cursor": None,
            "counts": {"total_count": 1, "active_count": 0, "finished_count": 1},
        },
    )

    page = task_service.load_cover_lookup_task_summary_page(
        config={}, limit=50, cursor=None, active_only=False
    )

    assert page["items"][0]["status"] == "failed"
    assert page["items"][0]["result_kind"] == "interrupted"


def test_notification_reconciliation_interrupts_stale_live_worker(monkeypatch, config):
    task_id, cancel_event = create_cover_lookup_task(
        {"album_artist": "Perelandra", "name": "Eden"}, set()
    )
    update_cover_lookup_task(
        task_id,
        config=config,
        status="running",
        created_at="2020-01-01T00:00:00+00:00",
        started_at="2020-01-01T00:00:00+00:00",
        updated_at="2020-01-01T00:00:00+00:00",
    )
    monkeypatch.setattr(
        task_service,
        "interrupt_stale_cover_lookup_notifications",
        lambda *_args, **_kwargs: set(),
        raising=False,
    )
    monkeypatch.setattr(
        task_service,
        "_save_cover_lookup_notification_tasks",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        task_service,
        "count_cover_lookup_notifications",
        lambda _config: {"total_count": 1, "active_count": 0, "finished_count": 1},
    )

    task_service.count_cover_lookup_task_notifications(config=config)

    assert cancel_event.is_set()
    assert cover_lookup_result(task_id)["status"] == "failed"
    assert cover_lookup_result(task_id)["result_kind"] == "interrupted"


def test_failed_worker_future_terminalizes_live_task(monkeypatch, config):
    monkeypatch.setattr(
        task_service,
        "_save_cover_lookup_notification_tasks",
        lambda *_args, **_kwargs: None,
    )
    task_id, cancel_event = create_cover_lookup_task(
        {"album_artist": "Perelandra", "name": "Eden"}, set()
    )
    worker_future = Future()
    task_service.register_cover_lookup_future(task_id, worker_future, config=config)

    worker_future.set_exception(RuntimeError("worker stopped"))

    task = cover_lookup_result(task_id)
    assert cancel_event.is_set()
    assert task["status"] == "failed"
    assert task["result_kind"] == "interrupted"
    assert task["progress_label"] == "Interrupted"


def test_superseded_candidate_future_cannot_fail_active_cover_save(monkeypatch, config):
    monkeypatch.setattr(
        task_service,
        "_save_cover_lookup_notification_tasks",
        lambda *_args, **_kwargs: None,
    )
    task_id, cancel_event = create_cover_lookup_task(
        {"album_artist": "Rush", "name": "A Farewell to Kings"}, set()
    )
    candidate_future = Future()
    task_service.register_cover_lookup_future(task_id, candidate_future, config=config)
    update_cover_lookup_task(
        task_id,
        status="running",
        progress_label="Saving art",
        job_contract=build_cover_lookup_job_contract("save_remote_selection"),
    )

    candidate_future.set_exception(RuntimeError("superseded lookup worker stopped"))

    task = cover_lookup_result(task_id)
    assert not cancel_event.is_set()
    assert task["status"] == "running"
    assert task["progress_label"] == "Saving art"
    assert task["job_contract"]["job_kind"] == "save_remote_selection"


def test_failed_cover_save_future_reports_a_save_failure(monkeypatch, config):
    monkeypatch.setattr(
        task_service,
        "_save_cover_lookup_notification_tasks",
        lambda *_args, **_kwargs: None,
    )
    task_id, _cancel_event = create_cover_lookup_task(
        {"album_artist": "Rush", "name": "A Farewell to Kings"}, set()
    )
    update_cover_lookup_task(
        task_id,
        status="running",
        progress_label="Saving art",
        job_contract=build_cover_lookup_job_contract("save_remote_selection"),
    )
    save_future = Future()
    task_service.register_cover_lookup_future(task_id, save_future, config=config)

    save_future.set_exception(RuntimeError("save worker stopped"))

    task = cover_lookup_result(task_id)
    assert task["status"] == "failed"
    assert task["result_kind"] == "save-failed"
    assert task["progress_label"] == "Save failed"
    assert "save worker stopped" in task["message"].casefold()


def test_failed_future_does_not_resurrect_cleared_terminal_task(monkeypatch):
    monkeypatch.setattr(
        task_service,
        "_save_cover_lookup_notification_tasks",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        task_service,
        "delete_cover_lookup_notifications",
        lambda *_args, **_kwargs: set(),
    )
    task_id, _cancel_event = create_cover_lookup_task(
        {"album_artist": "Perelandra", "name": "Eden"}, set()
    )
    worker_future = Future()
    task_service.register_cover_lookup_future(task_id, worker_future)
    update_cover_lookup_task(task_id, status="failed")
    assert clear_completed_cover_lookup_tasks([task_id]) == 1

    worker_future.set_exception(RuntimeError("late worker failure"))

    assert cover_lookup_result(task_id) == {}


def test_notification_reconciliation_keeps_recent_candidate_worker_alive(
    monkeypatch, config
):
    task_id, cancel_event = create_cover_lookup_task(
        {"album_artist": "Perelandra", "name": "Eden"}, set()
    )
    update_cover_lookup_task(
        task_id,
        config=config,
        status="running",
        started_at="2020-01-01T00:00:00+00:00",
        candidate_updated_at="2999-01-01T00:00:00+00:00",
    )
    monkeypatch.setattr(
        task_service,
        "interrupt_stale_cover_lookup_notifications",
        lambda *_args, **_kwargs: set(),
    )
    monkeypatch.setattr(
        task_service,
        "_save_cover_lookup_notification_tasks",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        task_service,
        "count_cover_lookup_notifications",
        lambda _config: {"total_count": 1, "active_count": 1, "finished_count": 0},
    )

    task_service.count_cover_lookup_task_notifications(config=config)

    assert not cancel_event.is_set()
    assert cover_lookup_result(task_id)["status"] == "running"


def test_notification_reconciliation_uses_newest_activity_timestamp(
    monkeypatch, config
):
    task_id, cancel_event = create_cover_lookup_task(
        {"album_artist": "Perelandra", "name": "Eden"}, set()
    )
    update_cover_lookup_task(
        task_id,
        config=config,
        status="running",
        candidate_updated_at="2020-01-01T00:00:00+00:00",
        updated_at="2999-01-01T00:00:00+00:00",
    )
    monkeypatch.setattr(
        task_service,
        "interrupt_stale_cover_lookup_notifications",
        lambda *_args, **_kwargs: set(),
    )
    monkeypatch.setattr(
        task_service,
        "_save_cover_lookup_notification_tasks",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        task_service,
        "count_cover_lookup_notifications",
        lambda _config: {"total_count": 1, "active_count": 1, "finished_count": 0},
    )

    task_service.count_cover_lookup_task_notifications(config=config)

    assert not cancel_event.is_set()
    assert cover_lookup_result(task_id)["status"] == "running"


def test_running_transition_records_fresh_activity_timestamp(monkeypatch):
    monkeypatch.setattr(
        task_service,
        "_save_cover_lookup_notification_tasks",
        lambda *_args, **_kwargs: None,
    )
    task_id, _cancel_event = create_cover_lookup_task(
        {"album_artist": "Perelandra", "name": "Eden"}, set()
    )
    update_cover_lookup_task(task_id, status="completed")

    update_cover_lookup_task(
        task_id,
        status="running",
        job_contract=build_cover_lookup_job_contract("save_remote_selection"),
    )

    task = cover_lookup_result(task_id)
    assert task["status"] == "running"
    assert task["updated_at"]


def test_failed_lookup_can_transition_to_remote_cover_save(monkeypatch):
    monkeypatch.setattr(
        task_service,
        "_save_cover_lookup_notification_tasks",
        lambda *_args, **_kwargs: None,
    )
    task_id, _cancel_event = create_cover_lookup_task(
        {"album_artist": "Perelandra", "name": "Eden"}, set()
    )
    update_cover_lookup_task(
        task_id,
        status="failed",
        result_kind="interrupted",
        message="Cover art lookup stopped before it could finish.",
        possible_matches=[],
    )

    update_cover_lookup_task(
        task_id,
        status="running",
        progress=100,
        progress_label="Saving art",
        job_contract=build_cover_lookup_job_contract("save_remote_selection"),
    )

    task = cover_lookup_result(task_id)
    assert task["status"] == "running"
    assert task["job_contract"]["job_kind"] == "save_remote_selection"
    assert task["progress_label"] == "Saving art"


def test_timeout_failure_cannot_be_reversed_by_late_worker_completion(monkeypatch):
    monkeypatch.setattr(
        task_service,
        "_save_cover_lookup_notification_tasks",
        lambda *_args, **_kwargs: None,
    )
    task_id, _cancel_event = create_cover_lookup_task(
        {"album_artist": "Perelandra", "name": "Eden"}, set()
    )
    update_cover_lookup_task(
        task_id,
        status="failed",
        result_kind="interrupted",
        message="Cover art lookup stopped before it could finish.",
    )

    update_cover_lookup_task(
        task_id,
        status="completed",
        result_kind="possible-matches",
        message="Late worker completion.",
        possible_matches=[{"id": "late-provider-result"}],
    )
    update_cover_lookup_task(
        task_id,
        possible_matches=[{"id": "late-progressive-provider-result"}],
    )

    task = cover_lookup_result(task_id)
    assert task["status"] == "failed"
    assert task["result_kind"] == "interrupted"
    assert task["message"] == "Cover art lookup stopped before it could finish."
    assert task["possible_matches"] == []


def test_live_terminal_completion_beats_stale_persisted_running_timestamp():
    created_at = "2026-07-21T14:18:16.697629+00:00"
    finished_at = "2026-07-21T14:18:34.401339+00:00"

    merged = _merge_cover_lookup_task_with_notification(
        {
            "id": "transitioning-task",
            "status": "completed",
            "created_at": created_at,
            "finished_at": finished_at,
        },
        {
            "id": "transitioning-task",
            "status": "running",
            "created_at": created_at,
            "notification_completed_at": created_at,
        },
    )

    assert merged is not None
    assert merged["notification_completed_at"] == finished_at


def _album_payload(track_path: Path) -> dict[str, object]:
    return {
        "name": "Test Album",
        "album_artist": "Test Artist",
        "year": 2001,
        "edition": "",
        "tracks": [{"path": str(track_path)}],
    }


def _install_fake_notification_adapter(monkeypatch, config, initial_tasks=None):
    persisted_tasks = list(initial_tasks or [])

    class FakeAdapter:
        def __init__(self, _config):
            pass

        def load_notifications(self):
            return list(persisted_tasks)

        def load_notification(self, task_id):
            return next((task for task in persisted_tasks if task["id"] == task_id), None)

        def load_reusable_notification(self, track_paths, *, manual_urls, excluded_task_ids):
            normalize = lambda paths: sorted(os.path.normcase(str(Path(path).resolve())) for path in paths)
            matches = [task for task in persisted_tasks if (
                task["id"] not in excluded_task_ids
                and task.get("status") in {"completed", "failed", "canceled"}
                and not task.get("internal")
                and normalize(task.get("track_paths", [])) == normalize(track_paths)
            )]
            matches.sort(key=lambda task: (
                set(task.get("manual_urls", [])) == set(manual_urls),
                task.get("finished_at", ""), task["id"],
            ), reverse=True)
            return matches[0] if matches else None

        def save_notifications(self, tasks):
            persisted_tasks[:] = list(tasks)

    monkeypatch.setattr(
        "music_app.services.cover_lookup_notifications.CoverLookupTasksPostgresAdapter",
        FakeAdapter,
    )
    monkeypatch.setattr(
        "music_app.services.cover_lookup_notifications.select_runtime_persistence_adapter",
        lambda _seam_id, _config: type(
            "Selection",
            (),
            {"effective_backend": "postgres"},
        )(),
    )
    config["PERSISTENCE_BACKENDS"] = {"cover_lookup_tasks": "postgres"}
    return persisted_tasks


@pytest.mark.parametrize("preferred_task_id", ["", "  "])
@pytest.mark.parametrize("manual_urls", [[], ["https://covers.example/new.jpg"]])
def test_gallery_lookup_reuses_terminal_notification_when_manual_urls_change(
    config,
    monkeypatch,
    preferred_task_id,
    manual_urls,
):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    other_track_path = track_path.with_name("different.mp3")
    completed_id = "completed-same-album"
    _install_fake_notification_adapter(monkeypatch, config, [
        {
            "id": completed_id,
            "status": "completed",
            "artist": "Test Artist",
            "album": "Test Album",
            "track_paths": [str(track_path).swapcase() if os.name == "nt" else str(track_path)],
            "created_at": "2026-05-17T00:00:00+00:00",
            "finished_at": "2026-05-17T00:01:00+00:00",
            "started_at": "2026-05-17T00:00:01+00:00",
            "progress": 100,
            "progress_label": "Interrupted",
            "result_kind": "interrupted",
            "notification_action_taken": True,
            "possible_matches": [{"id": "cached", "url": "https://covers.example/front.jpg"}],
            "best_candidate_id": "cached",
            "manual_urls": ["https://covers.example/previous.jpg"],
        },
        {
            "id": "different-files-same-labels",
            "status": "completed",
            "artist": "Test Artist",
            "album": "Test Album",
            "track_paths": [str(other_track_path)],
            "created_at": "2026-05-18T00:00:00+00:00",
            "finished_at": "2026-05-18T00:01:00+00:00",
        },
    ])

    task_id, _cancel_event = create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
        manual_urls,
        config=config,
        preferred_task_id=preferred_task_id,
    )

    assert task_id == completed_id
    task = cover_lookup_result(task_id)
    assert task["status"] == "pending"
    assert task["progress"] == 0
    assert task["progress_label"] == "Queued"
    assert task["finished_at"] == ""
    assert task["started_at"] == ""
    assert task["result_kind"] == ""
    assert task["notification_action_taken"] is False
    assert task["best_candidate_id"] == "cached"
    assert task["created_at"] > "2026-05-18T00:00:00+00:00"
    assert task["notification_order_at"] == "2026-05-17T00:01:00+00:00"
    assert task["possible_matches"] == [{"id": "cached", "url": "https://covers.example/front.jpg"}]
    assert {task["id"] for task in list_cover_lookup_tasks(config=config)} == {
        completed_id,
        "different-files-same-labels",
    }
    assert [task["id"] for task in list_cover_lookup_tasks(config=config)] == [
        "different-files-same-labels", completed_id,
    ]


@pytest.mark.parametrize("preferred_task_id", ["", "completed-public-lookup"])
def test_internal_cover_save_does_not_repurpose_public_notification(
    config, monkeypatch, preferred_task_id,
):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    public_task = {
        "id": "completed-public-lookup",
        "status": "completed",
        "track_paths": [str(track_path)],
        "created_at": "2026-05-17T00:00:00+00:00",
        "finished_at": "2026-05-17T00:01:00+00:00",
    }
    persisted = _install_fake_notification_adapter(monkeypatch, config, [public_task])

    task_id, _ = create_cover_lookup_task(
        _album_payload(track_path), {str(track_path)}, config=config,
        internal=True, preferred_task_id=preferred_task_id,
    )

    assert task_id != public_task["id"]
    assert cover_lookup_result(task_id)["internal"] is True
    assert persisted == [public_task]


def test_retry_preserves_full_known_candidate_inventory_after_reload_but_bounds_progress(config, monkeypatch):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    old = [{"id": f"old-{index}", "url": f"https://covers.example/old-{index}.jpg"} for index in range(80)]
    new = [{"id": f"new-{index}", "url": f"https://covers.example/new-{index}.jpg"} for index in range(100)]
    persisted = _install_fake_notification_adapter(monkeypatch, config, [{
        "id": "retained-gallery", "status": "completed", "track_paths": [str(track_path)],
        "possible_matches": old,
    }])

    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)}, config=config)
    assert task_id == "retained-gallery"
    assert persisted[0]["possible_matches"] == old
    update_cover_lookup_task(task_id, config=config, possible_matches=[*old, *new])
    durable = dict(persisted[0])
    assert durable["possible_matches"] == [*old, *new[:64]]
    reset_cover_lookup_runtime_state()

    reloaded = task_service.load_cover_lookup_notification(config, task_id)
    gallery_task = task_service.serialize_cover_lookup_task_payload(reloaded, include_retained_candidates=True)
    assert gallery_task["possible_matches"] == [*old, *new[:64]]
    polling_task = task_service.serialize_cover_lookup_task_payload(durable)
    assert polling_task["possible_matches"] == old[:64]


def test_manual_lookup_reuses_terminal_task_for_same_files_and_urls_without_preferred_id(
    config,
    monkeypatch,
):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    completed_id = "completed-manual-lookup"
    manual_urls = [
        "https://covers.example/front.jpg",
        "https://covers.example/back.jpg",
    ]
    _install_fake_notification_adapter(monkeypatch, config, [
        {
            "id": completed_id,
            "status": "completed",
            "artist": "Test Artist",
            "album": "Test Album",
            "track_paths": [str(track_path).swapcase()],
            "manual_urls": list(manual_urls),
            "created_at": "2026-05-17T00:00:00+00:00",
            "finished_at": "2026-05-17T00:01:00+00:00",
        },
        {
            "id": "different-manual-lookup",
            "status": "completed",
            "artist": "Test Artist",
            "album": "Test Album",
            "track_paths": [str(track_path)],
            "manual_urls": ["https://covers.example/different.jpg"],
            "created_at": "2026-05-18T00:00:00+00:00",
            "finished_at": "2026-05-18T00:01:00+00:00",
        },
    ])

    task_id, _cancel_event = create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
        list(reversed(manual_urls)),
        config=config,
    )

    assert task_id == completed_id
    assert cover_lookup_result(task_id)["status"] == "pending"
    assert {task["id"] for task in list_cover_lookup_tasks(config=config)} == {
        completed_id,
        "different-manual-lookup",
    }


def test_retry_reuses_preferred_terminal_notification_after_album_paths_change(config, monkeypatch):
    old_path = (config["MUSIC_DIR"] / "Eden" / "Perelandra Disc 1" / "01.mp3").resolve()
    current_path = (config["MUSIC_DIR"] / "Eden" / "Perelandra" / "01.mp3").resolve()
    task_id = "eden-interrupted-task"
    _install_fake_notification_adapter(
        monkeypatch,
        config,
        [{
            "id": task_id,
            "status": "failed",
            "result_kind": "interrupted",
            "track_paths": [str(old_path)],
            "created_at": "2026-10-20T00:00:00+00:00",
            "finished_at": "2026-10-20T01:58:00+00:00",
        }],
    )

    retried_id, _cancel_event = create_cover_lookup_task(
        _album_payload(current_path),
        {str(current_path)},
        config=config,
        preferred_task_id=task_id,
        allow_preferred_path_rebind=True,
    )

    assert retried_id == task_id
    assert cover_lookup_result(task_id)["status"] == "pending"
    assert cover_lookup_result(task_id)["track_paths"] == [str(current_path)]


def test_preferred_task_id_does_not_bypass_path_match_without_validated_rebind(config, monkeypatch):
    old_path = (config["MUSIC_DIR"] / "Artist A" / "Album A" / "01.mp3").resolve()
    unrelated_path = (config["MUSIC_DIR"] / "Artist B" / "Album B" / "01.mp3").resolve()
    preferred_id = "unrelated-terminal-task"
    _install_fake_notification_adapter(
        monkeypatch,
        config,
        [{
            "id": preferred_id,
            "status": "failed",
            "track_paths": [str(old_path)],
            "created_at": "2026-10-20T00:00:00+00:00",
            "finished_at": "2026-10-20T00:01:00+00:00",
        }],
    )

    task_id, _cancel_event = create_cover_lookup_task(
        _album_payload(unrelated_path),
        {str(unrelated_path)},
        config=config,
        preferred_task_id=preferred_id,
    )

    assert task_id != preferred_id


def test_cover_lookup_tasks_list_serializes_without_raw_bytes(config, monkeypatch):
    _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    reset_cover_lookup_runtime_state()
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(
        task_id,
        status="completed",
        finished_at="2026-05-18T00:00:00+00:00",
        possible_matches=[
            {
                "id": "candidate-1",
                "url": "https://images.example/cover.jpg",
                "prefetched_raw_bytes": b"skip-me",
            }
        ],
    )

    tasks = list_cover_lookup_tasks()

    assert [item["id"] for item in tasks] == [task_id]
    assert "prefetched_raw_bytes" not in json.dumps(tasks)


def test_terminal_task_serialization_sanitizes_without_truncating_final_matches(config, monkeypatch):
    _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    final_matches = [
        {
            "id": f"candidate-{index}",
            "url": f"https://images.example/{index}.jpg",
            "prefetched_raw_bytes": b"remove-me",
            **({
                "album": "Final Album " + ("x" * 5_000),
                "debug": {"raw_results": [{"name": "complete-terminal-detail"}]},
            } if index == 0 else {}),
        }
        for index in range(70)
    ]

    update_cover_lookup_task(
        task_id,
        config=config,
        status="completed",
        finished_at="2026-05-18T00:15:00+00:00",
        possible_matches=final_matches,
    )

    serialized = next(item for item in list_cover_lookup_tasks(config=config) if item["id"] == task_id)
    assert [match["id"] for match in serialized["possible_matches"]] == [
        f"candidate-{index}" for index in range(70)
    ]
    assert serialized["possible_matches"][0]["album"] == "Final Album " + ("x" * 5_000)
    assert serialized["possible_matches"][0]["debug"] == {
        "raw_results": [{"name": "complete-terminal-detail"}]
    }
    assert "prefetched_raw_bytes" not in json.dumps(serialized)


def test_running_task_serialization_bounds_and_deduplicates_partial_matches(config, monkeypatch):
    from music_app.services import cover_lookup_tasks as task_service

    _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    possible_matches = [
        {"id": "first", "url": "https://images.example/first.jpg"},
        {"id": "first", "url": "https://images.example/duplicate-id.jpg"},
        {"id": "duplicate-url", "url": "https://images.example/first.jpg"},
        *[
            {"id": f"candidate-{index}", "url": f"https://images.example/{index}.jpg"}
            for index in range(70)
        ],
    ]

    update_cover_lookup_task(
        task_id,
        config=config,
        status="running",
        possible_matches=possible_matches,
    )

    assert getattr(task_service, "MAX_ACTIVE_COVER_LOOKUP_MATCHES", None) == 64
    serialized = next(item for item in list_cover_lookup_tasks(config=config) if item["id"] == task_id)
    assert [match["id"] for match in serialized["possible_matches"]] == [
        "first",
        *[f"candidate-{index}" for index in range(63)],
    ]


def test_active_match_payload_is_allowlisted_and_bounded_by_bytes(config, monkeypatch):
    from music_app.services import cover_lookup_tasks as task_service

    assert getattr(task_service, "ACTIVE_COVER_LOOKUP_MATCH_FIELDS", None) == EXPECTED_ACTIVE_COVER_LOOKUP_MATCH_FIELDS
    assert (
        getattr(task_service, "MAX_ACTIVE_COVER_LOOKUP_STRING_CHARS", None)
        == EXPECTED_MAX_ACTIVE_COVER_LOOKUP_STRING_CHARS
    )
    assert (
        getattr(task_service, "MAX_ACTIVE_COVER_LOOKUP_MATCHES_JSON_BYTES", None)
        == EXPECTED_MAX_ACTIVE_COVER_LOOKUP_MATCHES_JSON_BYTES
    )
    persisted_tasks = _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    huge_text = "provider-detail-" + ("x" * 5_000)
    possible_matches = [
        {
            "id": f"candidate-{index}",
            "source": "discogs",
            "source_label": huge_text,
            "lookup_group": "discogs",
            "url": f"https://images.example/{index}.jpg",
            "thumbnail_url": f"https://images.example/{index}-thumb.jpg",
            "artist": huge_text,
            "album": huge_text,
            "year": 2001,
            "score": 0.9,
            "future_provider_payload": huge_text,
            "debug": {
                "raw_results": [
                    {"name": huge_text, "url": f"https://provider.example/{item_index}"}
                    for item_index in range(12)
                ],
                "probed_contenders": [
                    {"name": huge_text, "url": f"https://probe.example/{item_index}"}
                    for item_index in range(12)
                ],
                "nested_payload": {"body": huge_text},
            },
        }
        for index in range(64)
    ]

    update_cover_lookup_task(
        task_id,
        config=config,
        status="running",
        possible_matches=possible_matches,
    )

    listed_matches = list_cover_lookup_tasks(config=config)[0]["possible_matches"]
    persisted_matches = persisted_tasks[0]["possible_matches"]
    for bounded_matches in (listed_matches, persisted_matches):
        assert len(json.dumps(bounded_matches).encode("utf-8")) <= EXPECTED_MAX_ACTIVE_COVER_LOOKUP_MATCHES_JSON_BYTES
        assert all(set(match) <= EXPECTED_ACTIVE_COVER_LOOKUP_MATCH_FIELDS for match in bounded_matches)
        assert all(
            len(value) <= EXPECTED_MAX_ACTIVE_COVER_LOOKUP_STRING_CHARS
            for match in bounded_matches
            for value in match.values()
            if isinstance(value, str)
        )
        assert all("debug" not in match for match in bounded_matches)


def test_running_partial_snapshot_persists_and_supplements_matching_live_task(config, monkeypatch):
    persisted_tasks = _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})

    update_cover_lookup_task(
        task_id,
        config=config,
        status="running",
        progress=48,
        progress_label="Checking providers...",
        possible_matches=[{"id": "candidate-1", "url": "https://images.example/cover.jpg"}],
    )

    assert [task["id"] for task in persisted_tasks] == [task_id]
    assert persisted_tasks[0]["status"] == "running"
    assert persisted_tasks[0]["possible_matches"] == [
        {"id": "candidate-1", "url": "https://images.example/cover.jpg"}
    ]
    update_cover_lookup_task(
        task_id,
        status="running",
        progress=49,
        possible_matches=[{"id": "live-only", "url": "https://images.example/live.jpg"}],
    )
    assert cover_lookup_result(task_id)["possible_matches"] == [
        {"id": "live-only", "url": "https://images.example/live.jpg"}
    ]
    listed = list_cover_lookup_tasks(config=config)
    assert [task["id"] for task in listed] == [task_id]
    assert listed[0]["status"] == "running"
    assert listed[0]["progress"] == 49
    assert listed[0]["possible_matches"] == [
        {"id": "live-only", "url": "https://images.example/live.jpg"},
        {"id": "candidate-1", "url": "https://images.example/cover.jpg"}
    ]


def test_candidate_snapshot_diagnostic_preserves_task_candidates_and_notification(config, monkeypatch):
    persisted_tasks = _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})

    update_cover_lookup_task(
        task_id,
        config=config,
        status="running",
        possible_matches=[{
            "id": "candidate-1",
            "url": "https://images.example/cover.jpg",
        }],
        candidate_snapshot_diagnostic="durable_candidate_persistence_failed",
    )

    live_task = cover_lookup_result(task_id)
    listed_task = list_cover_lookup_tasks(config=config)[0]
    assert live_task["possible_matches"] == [{
        "id": "candidate-1",
        "url": "https://images.example/cover.jpg",
    }]
    assert listed_task["possible_matches"] == live_task["possible_matches"]
    assert listed_task["candidate_snapshot_diagnostic"] == (
        "durable_candidate_persistence_failed"
    )
    assert persisted_tasks[0]["candidate_snapshot_diagnostic"] == (
        "durable_candidate_persistence_failed"
    )


def test_older_running_persistence_cannot_overwrite_newer_completed_save(config, monkeypatch):
    from music_app.services import cover_lookup_tasks as task_service

    unrelated_task = {
        "id": "unrelated-completed-task",
        "status": "completed",
        "result_kind": "no-results",
        "finished_at": "2026-05-18T00:00:00+00:00",
    }
    persisted_tasks = [dict(unrelated_task)]
    older_load_entered = Event()
    release_older_save = Event()
    older_thread_errors: list[BaseException] = []

    def fake_load_notifications(_config):
        snapshot = [dict(task) for task in persisted_tasks]
        if current_thread().name == "older-running-persist":
            older_load_entered.set()
            if not release_older_save.wait(5):
                raise AssertionError("Timed out waiting to release the older persistence call")
        return snapshot

    def fake_save_notifications(_config, tasks):
        persisted_tasks[:] = [dict(task) for task in tasks]

    monkeypatch.setattr(task_service, "load_cover_lookup_notifications", fake_load_notifications)
    monkeypatch.setattr(task_service, "save_cover_lookup_notifications", fake_save_notifications)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})

    def persist_older_running_snapshot():
        try:
            update_cover_lookup_task(
                task_id,
                config=config,
                status="running",
                progress=52,
                possible_matches=[{"id": "older-partial"}],
            )
        except BaseException as exc:  # pragma: no cover - asserted below
            older_thread_errors.append(exc)

    older_thread = Thread(
        target=persist_older_running_snapshot,
        name="older-running-persist",
    )
    older_thread.start()
    assert older_load_entered.wait(5)

    try:
        update_cover_lookup_task(
            task_id,
            config=config,
            job_contract=build_cover_lookup_job_contract("save_remote_selection"),
            status="completed",
            progress=100,
            finished_at="2026-05-18T00:01:00+00:00",
            result_kind="cover-updated",
            selected_candidate_id="selected-candidate",
            possible_matches=[{"id": "selected-candidate"}],
        )
    finally:
        release_older_save.set()
        older_thread.join(5)

    assert older_thread.is_alive() is False
    assert older_thread_errors == []
    live_task = cover_lookup_result(task_id)
    assert live_task["status"] == "completed"
    assert live_task["job_contract"]["job_kind"] == "save_remote_selection"
    assert live_task["result_kind"] == "cover-updated"
    persisted_by_id = {str(task["id"]): task for task in persisted_tasks}
    assert persisted_by_id[task_id]["status"] == "completed"
    assert persisted_by_id[task_id]["job_contract"]["job_kind"] == "save_remote_selection"
    assert persisted_by_id[task_id]["result_kind"] == "cover-updated"
    assert persisted_by_id["unrelated-completed-task"] == unrelated_task


def test_persisted_running_snapshot_does_not_reappear_after_runtime_reset(config, monkeypatch):
    _install_fake_notification_adapter(
        monkeypatch,
        config,
        initial_tasks=[{
            "id": "persisted-running-task",
            "status": "running",
            "progress": 48,
            "possible_matches": [{"id": "candidate-1", "url": "https://images.example/cover.jpg"}],
        }],
    )

    reset_cover_lookup_runtime_state()

    assert list_cover_lookup_tasks(config=config) == []


def test_remote_save_transition_replaces_persisted_completed_lookup(config, monkeypatch):
    persisted_tasks = _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(
        task_id,
        config=config,
        status="completed",
        progress=100,
        possible_matches=[{"id": "candidate-1", "url": "https://images.example/cover.jpg"}],
        job_contract=build_cover_lookup_job_contract("candidate_lookup"),
    )

    update_cover_lookup_task(
        task_id,
        config=config,
        status="running",
        progress=92,
        progress_label="Saving selected cover art...",
        job_contract=build_cover_lookup_job_contract("save_remote_selection"),
    )

    persisted = next(task for task in persisted_tasks if task["id"] == task_id)
    assert persisted["status"] == "running"
    assert persisted["job_contract"]["job_kind"] == "save_remote_selection"


def test_candidate_lookup_finalizer_cannot_overwrite_successful_remote_save(config, monkeypatch):
    _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(
        task_id,
        config=config,
        job_contract=build_cover_lookup_job_contract("save_remote_selection"),
        status="completed",
        result_kind="cover-updated",
        selected_candidate_id="candidate-1",
    )

    finalized = finalize_cover_lookup_task_canceled(task_id, config=config)

    assert finalized["status"] == "completed"
    assert finalized["job_contract"]["job_kind"] == "save_remote_selection"
    assert finalized["result_kind"] == "cover-updated"
    assert finalized["selected_candidate_id"] == "candidate-1"


def test_cleared_successful_save_cannot_be_resurrected_by_delayed_candidate_finalizer(
    config,
    monkeypatch,
):
    from music_app.services import cover_lookup_tasks as task_service

    persisted_tasks = _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    candidate_worker_waiting = Event()
    release_candidate_worker = Event()
    finalizer_results: list[dict[str, object]] = []
    candidate_future = Future()

    def finish_delayed_candidate_worker():
        candidate_worker_waiting.set()
        if not release_candidate_worker.wait(5):
            raise AssertionError("Timed out waiting to release delayed candidate worker")
        finalizer_results.append(finalize_cover_lookup_task_canceled(task_id, config=config))

    candidate_worker = Thread(target=finish_delayed_candidate_worker)
    candidate_worker.start()
    assert candidate_worker_waiting.wait(5)
    task_service.register_cover_lookup_future(task_id, candidate_future)

    update_cover_lookup_task(
        task_id,
        config=config,
        job_contract=build_cover_lookup_job_contract("save_remote_selection"),
        status="completed",
        result_kind="cover-updated",
        selected_candidate_id="candidate-1",
    )
    assert [task["id"] for task in persisted_tasks] == [task_id]

    try:
        assert clear_completed_cover_lookup_tasks([task_id], config=config) == 1
    finally:
        release_candidate_worker.set()
        candidate_worker.join(5)
        candidate_future.set_result(None)

    assert candidate_worker.is_alive() is False
    assert finalizer_results == [{}]
    assert cover_lookup_result(task_id) == {}
    assert persisted_tasks == []
    assert list_cover_lookup_tasks(config=config) == []


def test_cleared_task_reclaims_tombstone_and_persistence_lock_after_last_future_finishes(
    config,
    monkeypatch,
    tmp_path: Path,
):
    from music_app.services import cover_lookup_tasks as task_service

    config["ALBUM_HAVEN_APP_DATABASE_URL"] = "postgresql://album_haven_app@localhost/test"
    monkeypatch.setattr(task_service, "upsert_cover_lookup_notifications", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        task_service,
        "delete_cover_lookup_notifications",
        lambda _config, task_ids: set(task_ids),
    )
    reset_cover_lookup_runtime_state()

    for index in range(3):
        track_path = tmp_path / f"album-{index}" / "song.mp3"
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
        task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
        candidate_future = Future()
        save_future = Future()
        task_service.register_cover_lookup_future(task_id, candidate_future)
        task_service.register_cover_lookup_future(task_id, save_future)
        update_cover_lookup_task(task_id, config=config, status="completed")

        assert clear_completed_cover_lookup_tasks([task_id], config=config) == 1
        assert task_id in task_service._COVER_LOOKUP_TASK_REVISIONS
        assert task_id in task_service._COVER_LOOKUP_PERSISTENCE_LOCKS
        assert cover_lookup_result(task_id) == {}

        candidate_future.set_result(None)
        assert task_id in task_service._COVER_LOOKUP_TASK_REVISIONS
        assert task_id in task_service._COVER_LOOKUP_PERSISTENCE_LOCKS
        update_cover_lookup_task(task_id, config=config, status="completed", message="late candidate")
        assert cover_lookup_result(task_id) == {}

        save_future.set_result(None)
        assert task_id not in task_service._COVER_LOOKUP_TASK_REVISIONS
        assert task_id not in task_service._COVER_LOOKUP_PERSISTENCE_LOCKS

    assert task_service._COVER_LOOKUP_TASK_REVISIONS == {}
    assert task_service._COVER_LOOKUP_PERSISTENCE_LOCKS == {}


def test_terminal_internal_task_is_reclaimed_without_affecting_clear_counts(tmp_path):
    from music_app.services import cover_lookup_tasks as task_service

    track_path = tmp_path / "Artist" / "Album" / "song.flac"
    task_id, _cancel = task_service.create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
        internal=True,
    )

    task_service.update_cover_lookup_task(
        task_id,
        status="completed",
        progress=100,
        finished_at="2026-08-04T00:00:00+00:00",
    )

    assert task_service.cover_lookup_result(task_id) == {}
    assert task_service.request_cover_lookup_task_stop(task_id) is False
    assert task_service.list_cover_lookup_tasks() == []
    assert task_service.clear_completed_cover_lookup_tasks() == 0


def test_late_candidate_worker_update_cannot_clobber_successful_remote_save(config, monkeypatch):
    _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(
        task_id,
        config=config,
        job_contract=build_cover_lookup_job_contract("save_remote_selection"),
        status="completed",
        result_kind="cover-updated",
        selected_candidate_id="candidate-1",
        possible_matches=[{"id": "candidate-1"}],
    )

    update_cover_lookup_task(
        task_id,
        config=config,
        job_contract=build_cover_lookup_job_contract("candidate_lookup"),
        status="completed",
        result_kind="candidates-found",
        selected_candidate_id="",
        possible_matches=[{"id": "late-candidate"}],
    )

    task = cover_lookup_result(task_id)
    assert task["job_contract"]["job_kind"] == "save_remote_selection"
    assert task["status"] == "completed"
    assert task["result_kind"] == "cover-updated"
    assert task["selected_candidate_id"] == "candidate-1"
    assert task["possible_matches"] == [{"id": "candidate-1"}]


def test_terminal_update_without_config_updates_live_memory_only(config):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    reset_cover_lookup_runtime_state()
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})

    update_cover_lookup_task(
        task_id,
        status="completed",
        finished_at="2026-05-18T00:30:00+00:00",
    )

    assert cover_lookup_result(task_id)["status"] == "completed"
    reset_cover_lookup_runtime_state()
    assert list_cover_lookup_tasks() == []


def test_notification_persistence_uses_explicit_config_without_flask_context(config, monkeypatch):
    from music_app.services import cover_lookup_tasks as task_service

    persisted_tasks: list[dict[str, object]] = []
    seen_configs: list[object] = []

    def fake_load_notifications(config):
        seen_configs.append(config)
        return list(persisted_tasks)

    def fake_save_notifications(config, tasks):
        seen_configs.append(config)
        persisted_tasks[:] = list(tasks)

    monkeypatch.setattr(task_service, "load_cover_lookup_notifications", fake_load_notifications)
    monkeypatch.setattr(task_service, "save_cover_lookup_notifications", fake_save_notifications)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    reset_cover_lookup_runtime_state()
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(
        task_id,
        status="failed",
        finished_at="2026-05-18T00:45:00+00:00",
        config=config,
    )
    reset_cover_lookup_runtime_state()

    listed = list_cover_lookup_tasks(config=config)
    marked = mark_cover_lookup_task_notification_action_taken(task_id, config=config)
    removed_count = clear_completed_cover_lookup_tasks([task_id], config=config)

    assert [item["id"] for item in listed] == [task_id]
    assert marked is not None
    assert marked["notification_action_taken"] is True
    assert removed_count == 1
    assert persisted_tasks == []
    assert seen_configs and set(map(id, seen_configs)) == {id(config)}


def test_cover_lookup_task_payload_exposes_portable_job_contract(config, monkeypatch):
    _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    reset_cover_lookup_runtime_state()
    task_id, _ = create_cover_lookup_task(
        _album_payload(track_path),
        {str(track_path)},
        manual_urls=[" https://images.example/manual.jpg "],
    )

    task = cover_lookup_result(task_id)
    serialized = list_cover_lookup_tasks()[0]

    expected_contract = {
        "schema_version": 1,
        "job_family": "cover_lookup",
        "job_kind": "candidate_lookup",
        "runtime_backend": "in_process_executor",
        "durability": "ephemeral",
        "provider_groups": [
            "music_services",
            "manual_urls",
            "bandcamp",
            "cover_art_archive",
            "discogs",
            "artist_website_fallback",
        ],
        "status_contract": {
            "task_id_field": "id",
            "status_field": "status",
            "cancel_requested_field": "cancel_requested",
        },
    }
    assert task["job_contract"] == expected_contract
    assert serialized["job_contract"] == expected_contract
    assert task["manual_urls"] == ["https://images.example/manual.jpg"]


def test_cover_lookup_tasks_notification_action_persists_after_runtime_reset(config, monkeypatch):
    persisted_tasks = _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    reset_cover_lookup_runtime_state()
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(
        task_id,
        config=config,
        status="failed",
        finished_at="2026-05-18T01:00:00+00:00",
    )
    reset_cover_lookup_runtime_state()

    marked = mark_cover_lookup_task_notification_action_taken(task_id, config=config)

    assert marked is not None
    assert marked["notification_action_taken"] is True
    assert persisted_tasks[0]["id"] == task_id
    assert persisted_tasks[0]["notification_action_taken"] is True


def test_cover_lookup_tasks_clear_completed_removes_persisted_notifications(config, monkeypatch):
    persisted_tasks = _install_fake_notification_adapter(monkeypatch, config)
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    reset_cover_lookup_runtime_state()
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(
        task_id,
        config=config,
        status="completed",
        finished_at="2026-05-18T02:00:00+00:00",
    )
    reset_cover_lookup_runtime_state()

    removed_count = clear_completed_cover_lookup_tasks([task_id], config=config)

    assert removed_count == 1
    assert persisted_tasks == []
    assert list_cover_lookup_tasks(config=config) == []


def test_cover_lookup_tasks_mark_action_taken_uses_postgres_selection_without_touching_file(
    config,
    monkeypatch,
):
    notifications_path = Path(config["DATA_DIR"]) / "cover_lookup_notifications.json"
    notifications_path.write_text(
        json.dumps({"tasks": [{"id": "stale-file-task", "status": "completed"}]}),
        encoding="utf-8",
    )
    persisted_tasks = [
        {
            "id": "postgres-task",
            "status": "completed",
            "finished_at": "2026-05-18T03:00:00+00:00",
        }
    ]

    class FakeAdapter:
        def __init__(self, _config):
            pass

        def load_notifications(self):
            return list(persisted_tasks)

        def save_notifications(self, tasks):
            persisted_tasks[:] = list(tasks)

    monkeypatch.setattr(
        "music_app.services.cover_lookup_notifications.CoverLookupTasksPostgresAdapter",
        FakeAdapter,
    )
    monkeypatch.setattr(
        "music_app.services.cover_lookup_notifications.select_runtime_persistence_adapter",
        lambda _seam_id, _config: type(
            "Selection",
            (),
            {"effective_backend": "postgres"},
        )(),
    )
    config["PERSISTENCE_BACKENDS"] = {"cover_lookup_tasks": "postgres"}

    reset_cover_lookup_runtime_state()
    # A lookup restored after a restart is only persisted; an ordered save names its chosen candidate.
    marked = mark_cover_lookup_task_notification_action_taken(
        "postgres-task", config=config, selected_candidate_id="candidate-2",
    )

    assert marked is not None
    assert marked["notification_action_taken"] is True
    assert marked["selected_candidate_id"] == "candidate-2"
    assert persisted_tasks[0]["id"] == "postgres-task"
    assert persisted_tasks[0]["notification_action_taken"] is True
    assert persisted_tasks[0]["selected_candidate_id"] == "candidate-2"
    assert json.loads(notifications_path.read_text(encoding="utf-8")) == {
        "tasks": [{"id": "stale-file-task", "status": "completed"}]
    }


def test_a_cover_chosen_while_its_search_runs_says_art_chosen_once_the_search_ends_with_no_results():
    """FTC-COVERS-037: a cover saved from a notification while its search still ran was kept, but the notification
    ended as "No covers found": the choice was dropped because the task had not ended yet."""
    reset_cover_lookup_runtime_state()
    task_id, _ = create_cover_lookup_task({"album_artist": "Artist", "name": "Album"}, set())
    update_cover_lookup_task(task_id, status="running", progress=10)

    mark_cover_lookup_task_notification_action_taken(task_id)
    assert task_service._is_actioned_cover_lookup_notification(cover_lookup_result(task_id)) is False, (
        "a running search does not read as acted on")

    update_cover_lookup_task(task_id, status="completed", progress=100, result_kind="no-results", possible_matches=[])
    finished = cover_lookup_result(task_id)
    assert finished["result_kind"] == "no-results"
    assert task_service._is_actioned_cover_lookup_notification(finished) is True


def test_a_search_canceled_after_a_cover_was_chosen_keeps_its_own_end():
    """The kept choice changes only how a finished search reads; a canceled one still reads canceled."""
    reset_cover_lookup_runtime_state()
    task_id, _ = create_cover_lookup_task({"album_artist": "Artist", "name": "Album"}, set())
    update_cover_lookup_task(task_id, status="running", progress=10)
    mark_cover_lookup_task_notification_action_taken(task_id)
    update_cover_lookup_task(task_id, status="canceled", result_kind="canceled")
    assert cover_lookup_result(task_id)["status"] == "canceled"


def test_mark_action_taken_for_track_paths_waits_for_matching_active_task(monkeypatch, tmp_path):
    matching_path = tmp_path / "Artist" / "Album" / "song.mp3"
    other_path = tmp_path / "Other" / "Album" / "song.mp3"
    tasks = [
        {
            "id": "completed-match",
            "status": "completed",
            "album_payload": {"tracks": [{"path": str(matching_path)}]},
        },
        {
            "id": "running-match",
            "status": "running",
            "track_paths": [str(matching_path)],
        },
        {
            "id": "completed-other",
            "status": "completed",
            "track_paths": [str(other_path)],
        },
    ]
    marked_ids = []
    monkeypatch.setattr(task_service, "load_cover_lookup_notifications", lambda _config: tasks)
    monkeypatch.setattr(
        task_service,
        "mark_cover_lookup_tasks_notification_action_taken",
        lambda task_ids, *, config: [marked_ids.append(task_id) or {"id": task_id} for task_id in task_ids],
    )
    reset_cover_lookup_runtime_state()

    marked = task_service.mark_cover_lookup_notifications_action_taken_for_track_paths(
        {str(matching_path)},
        config={"PERSISTENCE_BACKENDS": {"cover_lookup_tasks": "postgres"}},
    )

    assert marked_ids == []
    assert marked == []

    tasks[:] = [task for task in tasks if task["id"] != "running-match"]
    marked = task_service.mark_cover_lookup_notifications_action_taken_for_track_paths(
        {str(matching_path)},
        config={"PERSISTENCE_BACKENDS": {"cover_lookup_tasks": "postgres"}},
    )

    assert marked_ids == ["completed-match"]
    assert marked == [{"id": "completed-match"}]


def test_cover_lookup_tasks_clear_completed_keeps_early_provider_choice():
    task_id, _ = create_cover_lookup_task(
        {"album_artist": "Artist", "name": "Album"},
        set(),
    )
    update_cover_lookup_task(
        task_id,
        status="completed",
        result_kind="cover-updated",
        notification_action_taken=False,
        job_contract=build_cover_lookup_job_contract("save_remote_selection"),
    )

    assert clear_completed_cover_lookup_tasks(
        [task_id],
        actioned_only=True,
    ) == 0
    assert cover_lookup_result(task_id)["notification_action_taken"] is False


def test_cover_lookup_tasks_clear_completed_uses_postgres_selection_without_touching_file(
    config,
    monkeypatch,
):
    notifications_path = Path(config["DATA_DIR"]) / "cover_lookup_notifications.json"
    notifications_path.write_text(
        json.dumps({"tasks": [{"id": "stale-file-task", "status": "completed"}]}),
        encoding="utf-8",
    )
    persisted_tasks = [
        {
            "id": "postgres-task",
            "status": "completed",
            "finished_at": "2026-05-18T04:00:00+00:00",
        }
    ]

    class FakeAdapter:
        def __init__(self, _config):
            pass

        def load_notifications(self):
            return list(persisted_tasks)

        def save_notifications(self, tasks):
            persisted_tasks[:] = list(tasks)

    monkeypatch.setattr(
        "music_app.services.cover_lookup_notifications.CoverLookupTasksPostgresAdapter",
        FakeAdapter,
    )
    monkeypatch.setattr(
        "music_app.services.cover_lookup_notifications.select_runtime_persistence_adapter",
        lambda _seam_id, _config: type(
            "Selection",
            (),
            {"effective_backend": "postgres"},
        )(),
    )
    config["PERSISTENCE_BACKENDS"] = {"cover_lookup_tasks": "postgres"}

    reset_cover_lookup_runtime_state()
    removed_count = clear_completed_cover_lookup_tasks(["postgres-task"], config=config)

    assert removed_count == 1
    assert persisted_tasks == []
    assert json.loads(notifications_path.read_text(encoding="utf-8")) == {
        "tasks": [{"id": "stale-file-task", "status": "completed"}]
    }


def test_cancel_cover_lookup_task_payload_marks_running_task_cancel_requested(config):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    reset_cover_lookup_runtime_state()
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(
        task_id,
        status="running",
        progress=62,
        progress_label="Checking Bandcamp...",
        message="Still searching...",
    )

    outcome, payload = cancel_cover_lookup_task_payload(task_id)

    assert outcome == "canceled"
    assert payload is not None
    assert payload["id"] == task_id
    assert payload["status"] == "running"
    assert payload["cancel_requested"] is True
    assert payload["progress_label"] == "Canceling..."
    assert payload["message"] == "Cancel requested. Finishing the current step..."


def test_cancel_running_cover_lookup_task_does_not_cancel_registered_future(config):
    from music_app.services import cover_lookup_tasks as task_service

    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    registered_future = Future()
    task_service.register_cover_lookup_future(task_id, registered_future)
    update_cover_lookup_task(task_id, status="running")

    outcome, payload = cancel_cover_lookup_task_payload(task_id)

    assert outcome == "canceled"
    assert payload is not None
    assert payload["status"] == "running"
    assert registered_future.cancelled() is False


def _running_task(config):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    reset_cover_lookup_runtime_state()
    task_id, cancel_event = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(task_id, status="running", progress=62, progress_label="Checking Bandcamp...")
    return task_id, cancel_event


@pytest.mark.parametrize("ended", ["completed", "failed", "canceled"])
def test_cancel_of_a_search_that_ended_changes_nothing_and_answers_finished(config, ended):
    task_id, cancel_event = _running_task(config)
    update_cover_lookup_task(task_id, status=ended, progress=100, progress_label=ended.title())
    before = cover_lookup_result(task_id)

    outcome, payload = cancel_cover_lookup_task_payload(task_id)

    assert outcome == "finished"
    assert payload["status"] == ended
    assert cover_lookup_result(task_id) == before
    assert cancel_event.is_set() is False


def test_cancel_after_the_worker_claimed_its_completion_answers_finished(config):
    task_id, cancel_event = _running_task(config)
    assert task_service.claim_cover_lookup_completion(task_id, cancel_event) is True

    outcome, payload = cancel_cover_lookup_task_payload(task_id)

    # The worker is writing its result: the cancel neither stops it nor marks it "Canceling...".
    assert outcome == "finished"
    assert payload["status"] == "running"
    assert payload["cancel_requested"] is False
    assert payload["progress_label"] == "Checking Bandcamp..."
    assert cancel_event.is_set() is False


def test_a_cancel_before_the_worker_claims_its_completion_ends_the_search_canceled(config):
    task_id, cancel_event = _running_task(config)
    outcome, _payload = cancel_cover_lookup_task_payload(task_id)
    assert outcome == "canceled"

    # The worker's last step finds the cancel and ends the search canceled, never "completed".
    assert task_service.claim_cover_lookup_completion(task_id, cancel_event) is False
    finalize_cover_lookup_task_canceled(task_id)
    update_cover_lookup_task(task_id, status="completed", progress_label="Completed")

    assert cover_lookup_result(task_id)["status"] == "canceled"


def test_a_reused_task_starts_without_its_previous_runs_completion_claim(config):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    reset_cover_lookup_runtime_state()
    task_id, first_event = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(task_id, status="running")
    assert task_service.claim_cover_lookup_completion(task_id, first_event) is True
    update_cover_lookup_task(task_id, status="completed")
    reused_id, second_event = create_cover_lookup_task(
        _album_payload(track_path), {str(track_path)}, preferred_task_id=task_id,
    )
    assert reused_id == task_id and second_event is not first_event
    update_cover_lookup_task(task_id, status="running")

    outcome, _payload = cancel_cover_lookup_task_payload(task_id)

    assert outcome == "canceled"
    assert second_event.is_set() is True


def test_canceled_task_rejects_late_provider_completion(config):
    track_path = (config["MUSIC_DIR"] / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    task_id, _ = create_cover_lookup_task(_album_payload(track_path), {str(track_path)})
    update_cover_lookup_task(task_id, status="canceled", progress=100, possible_matches=[])
    update_cover_lookup_task(
        task_id,
        status="completed",
        progress_label="Completed",
        possible_matches=[{"id": "late-apple-result"}],
    )

    payload = cover_lookup_result(task_id)
    assert payload["status"] == "canceled"
    assert payload["possible_matches"] == []


def test_bounded_notification_reads_delegate_to_postgres_adapter(monkeypatch):
    from music_app.services import cover_lookup_notifications as notification_service

    calls = []

    class FakeAdapter:
        def count_notifications(self):
            calls.append(("count",))
            return {"total_count": 8, "active_count": 2, "finished_count": 6}

        def load_notification_summary_page(self, *, limit, cursor, active_only):
            calls.append(("page", limit, cursor, active_only))
            return {
                "items": [{"id": "task-8"}],
                "next_cursor": "next",
                "counts": {"total_count": 8, "active_count": 2, "finished_count": 6},
            }

    monkeypatch.setattr(
        notification_service,
        "_cover_lookup_notifications_adapter",
        lambda _config: FakeAdapter(),
    )

    assert notification_service.count_cover_lookup_notifications({})["total_count"] == 8
    page = notification_service.load_cover_lookup_notification_summary_page(
        {}, limit=20, cursor="cursor", active_only=True
    )
    assert page["items"] == [{"id": "task-8"}]
    assert calls == [("count",), ("page", 20, "cursor", True)]


def test_task_level_bounded_notification_reads_preserve_contract(monkeypatch):
    from music_app.services import cover_lookup_tasks as task_service

    counts = {"total_count": 4, "active_count": 1, "finished_count": 3}
    page = {"items": [{"id": "task-4"}], "next_cursor": None, "counts": counts}
    monkeypatch.setattr(
        task_service,
        "interrupt_stale_cover_lookup_notifications",
        lambda *_args, **_kwargs: set(),
    )
    monkeypatch.setattr(
        task_service,
        "count_cover_lookup_notifications",
        lambda config: counts if config == {"key": "value"} else None,
        raising=False,
    )
    monkeypatch.setattr(
        task_service,
        "load_cover_lookup_notification_summary_page",
        lambda config, *, limit, cursor, active_only, task_ids: page
        if (config, limit, cursor, active_only, task_ids)
        == ({"key": "value"}, 50, None, False, ())
        else None,
        raising=False,
    )

    assert task_service.count_cover_lookup_task_notifications(
        config={"key": "value"}
    ) == counts
    assert task_service.load_cover_lookup_task_summary_page(
        config={"key": "value"}, limit=50, cursor=None, active_only=False
    ) == page


class _Rows:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _NotificationStoreDatabase:
    """Stands in for ops.cover_lookup_tasks behind the real Postgres adapter: it
    answers the bootstrap check, the compact summary read, the per-task upsert
    and the in-place stale interrupt."""

    # The summary read returns these task fields, never the full stored payload.
    _SUMMARY_FIELDS = ("artist", "album", "progress", "progress_label", "message", "result_kind",
                       "started_at", "updated_at", "finished_at")

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, object]] = {}

    def _interrupt_stale(self, params):
        completed_at, message, _completed, finished_at, _message, _families, statuses, stale_before = params
        interrupted = []
        for task_key, row in self.rows.items():
            payload = row["payload"]
            activity = max(
                datetime.fromisoformat(str(payload[field]))
                for field in ("candidate_updated_at", "updated_at", "started_at", "created_at")
                if payload.get(field)
            )
            if row["status"] in statuses and activity <= stale_before:
                row["status"] = "failed"
                row["payload"] = {**payload, "status": "failed", "progress": 100, "progress_label": "Interrupted",
                                  "result_kind": "interrupted", "finished_at": finished_at.isoformat(),
                                  "message": message}
                interrupted.append({"task_key": task_key})
        return _Rows(interrupted)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def transaction(self):
        from contextlib import nullcontext

        return nullcontext()

    def execute(self, query, params=None):
        if "bootstrap_context_ready" in query:
            return _Rows([{"bootstrap_context_ready": 1}])
        if "insert into ops.cover_lookup_tasks" in query:
            task_key, status, *_rest, metadata = params
            self.rows[task_key] = {"status": status, "payload": dict(metadata["source_payload"])}
            return _Rows()
        if "update ops.cover_lookup_tasks" in query:
            return self._interrupt_stale(params)
        if "jsonb_strip_nulls" in query:
            return _Rows([
                {"task_summary": {
                    **{field: row["payload"][field] for field in self._SUMMARY_FIELDS if field in row["payload"]},
                    "id": task_key,
                    "status": row["status"],
                    "created_at": row["payload"].get("created_at"),
                }}
                for task_key, row in self.rows.items()
            ])
        raise AssertionError(f"unexpected cover lookup store statement: {query[:120]}")


def test_cover_lookup_notification_store_contract_opens_one_connection_per_call_at_any_task_count(monkeypatch):
    """Upserting tasks, and the stale recovery in the task summary list, each
    lease one connection however many tasks they touch."""
    from contextlib import contextmanager

    from music_app.services import cover_lookup_notifications, cover_lookup_tasks_postgres
    from tests.py.bounded_interactions import CountingConnection, OperationCounts, assert_plateau

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated.invalid/cover-lookup-store"}
    monkeypatch.setattr(cover_lookup_notifications, "select_runtime_persistence_adapter", lambda *_args: None)
    monkeypatch.setattr(cover_lookup_tasks_postgres, "Jsonb", None)
    current: dict[str, object] = {}

    @contextmanager
    def pooled_connection(_database_url, **_options):
        current["counts"].pool_leases += 1
        yield CountingConnection(current["database"], current["counts"])

    monkeypatch.setattr(cover_lookup_tasks_postgres, "_pooled_connection", pooled_connection)
    stale = "2026-01-01T00:00:00+00:00"

    def run(task_count: int) -> tuple[OperationCounts, OperationCounts]:
        reset_cover_lookup_runtime_state()
        database = current["database"] = _NotificationStoreDatabase()
        tasks = [({"id": f"task-{index:05d}", "status": "running", "artist": "Artist", "album": f"Album {index}",
                   "created_at": stale, "updated_at": stale}, 1) for index in range(task_count)]
        upsert = current["counts"] = OperationCounts()
        task_service.upsert_cover_lookup_notifications(config, tasks)
        assert len(database.rows) == task_count
        recovery = current["counts"] = OperationCounts()
        summaries = task_service.list_cover_lookup_task_summaries(config=config)
        assert len(summaries) == task_count
        assert {row["status"] for row in database.rows.values()} == {"failed"}
        assert {row["payload"]["result_kind"] for row in database.rows.values()} == {"interrupted"}
        return upsert, recovery

    small, large = run(5), run(500)

    assert (small[0].pool_leases, small[1].pool_leases) == (1, 3)
    assert_plateau([small[0].pool_leases, large[0].pool_leases], label="upsert connections")
    # One summary read, one in-place interrupt of every stale task, and one re-read.
    assert_plateau([small[1].pool_leases, large[1].pool_leases], label="stale recovery connections")


def test_admission_resolves_paths_without_holding_the_task_lock_request_routes_take(monkeypatch, tmp_path):
    # Freeze guard (BI-08): async Cover Look Up routes read tasks under this lock, so resolving
    # paths (filesystem work, slow on a network drive) inside it blocked the event loop.
    from music_app.services import cover_lookup_tasks as tasks

    album = tmp_path / "Album"
    album.mkdir()
    track = album / "01.flac"
    track.write_bytes(b"")
    monkeypatch.setattr(tasks, "_COVER_LOOKUP_TASKS", {
        "running": {"status": "running", "track_paths": [str(track)]},
        "internal": {"status": "running", "internal": True, "track_paths": [str(track)]},
    })
    resolved_under_lock = []
    real_resolve = tasks.Path.resolve

    def watched_resolve(self, *args, **kwargs):
        resolved_under_lock.append(tasks._COVER_LOOKUP_TASKS_LOCK.locked())
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(tasks.Path, "resolve", watched_resolve)

    assert tasks.cover_lookup_admission_state({str(track)}) == ("running", "")
    assert resolved_under_lock and not any(resolved_under_lock)


def test_guarded_notification_writes_share_one_connection_however_many_tasks_change(monkeypatch):
    # Freeze guard (BI-05): each task carrying a search generation opened its own connection, so a
    # request that touched N notifications opened N connections.
    from music_app.services import cover_lookup_notifications, cover_lookup_tasks as tasks
    from music_app.services.cover_lookup_tasks_postgres import CoverLookupTasksPostgresAdapter

    class _Cursor:
        def __init__(self, rows=()):
            self._rows = list(rows)

        def fetchone(self):
            return self._rows[0] if self._rows else None

    class _Connection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def execute(self, sql, params=None):
            if "bootstrap_context_ready" in str(sql).lower():
                return _Cursor([{"bootstrap_context_ready": 1}])
            return _Cursor()

    connections = []

    def connect(_url):
        connections.append(_Connection())
        return connections[-1]

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://isolated/test"}
    monkeypatch.setattr(
        cover_lookup_notifications, "_cover_lookup_notifications_adapter",
        lambda _config: CoverLookupTasksPostgresAdapter(config, connect=connect),
    )
    snapshots = []
    for index in range(5):
        task_id = f"task-{index}"
        monkeypatch.setitem(tasks._COVER_LOOKUP_TASK_REVISIONS, task_id, 1)
        snapshots.append(({
            "id": task_id, "status": "running", "type": "cover-art-lookup",
            "track_paths": [f"C:/Music/Album {index}/01.flac"], "search_generation": f"generation-{index}",
        }, 1))

    tasks._save_cover_lookup_notification_tasks(snapshots, config=config, guard_search_generation=True)

    assert len(connections) == 1
