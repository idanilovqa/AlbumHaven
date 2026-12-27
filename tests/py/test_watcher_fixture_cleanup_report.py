"""The watcher cleanup names which check refused, with counts and never a fixture path.

Run 50511889567 (lane functional-25) reported only `{"status":1,"error":"RuntimeError"}` after
FTC-PREVIEW-STORAGE-001/002, so the refused check could not be told apart.
"""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres, watcherFixture

# scripts/run-playwright.cjs watcherCleanupFailureKind forwards `error` only when it matches this.
_RUNNER_ERROR_FIELD = re.compile(r"^\w{1,64}$")


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeConnection:
    def __init__(self, files, *, removed_album_count=1):
        self._files = files
        self._removed_album_count = removed_album_count

    def execute(self, sql, params=None):
        if "from library.local_track_files file" in sql and "for update of file" in sql:
            return _Rows(self._files)
        if "limit 1" in sql:
            return _Rows([])  # no outside files
        if "from library.local_albums" in sql:
            return _Rows([{"album_key": f"album-{album_id}"} for album_id in params[0]])
        if "confirm_missing_album_removal" in sql:
            return _Rows([{"removed_album_count": self._removed_album_count, "active_file_count": 0,
                           "unhealthy_root_count": 2}])
        return _Rows([])


@pytest.fixture
def owned_root(tmp_path):
    root = tmp_path / "cases" / "generated-preview-storage"
    root.mkdir(parents=True)
    return root


def _use_connection(monkeypatch, connection):
    @contextmanager
    def connect(_url):
        yield connection

    monkeypatch.setattr(isolatedPostgres, "resolve_isolated_database_urls", lambda: ("setup", "runtime"))
    monkeypatch.setattr(isolatedPostgres, "_connect", connect)
    monkeypatch.setattr(isolatedPostgres, "_assert_connected_role", lambda *_args: None)


def _file(owned_root: Path, index: int, *, album_id=7):
    return {
        "id": index,
        "private_path": str(owned_root / "Artist" / "Album" / f"{index:02d}.flac"),
        "track_id": 100 + index,
        "album_id": album_id,
    }


def _assert_runner_line_names_reason(error, reason, counts, owned_root):
    report = watcherFixture.cleanup_failure_report(error)
    line = json.dumps(report)
    assert report["error"] == reason
    assert _RUNNER_ERROR_FIELD.fullmatch(report["error"])
    assert report["counts"] == counts
    assert report["kind"] == "WatcherCleanupRefused"
    assert str(owned_root) not in line and owned_root.as_posix() not in line
    assert str(owned_root) not in str(error)


def test_media_still_present_is_reported_with_its_counts(monkeypatch, owned_root):
    files = [_file(owned_root, 1), _file(owned_root, 2), _file(owned_root, 3)]
    present = Path(files[1]["private_path"])
    present.parent.mkdir(parents=True)
    present.write_bytes(b"still here")
    _use_connection(monkeypatch, _FakeConnection(files))

    with pytest.raises(watcherFixture.WatcherCleanupRefused) as raised:
        watcherFixture.remove_watched_inventory(owned_root)

    assert isinstance(raised.value, RuntimeError)
    _assert_runner_line_names_reason(
        raised.value, "media_still_present", {"owned_files": 3, "present_files": 1}, owned_root,
    )


def test_album_removal_mismatch_is_reported_with_its_counts(monkeypatch, owned_root):
    files = [_file(owned_root, 1), _file(owned_root, 2)]
    _use_connection(monkeypatch, _FakeConnection(files, removed_album_count=0))

    with pytest.raises(watcherFixture.WatcherCleanupRefused) as raised:
        watcherFixture.remove_watched_inventory(owned_root)

    _assert_runner_line_names_reason(
        raised.value,
        "album_removal_mismatch",
        {"removed_album_count": 0, "active_file_count": 0, "unhealthy_root_count": 2,
         "owned_albums": 1, "locked_album_rows": 1, "owned_files": 2},
        owned_root,
    )


def test_other_failures_keep_their_kind_and_sqlstate():
    class _DatabaseError(Exception):
        sqlstate = "40P01"

    assert watcherFixture.cleanup_failure_report(_DatabaseError("deadlock at a path")) == {
        "error": "_DatabaseError", "sqlstate": "40P01",
    }
