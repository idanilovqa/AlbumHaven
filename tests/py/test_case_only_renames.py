"""A file renamed only in upper and lower case, on real files: Windows takes both names for one file, a
case-sensitive folder for two. The same expectations hold in both; where they differ, the folder says which."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from music_app.services import musicbrainz_file_steps as steps
from music_app.services.moved_cue_sheets import carry_sheets, plan_sheets
from music_app.services.musicbrainz_corrections_write import AlbumNotWritable, file_renames
from music_app.services.musicbrainz_file_steps import FileStepFailed, execute_renames, plan_moves, roll_forward
from music_app.services.musicbrainz_history_undo import HistoryUndo
from music_app.services.storage_devices import ignores_case

OLD, NEW = "01 - Copper Tide (Harbour Mix).mp3", "01 - Copper Tide (Harbour mix).mp3"


# A case that has a meaning in one kind of folder only asks for that kind, and so runs there and nowhere else.
ONLY_CASE_SENSITIVE = pytest.mark.parametrize("folder", ["case-sensitive"], indirect=True)
ONLY_AS_THE_DRIVE_IS = pytest.mark.parametrize("folder", ["as the drive is"], indirect=True)


@pytest.fixture(params=["as the drive is", "case-sensitive"])
def folder(request, tmp_path):
    if request.param == "case-sensitive" and os.name == "nt":
        subprocess.run(["fsutil.exe", "file", "setCaseSensitiveInfo", str(tmp_path), "enable"], capture_output=True)
        # The command reports success also when it was refused: the folder itself says whether it took.
        probe = tmp_path / "probe"
        probe.write_bytes(b"")
        refused = ignores_case(str(probe))
        probe.unlink()
        if refused:
            pytest.skip("Windows cannot make a case-sensitive folder here")
    return tmp_path


def _names(folder):
    return sorted(path.name for path in folder.iterdir())


def _album(folder, titles):
    """Each file on disk with the title it is given: ("01 - Copper Tide.mp3", "Copper tide")."""
    tracks, rows = [], []
    for number, (name, title) in enumerate(titles, 1):
        (folder / name).write_bytes(name.encode())
        tracks.append({"path": str(folder / name), "disc_number": 1, "track_number": number})
        if title:
            rows.append({"field": "title", "disc_number": 1, "track_number": number, "current_value": "",
                         "proposed_value": title})
    return {"tracks": tracks, "rows": rows}


def _renames(folder, titles):
    return file_renames(_album(folder, titles), exists=os.path.lexists)


def test_a_title_changed_only_in_case_renames_its_file(folder):
    renames = _renames(folder, [(OLD, "Copper Tide (Harbour mix)")])
    assert renames == [(str(folder / OLD), str(folder / NEW))]
    execute_renames(plan_moves(renames))
    assert _names(folder) == [NEW] and (folder / NEW).read_bytes() == OLD.encode()


@ONLY_CASE_SENSITIVE
def test_another_file_of_that_name_is_never_replaced(folder):
    # Only a folder that tells the two names apart can hold both.
    (folder / OLD).write_bytes(b"")
    assert not ignores_case(str(folder / OLD))
    (folder / NEW).write_bytes(b"another file")
    with pytest.raises(AlbumNotWritable, match="would replace another file"):
        _renames(folder, [(OLD, "Copper Tide (Harbour mix)")])
    with pytest.raises(FileStepFailed, match="would replace another file"):
        execute_renames(plan_moves([(str(folder / OLD), str(folder / NEW))]))
    assert _names(folder) == sorted([OLD, NEW]) and (folder / NEW).read_bytes() == b"another file"


def test_a_kept_file_whose_name_differs_only_in_case_is_not_replaced(folder):
    names = [("01 - Fen Lantern.mp3", "copper tide"), ("01 - Copper Tide.mp3", None)]
    album = _album(folder, names)
    if ignores_case(str(folder / names[0][0])):
        with pytest.raises(AlbumNotWritable, match="would replace another file"):
            file_renames(album, exists=os.path.lexists)
    else:
        assert file_renames(album, exists=os.path.lexists) == [(str(folder / names[0][0]), str(folder / "01 - copper tide.mp3"))]


def test_two_new_names_that_differ_only_in_case_need_a_folder_that_tells_them_apart(folder):
    names = [("01 - Fen Lantern.mp3", "Copper Tide"), ("01 - Slow Ember.mp3", "Copper tide")]
    album = _album(folder, names)
    if ignores_case(str(folder / names[0][0])):
        with pytest.raises(AlbumNotWritable, match="would replace another file"):
            file_renames(album, exists=os.path.lexists)
    else:
        execute_renames(plan_moves(file_renames(album, exists=os.path.lexists)))
        assert _names(folder) == ["01 - Copper Tide.mp3", "01 - Copper tide.mp3"]


@pytest.mark.parametrize("done", ["nothing", "the temporary name", "all"])
def test_recovery_finishes_a_case_only_rename(folder, done):
    (folder / OLD).write_bytes(b"audio")
    moves = plan_moves([(str(folder / OLD), str(folder / NEW))])
    if done != "nothing":
        os.rename(moves[0]["source"], moves[0]["temp"])
    if done == "all":
        os.rename(moves[0]["temp"], moves[0]["target"])
    roll_forward(moves)
    assert _names(folder) == [NEW] and (folder / NEW).read_bytes() == b"audio"


def test_undo_gives_the_file_its_old_name_back(folder):
    (folder / NEW).write_bytes(b"audio")
    move = {**plan_moves([(str(folder / OLD), str(folder / NEW))])[0], "current": str(folder / NEW), "track_id": 1}
    plan = HistoryUndo({})._plan_steps({"rows": [{"kind": "rename", "state": "done", "moves": [move]}]})
    assert plan["state"] == "ready" and plan["questions"] == []
    execute_renames(plan_moves([(back["source"], back["target"]) for back in plan["work"]["moves"]]))
    assert _names(folder) == [OLD]


def test_the_sheet_named_after_the_file_is_renamed_with_it(folder):
    old_sheet, new_sheet = Path(OLD).with_suffix(".cue").name, Path(NEW).with_suffix(".cue").name
    (folder / OLD).write_bytes(b"audio")
    (folder / old_sheet).write_bytes(f'FILE "{OLD}" WAVE\r\n  TRACK 01 AUDIO\r\n'.encode())
    moves = plan_moves([(str(folder / OLD), str(folder / NEW))])
    plans = plan_sheets(moves, [{"sheet": str(folder / old_sheet), "own_sha256": None}])
    execute_renames(moves)
    for _again in range(2):  # Recovery runs it once more.
        [carried] = carry_sheets(plans)
        assert carried["target"] == str(folder / new_sheet)
    assert (folder / new_sheet).read_bytes() == f'FILE "{NEW}" WAVE\r\n  TRACK 01 AUDIO\r\n'.encode()
    assert [name for name in _names(folder) if name.endswith((".cue", ".mp3"))] == sorted([new_sheet, NEW])


@ONLY_AS_THE_DRIVE_IS
def test_recovery_never_removes_a_file_whose_new_place_is_its_own(folder, monkeypatch):
    # A move whose folder differs only in case names the file itself: never the checked copy of it.
    (folder / "Tidewater").mkdir()
    source = folder / "Tidewater" / "Song.mp3"
    source.write_bytes(b"audio")
    if not ignores_case(str(folder / "Tidewater" / "Song.mp3")):
        pytest.skip("this drive tells the two folders apart")
    store = steps.FileStepsPostgres({}, connect=None)
    finished = []
    monkeypatch.setattr(store, "finish", lambda step, state, reason=None: finished.append(state))
    move = steps.plan_relocation(str(source), str(folder / "tidewater" / "Song.mp3"))
    store._recover_relocation({"id": 1, "library_id": 1, "moves": [move]})
    assert source.read_bytes() == b"audio" and finished == ["cancelled"]
