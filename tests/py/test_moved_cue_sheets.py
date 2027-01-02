"""CUE sheets that move with the files they play, on real files in a throwaway folder (moved_cue_sheets)."""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from music_app.services.musicbrainz_file_steps import FileStepFailed
from music_app.services.moved_cue_sheets import carry_sheets, plan_sheets


def _sheet(*names: str) -> bytes:
    lines = ['REM GENRE "Ambient"', 'TITLE "Tidewater Hours"']
    for name in names:
        lines += [f'FILE "{name}" WAVE', "  TRACK 01 AUDIO", "    INDEX 01 00:00:00"]
    return ("\r\n".join(lines) + "\r\n").encode()


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _files(folder):
    return {path.name: path.read_bytes() for path in sorted(folder.iterdir()) if path.is_file()}


def _move(tmp_path, source, target, sheets, **found):
    """The audio moved as the step moves it, then its sheets carried."""
    moves = [{"source": str(source), "target": str(target)}]
    planned = plan_sheets(moves, sheets, **found)
    target.parent.mkdir(parents=True, exist_ok=True)
    source.rename(target)
    return planned, carry_sheets(planned)


def test_a_users_sheet_named_after_its_file_follows_a_rename_and_keeps_its_original_once(tmp_path):
    original = _sheet("Side A.flac")
    (tmp_path / "Side A.flac").write_bytes(b"audio")
    (tmp_path / "Side A.cue").write_bytes(original)
    sheets = [{"sheet": str(tmp_path / "Side A.cue"), "own_sha256": None}]

    _planned, carried = _move(tmp_path, tmp_path / "Side A.flac", tmp_path / "Lantern Suite.flac", sheets)

    # The sheet takes the file's new name and plays it; the user's original is kept beside it, unread as a sheet.
    assert _files(tmp_path) == {"Lantern Suite.cue": _sheet("Lantern Suite.flac"),
                                "Lantern Suite.cue.inactive": original, "Lantern Suite.flac": b"audio"}
    assert [(entry["sheet"], entry["target"]) for entry in carried] == [
        (str(tmp_path / "Side A.cue"), str(tmp_path / "Lantern Suite.cue"))]
    # Renamed again: the original already kept moves along, and no second copy is made.
    sheets = [{"sheet": str(tmp_path / "Lantern Suite.cue"), "own_sha256": None}]
    _move(tmp_path, tmp_path / "Lantern Suite.flac", tmp_path / "Ferry Song.flac", sheets)
    assert _files(tmp_path) == {"Ferry Song.cue": _sheet("Ferry Song.flac"), "Ferry Song.cue.inactive": original,
                                "Ferry Song.flac": b"audio"}


def test_the_undo_of_a_rename_brings_the_users_original_sheet_back_byte_for_byte(tmp_path):
    original = _sheet("Side A.flac").replace(b"\r\n", b"\n")  # Its own line endings, kept.
    (tmp_path / "Side A.flac").write_bytes(b"audio")
    (tmp_path / "Side A.cue").write_bytes(original)
    _move(tmp_path, tmp_path / "Side A.flac", tmp_path / "Lantern Suite.flac",
          [{"sheet": str(tmp_path / "Side A.cue"), "own_sha256": None}])

    _move(tmp_path, tmp_path / "Lantern Suite.flac", tmp_path / "Side A.flac",
          [{"sheet": str(tmp_path / "Lantern Suite.cue"), "own_sha256": None}])

    assert _files(tmp_path) == {"Side A.cue": original, "Side A.flac": b"audio"}


def test_a_sheet_edited_since_the_rename_is_not_undone_over(tmp_path):
    (tmp_path / "Side A.flac").write_bytes(b"audio")
    (tmp_path / "Side A.cue").write_bytes(_sheet("Side A.flac"))
    _move(tmp_path, tmp_path / "Side A.flac", tmp_path / "Lantern Suite.flac",
          [{"sheet": str(tmp_path / "Side A.cue"), "own_sha256": None}])
    edited = _sheet("Lantern Suite.flac").replace(b"Ambient", b"Drone")
    (tmp_path / "Lantern Suite.cue").write_bytes(edited)

    _move(tmp_path, tmp_path / "Lantern Suite.flac", tmp_path / "Side A.flac",
          [{"sheet": str(tmp_path / "Lantern Suite.cue"), "own_sha256": None}])

    # The edit is the user's: it follows the file, and the original stays kept, once.
    assert _files(tmp_path) == {"Side A.cue": edited.replace(b"Lantern Suite.flac", b"Side A.flac"),
                                "Side A.cue.inactive": _sheet("Side A.flac"), "Side A.flac": b"audio"}


def test_the_apps_own_sheet_is_just_replaced_and_its_inactive_copy_moves_with_it(tmp_path):
    own, kept = _sheet("Side A.flac"), _sheet("Old Name.flac")
    (tmp_path / "Side A.flac").write_bytes(b"audio")
    (tmp_path / "Side A.cue").write_bytes(own)
    sheets = [{"sheet": str(tmp_path / "Side A.cue"), "own_sha256": _digest(own),
               "own_inactive": str(tmp_path / "Side A.cue.inactive")}]
    (tmp_path / "Side A.cue.inactive").write_bytes(kept)

    _planned, [carried] = _move(tmp_path, tmp_path / "Side A.flac", tmp_path / "CD1" / "Lantern Suite.flac", sheets)

    assert _files(tmp_path) == {}
    assert _files(tmp_path / "CD1") == {"Lantern Suite.cue": _sheet("Lantern Suite.flac"),
                                        "Lantern Suite.cue.inactive": kept, "Lantern Suite.flac": b"audio"}
    # As its record takes it.
    assert (carried["own"], carried["content"], carried["inactive"]) == (
        True, _sheet("Lantern Suite.flac"), str(tmp_path / "CD1" / "Lantern Suite.cue.inactive"))


def test_a_sheet_of_another_name_moves_unchanged_with_all_the_files_it_plays(tmp_path):
    old, new = tmp_path / "Ember Season (bonus tracks)", tmp_path / "Ember Season"
    old.mkdir()
    for name in ("CD1.flac", "CD2.flac"):
        (old / name).write_bytes(b"audio")
    sheet = _sheet("CD1.flac", "CD2.flac")
    (old / "Ember Season.cue").write_bytes(sheet)
    moves = [{"source": str(old / name), "target": str(new / name)} for name in ("CD1.flac", "CD2.flac")]
    planned = plan_sheets(moves, [{"sheet": str(old / "Ember Season.cue"), "own_sha256": None}])
    new.mkdir()
    for move in moves:
        Path(move["source"]).rename(move["target"])

    carry_sheets(planned)

    assert _files(old) == {} and _files(new) == {"CD1.flac": b"audio", "CD2.flac": b"audio",
                                                 "Ember Season.cue": sheet}


def test_a_sheet_whose_files_do_not_all_move_together_stays(tmp_path):
    for name in ("CD1.flac", "CD2.flac"):
        (tmp_path / name).write_bytes(b"audio")
    (tmp_path / "Ember Season.cue").write_bytes(_sheet("CD1.flac", "CD2.flac"))
    moves = [{"source": str(tmp_path / "CD1.flac"), "target": str(tmp_path / "Disc 1" / "CD1.flac")}]

    assert plan_sheets(moves, [{"sheet": str(tmp_path / "Ember Season.cue"), "own_sha256": None}]) == []


def test_a_move_that_would_replace_another_sheet_is_refused_before_anything_moves(tmp_path):
    (tmp_path / "Side A.flac").write_bytes(b"audio")
    (tmp_path / "Side A.cue").write_bytes(_sheet("Side A.flac"))
    (tmp_path / "Lantern Suite.cue").write_bytes(b"another sheet")

    with pytest.raises(FileStepFailed, match="^Moving Side A.flac would replace another CUE sheet.$"):
        plan_sheets([{"source": str(tmp_path / "Side A.flac"), "target": str(tmp_path / "Lantern Suite.flac")}],
                    [{"sheet": str(tmp_path / "Side A.cue"), "own_sha256": None}])


def test_carrying_again_after_a_crash_finishes_what_is_left_and_changes_nothing_done(tmp_path):
    original = _sheet("Side A.flac")
    (tmp_path / "Side A.flac").write_bytes(b"audio")
    (tmp_path / "Side A.cue").write_bytes(original)
    planned, _carried = _move(tmp_path, tmp_path / "Side A.flac", tmp_path / "Lantern Suite.flac",
                              [{"sheet": str(tmp_path / "Side A.cue"), "own_sha256": None}])
    done = _files(tmp_path)

    # Recovery runs the recorded plan again.
    assert [entry["target"] for entry in carry_sheets(planned)] == [str(tmp_path / "Lantern Suite.cue")]
    assert _files(tmp_path) == done


def _rename_some(folder, renames, sheets, left=None):
    """Some of a folder's files renamed in place, as a title correction renames them, then their sheets carried."""
    moves = [{"source": str(folder / old), "target": str(folder / new)} for old, new in renames]
    planned = plan_sheets(moves, sheets, left=left)
    for old, new in renames:
        (folder / old).rename(folder / new)
    return carry_sheets(planned, left=left)


def _songs(folder, *names):
    for name in names:
        (folder / name).write_bytes(name.encode())


def test_renaming_some_of_a_sheets_files_in_their_folder_rewrites_their_lines_and_keeps_the_others(tmp_path):
    original = _sheet("01 Dune.flac", "02 Lantren.flac", "03 Ferry.flac")
    _songs(tmp_path, "01 Dune.flac", "02 Lantren.flac", "03 Ferry.flac")
    (tmp_path / "Tidewater Hours.cue").write_bytes(original)
    sheets = [{"sheet": str(tmp_path / "Tidewater Hours.cue"), "own_sha256": None}]

    _rename_some(tmp_path, [("02 Lantren.flac", "02 Lantern.flac")], sheets)

    # The sheet stays where it is and plays every file; the user's original is kept once.
    assert _files(tmp_path)["Tidewater Hours.cue"] == _sheet("01 Dune.flac", "02 Lantern.flac", "03 Ferry.flac")
    assert _files(tmp_path)["Tidewater Hours.cue.inactive"] == original
    # Undone: the original back byte for byte, and no copy left.
    _rename_some(tmp_path, [("02 Lantern.flac", "02 Lantren.flac")], sheets)
    files = _files(tmp_path)
    assert files["Tidewater Hours.cue"] == original and "Tidewater Hours.cue.inactive" not in files


@pytest.mark.parametrize("undo_order", [(1, 0), (0, 1)])
def test_two_partial_renames_keep_the_first_original_once_and_undo_in_either_order_plays_files_that_exist(
        tmp_path, undo_order):
    original = _sheet("01 Dune.flac", "02 Lantren.flac", "03 Fery.flac")
    _songs(tmp_path, "01 Dune.flac", "02 Lantren.flac", "03 Fery.flac")
    (tmp_path / "Tidewater Hours.cue").write_bytes(original)
    sheets = [{"sheet": str(tmp_path / "Tidewater Hours.cue"), "own_sha256": None}]
    renames = [("02 Lantren.flac", "02 Lantern.flac"), ("03 Fery.flac", "03 Ferry.flac")]

    for rename in renames:
        _rename_some(tmp_path, [rename], sheets)
    files = _files(tmp_path)
    assert files["Tidewater Hours.cue"] == _sheet("01 Dune.flac", "02 Lantern.flac", "03 Ferry.flac")
    assert files["Tidewater Hours.cue.inactive"] == original
    assert not any(name.endswith(".inactive") and name != "Tidewater Hours.cue.inactive" for name in files)

    for index in undo_order:
        old, new = renames[index]
        _rename_some(tmp_path, [(new, old)], sheets)
        sheet = (tmp_path / "Tidewater Hours.cue").read_bytes()
        from music_app.services.moved_cue_sheets import file_names

        assert all((tmp_path / name).exists() for name in file_names(sheet))
    files = _files(tmp_path)
    assert files["Tidewater Hours.cue"] == original and "Tidewater Hours.cue.inactive" not in files


def test_a_sheet_whose_files_go_to_different_folders_stays_and_is_named_as_no_longer_matching(tmp_path):
    original = _sheet("01 Dune.flac", "02 Lantern.flac")
    _songs(tmp_path, "01 Dune.flac", "02 Lantern.flac")
    (tmp_path / "Tidewater Hours.cue").write_bytes(original)
    (tmp_path / "Other").mkdir()
    sheets = [{"sheet": str(tmp_path / "Tidewater Hours.cue"), "own_sha256": None}]
    left = []

    moves = [{"source": str(tmp_path / "02 Lantern.flac"), "target": str(tmp_path / "Other" / "02 Lantern.flac")}]
    assert plan_sheets(moves, sheets, left=left) == []
    assert (tmp_path / "Tidewater Hours.cue").read_bytes() == original
    assert left == [{"sheet": "Tidewater Hours.cue", "reason": "mismatch"}]


def test_a_sheet_that_cannot_be_removed_after_its_copy_is_written_stays_with_it_and_the_audio_goes_on(
        tmp_path, monkeypatch):
    from music_app.services import moved_cue_sheets

    original = _sheet("Side A.flac")
    (tmp_path / "Side A.flac").write_bytes(b"audio")
    (tmp_path / "Side A.cue").write_bytes(original)
    sheets = [{"sheet": str(tmp_path / "Side A.cue"), "own_sha256": None}]
    real_remove = moved_cue_sheets.os.remove

    def refuse(path):
        if str(path).endswith("Side A.cue"):
            raise PermissionError(13, "The process cannot access the file", str(path))
        real_remove(path)

    monkeypatch.setattr(moved_cue_sheets.os, "remove", refuse)
    left = []
    carried = _rename_some(tmp_path, [("Side A.flac", "Lantern Suite.flac")], sheets, left=left)

    # Nothing lost: the old sheet stays, the carried one plays the new name, and the original is kept.
    assert _files(tmp_path) == {"Side A.cue": original, "Lantern Suite.cue": _sheet("Lantern Suite.flac"),
                                "Lantern Suite.cue.inactive": original, "Lantern Suite.flac": b"audio"}
    assert [entry["target"] for entry in carried] == [str(tmp_path / "Lantern Suite.cue")]
    assert left == [{"sheet": "Side A.cue", "reason": "The process cannot access the file"}]


@pytest.mark.parametrize("step", ["read", "write"])
def test_a_sheet_that_cannot_be_read_or_written_is_left_as_it_is_and_named(tmp_path, monkeypatch, step):
    from music_app.services import moved_cue_sheets

    original = _sheet("01 Dune.flac", "02 Lantren.flac")
    _songs(tmp_path, "01 Dune.flac", "02 Lantren.flac")
    (tmp_path / "Tidewater Hours.cue").write_bytes(original)
    sheets = [{"sheet": str(tmp_path / "Tidewater Hours.cue"), "own_sha256": None}]

    def refuse(*_args, **_kwargs):
        raise PermissionError(13, "Access is denied")

    if step == "read":
        real_open = open
        monkeypatch.setattr("builtins.open", lambda path, *args, **kwargs: refuse() if str(path).endswith(".cue")
                            else real_open(path, *args, **kwargs))
    else:
        monkeypatch.setattr(moved_cue_sheets, "_replace", refuse)
        monkeypatch.setattr(moved_cue_sheets, "_write_new", refuse)
    left = []
    carried = _rename_some(tmp_path, [("02 Lantren.flac", "02 Lantern.flac")], sheets, left=left)

    monkeypatch.undo()
    assert carried == [] and (tmp_path / "Tidewater Hours.cue").read_bytes() == original
    assert (tmp_path / "02 Lantern.flac").exists()
    assert left == [{"sheet": "Tidewater Hours.cue", "reason": "Access is denied"}]


@pytest.mark.skipif(__import__("os").name != "nt", reason="Windows' read-only attribute")
def test_a_read_only_sheet_is_carried_as_the_audio_writes_carry_it(tmp_path):
    import os
    import stat

    original = _sheet("Side A.flac")
    (tmp_path / "Side A.flac").write_bytes(b"audio")
    sheet = tmp_path / "Side A.cue"
    sheet.write_bytes(original)
    os.chmod(sheet, stat.S_IREAD)
    sheets = [{"sheet": str(sheet), "own_sha256": None}]
    left = []

    _rename_some(tmp_path, [("Side A.flac", "Lantern Suite.flac")], sheets, left=left)

    assert left == []
    assert _files(tmp_path) == {"Lantern Suite.cue": _sheet("Lantern Suite.flac"),
                                "Lantern Suite.cue.inactive": original, "Lantern Suite.flac": b"audio"}


@pytest.mark.parametrize("separator", ["\\", "/"])
def test_songs_renamed_inside_a_subfolder_keep_their_lines_folder_part_and_the_sheet_stays(tmp_path, separator):
    names = [f"CD1{separator}01 Dune.flac", f"CD1{separator}02 Lantren.flac"]
    original = _sheet(*names)
    (tmp_path / "CD1").mkdir()
    _songs(tmp_path / "CD1", "01 Dune.flac", "02 Lantren.flac")
    (tmp_path / "Tidewater Hours.cue").write_bytes(original)
    sheets = [{"sheet": str(tmp_path / "Tidewater Hours.cue"), "own_sha256": None}]
    left = []

    _rename_some(tmp_path / "CD1", [("02 Lantren.flac", "02 Lantern.flac")], sheets, left=left)

    assert left == []
    assert _files(tmp_path) == {"Tidewater Hours.cue": _sheet(names[0], f"CD1{separator}02 Lantern.flac"),
                                "Tidewater Hours.cue.inactive": original}
    # Undone: the original back byte for byte, and no copy left.
    _rename_some(tmp_path / "CD1", [("02 Lantern.flac", "02 Lantren.flac")], sheets, left=left)
    assert left == [] and _files(tmp_path) == {"Tidewater Hours.cue": original}
