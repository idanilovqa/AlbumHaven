"""When an Edit Tags move can neither add nor clear a keep-together decision, told by the save's own statement."""
from __future__ import annotations

import pytest

from music_app.services.album_separation_postgres import edit_tags_move_keeps_nothing

ONE_FOLDER = ["D:/Music/Owner/Harbour/01.flac", "D:/Music/Owner/Harbour/02.flac"]
NEW_ALBUM = {"inserted_destination_album": True, "source_kept_together": False, "moved_track_file_count": 2}


def test_songs_of_one_folder_on_an_album_made_for_them_need_no_decision():
    assert edit_tags_move_keeps_nothing(NEW_ALBUM, ONE_FOLDER) is True
    assert edit_tags_move_keeps_nothing(NEW_ALBUM, [path.replace("/", "\\") for path in ONE_FOLDER]) is True


@pytest.mark.parametrize("changes", [
    {"inserted_destination_album": False},  # the album may hold another folder's songs
    {"source_kept_together": True},  # the album they left loses its decision
    {"moved_track_file_count": 3},  # a moved song has another file, which may lie elsewhere
])
def test_any_other_move_is_decided_by_the_statement(changes):
    assert edit_tags_move_keeps_nothing({**NEW_ALBUM, **changes}, ONE_FOLDER) is False


def test_two_folders_are_decided_by_the_statement():
    assert edit_tags_move_keeps_nothing(NEW_ALBUM, [ONE_FOLDER[0], "D:/Music/Owner/Other/02.flac"]) is False


def test_a_row_that_does_not_say_is_decided_by_the_statement():
    assert edit_tags_move_keeps_nothing({"inserted_destination_album": True}, ONE_FOLDER) is False
