from __future__ import annotations

from types import SimpleNamespace

from music_app.services.edit_tag_timings import EditTagTimingRecorder
from music_app.services.save_tasks import (
    create_save_task,
    finalize_structural_tag_edit_save_task,
    save_task_result,
)


class _FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


def test_edit_tag_timing_recorder_accumulates_repeated_phases():
    clock = _FakeClock()
    recorder = EditTagTimingRecorder("save-123", clock=clock)

    with recorder.measure("media_writes"):
        clock.advance(0.010)
    with recorder.measure("media_writes"):
        clock.advance(0.005)

    assert recorder.snapshot()["phase_timings_ms"] == {"media_writes": 15.0}


def test_edit_tag_timing_recorder_reports_cpu_time_beside_each_measured_phase(monkeypatch):
    """FTC-TAGS-032P: one save stretched in every phase at once. Thread and process CPU beside wall time tell a
    process kept off CPU (both far below wall) from another thread's work (process near wall, thread low)."""
    from music_app.services import edit_tag_timings

    wall, thread, process = _FakeClock(), _FakeClock(), _FakeClock()
    monkeypatch.setattr(edit_tag_timings, "thread_time", thread)
    monkeypatch.setattr(edit_tag_timings, "process_time", process)
    recorder = EditTagTimingRecorder("save-123", clock=wall)

    for _ in range(2):
        with recorder.measure("runtime_reconciliation"):
            wall.advance(0.060)
            thread.advance(0.001)
            process.advance(0.004)
    recorder.record("payload_read", 2.0)

    snapshot = recorder.snapshot()
    assert snapshot["phase_timings_ms"] == {"runtime_reconciliation": 120.0, "payload_read": 2.0}
    assert snapshot["phase_cpu_ms"] == {"runtime_reconciliation": {"thread": 2.0, "process": 8.0}}


def test_edit_tag_timing_snapshot_never_contains_private_context():
    recorder = EditTagTimingRecorder("save-123")

    recorder.observe_pool_lease(
        "released",
        {
            "workload": "default",
            "wait_ms": 4.0,
            "held_ms": 8.0,
            "pool_size": 4,
            "pool_available": 3,
            "requests_waiting": 2,
            "private_path": r"D:\Music\Secret\01.mp3",
        },
    )

    snapshot = recorder.snapshot()
    assert snapshot["pool_lease_timings_ms"] == {
        "default": {"held_ms": 8.0, "wait_ms": 4.0},
    }
    assert snapshot["pool_lease_counts"] == {
        "default": {
            "acquired": 0,
            "pool_available_min": 3,
            "pool_size_max": 4,
            "released": 1,
            "requests_waiting_max": 2,
            "timeout": 0,
        },
    }
    assert "Secret" not in repr(snapshot)


def test_edit_tag_timing_recorder_preserves_zero_pool_available_minimum():
    recorder = EditTagTimingRecorder("save-123")

    recorder.observe_pool_lease(
        "acquired",
        {"workload": "default", "pool_available": 0},
    )
    recorder.observe_pool_lease(
        "released",
        {"workload": "default", "pool_available": 3},
    )

    assert recorder.snapshot()["pool_lease_counts"]["default"][
        "pool_available_min"
    ] == 0


def test_structural_save_task_publishes_recorder_snapshot_with_legacy_timings():
    task_id = create_save_task("edit-tags")
    recorder = EditTagTimingRecorder(task_id)
    recorder.record("reservation_wait", 1.0)
    recorder.observe_pool_lease(
        "released",
        {
            "workload": "default",
            "held_ms": 2.0,
            "wait_ms": 3.0,
            "pool_size": 4,
            "pool_available": 3,
            "requests_waiting": 0,
        },
    )

    finalize_structural_tag_edit_save_task(
        task_id,
        config={},
        logger=SimpleNamespace(exception=lambda *_args, **_kwargs: None),
        get_state=lambda: {"file_cache": {}},
        rebuild_affected_albums_in_state=lambda *_args, **_kwargs: None,
        persist_structural_tag_edit=lambda **_kwargs: {},
        append_log_history=lambda *_args, **_kwargs: None,
        log_app_event=lambda *_args, **_kwargs: None,
        find_albums_by_track_paths=lambda _paths: [],
        find_problematic_album_by_track_paths=lambda _paths: None,
        updated_file_cache={},
        previous_file_cache={},
        changed_paths=set(),
        requested_track_paths=set(),
        separate_release_keys=set(),
        changed_field_names=set(),
        structural_edit_fields=set(),
        log_entry={},
        timing_recorder=recorder,
    )

    task = save_task_result(task_id)
    assert task["operation_id"] == task_id
    assert task["phase_timings_ms"]["reservation_wait"] == 1.0
    assert task["phase_timings_ms"]["postgres_commit"] >= 0
    assert task["pool_lease_timings_ms"]["default"] == {
        "held_ms": 2.0,
        "wait_ms": 3.0,
    }
    assert task["pool_lease_counts"]["default"]["released"] == 1
    assert task["timings"]["postgres_ms"] >= 0
    assert task["timings"]["finalization_ms"] >= 0


def test_media_write_stages_name_the_slowest_file_and_the_sums_over_all_files():
    """FTC-TAGS-032P: the first save after a start waited 888 ms in media writes with nothing saying on what."""
    recorder = EditTagTimingRecorder("save-123")
    assert recorder.snapshot()["media_write_stages_ms"] == {}

    recorder.record_media_write_files([
        {"open": 1.0, "open_tags": 2.0, "save": 3.0, "read_back": 1.0, "total": 7.0},
        {"open": 400.0, "open_tags": 2.0, "retry_wait": 200.0, "save": 3.0, "read_back": 1.0, "total": 606.0},
    ])

    assert recorder.snapshot()["media_write_stages_ms"] == {
        "slowest_file": {
            "open": 400.0, "open_tags": 2.0, "retry_wait": 200.0, "save": 3.0, "read_back": 1.0, "total": 606.0,
        },
        "all_files": {
            "open": 401.0, "open_tags": 4.0, "retry_wait": 200.0, "save": 6.0, "read_back": 2.0, "total": 613.0,
        },
    }


def test_a_file_write_reports_its_open_its_tag_steps_and_the_wait_before_a_retry(tmp_path, monkeypatch):
    """A file another program holds is written again after a pause; that pause was in no record."""
    from music_app.services import edit_workflows, metadata
    from music_app.services.media_write_reservations import MediaWriteReservation

    path = tmp_path / "01.mp3"
    path.write_bytes((b"\xff\xfb\x90\x64" + bytes(413)) * 40)
    monkeypatch.setattr(edit_workflows, "_RESTORE_RETRY_SECONDS", 0.02)
    held_once = [PermissionError(13, "Permission denied")]

    def clear_read_only_flag(_path):
        if held_once:
            raise held_once.pop()

    monkeypatch.setattr(metadata, "clear_read_only_flag", clear_read_only_flag)

    def write(raw_path, repairs):
        return (raw_path, *metadata.apply_text_repairs_to_file(path, repairs))

    verified = MediaWriteReservation(None, [], {}).verified_media_write
    files = []
    result = edit_workflows._write_media_tags(
        write, verified, str(path), {}, {"title": "Example"}, files,
    )

    assert result == (str(path), True, ["title"])
    (stages,) = files
    assert {"open", "open_tags", "retry_wait", "save", "read_back", "total"} <= set(stages)
    assert stages["retry_wait"] >= 10.0
    parts = sum(ms for name, ms in stages.items() if name != "total" and not name.startswith("gc."))
    assert parts <= stages["total"]


def _held_file(tmp_path, monkeypatch, failures):
    """An MP3 whose save meets another program's hold on the file, once for each of `failures`."""
    from music_app.services import edit_workflows, metadata

    path = tmp_path / "Example Private Title.mp3"
    path.write_bytes((b"\xff\xfb\x90\x64" + bytes(413)) * 40)
    monkeypatch.setattr(edit_workflows, "_RESTORE_RETRY_SECONDS", 0.02)
    left = list(failures)

    def clear_read_only_flag(_path):
        if left:
            raise left.pop(0)

    monkeypatch.setattr(metadata, "clear_read_only_flag", clear_read_only_flag)
    return path, lambda raw_path, repairs: (raw_path, *metadata.apply_text_repairs_to_file(path, repairs))


def _retry_lines(caplog):
    return [record.getMessage() for record in caplog.records if "Tag write" in record.getMessage()]


def test_a_retried_tag_write_logs_its_step_tries_wait_and_windows_error_but_no_name(tmp_path, monkeypatch, caplog):
    from music_app.services import edit_workflows

    held = PermissionError(13, "Permission denied", str(tmp_path / "Example Private Title.mp3"), 32)
    path, write = _held_file(tmp_path, monkeypatch, [held, held])
    with caplog.at_level("WARNING"):
        edit_workflows.write_media_tags_retrying_transient_errors(write, str(path), {"title": "Example"})

    (line,) = _retry_lines(caplog)
    assert line.startswith("Tag write needed 3 tries: written, step=save waited_ms=")
    assert float(line.split("waited_ms=")[1].split()[0]) >= 40.0
    assert line.endswith(" error=PermissionError winerror=32 errno=13")
    assert "Private" not in line and str(tmp_path) not in line


def test_a_tag_write_that_stays_held_logs_that_it_failed(tmp_path, monkeypatch, caplog):
    import pytest

    from music_app.services import edit_workflows

    path, write = _held_file(tmp_path, monkeypatch, [PermissionError(13, "Permission denied")] * 5)
    with caplog.at_level("WARNING"), pytest.raises(RuntimeError, match="Could not save tags"):
        edit_workflows.write_media_tags_retrying_transient_errors(write, str(path), {"title": "Example"})

    (line,) = _retry_lines(caplog)
    assert line.startswith("Tag write needed 5 tries: failed, step=save waited_ms=")
    assert line.endswith(" error=PermissionError winerror=None errno=13")


def test_a_tag_write_that_succeeds_at_once_logs_nothing(tmp_path, monkeypatch, caplog):
    from music_app.services import edit_workflows

    path, write = _held_file(tmp_path, monkeypatch, [])
    with caplog.at_level("WARNING"):
        edit_workflows.write_media_tags_retrying_transient_errors(write, str(path), {"title": "Example"})
    assert _retry_lines(caplog) == []
