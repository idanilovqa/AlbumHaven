"""Only exact proof makes a move: one row holds the file's identity and its old path is gone, not unreadable."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import moved_track_files


class _Connection:
    def __init__(self, holders, known=()):
        self.holders = holders
        self.known = known
        self.repointed = []

    def execute(self, sql, params=None):
        connection = self

        if sql is moved_track_files._MOVE_SOURCES_SQL:
            return SimpleNamespace(fetchall=lambda: connection.holders)
        if sql is moved_track_files._KNOWN_ELSEWHERE_SQL:
            return SimpleNamespace(fetchall=lambda: [
                {"path": asked["path"]} for asked in json.loads(params["asked"])
                if (asked["volume_id"], int(asked["object_id"])) in connection.known])
        moves = json.loads(params["moves"]) if sql is moved_track_files._REPOINT_SQL else []
        connection.repointed.extend((move["old_path"], move["new_path"]) for move in moves)
        return SimpleNamespace(fetchall=lambda: [
            {"track_id": 1, "library_id": 1, "album_id": None, "old_path": move["old_path"], "new_path": move["new_path"]}
            for move in moves
        ])


def _holder(tmp_path, *, root=None, track_id=1, missing=False, own_track_id=None):
    return {"new_path": str(tmp_path / "new" / "song.flac"), "old_path": str(tmp_path / "old" / "song.flac"),
            "root_id": "main", "root_path": str(root or tmp_path), "track_id": track_id, "missing": missing,
            "volume_id": 7, "object_id": 42, "seconds": 1, "own_track_id": own_track_id}


def _entry(path, volume_id=7, object_id=42):
    return {"path": str(path), "file_volume_id": volume_id, "file_object_id": object_id, "size": 1, "duration_seconds": 1}


def _gone(_path):
    raise FileNotFoundError


def _adopt(connection, tmp_path, stat=_gone, *, incoming=None):
    return len(moved_track_files.adopt_moved_files(
        connection, incoming or [_entry(tmp_path / "new" / "song.flac")], stat=stat,
        identity=lambda _path, there: there,
    ).paths)


def test_a_gone_path_under_a_readable_folder_is_a_move(tmp_path):
    connection = _Connection([_holder(tmp_path)])
    assert _adopt(connection, tmp_path) == 1
    assert connection.repointed == [(str(tmp_path / "old" / "song.flac"), str(tmp_path / "new" / "song.flac"))]


@pytest.mark.parametrize("error", [PermissionError, OSError])
def test_an_old_path_that_cannot_be_read_is_no_move(tmp_path, error):
    def unreadable(_path):
        raise error

    connection = _Connection([_holder(tmp_path)])
    assert _adopt(connection, tmp_path, unreadable) == 0 and connection.repointed == []


def test_an_old_path_that_still_exists_is_no_move(tmp_path):
    connection = _Connection([_holder(tmp_path)])
    assert _adopt(connection, tmp_path, lambda _path: (7, 42)) == 0 and connection.repointed == []


def test_an_old_path_on_an_unreachable_root_is_no_move(tmp_path):
    connection = _Connection([_holder(tmp_path, root=tmp_path / "dropped-drive")])
    assert _adopt(connection, tmp_path) == 0 and connection.repointed == []


def test_an_identity_two_rows_hold_is_no_move(tmp_path):
    connection = _Connection([_holder(tmp_path), _holder(tmp_path, track_id=2)])
    assert _adopt(connection, tmp_path) == 0 and connection.repointed == []


def test_two_new_paths_of_one_file_or_no_identity_read_nothing(tmp_path):
    connection = _Connection(None)  # any read fails the test
    links = [_entry(tmp_path / "a.flac"), _entry(tmp_path / "b.flac"), _entry(tmp_path / "c.flac", None, None)]
    assert _adopt(connection, tmp_path, incoming=links) == 0


def test_a_present_row_comes_before_one_an_earlier_move_left_missing(tmp_path):
    left = {**_holder(tmp_path, track_id=2, missing=True), "old_path": str(tmp_path / "older" / "song.flac")}
    connection = _Connection([left, _holder(tmp_path)])
    assert _adopt(connection, tmp_path) == 1
    assert [old for old, _new in connection.repointed] == [str(tmp_path / "old" / "song.flac")]


@pytest.mark.parametrize("path, moves, source", (
    ("/m/New/CD1/1.flac", [("/m/Old", "/m/New", True)], "/m/Old/CD1/1.flac"),
    ("/m/New/1.flac", [("/m/Old", "/m/New", True), ("/m/Old/0.flac", "/m/New/1.flac", False)], "/m/Old/0.flac"),
    ("/m/Newer/1.flac", [("/m/Old", "/m/New", True)], None),
))
def test_the_most_specific_reported_move_names_the_old_path(path, moves, source):
    moves = [{"source_path": str(Path(old)), "destination_path": str(Path(new)), "is_directory": folder}
             for old, new, folder in moves]
    found = moved_track_files.reported_sources([str(Path(path))], moves)
    assert found == ({str(Path(path)): str(Path(source))} if source else {})


@pytest.mark.parametrize("known, new_file_seconds, moves", (
    ({(7, 43)}, None, 1),  # another song of the library was renamed to the old path
    ((), 2, 1),            # a new song was put there: read by the same publication, of another length
    ((), 1, 0),            # the song saved anew there, the old file kept beside it as a backup
    ((), None, 0),         # nobody can say
))
def test_an_old_path_another_song_took_over_is_a_move_and_a_backup_copy_is_not(
    tmp_path, caplog, known, new_file_seconds, moves,
):
    connection = _Connection([_holder(tmp_path)], known)
    incoming = [_entry(tmp_path / "new" / "song.flac")]
    if new_file_seconds:
        incoming.append({**_entry(tmp_path / "old" / "song.flac", 7, 43), "duration_seconds": new_file_seconds})
    assert _adopt(connection, tmp_path, lambda _path: (7, 43), incoming=incoming) == moves
    lines = [record.getMessage() for record in caplog.records]
    assert len(lines) == 1 - moves and all(line.startswith("1 ") and "flac" not in line for line in lines)
