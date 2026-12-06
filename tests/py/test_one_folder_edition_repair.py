"""SMALL-11 / COV-005: the one-time repair of editions merged in one folder (owner D1-D3, 2026-12-05; 0354).

The repair walks only albums keyed '::year::unresolved' from its cursor, re-publishes the albums whose tracks are
editions (disc/track numbers repeat across years) through the watcher's reconciliation, leaves mistagged single
albums alone, and stops at its completion marker. These tests drive the real batch code against a recording
connection; the SQL runs in the real-Postgres tests.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from music_app.services import one_folder_edition_repair as repair


class _Connection:
    def __init__(self, album_ids, tracks):
        self.album_ids, self.tracks = album_ids, tracks
        self.statements: list[tuple[str, dict]] = []
        self.commits = 0

    def execute(self, sql, params=None):
        self.statements.append((sql, dict(params or {})))
        connection = self

        class _Result:
            def fetchall(self):
                if "order by library.local_albums.id" in sql:
                    return [{"id": album_id} for album_id in connection.album_ids]
                if "from library.local_tracks tracks" in sql:
                    return connection.tracks
                return []

        return _Result()

    def commit(self):
        self.commits += 1


def _track(album_id, path, year, number, root="repair-main", disc=1):
    return {"album_id": album_id, "private_path": path, "root_id": root, "year": str(year),
            "track_number": number, "disc_number": disc}


def test_only_albums_of_editions_are_republished_and_the_cursor_and_counts_advance():
    connection = _Connection([5, 6], [
        _track(5, "A/Shared/2003-01.mp3", 2003, 1), _track(5, "A/Shared/2013-01.mp3", 2013, 1),   # editions
        _track(6, "A/Mis/01.mp3", 2001, 1), _track(6, "A/Mis/02.mp3", 2002, 2),                   # mistagged
    ])
    reconciled = []
    complete = repair.run_batch(connection, 7, {"after_album_id": 0}, reconcile=reconciled.append)
    assert complete is False
    assert [(request.root_id, sorted(request.paths)) for request in reconciled] == [
        ("repair-main", [Path("A/Shared/2003-01.mp3"), Path("A/Shared/2013-01.mp3")]),
    ]
    [advance] = [params for sql, params in connection.statements if "set after_album_id" in sql]
    assert advance == {"library_id": 7, "after": 6, "checked": 2, "separated": 1}


def test_the_batch_reads_unresolved_albums_from_the_saved_cursor():
    connection = _Connection([9], [])
    repair.run_batch(connection, 7, {"after_album_id": 8}, reconcile=lambda _request: None)
    [albums] = [params for sql, params in connection.statements if "order by library.local_albums.id" in sql]
    assert albums == {"library_id": 7, "after": 8, "limit": repair.BATCH_SIZE}
    assert "::year::unresolved" in next(sql for sql, _params in connection.statements if "order by" in sql)


def test_an_empty_batch_sets_the_completion_marker():
    connection = _Connection([], [])
    assert repair.run_batch(connection, 7, {"after_album_id": 0}, reconcile=lambda _request: None) is True
    assert any("completed_at = now()" in sql for sql, _params in connection.statements)


def test_the_status_line_shows_only_while_the_repair_runs():
    assert repair.progress_fields({"status": "running", "checked": 3, "total": 12}) == {
        "edition_repair_in_progress": True, "edition_repair_checked": 3, "edition_repair_total": 12,
    }
    assert repair.progress_fields({"status": "completed", "checked": 12, "total": 12})["edition_repair_in_progress"] is False


def test_the_owner_yields_while_a_scan_runs_and_does_no_database_work():
    owner = repair.OneFolderEditionRepairOwner(
        {}, reconcile=lambda _request: None, scan_running=lambda: True, progress=lambda _fields: None,
    )

    class _Untouchable:
        def execute(self, *_args, **_kwargs):
            pytest.fail("a running scan must not be met with database work")

    assert owner.step(_Untouchable()) == repair.SCAN_WAIT_SECONDS
