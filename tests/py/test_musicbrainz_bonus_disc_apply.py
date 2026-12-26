"""The Edits Queue's bonus-disc item as the writer applies it: the tag saves and file moves, refused before anything
is written when a move could not be made cleanly."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_bonus_disc_apply import bonus_disc_writes
from music_app.services.musicbrainz_corrections_write import AlbumNotWritable

MAIN = "C:\\Music\\Lanternfish Orchard\\2008 - Ten Floors Below"
BONUS = "C:\\Music\\Lanternfish Orchard\\2008 - Nine Nights After"


def _item(**main):
    return {
        "main": {"title": "Ten Floors Below", "album_artist": "Lanternfish Orchard", "year": "2008",
                 "genres": ["Art Rock"], "folder": MAIN,
                 "tracks": [{"track_id": 1, "path": f"{MAIN}\\01 - Glass Stairwell.flac"},
                            {"track_id": 2, "path": f"{MAIN}\\02 - Lower Ground.flac"}], **main},
        "bonus": {"title": "Nine Nights After", "folder": BONUS,
                  "tracks": [{"track_id": 10, "path": f"{BONUS}\\01 - Night One.flac"}]},
        "media": [{"position": 1, "title": None}, {"position": 2, "title": "Nine Nights After"}],
        "disc_position": 2,
    }


def _folders(extra=None):
    """Each folder's file names as on disk: the albums' own files, plus ``extra`` by folder."""
    names = {MAIN: ["01 - Glass Stairwell.flac", "02 - Lower Ground.flac", "folder.jpg"],
             BONUS: ["01 - Night One.flac"]}
    for folder, more in (extra or {}).items():
        names[folder] = names.get(folder, []) + more
    return lambda folder: names.get(folder, [])


def test_the_item_saves_each_albums_tags_and_moves_both_into_disc_folders_with_the_files_own_separators():
    writes = bonus_disc_writes(_item(), exists=lambda _path: False, folder_names=_folders())

    assert writes["main_updates"] == {
        f"{MAIN}\\01 - Glass Stairwell.flac": {"disc_number": "1", "total_discs": "2",
                                               "disc_subtitle": "Ten Floors Below"},
        f"{MAIN}\\02 - Lower Ground.flac": {"disc_number": "1", "total_discs": "2",
                                            "disc_subtitle": "Ten Floors Below"}}
    # Edit Tags writes a genre as one value.
    assert writes["bonus_updates"] == {f"{BONUS}\\01 - Night One.flac": {
        "album": "Ten Floors Below", "album_artist": "Lanternfish Orchard", "year": "2008", "genre": "Art Rock",
        "disc_number": "2", "total_discs": "2", "disc_subtitle": "Nine Nights After"}}
    assert writes["moves"] == [
        (f"{MAIN}\\01 - Glass Stairwell.flac", f"{MAIN}\\CD1 - Ten Floors Below\\01 - Glass Stairwell.flac"),
        (f"{MAIN}\\02 - Lower Ground.flac", f"{MAIN}\\CD1 - Ten Floors Below\\02 - Lower Ground.flac"),
        (f"{BONUS}\\01 - Night One.flac", f"{MAIN}\\CD2 - Nine Nights After\\01 - Night One.flac")]
    assert writes["bonus_folders"] == [BONUS]


def test_a_name_another_file_holds_refuses_the_item():
    taken = f"{MAIN}\\CD2 - Nine Nights After\\01 - Night One.flac"
    with pytest.raises(AlbumNotWritable, match="would replace another file"):
        bonus_disc_writes(_item(), exists=lambda path: path == taken, folder_names=_folders())


@pytest.mark.parametrize("folder", [MAIN, BONUS])
def test_a_cue_sheet_in_either_albums_folder_refuses_the_item(folder):
    with pytest.raises(AlbumNotWritable, match="CUE sheet"):
        bonus_disc_writes(_item(), exists=lambda _path: False, folder_names=_folders({folder: ["album.cue"]}))


def test_another_albums_music_in_the_main_albums_folder_refuses_the_item():
    with pytest.raises(AlbumNotWritable, match="another album's files"):
        bonus_disc_writes(_item(), exists=lambda _path: False,
                          folder_names=_folders({MAIN: ["07 - Someone Else.mp3"]}))


def test_a_track_without_a_file_of_its_own_refuses_the_item():
    item = _item(tracks=[{"track_id": 1, "path": None}])
    with pytest.raises(AlbumNotWritable, match="no file of its own"):
        bonus_disc_writes(item, exists=lambda _path: False, folder_names=_folders())
