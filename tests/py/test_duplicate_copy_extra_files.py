"""Deleting a duplicate copy that holds a song the remaining copy lacks: the Delete dialog names the extra music
files, and a confirmed delete copies them into the remaining copy's folder when the user says Yes."""

from pathlib import Path

import pytest

from music_app.services.duplicate_copy_preview import DuplicateCopyPreviewService
from music_app.services.duplicate_copy_removal import DuplicateCopyRemovalConflict, DuplicateCopyRemovalService
from music_app.services.duplicate_copy_review import DuplicateCopyReferenceService
from tests.py.test_duplicate_copy_removal import _Connection, _Reservation, _row

CONFIG = {"hmac": {"secret": "s" * 32, "key_version": 7}}


def _library(tmp_path, deleted_titles, kept_titles):
    """Two copies of one album: the one to delete in main/Release, the one kept in hoard/Release. Each song is
    a file named by its position and title; a title of None leaves the track untitled."""
    copies = []
    for root_name, titles in (("main", deleted_titles), ("hoard", kept_titles)):
        root = tmp_path / root_name
        release = root / "Artist" / "Release"
        release.mkdir(parents=True)
        tracks = []
        for number, title in enumerate(titles, 1):
            path = release / f"{number:02d} - {title or 'untitled'}.flac"
            path.write_bytes(f"{root_name}-{number}".encode())
            tracks.append((root, path, title, number))
        copies.append(tracks)
    rows, sources = [], []
    for tracks in copies:
        source = []
        for root, path, title, number in tracks:
            rows.append(_row(len(rows) + 1, 1 if root.name == "main" else 2, root, path))
            source.append({"path": str(path), "title": title, "disc_number": 1, "track_number": number})
        sources.append({"tracks": source})
    copy_ref = DuplicateCopyReferenceService(CONFIG).issue(
        library_id=5, album_key="album:key", paths=[str(path) for _root, path, _title, _n in copies[0]],
    )
    return rows, sources, copy_ref, copies


def _preview_service(rows, sources):
    return DuplicateCopyPreviewService(
        CONFIG, connect=lambda _url: _Connection(rows), load_duplicate_sources=lambda _key: sources,
    )


def _removal_service(rows, sources):
    class Publisher:
        def persist_targeted_inventory_mutation(self, **_values):
            return {"retired_file_count": 3, "affected_album_keys": ["album:key"]}

    return DuplicateCopyRemovalService(
        CONFIG, connect=lambda _url: _Connection(rows), load_duplicate_sources=lambda _key: sources,
        publisher=Publisher(), reservation_acquirer=lambda _keys: _Reservation(),
    )


def test_the_delete_dialog_names_the_music_files_only_the_deleted_copy_holds(tmp_path):
    rows, sources, copy_ref, _copies = _library(tmp_path, ["Intro", "Song", "Bonus Song"], ["Intro", "song"])

    preview = _preview_service(rows, sources).preview(library_id=5, album_key="album:key", copy_ref=copy_ref)

    # A title differing only in case is the same song; the bonus song is the deleted copy's own.
    assert preview["extra_files"] == ["03 - Bonus Song.flac"]
    assert preview["extra_target_folder"] == "Release"


def test_a_deleted_copy_with_no_song_of_its_own_names_no_extra_files(tmp_path):
    rows, sources, copy_ref, _copies = _library(tmp_path, ["Intro", "Song", None], ["Intro", "Song", "Outro"])

    preview = _preview_service(rows, sources).preview(library_id=5, album_key="album:key", copy_ref=copy_ref)

    # An untitled track is never offered: nothing says it is a song the other copy lacks.
    assert "extra_files" not in preview and "extra_target_folder" not in preview


def test_yes_copies_the_extra_music_file_into_the_remaining_folder_and_deletes_the_copy(tmp_path):
    rows, sources, copy_ref, copies = _library(tmp_path, ["Intro", "Song", "Bonus Song"], ["Intro", "Song"])
    deleted_folder = copies[0][0][1].parent
    (deleted_folder / "cover.jpg").write_bytes(b"cover")
    preview = _preview_service(rows, sources).preview(library_id=5, album_key="album:key", copy_ref=copy_ref)

    _removal_service(rows, sources).remove(
        library_id=5, album_key="album:key", copy_ref=copy_ref,
        confirmation_ref=preview["confirmation_ref"], copy_extra_files=True,
    )

    kept_folder = copies[1][0][1].parent
    assert not deleted_folder.exists()
    assert (kept_folder / "03 - Bonus Song.flac").read_bytes() == b"main-3"
    # Music files only: the deleted copy's other files go with its folder.
    assert sorted(path.name for path in kept_folder.iterdir()) == [
        "01 - Intro.flac", "02 - Song.flac", "03 - Bonus Song.flac",
    ]


def test_no_deletes_the_copy_without_copying(tmp_path):
    rows, sources, copy_ref, copies = _library(tmp_path, ["Intro", "Song", "Bonus Song"], ["Intro", "Song"])
    preview = _preview_service(rows, sources).preview(library_id=5, album_key="album:key", copy_ref=copy_ref)

    _removal_service(rows, sources).remove(
        library_id=5, album_key="album:key", copy_ref=copy_ref,
        confirmation_ref=preview["confirmation_ref"], copy_extra_files=False,
    )

    kept_folder = copies[1][0][1].parent
    assert not copies[0][0][1].parent.exists()
    assert sorted(path.name for path in kept_folder.iterdir()) == ["01 - Intro.flac", "02 - Song.flac"]


def test_a_name_already_taken_in_the_remaining_folder_refuses_before_anything_moves(tmp_path):
    rows, sources, copy_ref, copies = _library(tmp_path, ["Intro", "Song", "Bonus Song"], ["Intro", "Song"])
    kept_folder = copies[1][0][1].parent
    (kept_folder / "03 - Bonus Song.flac").write_bytes(b"someone else's file")
    preview = _preview_service(rows, sources).preview(library_id=5, album_key="album:key", copy_ref=copy_ref)

    with pytest.raises(DuplicateCopyRemovalConflict, match="03 - Bonus Song.flac"):
        _removal_service(rows, sources).remove(
            library_id=5, album_key="album:key", copy_ref=copy_ref,
            confirmation_ref=preview["confirmation_ref"], copy_extra_files=True,
        )

    assert copies[0][0][1].parent.is_dir()
    assert (kept_folder / "03 - Bonus Song.flac").read_bytes() == b"someone else's file"
