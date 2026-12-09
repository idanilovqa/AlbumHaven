"""Media-write lock keys, step 2 (design 2026-12-08).

Building a save's keys makes no filesystem call and no query; a path's key follows how the database compares
paths.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from music_app.services import file_lock_keys, save_tasks


def _keys_without_filesystem(*args):
    """Build keys while every path-resolving or stat call fails the test."""
    def refuse(name):
        def call(*_args, **_kwargs):
            raise AssertionError(f"lock keys called {name}")
        return call

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "resolve", refuse("Path.resolve"))
        patch.setattr(Path, "stat", refuse("Path.stat"))
        patch.setattr(os.path, "realpath", refuse("os.path.realpath"))
        patch.setattr(os, "stat", refuse("os.stat"))
        return save_tasks.structural_tag_edit_resource_keys(*args)


@pytest.mark.parametrize("cardinality", [2, 160000])
def test_a_saves_keys_make_no_filesystem_call(cardinality):
    paths = {f"C:/Music/Artist/Album/{index:06d}.flac" for index in range(cardinality)}
    keys = _keys_without_filesystem(" Artist::Album ", paths)
    assert "album:artist::album" in keys
    assert sum(key.startswith("path:") for key in keys) == cardinality


def test_paths_lock_as_the_database_compares_them():
    keys = _keys_without_filesystem(
        " Artist::Old Album ",
        {
            "C:/Music/Artist/Old Album/../Old Album/song.mp3",
            r"c:\music\artist\old album\SONG.mp3",
            "/srv/music/Artist/Song.mp3/",
            " ",
        },
    )
    assert keys == {
        "album:artist::old album",
        r"path:c:\music\artist\old album\song.mp3",
        "path:/srv/music/Artist/Song.mp3",
    }


def test_the_python_path_key_matches_the_sql_normalizer_on_canonical_paths():
    assert file_lock_keys.local_path_key("C:/Music/Album/") == r"c:\music\album"
    assert file_lock_keys.local_path_key(r"\\nas\share\Album") == r"\\nas\share\album"
    assert file_lock_keys.local_path_key("/srv/Music//") == "/srv/Music"
    assert file_lock_keys.local_path_key("///") == "/"
