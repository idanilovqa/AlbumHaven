"""When a chosen cover counts as gone, and where it is looked for. Files in a temporary folder only."""
import errno
import hashlib
from pathlib import Path

import pytest

from music_app.services import chosen_cover_files
from music_app.services.chosen_cover_files import ChosenCoverDisk, absent_cover_path, own_cover_places


def _is_gone(path, revision, *roots):
    return ChosenCoverDisk(lambda: [str(root) for root in roots]).is_gone(path, revision)


def _missing(winerror=None):
    error = FileNotFoundError(errno.ENOENT, "no such file")
    if winerror is not None:
        error.winerror = winerror
    return error


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "Music"
    (root / "Owner" / "Album").mkdir(parents=True)
    (root / "Owner" / "Album" / "01.flac").write_bytes(b"song")
    return root


def test_a_file_missing_from_a_folder_that_answers_is_gone(library):
    assert _is_gone(library / "Owner" / "Album" / "chosen.jpg", "", library)


def test_a_file_whose_folder_is_gone_from_a_library_that_answers_is_gone(library):
    assert _is_gone(library / "Owner" / "Old" / "Art" / "chosen.jpg", "", library)


@pytest.mark.parametrize("empty", [False, True])
def test_a_library_that_is_away_or_lists_empty_proves_nothing(tmp_path, empty):
    root = tmp_path / "Off"
    if empty:
        root.mkdir()
    assert not _is_gone(root / "Album" / "chosen.jpg", "", tmp_path / "Other", root)


def test_a_missing_folder_outside_every_library_proves_nothing(library, tmp_path):
    assert not _is_gone(tmp_path / "Elsewhere" / "chosen.jpg", "", library)


@pytest.mark.parametrize(("winerror", "gone"), [(2, True), (3, False), (53, False), (67, False)])
def test_windows_own_answer_tells_a_missing_file_from_a_missing_drive(monkeypatch, tmp_path, winerror, gone):
    def stat(_path):
        raise _missing(winerror)

    monkeypatch.setattr(chosen_cover_files.os, "stat", stat)
    assert _is_gone(tmp_path / "off" / "chosen.jpg", "", tmp_path / "off") is gone


def test_a_file_that_cannot_be_read_stays_the_choice(monkeypatch, tmp_path):
    def stat(_path):
        raise PermissionError(errno.EACCES, "refused")

    monkeypatch.setattr(chosen_cover_files.os, "stat", stat)
    assert not _is_gone(tmp_path / "chosen.jpg", "", tmp_path)


def test_other_bytes_at_the_path_are_not_the_choice(tmp_path):
    cover = tmp_path / "chosen.jpg"
    cover.write_bytes(b"chosen")
    chosen = hashlib.sha256(b"chosen").hexdigest()
    assert not _is_gone(cover, chosen)
    cover.write_bytes(b"other")
    assert _is_gone(cover, chosen)
    assert not _is_gone(cover, ""), "a file in the album's own folder is not read"


def test_only_the_recorded_bytes_are_found_again(tmp_path):
    first, second = tmp_path / "first.jpg", tmp_path / "second.jpg"
    first.write_bytes(b"other")
    second.write_bytes(b"chosen")
    places = [str(tmp_path / "missing.jpg"), str(first), str(second)]
    assert ChosenCoverDisk(list).find(places, hashlib.sha256(b"chosen").hexdigest()) == str(second)
    assert ChosenCoverDisk(list).find(places, hashlib.sha256(b"third").hexdigest()) is None
    assert ChosenCoverDisk(list).find(places, "") is None, "a choice without recorded bytes was guessed"


def test_a_library_that_does_not_answer_is_asked_once(monkeypatch, tmp_path):
    """Each question to a share that is off can take many seconds, inside the publication's transaction."""
    off, asked = tmp_path / "Off", []
    for name in ("stat", "scandir"):
        real = getattr(chosen_cover_files.os, name)

        def ask(path=".", *args, _real=real, _name=name, **kwargs):
            if str(path).startswith(str(off)):
                asked.append(_name)
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(chosen_cover_files.os, name, ask)
    disk = ChosenCoverDisk(lambda: [str(off)])
    for number in range(200):
        path = off / f"Album {number}" / "chosen.jpg"
        assert not disk.is_gone(path, "")
        assert disk.find([str(path)], "recorded") is None
    assert asked == ["stat", "scandir"]


def test_the_place_of_an_absent_cover_belongs_to_its_own_bytes():
    absent = {"path": "/music/chosen.jpg", "cover_revision": "first"}
    assert absent_cover_path({"cover_revision": "first", "absent_cover": absent}) == "/music/chosen.jpg"
    assert absent_cover_path({"cover_revision": "second", "absent_cover": absent}) == ""
    assert absent_cover_path({"absent_cover": absent}) == ""
    assert absent_cover_path({"cover_revision": "first"}) == ""


def test_a_cover_is_looked_for_beside_the_songs_and_beside_their_disc_folders():
    album = Path("/music/Owner/Album")
    tracks = [str(album / "CD1" / "01.flac"), str(album / "CD1" / "02.flac"), str(album / "CD2" / "01.flac")]
    assert set(own_cover_places("chosen.jpg", tracks)) == {
        album / "chosen.jpg", album / "CD1" / "chosen.jpg", album / "CD2" / "chosen.jpg"}
    assert own_cover_places("chosen.jpg", [str(album / "01.flac")]) == [album / "chosen.jpg"]
