"""Only exact proof makes a move: one row holds the file's identity and its old path is gone, not unreadable."""
from __future__ import annotations

import json

import pytest

from music_app.services import moved_track_files


class _Connection:
    def __init__(self, holders):
        self.holders = holders
        self.repointed = []

    def execute(self, sql, params):
        connection = self

        class Cursor:
            def fetchall(self):
                if sql is moved_track_files._MOVE_SOURCES_SQL:
                    return connection.holders
                moves = json.loads(params["moves"])
                connection.repointed.extend((move["old_path"], move["new_path"]) for move in moves)
                return [{"old_path": move["old_path"], "new_path": move["new_path"]} for move in moves]

        return Cursor()


def _holder(tmp_path, *, holders=1, root=None):
    return {"new_path": str(tmp_path / "new" / "song.flac"), "old_path": str(tmp_path / "old" / "song.flac"),
            "root_id": "main", "root_path": str(root or tmp_path), "holders": holders}


def _gone(_path):
    raise FileNotFoundError


def _adopt(connection, tmp_path, stat=_gone, *, incoming=None):
    return moved_track_files.adopt_moved_files(
        connection, incoming or [(str(tmp_path / "new" / "song.flac"), 7, 42)], stat=stat,
    )


def test_a_gone_path_under_a_readable_folder_is_a_move(tmp_path):
    connection = _Connection([_holder(tmp_path)])
    assert _adopt(connection, tmp_path) == [(str(tmp_path / "old" / "song.flac"), str(tmp_path / "new" / "song.flac"))]


@pytest.mark.parametrize("error", [PermissionError, OSError])
def test_an_old_path_that_cannot_be_read_is_no_move(tmp_path, error):
    def unreadable(_path):
        raise error

    connection = _Connection([_holder(tmp_path)])
    assert _adopt(connection, tmp_path, unreadable) == [] and connection.repointed == []


def test_an_old_path_that_still_exists_is_no_move(tmp_path):
    connection = _Connection([_holder(tmp_path)])
    assert _adopt(connection, tmp_path, lambda _path: object()) == [] and connection.repointed == []


def test_an_old_path_on_an_unreachable_root_is_no_move(tmp_path):
    connection = _Connection([_holder(tmp_path, root=tmp_path / "dropped-drive")])
    assert _adopt(connection, tmp_path) == [] and connection.repointed == []


def test_an_identity_two_rows_hold_is_no_move(tmp_path):
    connection = _Connection([_holder(tmp_path, holders=2), _holder(tmp_path, holders=2)])
    assert _adopt(connection, tmp_path) == [] and connection.repointed == []


def test_two_new_paths_of_one_file_or_no_identity_read_nothing(tmp_path):
    connection = _Connection(None)  # any read fails the test
    links = [(str(tmp_path / "a.flac"), 7, 42), (str(tmp_path / "b.flac"), 7, 42), (str(tmp_path / "c.flac"), None, None)]
    assert _adopt(connection, tmp_path, incoming=links) == []
