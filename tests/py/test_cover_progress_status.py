"""Cover progress uses completed albums and includes preparation in elapsed time."""

from threading import RLock
from types import SimpleNamespace

import pytest

from music_app.services.cover_refresh_runtime import (
    build_cover_progress_status, _reset_cover_refresh_progress, execute_cover_refresh_request,
    _handle_cover_refresh_failure, cancel_cover_refresh,
)


def test_cover_progress_elapsed_includes_preparation_but_eta_uses_execution():
    status = build_cover_progress_status({
        "covers_in_progress": True,
        "covers_started_monotonic": 100.0,
        "covers_execution_started_monotonic": 160.0,
        "covers_processed": 25,
        "covers_total": 100,
    }, now=280.0)
    assert status["covers_elapsed_seconds"] == 180.0
    assert status["covers_estimated_remaining_seconds"] == 360.0


def test_cover_progress_unknown_timing_does_not_invent_eta():
    status = build_cover_progress_status({"covers_in_progress": True}, now=280.0)
    assert status["covers_elapsed_seconds"] is None
    assert status["covers_estimated_remaining_seconds"] is None


def test_post_scan_cover_handoff_projects_one_consistent_preparing_status():
    status = build_cover_progress_status({
        "covers_in_progress": False,
        "post_scan_cover_refresh_pending": True,
        "covers_started_monotonic": 100.0,
        "covers_execution_started_monotonic": 120.0,
        "covers_finished_monotonic": 200.0,
        "covers_run_mode": "background",
        "covers_outcome": "completed",
        "covers_processed": 5,
        "covers_completed": 5,
        "covers_total": 10,
        "covers_downloaded": 3,
        "covers_current_folder": "Old/Album",
    }, now=300.0)

    assert status["covers_in_progress"] is True
    assert status["covers_cancelable"] is False
    assert status["covers_phase"] == "preparing"
    assert status["covers_elapsed_seconds"] is None
    assert status["covers_estimated_remaining_seconds"] is None
    assert status["covers_run_mode"] == "unknown"
    assert status["covers_outcome"] == "running"
    assert status["covers_processed"] == 0
    assert status["covers_completed"] == 0
    assert status["covers_total"] == 0
    assert status["covers_downloaded"] == 0
    assert status["covers_current_folder"] == ""


def test_running_cover_refresh_is_cancelable():
    status = build_cover_progress_status({"covers_in_progress": True})

    assert status["covers_cancelable"] is True


def test_new_run_discards_previous_run_timing():
    state = {"covers_execution_started_monotonic": 10.0, "covers_finished_monotonic": 20.0}
    _reset_cover_refresh_progress(state, in_progress=True)
    assert state["covers_started_monotonic"] > 0
    assert state["covers_execution_started_monotonic"] is None
    assert state["covers_finished_monotonic"] is None
    assert build_cover_progress_status(state)["covers_estimated_remaining_seconds"] is None
    assert build_cover_progress_status(state)["covers_phase"] == "preparing"


def test_finished_run_elapsed_is_frozen_and_has_no_active_eta():
    status = build_cover_progress_status({
        "covers_in_progress": False,
        "covers_started_monotonic": 100.0,
        "covers_execution_started_monotonic": 160.0,
        "covers_finished_monotonic": 280.0,
        "covers_processed": 25,
        "covers_total": 100,
    }, now=900.0)
    assert status["covers_elapsed_seconds"] == 180.0
    assert status["covers_estimated_remaining_seconds"] is None
    assert status["covers_phase"] == "finished"


@pytest.mark.parametrize("fails", [False, True])
def test_executor_terminal_paths_freeze_timing(fails):
    state = {"cover_generation": 1, "covers_started_monotonic": 1.0}
    context = SimpleNamespace(
        library_state=state, cover_generation=1, scan_generation=0,
        file_cache={}, separate_release_keys=set(), image_extensions=set(),
        user_agent="test", cover_cache=None,
    )

    def fail_executor(**kwargs):
        raise RuntimeError("executor failed")

    kwargs = dict(
        context=context, cache_lock=RLock(), jobs=[{}] if fails else [],
        run_cover_jobs=fail_executor, log_cover_refresh_completion=lambda **kwargs: None,
        config={}, logger=None, log_app_event=None, mode="manual-bulk",
        allow_apple_web_fallback=False, allow_apple_web_fallback_when_has_cover=False,
    )
    if fails:
        with pytest.raises(RuntimeError, match="executor failed"):
            execute_cover_refresh_request(**kwargs)
    else:
        execute_cover_refresh_request(**kwargs)
    assert state["covers_in_progress"] is False
    assert state["covers_finished_monotonic"] > 0
    assert state["covers_outcome"] == ("failed" if fails else "completed")
    assert build_cover_progress_status(state)["covers_estimated_remaining_seconds"] is None
    # An empty run changed nothing; a failed run may have, so open pages refresh.
    assert build_cover_progress_status(state)["covers_change_revision"] == int(fails)


def test_failure_preserves_completed_counters_and_reports_failed():
    state = {
        "covers_processed": 3,
        "covers_total": 10,
        "covers_downloaded": 2,
        "last_error": "Earlier scan failed",
    }
    _handle_cover_refresh_failure(state, RuntimeError("failed"))
    assert state["covers_processed"] == 3
    assert state["covers_total"] == 10
    assert state["covers_downloaded"] == 2
    assert state["last_error"] == "Earlier scan failed"
    assert state["covers_last_error"] == "failed"
    assert build_cover_progress_status(state)["covers_outcome"] == "failed"


def test_cancellation_is_not_completion():
    state = {"covers_in_progress": True, "cover_generation": 1, "covers_processed": 3, "covers_total": 10}
    assert cancel_cover_refresh(lambda: state)
    assert state["covers_outcome"] == "cancelled"
    assert state["covers_processed"] == 3


def test_cover_progress_eta_uses_completed_results_not_queue_position():
    status = build_cover_progress_status({
        "covers_in_progress": True,
        "covers_started_monotonic": 100.0,
        "covers_execution_started_monotonic": 160.0,
        "covers_processed": 100,
        "covers_completed": 25,
        "covers_total": 100,
    }, now=280.0)
    assert status["covers_estimated_remaining_seconds"] == 360.0


def test_cover_progress_has_no_eta_before_first_completed_result():
    status = build_cover_progress_status({
        "covers_in_progress": True,
        "covers_execution_started_monotonic": 160.0,
        "covers_processed": 1,
        "covers_completed": 0,
        "covers_total": 100,
    }, now=280.0)
    assert status["covers_estimated_remaining_seconds"] is None


def test_new_cover_run_resets_completed_results():
    state = {"covers_processed": 10, "covers_completed": 7, "covers_total": 10}
    _reset_cover_refresh_progress(state, in_progress=True)
    assert state["covers_completed"] == 0


def test_spotify_quota_does_not_remove_checked_albums_or_inflate_eta():
    status = build_cover_progress_status({
        "covers_in_progress": True, "covers_execution_started_monotonic": 0,
        "covers_completed": 2487, "covers_processed": 2488, "covers_total": 3353,
        "covers_spotify_quota_exceeded": True,
    }, now=29820)
    assert status["covers_spotify_quota_exceeded"] is True
    assert status["covers_estimated_remaining_seconds"] == pytest.approx(29820 / 2487 * (3353 - 2487))


def test_new_run_clears_spotify_quota_status():
    state = {"covers_spotify_quota_exceeded": True}
    _reset_cover_refresh_progress(state, in_progress=True)
    assert build_cover_progress_status(state)["covers_spotify_quota_exceeded"] is False


@pytest.mark.parametrize("fails", [False, True])
def test_terminal_failure_or_cancellation_preserves_completed_results(fails):
    state = {"covers_in_progress": True, "cover_generation": 1,
             "covers_processed": 10, "covers_completed": 3, "covers_total": 10}
    if fails:
        _handle_cover_refresh_failure(state, RuntimeError("failed"))
    else:
        assert cancel_cover_refresh(lambda: state)
    assert state["covers_completed"] == 3
    assert state["covers_processed"] == 10
