"""LIB-010: the one-time MP3 length correction (migration 0353; owner, 2026-12-05).

The pass checks MP3 track files in id order from its cursor, re-publishes only the files whose length or
completeness changed through the watcher's reconciliation (grouped per root), commits its cursor and counts per
batch, and stops for good at its completion marker. These tests drive the real batch code against a recording
connection; the SQL itself runs in the real-Postgres tests.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from music_app.services import track_length_correction as correction


class _Connection:
    def __init__(self, batches):
        self.batches = list(batches)
        self.statements: list[tuple[str, dict]] = []
        self.commits = 0

    def execute(self, sql, params=None):
        self.statements.append((sql, dict(params or {})))
        connection = self

        class _Result:
            def fetchall(self):
                return connection.batches.pop(0) if "order by files.id" in sql else []

            def fetchone(self):
                return None

        return _Result()

    def commit(self):
        self.commits += 1


def _row(file_id, path, root_id="root-a", duration=100, incomplete=False):
    return {"id": file_id, "private_path": path, "root_id": root_id, "file_size_bytes": 1,
            "modified_at_epoch": 1.0, "duration_seconds": str(duration), "audio_incomplete": incomplete}


def _run(connection, checks, state=None):
    reconciled = []
    complete = correction.run_batch(
        connection, 7, state or {"after_track_file_id": 0}, reconcile=reconciled.append,
        check=lambda row: checks.get(row["private_path"]),
    )
    return complete, reconciled


def test_only_changed_files_are_republished_grouped_by_root_and_the_cursor_and_counts_advance():
    connection = _Connection([[
        _row(11, "A/ok.mp3"),                              # unchanged: header agrees
        _row(12, "A/vbr.mp3", duration=98),                # VBR without a header: real length 240
        _row(13, "B/cut.mp3", root_id="root-b", duration=240),    # truncated: keeps 240, now marked incomplete
        _row(14, "A/moved.mp3"),                           # changed on disk: skipped (check gives None)
    ]])
    complete, reconciled = _run(connection, {
        "A/ok.mp3": (100, False), "A/vbr.mp3": (240, False), "B/cut.mp3": (240, True),
    })
    assert complete is False
    assert [(request.root_id, sorted(request.paths)) for request in reconciled] == [
        ("root-a", [Path("A/vbr.mp3")]), ("root-b", [Path("B/cut.mp3")]),
    ]
    advance = [params for sql, params in connection.statements if "set after_track_file_id" in sql]
    assert advance == [{"library_id": 7, "after": 14, "checked": 4, "corrected": 1, "incomplete": 1}]
    assert connection.commits == 1


def test_an_already_marked_incomplete_file_is_not_republished_or_counted_again():
    connection = _Connection([[_row(21, "A/cut.mp3", duration=240, incomplete=True)]])
    complete, reconciled = _run(connection, {"A/cut.mp3": (240, True)})
    assert complete is False and reconciled == []
    [advance] = [params for sql, params in connection.statements if "set after_track_file_id" in sql]
    assert (advance["corrected"], advance["incomplete"], advance["after"]) == (0, 0, 21)


def test_the_batch_reads_from_the_saved_cursor():
    connection = _Connection([[_row(31, "A/x.mp3")]])
    _run(connection, {"A/x.mp3": (100, False)}, state={"after_track_file_id": 30})
    [batch] = [params for sql, params in connection.statements if "order by files.id" in sql]
    assert batch == {"after": 30, "limit": correction.BATCH_SIZE}


def test_an_empty_batch_sets_the_completion_marker():
    connection = _Connection([[]])
    complete, reconciled = _run(connection, {})
    assert complete is True and reconciled == []
    assert any("set status = 'completed', completed_at = now()" in sql for sql, _params in connection.statements)


def test_the_status_line_shows_only_while_the_pass_runs():
    running = {"status": "running", "checked": 1240, "total": 52000, "corrected": 12, "incomplete": 3}
    assert correction.progress_fields(running) == {
        "mp3_length_check_in_progress": True, "mp3_length_check_checked": 1240, "mp3_length_check_total": 52000,
        "mp3_length_check_corrected": 12, "mp3_length_check_incomplete": 3,
    }
    assert correction.progress_fields({**running, "status": "completed"})["mp3_length_check_in_progress"] is False
    assert correction.progress_fields(None)["mp3_length_check_in_progress"] is False


def test_the_owner_yields_while_a_scan_runs_and_does_no_database_work():
    owner = correction.TrackLengthCorrectionOwner(
        {}, reconcile=lambda _request: None, scan_running=lambda: True, progress=lambda _fields: None,
    )

    class _Untouchable:
        def execute(self, *_args, **_kwargs):
            pytest.fail("a running scan must not be met with database work")

    assert owner.step(_Untouchable()) == correction.SCAN_WAIT_SECONDS


def test_a_file_changed_on_disk_is_skipped(tmp_path):
    path = tmp_path / "x.mp3"
    path.write_bytes(b"x")
    stat = path.stat()
    assert correction.check_file({"private_path": str(path), "file_size_bytes": stat.st_size + 1,
                                  "modified_at_epoch": stat.st_mtime}) is None
    assert correction.check_file({"private_path": str(tmp_path / "gone.mp3"), "file_size_bytes": 1,
                                  "modified_at_epoch": 1.0}) is None
