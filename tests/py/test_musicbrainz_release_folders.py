"""A found track's own folder: its name, the folder the user names to hold it, and the moved file's name."""
from __future__ import annotations

import os

import pytest

from music_app.services.musicbrainz_release_folders import (
    FolderRefused,
    moved_file_name,
    release_folder_name,
    resolve_parent_folder,
    told_apart,
    usual_parent,
)


def test_the_album_folder_is_named_year_album_artist_album_made_safe():
    assert release_folder_name(2019, "Various Artists", "Northern Tales (Original Score)") == \
        "2019 - Various Artists - Northern Tales (Original Score)"
    assert release_folder_name(2021, "Harbor/Lights", "Field: One?") == "2021 - Harbor Lights - Field One"
    assert release_folder_name(None, "Harbor Lights", "Harbor Field") == "Harbor Lights - Harbor Field", "no year known"


@pytest.mark.parametrize("year, artist, album, compilation, name", [
    (2005, None, "Harbor Songs", True, "2005 - Various Artists - Harbor Songs"),
    (2005, "Unknown Artist", "Harbor Songs", True, "2005 - Various Artists - Harbor Songs"),
    (2005, "VA", "Harbor Songs", False, "2005 - Various Artists - Harbor Songs"),
    (2005, "Amber Road / Paper Lamps", "Harbor Songs", True, "2005 - Amber Road - Paper Lamps - Harbor Songs"),
    (2005, "", "Harbor Songs", False, "2005 - Harbor Songs"),
    (2005, "Unknown Artist", "Harbor Songs", False, "2005 - Harbor Songs"),
    (None, "", "Harbor Songs", False, "Harbor Songs"),
    (None, "Amber Road", "Unknown Album", False, "Amber Road"),
    (2005, "Amber Road", None, False, "2005 - Amber Road"),
    (2005, " - ", "- Harbor - - Songs -", False, "2005 - Harbor - Songs"),
    (2005, "Amber Road", "Harbor - ?", False, "2005 - Amber Road - Harbor"),
])
def test_an_unknown_part_is_left_out_of_the_folder_name(year, artist, album, compilation, name):
    named = release_folder_name(year, artist, album, compilation=compilation)
    assert named == name.replace("Amber Road - Paper Lamps", "Amber Road Paper Lamps")
    assert "- -" not in named and not named.startswith(("-", " ")) and not named.endswith(("-", " "))


def _held(*folders, root="X:\\Music", main=True):
    return [{"folder": folder, "root_path": root, "main": main} for folder in folders]


def test_the_folder_most_of_the_artists_albums_stand_in_is_proposed_the_main_librarys_first():
    others = _held("Y:\\More\\Amber\\1", "Y:\\More\\Amber\\2", "Y:\\More\\Amber\\3", root="Y:\\More", main=False)
    main = _held("X:\\Music\\Amber\\One", "X:\\Music\\Amber\\Two\\CD 2", "X:\\Music\\Old\\Three")
    assert usual_parent([*others, *main]) == "X:\\Music\\Amber", "a disc folder stands in its album folder"
    assert usual_parent(others) == "Y:\\More\\Amber"
    assert usual_parent(_held("X:\\Music\\One")) == "X:\\Music"
    assert usual_parent(_held("X:\\Music")) is None, "never above the library"
    assert usual_parent([]) is None


def test_two_folders_are_named_with_what_tells_them_apart():
    assert told_apart("X:\\Music\\Ember", "X:\\Music\\Ember extra") == ("Ember", "Ember extra")
    assert told_apart("Y:\\Inbox\\Ember", "X:\\Music\\Ember") == ("Inbox/Ember", "Music/Ember")
    assert told_apart("Y:/Music/Ember", "X:/Music/Ember") == ("Y:/Music/Ember", "X:/Music/Ember")


def test_the_moved_file_takes_the_releases_number_and_title():
    assert moved_file_name(7, "Lantern Song", ".flac") == "07 - Lantern Song.flac"
    assert moved_file_name(104, "Coda: Last", ".mp3") == "104 - Coda Last.mp3"


@pytest.fixture()
def library(tmp_path):
    root = tmp_path / "Library"
    (root / "Soundtracks").mkdir(parents=True)
    (root / ".album-haven-trash" / "2026-12-21").mkdir(parents=True)
    (tmp_path / "Elsewhere").mkdir()
    (root / "a-file.txt").write_text("x")
    return root


def _roots(root):
    return [{"id": "main", "path": str(root)}]


def test_a_parent_folder_inside_a_library_root_is_resolved_with_its_root(library):
    resolved = resolve_parent_folder(str(library / "Soundtracks"), _roots(library))
    assert resolved == {"path": os.path.normpath(str(library / "Soundtracks")), "root_id": "main",
                        "root_path": str(library)}
    assert resolve_parent_folder(str(library), _roots(library))["path"] == os.path.normpath(str(library)), \
        "the root itself"


@pytest.mark.parametrize("named,reason", [
    (lambda root: str(root.parent / "Elsewhere"), "Choose a folder inside your library"),
    (lambda root: str(root / "Soundtracks" / ".." / ".." / "Elsewhere"), "Choose a folder inside your library"),
    (lambda root: str(root / "Missing"), "That folder doesn't exist"),
    (lambda root: str(root / "a-file.txt"), "That folder doesn't exist"),
    (lambda root: str(root / ".album-haven-trash" / "2026-12-21"), "Choose a folder inside your library"),
    (lambda root: "relative\\folder", "Choose a folder inside your library"),
    (lambda root: "", "Choose a folder inside your library"),
])
def test_a_parent_folder_outside_the_library_missing_or_in_its_trash_is_refused_with_why(library, named, reason):
    with pytest.raises(FolderRefused) as refused:
        resolve_parent_folder(named(library), _roots(library))
    assert str(refused.value) == reason
    assert str(library.parent) not in str(refused.value), "never echoes a path"
