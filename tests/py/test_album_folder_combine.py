"""Combine: the other folders' music files move into the kept folder under its naming,
the moves go through the Edits Queue's recorded relocation once, the moved files' entries are published for
those files only, emptied folders go, and nothing moves on any conflict."""
from __future__ import annotations

import inspect
import shutil

import pytest

from music_app.services.album_folder_combine import (
    AlbumCombineConflict,
    AlbumFolderCombineService,
    combined_file_name,
)
from music_app.services.musicbrainz_file_steps import FileStepFailed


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


def _relocate(calls, *, fail_on=None):
    """relocate_many as Combine calls it: the files move, or none do and FileStepFailed says why."""
    def relocate(*, library_id, album_key, moves, reserved):
        calls.setdefault("relocated", []).append({
            "library_id": library_id, "album_key": album_key, "moves": [dict(move) for move in moves],
            "reserved": reserved, "held": not calls["reservation"].released})
        if fail_on and any(fail_on in str(move["source"]) for move in moves):
            raise FileStepFailed("4 four.flac could not be moved: Access is denied.")
        for move in moves:
            shutil.move(str(move["source"]), str(move["target"]))
    return relocate


def _service(sources, calls, **overrides):
    reservation = Reservation()
    calls["reservation"] = reservation
    options = dict(
        relocate=_relocate(calls),
        track_ids=lambda paths: calls.setdefault("looked_up", []).append(sorted(paths)) or {
            path: index + 10 for index, path in enumerate(sorted(paths))},
        load_detail=lambda key: calls.setdefault("details", []).append(key) or {"folder_sources": sources},
        references=References(),
        publish=lambda **values: calls.setdefault("published", []).append(values) or {"affected_album_keys": ["k"]},
        refresh_entries=lambda moves: {destination: {"path": destination} for destination in moves.values()},
        root_for_path=lambda path: "hoard" if "Hoard" in path else "main",
        reservation_acquirer=lambda keys: calls.setdefault("reserved", []).append(sorted(keys)) or reservation,
        append_history=lambda entry: calls.setdefault("history", []).append(entry),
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
    [relocated] = calls["relocated"]
    sources_moved = [str(other / "two.flac"), str(other / "4 four.flac")]
    assert relocated["moves"] == [
        {"source": sources_moved[0], "target": str(kept / "02 - Two.flac"), "track_id": 11},
        {"source": sources_moved[1], "target": str(kept / "04 - Four.flac"), "track_id": 10}]
    assert (relocated["library_id"], relocated["album_key"]) == (1, "band::album")
    assert relocated["reserved"] is True and relocated["held"], "one recorded step, under Combine's own reservation"
    assert calls["looked_up"] == [sorted(sources_moved)], "the moved files' track ids, read once by path"
    [published] = calls["published"]
    assert published["root_id"] == "main"
    assert published["moves"] == (), "the relocation already repointed the rows; the publication never repoints again"
    assert sorted(published["active_file_entries"]) == [str(kept / "02 - Two.flac"), str(kept / "04 - Four.flac")]
    assert calls["details"] == ["band::album"] * 2, "read again under the reservation"
    assert calls["reservation"].released


@pytest.mark.parametrize("failing", [None, "refresh_entries", "publish"])
def test_one_drain_is_queued_after_the_publication_and_also_when_it_fails(tmp_path, failing):
    """The moved rows are committed by then: a failed reread or publication leaves them to the drain."""
    _kept, _other, sources = _library(tmp_path)
    calls = {}

    def fails(*_args, **_values):
        raise RuntimeError("the reread or publication failed")

    service = _service(sources, calls, queue_drain=lambda: calls.setdefault("drains", []).append(len(calls.get("published", []))),
                       **({failing: fails} if failing else {}))
    if failing:
        with pytest.raises(RuntimeError):
            service.combine(library_id=1, album_key="band::album", keep_ref=_ref(sources[0]))
    else:
        service.combine(library_id=1, album_key="band::album", keep_ref=_ref(sources[0]))
    assert calls["drains"] == [0 if failing else 1]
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
        overrides["relocate"] = _relocate(calls, fail_on="4 four")
    keep_ref = "keep:stale" if case == "stale-ref" else _ref(sources[0])
    with pytest.raises(AlbumCombineConflict) as refused:
        _service(sources, calls, **overrides).combine(library_id=1, album_key="band::album", keep_ref=keep_ref)
    assert sorted(str(path) for path in tmp_path.rglob("*")) == before
    assert "published" not in calls and "history" not in calls, "nothing moved, nothing recorded"
    if case == "move-fails":
        assert str(refused.value) == "4 four.flac could not be moved: Access is denied. Nothing was moved."
        assert calls["reservation"].released
    else:
        assert "relocated" not in calls, "a refusal before the moves never records a step"


def test_combine_moves_files_only_through_the_recorded_relocation():
    import music_app.services.album_folder_combine as combine

    assert "move" not in inspect.signature(AlbumFolderCombineService).parameters
    assert not hasattr(combine, "shutil"), "no unrecorded move is left in Combine"


def test_a_moved_file_follows_the_kept_numbering_and_a_multi_disc_album_names_its_disc():
    track = {"path": "X:/a/b/x.mp3", "track_number": 7, "disc_number": 2, "title": 'Who: "Me"?'}
    assert combined_file_name(track, (2, ". "), multi_disc=False) == "07. Who Me.mp3"
    assert combined_file_name(track, (3, " "), multi_disc=True) == "2-007 Who Me.mp3"
    assert combined_file_name({**track, "title": ""}, (2, " - "), multi_disc=False) == "x.mp3"


def test_the_moves_reach_log_history_by_type_with_each_files_old_and_new_name_and_no_path(tmp_path):
    kept, other, sources = _library(tmp_path)
    calls = {}
    _service(sources, calls).combine(library_id=1, album_key="band::album", keep_ref=_ref(sources[0]))
    [entry] = calls["history"]
    assert (entry["action"], entry["event_type"], entry["album"]) == ("Combine moved files", "album_combine_move",
                                                                      "Album")
    assert entry["file_count"] == 2 and entry["file_names"] == ["02 - Two.flac", "04 - Four.flac"]
    assert entry["message"] == 'Moved into "Album": two.flac → 02 - Two.flac; 4 four.flac → 04 - Four.flac'
    assert str(tmp_path) not in repr(entry), "names only, never a path"


def test_a_history_write_that_fails_never_undoes_the_moves(tmp_path):
    kept, other, sources = _library(tmp_path)
    def broken(_entry):
        raise RuntimeError("history down")
    result = _service(sources, {}, append_history=broken).combine(
        library_id=1, album_key="band::album", keep_ref=_ref(sources[0]))
    assert result["moved"] == 2 and (kept / "02 - Two.flac").exists()
