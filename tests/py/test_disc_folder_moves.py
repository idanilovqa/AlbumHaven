"""A joined album's disc folders: where each goes, what moves with it, and what stays."""
from __future__ import annotations

import os

import pytest

from music_app.services.disc_folder_moves import (
    OTHER_ALBUM, disc_folder_plans, folder_file_moves, remove_emptied, remove_left_disc_folders)
from music_app.services.musicbrainz_file_steps import FileStepFailed


def _album(first="X:/Music/Mira Vale/Glass Harbour", second="X:/Inbox/Harbour Nights", *, named=(None, None)):
    """Glass Harbour: songs 11-12 its own in ``first``, songs 21-22 a joined second disc in ``second``."""
    def track(track_id, folder):
        return {"track_id": track_id, "disc_number": 1, "track_number": track_id % 10, "title": f"Song {track_id}",
                "path": f"{folder}/0{track_id % 10} - Song {track_id}.flac"}

    def row(disc, folder, track_id, parent):
        return {"field": "folder", "disc_number": 0, "track_number": 0, "current_value": folder.rpartition("/")[2],
                "proposed_value": f"2002 - Glass Harbour/CD{disc}", "kind": "album_folder", "local_track_id": track_id,
                "move_parent": parent}
    return {"library_id": 1, "album_id": 5,
            "rows": [row(1, first, 11, named[0]), row(2, second, 21, named[1])],
            "tracks": [track(11, first), track(12, first), track(21, second), track(22, second)]}


def _targets(album, picked=None):
    return [(plan["source"], plan["target"]) for plan in disc_folder_plans(album, picked)]


def test_each_disc_folder_goes_under_one_album_folder_in_the_folder_that_holds_the_first_discs_album_folder():
    assert _targets(_album()) == [
        ("X:/Music/Mira Vale/Glass Harbour", "X:/Music/Mira Vale/2002 - Glass Harbour/CD1"),
        ("X:/Inbox/Harbour Nights", "X:/Music/Mira Vale/2002 - Glass Harbour/CD2")]
    [first, second] = disc_folder_plans(_album())
    assert (first["home"], second["home"]) == ("X:/Music/Mira Vale", "X:/Music/Mira Vale")
    assert [track["track_id"] for track in second["tracks"]] == [21, 22]


def test_discs_in_two_library_folders_both_go_under_the_first_discs():
    assert [target for _source, target in _targets(_album(second="Y:/Other Library/Harbour Nights"))] == [
        "X:/Music/Mira Vale/2002 - Glass Harbour/CD1", "X:/Music/Mira Vale/2002 - Glass Harbour/CD2"]


def test_a_folder_named_on_a_row_holds_the_album_folder_for_every_disc_of_the_album():
    album = _album(named=("Y:/Shelf/Mira Vale", None))
    assert [target for _source, target in _targets(album)] == [
        "Y:/Shelf/Mira Vale/2002 - Glass Harbour/CD1", "Y:/Shelf/Mira Vale/2002 - Glass Harbour/CD2"]
    # Each row's own name wins for its disc; the row without one shows the other's as its folder.
    [first, second] = disc_folder_plans(_album(named=(None, "Y:/Shelf/Mira Vale")))
    assert (first["holder"], second["holder"], second["home"]) == (
        "Y:/Shelf/Mira Vale", "Y:/Shelf/Mira Vale", "X:/Music/Mira Vale")


def test_a_disc_already_in_its_place_says_where_the_other_goes():
    album = _album(first="X:/Music/Mira Vale/2002 - Glass Harbour/CD1")
    album["rows"] = album["rows"][1:]
    assert _targets(album) == [("X:/Inbox/Harbour Nights", "X:/Music/Mira Vale/2002 - Glass Harbour/CD2")]


def test_only_the_picked_rows_are_planned_and_a_disc_with_no_folder_above_it_has_no_target():
    album = _album()
    assert [source for source, _target in _targets(album, [album["rows"][1]])] == ["X:/Inbox/Harbour Nights"]
    assert _targets(album, [{**album["rows"][1], "proposed_value": "other"}]) == []
    bare = _album(first="Glass Harbour")
    assert [(plan["holder"], plan["target"]) for plan in disc_folder_plans(bare)] == [("", ""), ("", "")]


def _walk(files):
    """os.walk over the given paths."""
    def walk(top):
        folders: dict[str, list[str]] = {}
        for path in files:
            folder, _, name = path.rpartition("/")
            folders.setdefault(folder, []).append(name)
        return [(folder, [], names) for folder, names in sorted(folders.items()) if (folder + "/").startswith(top + "/")]
    return walk


def test_everything_in_the_discs_folder_moves_with_it_keeping_its_place_and_its_sheet_is_left_to_the_step():
    [_first, plan] = disc_folder_plans(_album())
    there = "X:/Inbox/Harbour Nights"
    files = [f"{there}/01 - Song 21.flac", f"{there}/02 - Song 22.flac", f"{there}/cover.jpg", f"{there}/rip.log",
             f"{there}/Harbour Nights.cue", f"{there}/Scans/booklet 01.png", f"{there}/list.m3u"]

    moves = folder_file_moves(plan, [f"{there}/01 - Song 21.flac", f"{there}/02 - Song 22.flac"], walk=_walk(files))

    new = "X:/Music/Mira Vale/2002 - Glass Harbour/CD2"
    assert {(move["source"].replace("\\", "/"), move["target"].replace("\\", "/"), move["track_id"])
            for move in moves} == {
        (f"{there}/01 - Song 21.flac", f"{new}/01 - Song 21.flac", 21),
        (f"{there}/02 - Song 22.flac", f"{new}/02 - Song 22.flac", 22),
        (f"{there}/cover.jpg", f"{new}/cover.jpg", None), (f"{there}/rip.log", f"{new}/rip.log", None),
        (f"{there}/list.m3u", f"{new}/list.m3u", None),
        (f"{there}/Scans/booklet 01.png", f"{new}/Scans/booklet 01.png", None)}


def test_a_folder_that_also_holds_another_albums_music_moves_nothing_and_says_why():
    [_first, plan] = disc_folder_plans(_album())
    there = "X:/Inbox/Harbour Nights"
    files = [f"{there}/01 - Song 21.flac", f"{there}/02 - Song 22.flac", f"{there}/09 - Someone Else.mp3"]
    with pytest.raises(FileStepFailed) as refused:
        folder_file_moves(plan, files[:2], walk=_walk(files))
    assert str(refused.value) == OTHER_ALBUM == (
        "This folder also holds another album's files, so the disc stays where it is.")


def test_a_file_outside_the_discs_own_folder_never_moves():
    [_first, plan] = disc_folder_plans(_album())
    there = "X:/Inbox/Harbour Nights"
    files = [f"{there}/01 - Song 21.flac", "X:/Inbox/cover of both.jpg", "X:/Inbox/Harbour Nights extra/a.jpg"]
    moves = folder_file_moves(plan, files[:1], walk=_walk(files))
    assert [move["source"].replace("\\", "/") for move in moves] == [f"{there}/01 - Song 21.flac"]


def test_the_folder_a_disc_left_goes_only_when_empty_and_undo_takes_the_disc_folders_made(tmp_path):
    left = tmp_path / "Harbour Nights"
    (left / "Scans").mkdir(parents=True)
    remove_emptied(str(left))
    assert not left.exists()
    (left / "Scans").mkdir(parents=True)
    (left / "note.txt").write_text("kept")
    remove_emptied(str(left))
    assert left.exists() and not (left / "Scans").exists()

    made = tmp_path / "Mira Vale" / "2002 - Glass Harbour"
    (made / "CD2" / "Scans").mkdir(parents=True)
    (tmp_path / "Mira Vale" / "Other Album").mkdir()
    remove_left_disc_folders([os.path.join(str(made), "CD2", "01 - Song 21.flac"),
                              os.path.join(str(made), "CD2", "Scans", "booklet 01.png"),
                              os.path.join(str(tmp_path), "Mira Vale", "Other Album", "01 - Song.flac")])
    assert not made.exists() and (tmp_path / "Mira Vale" / "Other Album").exists()
