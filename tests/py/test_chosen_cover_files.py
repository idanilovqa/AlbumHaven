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


def test_a_large_picture_is_read_a_piece_at_a_time(monkeypatch, tmp_path):
    from music_app.services import cover_workflow

    monkeypatch.setattr(cover_workflow, "_REVISION_PIECE_BYTES", 1000)
    monkeypatch.setattr(Path, "read_bytes", None)
    cover = tmp_path / "large.jpg"
    cover.write_bytes(b"0123456789" * 1234)
    revision, stamp = cover_workflow.cover_revision_and_stamp(cover)
    assert revision == cover_workflow.cover_revision_for_path(cover) == hashlib.sha256(b"0123456789" * 1234).hexdigest()
    assert stamp == chosen_cover_files.file_stamp(cover)


@pytest.mark.parametrize(("winerror", "missing"), [(2, True), (3, False), (53, False)])
def test_without_a_proof_only_a_folder_that_answered_makes_a_file_missing(monkeypatch, winerror, missing):
    def stat(_path):
        raise _missing(winerror)

    monkeypatch.setattr(chosen_cover_files.os, "stat", stat)
    assert chosen_cover_files.is_plainly_missing("off/chosen.jpg") is missing
    assert chosen_cover_files.is_plainly_missing("off/chosen.jpg", folder_answered=True)


def test_the_search_goes_in_batches_and_stops_between_two_albums_when_the_app_stops(monkeypatch, tmp_path):
    from music_app.services import cover_workflow, scan_cache_persistence

    chosen, rows, songs = hashlib.sha256(b"chosen").hexdigest(), [], {}
    for number in range(1, 5):
        folder = tmp_path / f"Album {number}"
        folder.mkdir()
        (folder / "chosen.jpg").write_bytes(b"chosen")
        rows.append({"id": number, "album_key": str(number), "cover_path": str(tmp_path / "Was" / "chosen.jpg"),
                     "cover_revision": chosen})
        songs[str(number)] = [str(folder / "01.flac")]
    read, real = [], cover_workflow.cover_revision_and_stamp
    monkeypatch.setattr(cover_workflow, "cover_revision_and_stamp", lambda path: read.append(path) or real(path))
    monkeypatch.setattr(scan_cache_persistence, "_USER_COVER_BATCH", 2)
    asked = []

    def prove(stop):
        asked.clear()
        read.clear()
        return scan_cache_persistence._prove_user_covers(
            lambda after: asked.append(after) or [row for row in rows if row["id"] > after][:2],
            lambda row: songs[row["album_key"]], lambda: [str(tmp_path)], stop)

    assert list(prove(lambda: False)) == [1, 2, 3, 4]
    assert asked == [0, 2, 4]
    assert prove(lambda: len(read) == 2) == {}, "files that were not compared once more count as proven"
    assert read == [tmp_path / "Album 1" / "chosen.jpg", tmp_path / "Album 2" / "chosen.jpg"]

    def replaced_later(path):
        if path == tmp_path / "Album 4" / "chosen.jpg":  # a picture proven long before the search ends
            (tmp_path / "Album 1" / "chosen.jpg").write_bytes(b"another picture")
        return real(path)

    monkeypatch.setattr(cover_workflow, "cover_revision_and_stamp", replaced_later)
    proofs = prove(lambda: False)
    assert proofs[1].change is None, "a file changed since it was read is followed"
    for number in (2, 3, 4):
        moved, change = tmp_path / f"Album {number}" / "chosen.jpg", proofs[number].change
        assert change["cover_path"] == str(moved)
        assert (change["file_date"], change["file_size"]) == (moved.stat().st_mtime_ns, moved.stat().st_size)


@pytest.mark.parametrize("songs", [10, 1_000])
@pytest.mark.parametrize(("state", "stats", "listings"), [
    ("none chosen", 0, 0),
    ("shown", 1, 0),
    ("gone", 2, 2 * 2),  # looked at again at the end, as are the library and the album's folder where they are asked
    ("folder gone", 3, 2 * 2),
    ("absent", 1, 2),
    ("absent, two disc folders", 3, 2),
])
def test_an_albums_questions_to_the_disk_do_not_grow_with_its_songs(monkeypatch, tmp_path, state, stats, listings, songs):
    """A tag save of the album can wait while a watcher's pass asks them. A normal album asks none."""
    from music_app.services import scan_cache_persistence

    album = tmp_path / "Album"
    folders = [album / "CD1", album / "CD2"] if "disc folders" in state else [album]
    for folder in folders:
        folder.mkdir(parents=True)
    cover = (tmp_path / "Was" if state == "folder gone" else album) / "chosen.jpg"
    if state == "shown":
        cover.write_bytes(b"chosen")
    revision = hashlib.sha256(b"chosen").hexdigest()
    row = {"id": 1, "album_key": "album", "cover_path": str(cover), "cover_revision": revision}
    if state.startswith("absent"):
        row.update(cover_path=None, absent_cover={"path": str(cover), "cover_revision": revision})
    tracks = [str(folders[number % len(folders)] / f"{number:04d}.flac") for number in range(songs)]
    asked = {"stat": 0, "scandir": 0}
    for name in asked:
        real = getattr(chosen_cover_files.os, name)

        def ask(*args, _real=real, _name=name, **kwargs):
            asked[_name] += 1
            return _real(*args, **kwargs)

        monkeypatch.setattr(chosen_cover_files.os, name, ask)
    proofs = scan_cache_persistence._prove_user_covers(
        lambda _after: [] if state == "none chosen" else [row], lambda _row: tracks, lambda: [str(tmp_path)],
        lambda: False)
    spent = dict(asked)
    monkeypatch.undo()

    assert spent["stat"] == stats
    assert spent["scandir"] <= listings
    assert [bool(proof.change) for proof in proofs.values()] == (
        [] if state == "none chosen" else [state in ("gone", "folder gone")])


def test_a_library_that_goes_silent_after_the_proofs_is_asked_once_more(monkeypatch, tmp_path):
    root = tmp_path / "library"
    (root / "Album").mkdir(parents=True)
    disk = ChosenCoverDisk(lambda: [str(root)])
    gone = [root / "Album" / f"{number}.jpg" for number in range(3)]
    assert all(disk.is_gone(path, "") for path in gone)
    asked = []

    def silent(path, *_args, **_options):
        asked.append(path)
        raise _missing(3)

    monkeypatch.setattr(chosen_cover_files.os, "stat", silent)
    monkeypatch.setattr(chosen_cover_files.os, "scandir", silent)
    disk.ask_again()
    assert not any(disk.holds(str(path), None) for path in gone), "a silent drive proves that a file is gone"
    assert asked == [gone[0], root]


def test_the_stamp_of_a_followed_cover_belongs_to_its_own_place_and_bytes():
    followed = {"path": "a.jpg", "cover_revision": "r", "date": 5, "size": 7}
    stamp = chosen_cover_files.followed_cover_stamp
    assert stamp({"cover_path": "a.jpg", "cover_revision": "r", "followed_cover": followed}) == (5, 7)
    for other in ({"cover_path": "b.jpg"}, {"cover_revision": "s"}, {"followed_cover": None}):
        assert stamp({"cover_path": "a.jpg", "cover_revision": "r", "followed_cover": followed, **other}) is None
