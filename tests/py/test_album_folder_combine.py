"""Combine: the other folders' music files move into the kept folder under its naming,
the moves are published for those files only, emptied folders go, and nothing moves on any conflict."""
from __future__ import annotations

import pytest

from music_app.services.album_folder_combine import (
    AlbumCombineConflict,
    AlbumFolderCombineService,
    combined_file_name,
)


class References:
    def matches(self, token, *, library_id, album_key, paths):
        return token == "keep:" + "|".join(sorted(str(path) for path in paths))


def _ref(source):
    return "keep:" + "|".join(sorted(str(track["path"]) for track in source["tracks"]))


class Reservation:
    released = False

    def release(self):
        self.released = True


def _library(tmp_path, *, other_extra=()):
    kept, other = tmp_path / "Music" / "Band" / "Album", tmp_path / "Hoard" / "Album (more)"
    kept.mkdir(parents=True)
    other.mkdir(parents=True)
    tracks = []
    for folder, number, title, name in ((kept, 1, "One", "01 - One.flac"), (kept, 3, "Three", "03 - Three.flac"),
                                         (other, 2, "Two", "two.flac"), (other, 4, "Four?", "4 four.flac")):
        (folder / name).write_bytes(title.encode())
        tracks.append({"path": str(folder / name), "track_number": number, "disc_number": 1, "title": title})
    for name in other_extra:
        (other / name).write_bytes(b"x")
    sources = [{"folder_path": str(kept), "tracks": tracks[:2]}, {"folder_path": str(other), "tracks": tracks[2:]}]
    return kept, other, sources


def _service(sources, calls, **overrides):
    reservation = Reservation()
    calls["reservation"] = reservation
    options = dict(
        load_detail=lambda key: calls.setdefault("details", []).append(key) or {"folder_sources": sources},
        references=References(),
        publish=lambda **values: calls.setdefault("published", []).append(values) or {"affected_album_keys": ["k"]},
        refresh_entries=lambda moves: {destination: {"path": destination} for destination in moves.values()},
        root_for_path=lambda path: "hoard" if "Hoard" in path else "main",
        reservation_acquirer=lambda keys: calls.setdefault("reserved", []).append(sorted(keys)) or reservation,
    )
    return AlbumFolderCombineService({}, **{**options, **overrides})


def test_the_other_folders_files_move_into_the_kept_folder_named_like_its_files(tmp_path):
    kept, other, sources = _library(tmp_path)
    calls = {}
    result = _service(sources, calls).combine(library_id=1, album_key="band::album", keep_ref=_ref(sources[0]))

    assert sorted(path.name for path in kept.iterdir()) == ["01 - One.flac", "02 - Two.flac", "03 - Three.flac",
                                                             "04 - Four.flac"]
    assert not other.exists(), "the emptied folder is removed"
    assert result["moved"] == 2 and result["kept_folders"] == []
    [published] = calls["published"]
    assert published["root_id"] == "main"
    assert [(move["source_root_id"], move["destination_root_id"], move["is_directory"]) for move in published["moves"]] \
        == [("hoard", "main", False)] * 2
    assert sorted(published["active_file_entries"]) == [str(kept / "02 - Two.flac"), str(kept / "04 - Four.flac")]
    assert calls["details"] == ["band::album"] * 2, "read again under the reservation"
    assert calls["reservation"].released


def test_a_folder_left_holding_other_files_stays_and_is_named(tmp_path):
    kept, other, sources = _library(tmp_path, other_extra=("cover.jpg",))
    result = _service(sources, {}).combine(library_id=1, album_key="band::album", keep_ref=_ref(sources[0]))
    assert result["kept_folders"] == [str(other)]
    assert sorted(path.name for path in other.iterdir()) == ["cover.jpg"]


@pytest.mark.parametrize("case", ["taken", "cue", "stale-ref", "move-fails"])
def test_nothing_moves_on_a_conflict(tmp_path, case):
    kept, other, sources = _library(tmp_path, other_extra=("album.cue",) if case == "cue" else ())
    before = sorted(str(path) for path in tmp_path.rglob("*"))
    calls = {}
    overrides = {}
    if case == "taken":
        (kept / "02 - Two.flac").write_bytes(b"x")
        before = sorted(str(path) for path in tmp_path.rglob("*"))
    if case == "move-fails":
        import shutil

        def move(source, destination):
            if "4 four" in source:
                raise PermissionError(13, "Access is denied")
            return shutil.move(source, destination)
        overrides["move"] = move
    keep_ref = "keep:stale" if case == "stale-ref" else _ref(sources[0])
    with pytest.raises(AlbumCombineConflict):
        _service(sources, calls, **overrides).combine(library_id=1, album_key="band::album", keep_ref=keep_ref)
    assert sorted(str(path) for path in tmp_path.rglob("*")) == before
    assert "published" not in calls


def test_a_moved_file_follows_the_kept_numbering_and_a_multi_disc_album_names_its_disc():
    track = {"path": "X:/a/b/x.mp3", "track_number": 7, "disc_number": 2, "title": 'Who: "Me"?'}
    assert combined_file_name(track, (2, ". "), multi_disc=False) == "07. Who Me.mp3"
    assert combined_file_name(track, (3, " "), multi_disc=True) == "2-007 Who Me.mp3"
    assert combined_file_name({**track, "title": ""}, (2, " - "), multi_disc=False) == "x.mp3"
