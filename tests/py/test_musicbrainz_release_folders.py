"""A found track's own folder: its name, the folder the user names to hold it, and the moved file's name."""
from __future__ import annotations

import os

import pytest

from music_app.services.musicbrainz_release_folders import (
    FolderRefused,
    moved_file_name,
    release_folder_name,
    resolve_parent_folder,
)


def test_the_album_folder_is_named_year_album_artist_album_made_safe():
    assert release_folder_name(2019, "Various Artists", "Northern Tales (Original Score)") == \
        "2019 - Various Artists - Northern Tales (Original Score)"
    assert release_folder_name(2021, "Harbor/Lights", "Field: One?") == "2021 - Harbor Lights - Field One"
    assert release_folder_name(None, "Harbor Lights", "Harbor Field") == "Harbor Lights - Harbor Field", "no year known"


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
