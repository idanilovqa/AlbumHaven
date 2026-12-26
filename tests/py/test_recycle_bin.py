"""One recorded file into the Recycle Bin (services/recycle_bin): no real bin is ever asked here. The Windows calls are a
stand-in whose "bin" is a folder of the test's own."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from music_app.services import recycle_bin
from music_app.services.recycle_bin import SPARE_BYTES, Bin, refusal, take

MB = 1024 * 1024
ROOMY = Bin(False, 50_000 * MB, 100 * MB, 3)


class _Windows:
    """``moves``: what the call does to the file ("bin", "nothing", "deletes")."""

    def __init__(self, tmp_path, *, found=ROOMY, moves="bin", answer=0, background=False, has_bin=True, in_use=False,
                 answers=True):
        self.folder = tmp_path / "bin"
        self.folder.mkdir(exist_ok=True)
        self.found, self.moves, self.answer, self.background = found, moves, answer, background
        self.drive_has_bin, self.held, self.answers, self.called = has_bin, in_use, answers, []

    def in_background(self):
        return self.background

    def has_bin(self, _path):
        return self.drive_has_bin

    def bin(self, _path):
        return self.found

    def in_use(self, _path):
        return self.held

    def move(self, path):
        self.called.append(path)
        if self.moves == "bin":
            os.rename(path, self.folder / "$RTEST.mp3")
        elif self.moves == "deletes":
            os.remove(path)
        return self.answer

    def find(self, file):
        if not self.answers:
            return None
        for place in (*self.folder.iterdir(), *Path(file["root_path"]).rglob("*")):
            if place.stat().st_ino == file["object_id"]:
                return str(place)
        return ""

    def is_in_own_bin(self, path):
        return Path(path).parent == self.folder


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    # Whatever the test's drive is, its files have lasting IDs here.
    monkeypatch.setattr("music_app.services.storage_devices.file_identity", lambda _path, status: (1, status.st_ino))


@pytest.fixture
def file(tmp_path):
    root = tmp_path / "Music"
    path = root / "Tidewater Hours" / "Tidewater Hours.mp3"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"the whole album")
    status = path.stat()
    return {"path": str(path), "root_path": str(root), "volume_id": 1, "object_id": status.st_ino,
            "size_bytes": status.st_size, "mtime_ns": status.st_mtime_ns}


windows_paths = pytest.mark.skipif(os.name != "nt", reason="the paths checked are Windows'")


@pytest.mark.parametrize("found,size,expected", [
    (ROOMY, 700 * MB, None),
    (Bin(True, 0, 0, 0), 1, "switched_off"),
    (Bin(False, 700 * MB, 0, 0), 700 * MB, "too_large"),
    (Bin(False, 1000 * MB, 0, 0), 899 * MB, None),
    # Exactly the spare room left is not enough: Windows would soon drop the oldest items for good.
    (Bin(False, 1000 * MB, 0, 0), 900 * MB, "no_room"),
    (Bin(False, 1000 * MB, 600 * MB, 9), 300 * MB, "no_room"),
    (Bin(False, 1000 * MB, 600 * MB, 9), 299 * MB, None),
    (Bin(False, 1000 * MB, 600 * MB, 0), 1, "refused"),
    (None, 1, "refused"),
])
def test_the_bin_is_asked_only_where_nothing_can_be_lost(found, size, expected):
    assert SPARE_BYTES == 100 * MB
    assert refusal(size, found) == expected


def test_a_drive_without_a_bin_and_a_path_the_shell_cannot_take_are_refused():
    assert refusal(1, ROOMY, has_bin=False) == "no_bin"
    assert refusal(1, ROOMY, path_length=260) == "refused" and refusal(1, ROOMY, path_length=259) is None


@windows_paths
def test_a_file_is_in_the_bin_only_once_it_is_found_there(tmp_path, file):
    windows = _Windows(tmp_path)
    assert take(file, windows) == ("in_bin", None)
    assert windows.called == [file["path"]] and not os.path.exists(file["path"])
    # A run stopped before its report finds it there and moves nothing a second time.
    assert take(file, windows) == ("in_bin", None) and len(windows.called) == 1


@windows_paths
@pytest.mark.parametrize("options,expected", [
    ({"moves": "nothing", "answer": 5}, ("not_moved", "refused")),
    ({"moves": "nothing", "answer": 32}, ("not_moved", "in_use")),
    # Windows answered "done" and the file is nowhere: never called "in the bin".
    ({"moves": "deletes"}, ("unknown", None)),
])
def test_what_windows_answers_is_checked_against_the_file(tmp_path, file, options, expected):
    windows = _Windows(tmp_path, **options)
    assert take(file, windows) == expected and len(windows.called) == 1


@windows_paths
@pytest.mark.parametrize("options,expected", [
    ({"has_bin": False}, ("not_moved", "no_bin")),
    ({"found": Bin(True, 0, 0, 0)}, ("not_moved", "switched_off")),
    ({"found": Bin(False, 10, 0, 0)}, ("not_moved", "too_large")),
    ({"found": Bin(False, 90 * MB, 0, 0)}, ("not_moved", "no_room")),
    ({"found": None}, ("not_moved", "refused")),
    ({"in_use": True}, ("not_moved", "in_use")),
])
def test_a_file_the_bin_cannot_take_is_never_handed_to_windows(tmp_path, file, options, expected):
    windows = _Windows(tmp_path, **options)
    assert take(file, windows) == expected
    assert windows.called == [] and Path(file["path"]).read_bytes() == b"the whole album"


@windows_paths
def test_another_file_under_the_name_is_never_touched(tmp_path, file):
    path = Path(file["path"])
    path.rename(path.with_name("Kept.mp3"))
    path.write_bytes(b"another album")
    windows = _Windows(tmp_path)
    assert take(file, windows) == ("kept", None)
    assert windows.called == [] and path.read_bytes() == b"another album"


@windows_paths
def test_a_file_someone_took_away_is_gone_and_a_silent_drive_says_nothing(tmp_path, file):
    os.remove(file["path"])
    assert take(file, _Windows(tmp_path)) == ("gone", None)
    assert take(file, _Windows(tmp_path, answers=False)) is None


@windows_paths
def test_a_steps_old_file_is_moved_as_it_was_recorded_and_found_again_by_a_later_pass(tmp_path, file):
    from music_app.services.musicbrainz_file_steps import plan_removal
    from music_app.services.replaced_files_postgres import move_to_bin

    windows, config = _Windows(tmp_path), {"ALBUM_HAVEN_RECYCLE_BIN_ENABLED": True}
    planned = {**plan_removal(file["path"]), "volume_id": 1, "root_id": "main", "root_path": file["root_path"]}
    assert move_to_bin(config, planned, windows=windows) == ("in_bin", None) and windows.called == [file["path"]]
    # The server stopped before it stored that: the step, still open, asks again.
    assert move_to_bin(config, planned, windows=windows) == ("in_bin", None) and len(windows.called) == 1


@windows_paths
def test_a_file_outside_its_library_folder_is_refused(tmp_path, file):
    windows = _Windows(tmp_path)
    assert take({**file, "root_path": str(tmp_path / "Mus")}, windows) == ("not_moved", "refused")
    assert take({**file, "path": file["path"].replace("Tidewater Hours\\", "Tidewater Hours\\..\\Tidewater Hours\\", 1)},
                windows) == ("not_moved", "refused")
    assert windows.called == []


def test_a_background_server_leaves_the_file_until_its_bin_is_proven(tmp_path, file, monkeypatch):
    windows = _Windows(tmp_path, background=True)
    assert take(file, windows) == ("not_moved", "unsupported")
    assert windows.called == [] and Path(file["path"]).exists()
    monkeypatch.setattr(recycle_bin, "BACKGROUND_PROVEN", True)
    assert take(file, windows) == ("in_bin", None)


def test_a_file_without_a_lasting_id_is_not_moved(tmp_path, file):
    windows = _Windows(tmp_path)
    assert take({**file, "object_id": None}, windows) == ("not_moved", "no_bin") and windows.called == []


def test_every_reason_and_state_is_one_the_table_takes():
    sql = next(Path(__file__).resolve().parents[2].glob(
        "migrations/postgres/*_add_replaced_files_for_the_recycle_bin.sql")).read_text(encoding="utf-8")
    for name in ("TOO_LARGE", "NO_ROOM", "SWITCHED_OFF", "NO_BIN", "IN_USE", "REFUSED", "UNSUPPORTED",
                 "IN_BIN", "NOT_MOVED", "KEPT", "GONE", "UNKNOWN"):
        assert f"'{getattr(recycle_bin, name)}'" in sql
