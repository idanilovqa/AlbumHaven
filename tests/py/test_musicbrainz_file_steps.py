"""The Edits Queue's file step on real files in a throwaway folder: renames a written track order makes."""
from __future__ import annotations

import os

import pytest

from music_app.services import musicbrainz_file_steps as steps
from music_app.services.musicbrainz_file_steps import FileStepFailed, execute_renames, plan_moves, roll_forward


def _album(tmp_path, *names):
    for name in names:
        (tmp_path / name).write_bytes(f"audio of {name}".encode())
    return tmp_path


def _content(tmp_path):
    return {path.name: path.read_bytes().decode() for path in tmp_path.iterdir()}


def test_a_moved_track_takes_its_new_name(tmp_path):
    _album(tmp_path, "01 - Opening.flac", "12 - Extra.flac")
    execute_renames(plan_moves([(str(tmp_path / "12 - Extra.flac"), str(tmp_path / "08 - Extra.flac"))]))
    assert _content(tmp_path) == {"01 - Opening.flac": "audio of 01 - Opening.flac",
                                  "08 - Extra.flac": "audio of 12 - Extra.flac"}


def test_files_that_swap_names_both_move_and_no_temporary_name_is_left(tmp_path):
    _album(tmp_path, "01.flac", "02.flac")
    execute_renames(plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "02.flac")),
                                (str(tmp_path / "02.flac"), str(tmp_path / "01.flac"))]))
    assert _content(tmp_path) == {"01.flac": "audio of 02.flac", "02.flac": "audio of 01.flac"}


def test_a_file_that_appeared_at_a_new_name_stops_the_step_and_every_name_is_put_back(tmp_path):
    _album(tmp_path, "01.flac", "02.flac", "05.flac")
    moves = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "04.flac")),
                        (str(tmp_path / "02.flac"), str(tmp_path / "05.flac"))])
    with pytest.raises(FileStepFailed, match="would replace another file"):
        execute_renames(moves)
    assert _content(tmp_path) == {"01.flac": "audio of 01.flac", "02.flac": "audio of 02.flac",
                                  "05.flac": "audio of 05.flac"}


def test_a_refused_rename_puts_back_the_names_already_changed(tmp_path, monkeypatch):
    _album(tmp_path, "01.flac", "02.flac")
    moves = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "03.flac")),
                        (str(tmp_path / "02.flac"), str(tmp_path / "04.flac"))])
    real_rename = os.rename

    def refuse_the_last(source, target):
        if str(target).endswith("04.flac"):
            raise PermissionError("in use")
        real_rename(source, target)

    monkeypatch.setattr(steps.os, "rename", refuse_the_last)
    with pytest.raises(FileStepFailed, match="02.flac could not be renamed"):
        execute_renames(moves)
    assert _content(tmp_path) == {"01.flac": "audio of 01.flac", "02.flac": "audio of 02.flac"}


@pytest.mark.parametrize("done", [0, 1, 2])
def test_roll_forward_finishes_renames_a_crash_left_half_done(tmp_path, done):
    # Recovery: each file is found at its old, temporary or new name, and ends at the new one.
    _album(tmp_path, "01.flac", "02.flac")
    moves = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "02.flac")),
                        (str(tmp_path / "02.flac"), str(tmp_path / "01.flac"))])
    for move in moves[:done]:
        os.rename(move["source"], move["temp"])
    roll_forward(moves)
    assert _content(tmp_path) == {"01.flac": "audio of 02.flac", "02.flac": "audio of 01.flac"}


def test_roll_forward_of_finished_renames_changes_nothing(tmp_path):
    _album(tmp_path, "01.flac", "02.flac")
    moves = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "02.flac")),
                        (str(tmp_path / "02.flac"), str(tmp_path / "01.flac"))])
    execute_renames(moves)
    roll_forward(moves)
    assert _content(tmp_path) == {"01.flac": "audio of 02.flac", "02.flac": "audio of 01.flac"}


def test_a_temporary_name_stays_in_the_files_folder_and_is_hidden(tmp_path):
    _album(tmp_path, "01.flac")
    [move] = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "03.flac"))])
    assert os.path.dirname(move["temp"]) == str(tmp_path)
    assert os.path.basename(move["temp"]).startswith(".")
