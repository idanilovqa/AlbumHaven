"""The supposed artist of a Loose Tracks entry whose files name none (loose_entry_artist): folder names only."""
import pytest

from music_app.services.loose_entry_artist import supposed_artist

ROOT = "/fixture-music"


@pytest.mark.parametrize(("folder", "artist"), [
    # The three shapes read.
    ("Harbor Lanterns/Low Tide", "Harbor Lanterns"),
    ("Harbor Lanterns - Low Tide", "Harbor Lanterns"),
    ("Harbor Lanterns/1976 - Low Tide/CD1", "Harbor Lanterns"),
    # A genre folder around the artist's is stepped over; the album folder's own name comes first.
    ("Rock/Harbor Lanterns/1976 - Low Tide", "Harbor Lanterns"),
    ("Rock/Harbor Lanterns - Low Tide", "Harbor Lanterns"),
    ("Harbor Lanterns/1976 - Low Tide/Disc 2", "Harbor Lanterns"),
])
def test_the_folders_name_the_artist(folder, artist):
    assert supposed_artist(f"{ROOT}/{folder}/05. Broken.mp3", ROOT) == artist
    assert supposed_artist(f"{ROOT}\\{folder}\\05. Broken.mp3".replace("/", "\\"), ROOT.replace("/", "\\")) == artist


@pytest.mark.parametrize("folder", [
    # A disc or a year alone is no artist, and neither is the album's own plain name.
    "CD1", "1976", "1976/CD1", "Low Tide", "1976 - Low Tide", "1976 - Low Tide/CD2",
    # Folders that sort or gather music name none.
    "Rock/Low Tide", "Music/Low Tide", "Downloads/1976 - Low Tide",
    # An album filed under no artist.
    "Various Artists/Low Tide", "Unknown Artist/Low Tide",
])
def test_a_folder_whose_names_give_no_artist_supposes_none(folder):
    assert supposed_artist(f"{ROOT}/{folder}/05. Broken.mp3", ROOT) == ""


def test_a_file_right_in_the_root_or_outside_it_supposes_none():
    assert supposed_artist(f"{ROOT}/05. Broken.mp3", ROOT) == ""
    assert supposed_artist("/elsewhere/Harbor Lanterns/Low Tide/05. Broken.mp3", ROOT) == ""
    assert supposed_artist(f"{ROOT}/Harbor Lanterns/Low Tide/05. Broken.mp3", "") == ""
