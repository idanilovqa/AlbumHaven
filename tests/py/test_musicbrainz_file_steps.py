"""The Edits Queue's file step on real files in a throwaway folder: renames a written track order makes."""
from __future__ import annotations

import os

import pytest

from music_app.services import musicbrainz_file_steps as steps
from music_app.services.musicbrainz_file_steps import FileStepFailed, execute_renames, plan_moves, roll_forward


def _album(tmp_path, *names):
    for name in names:
        (tmp_path / name).write_bytes(f"audio of {name}".encode())
    return tmp_path


def _content(tmp_path):
    return {path.name: None if path.is_dir() else path.read_bytes().decode() for path in tmp_path.iterdir()}


def test_a_moved_track_takes_its_new_name(tmp_path):
    _album(tmp_path, "01 - Opening.flac", "12 - Extra.flac")
    execute_renames(plan_moves([(str(tmp_path / "12 - Extra.flac"), str(tmp_path / "08 - Extra.flac"))]))
    assert _content(tmp_path) == {"01 - Opening.flac": "audio of 01 - Opening.flac",
                                  "08 - Extra.flac": "audio of 12 - Extra.flac"}


def test_files_that_swap_names_both_move_and_no_temporary_name_is_left(tmp_path):
    _album(tmp_path, "01.flac", "02.flac")
    execute_renames(plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "02.flac")),
                                (str(tmp_path / "02.flac"), str(tmp_path / "01.flac"))]))
    assert _content(tmp_path) == {"01.flac": "audio of 02.flac", "02.flac": "audio of 01.flac"}


def test_a_file_that_appeared_at_a_new_name_stops_the_step_and_every_name_is_put_back(tmp_path):
    _album(tmp_path, "01.flac", "02.flac", "05.flac")
    moves = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "04.flac")),
                        (str(tmp_path / "02.flac"), str(tmp_path / "05.flac"))])
    with pytest.raises(FileStepFailed, match="would replace another file"):
        execute_renames(moves)
    assert _content(tmp_path) == {"01.flac": "audio of 01.flac", "02.flac": "audio of 02.flac",
                                  "05.flac": "audio of 05.flac"}


def test_a_refused_rename_puts_back_the_names_already_changed(tmp_path, monkeypatch):
    _album(tmp_path, "01.flac", "02.flac")
    moves = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "03.flac")),
                        (str(tmp_path / "02.flac"), str(tmp_path / "04.flac"))])
    real_rename = os.rename

    def refuse_the_last(source, target):
        if str(target).endswith("04.flac"):
            raise PermissionError("in use")
        real_rename(source, target)

    monkeypatch.setattr(steps.os, "rename", refuse_the_last)
    with pytest.raises(FileStepFailed, match="02.flac could not be renamed"):
        execute_renames(moves)
    assert _content(tmp_path) == {"01.flac": "audio of 01.flac", "02.flac": "audio of 02.flac"}


@pytest.mark.parametrize("done", [0, 1, 2])
def test_roll_forward_finishes_renames_a_crash_left_half_done(tmp_path, done):
    # Recovery: each file is found at its old, temporary or new name, and ends at the new one.
    _album(tmp_path, "01.flac", "02.flac")
    moves = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "02.flac")),
                        (str(tmp_path / "02.flac"), str(tmp_path / "01.flac"))])
    for move in moves[:done]:
        os.rename(move["source"], move["temp"])
    roll_forward(moves)
    assert _content(tmp_path) == {"01.flac": "audio of 02.flac", "02.flac": "audio of 01.flac"}


def test_roll_forward_of_finished_renames_changes_nothing(tmp_path):
    _album(tmp_path, "01.flac", "02.flac")
    moves = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "02.flac")),
                        (str(tmp_path / "02.flac"), str(tmp_path / "01.flac"))])
    execute_renames(moves)
    roll_forward(moves)
    assert _content(tmp_path) == {"01.flac": "audio of 02.flac", "02.flac": "audio of 01.flac"}


def test_a_file_moves_into_a_new_folder_of_its_album(tmp_path):
    _album(tmp_path, "01.flac")
    execute_renames(plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "CD2 - Extras" / "01.flac"))]))
    assert _content(tmp_path / "CD2 - Extras") == {"01.flac": "audio of 01.flac"}
    assert not (tmp_path / "01.flac").exists()


def test_a_stopped_move_puts_its_files_back_and_removes_the_folders_it_made(tmp_path):
    _album(tmp_path, "01.flac", "02.flac")
    (tmp_path / "CD1").mkdir()
    (tmp_path / "CD1" / "02.flac").write_bytes(b"other")
    moves = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "CD2" / "01.flac")),
                        (str(tmp_path / "02.flac"), str(tmp_path / "CD1" / "02.flac"))])
    with pytest.raises(FileStepFailed, match="would replace another file"):
        execute_renames(moves)
    assert _content(tmp_path) == {"01.flac": "audio of 01.flac", "02.flac": "audio of 02.flac", "CD1": None}
    assert not (tmp_path / "CD2").exists()


def test_roll_forward_makes_the_new_folder_a_crash_left_unmade(tmp_path):
    _album(tmp_path, "01.flac")
    moves = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "CD2" / "01.flac"))])
    os.rename(moves[0]["source"], moves[0]["temp"])
    roll_forward(moves)
    assert _content(tmp_path / "CD2") == {"01.flac": "audio of 01.flac"}


def test_a_temporary_name_stays_in_the_files_folder_and_is_hidden(tmp_path):
    _album(tmp_path, "01.flac")
    [move] = plan_moves([(str(tmp_path / "01.flac"), str(tmp_path / "03.flac"))])
    assert os.path.dirname(move["temp"]) == str(tmp_path)
    assert os.path.basename(move["temp"]).startswith(".")


# Taking a broken file out of the library: refused once it plays, and never another file that took its name.
from music_app.services.musicbrainz_file_steps import check_broken_file, plan_removal  # noqa: E402


def _broken(tmp_path, relative="Album/03 - Silent.flac"):
    path = tmp_path / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"no audio")
    return path


def _never(_path):
    raise AssertionError("not asked")


def test_an_approved_broken_file_is_checked_and_left_in_its_folder(tmp_path):
    path = _broken(tmp_path)
    move = plan_removal(str(path))
    assert check_broken_file(move, has_audio=lambda _path: False) is None
    assert (move["size"], move["mtime_ns"]) == (8, path.stat().st_mtime_ns)
    assert path.read_bytes() == b"no audio" and [item.name for item in tmp_path.iterdir()] == ["Album"]


def test_a_file_that_plays_now_is_not_removed(tmp_path):
    path = _broken(tmp_path)
    with pytest.raises(FileStepFailed, match=r"^03 - Silent.flac plays now, so it was not removed\.$"):
        check_broken_file(plan_removal(str(path)), has_audio=lambda _path: True)
    assert path.read_bytes() == b"no audio"


def test_a_file_already_gone_is_not_an_error_to_report_as_removed(tmp_path):
    move = plan_removal(str(tmp_path / "Album" / "gone.flac"))
    with pytest.raises(FileStepFailed, match=r"^gone.flac is no longer in its folder\.$"):
        check_broken_file(move, has_audio=_never)


def test_another_file_that_took_the_name_is_not_taken_out(tmp_path):
    path = _broken(tmp_path)
    move = plan_removal(str(path))
    path.unlink()
    path.write_bytes(b"another file")
    with pytest.raises(FileStepFailed,
                       match=r"^03 - Silent.flac has been replaced by another file, so it was left where it is\.$"):
        check_broken_file(move, has_audio=lambda _path: False)


from music_app.services.musicbrainz_file_steps import plan_relocation, relocate_file  # noqa: E402


def _found_track(tmp_path):
    shared = tmp_path / "Library" / "Shared Album"
    shared.mkdir(parents=True)
    source = shared / "05 - Lantern Song.flac"
    source.write_bytes(b"lantern-audio" * 64)
    target = tmp_path / "Library" / "Scores" / "2019 - Various Artists - Northern Tales" / "07 - Lantern Song.flac"
    (tmp_path / "Library" / "Scores").mkdir()
    return source, target


@pytest.mark.parametrize("same_drive", [True, False])
def test_a_found_track_moves_into_its_new_album_folder_on_this_drive_or_another(tmp_path, same_drive):
    # On another drive the file is copied, the copy's size and contents checked, then the original removed.
    source, target = _found_track(tmp_path)
    move = plan_relocation(str(source), str(target))

    relocate_file(move, same_device=lambda _a, _b: same_drive)

    assert target.read_bytes() == b"lantern-audio" * 64
    assert not source.exists()
    assert sorted(path.name for path in target.parent.iterdir()) == [target.name], "no temporary copy left"


def test_a_copy_that_differs_is_removed_and_the_original_kept(tmp_path, monkeypatch):
    source, target = _found_track(tmp_path)
    move = plan_relocation(str(source), str(target))
    real_copy = steps.shutil.copyfile

    def torn_copy(src, dst, **kwargs):
        real_copy(src, dst, **kwargs)
        with open(dst, "r+b") as copied:
            copied.write(b"X")

    monkeypatch.setattr(steps.shutil, "copyfile", torn_copy)
    with pytest.raises(FileStepFailed):
        relocate_file(move, same_device=lambda _a, _b: False)

    assert source.read_bytes() == b"lantern-audio" * 64
    assert not target.parent.exists(), "the album folder it made is removed"


def test_a_found_track_never_replaces_a_file_at_its_new_name(tmp_path):
    source, target = _found_track(tmp_path)
    target.parent.mkdir()
    target.write_bytes(b"other")
    with pytest.raises(FileStepFailed):
        relocate_file(plan_relocation(str(source), str(target)), same_device=lambda _a, _b: True)
    assert source.exists() and target.read_bytes() == b"other"


import contextlib  # noqa: E402
from pathlib import Path  # noqa: E402

from music_app.services.musicbrainz_file_steps import FileStepsPostgres  # noqa: E402


class _ManySteps(FileStepsPostgres):
    """The recorded step, its end and the rows' publication, kept in memory."""

    def __init__(self, root):
        super().__init__({}, roots=[{"id": "main", "path": str(root)}], count=lambda moved: self.counted.append(list(moved)))
        self.recorded, self.finished, self.published, self.counted = [], [], [], []

    def record(self, *, library_id, album_key, kind, moves, request_id):
        self.recorded.append((kind, [dict(move) for move in moves]))
        return 9

    def finish(self, step_id, state, reason=None):
        self.finished.append((step_id, state, reason))
        return True


@pytest.fixture
def many(tmp_path, monkeypatch):
    monkeypatch.setattr(steps, "finish_relocations",
                        lambda _connection, step_id, moves, *, library_id, config=None: store.published.append(
                            (step_id, [(move["source"], move["target"]) for move in moves])))
    monkeypatch.setattr("music_app.services.gallery_projection_postgres.queue_journaled_relation_drain",
                        lambda _config: None)
    monkeypatch.setattr("music_app.services.library_file_changes.begin_file_change",
                        lambda _connection, library_id: store.begun.append(library_id))
    root = tmp_path / "Library"
    store = _ManySteps(root)
    store.begun = []
    store._connect = lambda _url: contextlib.nullcontext(type("C", (), {"execute": lambda *_a, **_k: None})())
    kept, other = root / "Ember Season", root / "Ember Season (bonus tracks)"
    kept.mkdir(parents=True)
    (other / "CD2").mkdir(parents=True)
    sources = [other / "11 - Song 11.flac", other / "CD2" / "12 - Song 12.flac"]
    for index, source in enumerate(sources):
        source.write_bytes(b"audio-%d" % index)
    moves = [{"source": str(source), "target": str(kept / source.relative_to(other)), "track_id": 31 + index}
             for index, source in enumerate(sources)]
    return store, moves


def test_a_list_of_files_moves_as_one_recorded_step_and_publishes_once(many, monkeypatch):
    store, moves = many
    monkeypatch.setattr("music_app.services.save_tasks.acquire_structural_tag_edit_reservation",
                        lambda _keys: (_ for _ in ()).throw(AssertionError("the caller holds the reservation")))

    store.relocate_many(library_id=1, album_key="ember", moves=moves, reserved=True)

    assert [Path(move["target"]).read_bytes() for move in moves] == [b"audio-0", b"audio-1"]
    assert not any(Path(move["source"]).exists() for move in moves)
    [(kind, recorded)] = store.recorded
    root = store._roots[0]["path"]
    assert kind == "relocate" and [(move["source"], move["target"], move["root_id"], move["relative_path"])
                                   for move in recorded] == [
        (move["source"], move["target"], "main", str(Path(move["target"]).relative_to(root))) for move in moves]
    assert store.published == [(9, [(move["source"], move["target"]) for move in moves])]
    assert store.counted == [[(move["source"], move["target"]) for move in moves]], "one count write for the list"


def test_a_caller_that_publishes_itself_gets_the_rows_repointed_only(many, monkeypatch):
    store, moves = many
    finished, drains = [], []
    monkeypatch.setattr(steps, "finish_relocations", lambda *_args, **options: finished.append(options["publish"]))
    monkeypatch.setattr("music_app.services.gallery_projection_postgres.queue_journaled_relation_drain", drains.append)

    store.relocate_many(library_id=1, album_key="ember", moves=moves, reserved=True, publish=False)

    assert finished == [False] and drains == [], "the publication and its drain are the caller's"
    assert store.counted == [[(move["source"], move["target"]) for move in moves]]


def test_repointing_without_publication_moves_the_rows_names_the_old_paths_and_finishes_the_step(monkeypatch):
    ran = []
    monkeypatch.setattr("music_app.services.moved_track_files.repoint_track_files",
                        lambda _connection, moves: ran.append(("repoint", [move["new_path"] for move in moves])))
    monkeypatch.setattr("music_app.services.library_file_changes.apply_file_change",
                        lambda *_args, **_options: pytest.fail("the caller publishes"))
    monkeypatch.setattr(steps, "record_moved_paths", lambda _connection, _library, named: ran.append(("named", named)))
    monkeypatch.setattr(steps, "finish_step", lambda _connection, step_id, state: ran.append((step_id, state)))
    moves = [{"source": f"old {number}", "target": f"new {number}", "relative_path": f"new {number}", "root_id": "main",
              "track_id": track_id} for number, track_id in ((1, 31), (2, None))]

    steps.finish_relocations(None, 9, moves, library_id=1, publish=False)

    assert ran == [("repoint", ["new 1", "new 2"]), ("named", {"old 1": 31}), (9, "done")]


def test_a_file_that_cannot_move_puts_the_moved_ones_back_and_publishes_nothing(many):
    store, moves = many
    real = steps.relocate_file

    def second_fails(move, **kwargs):
        if move["source"] == moves[1]["source"]:
            raise steps.FileStepFailed("12 - Song 12.flac could not be moved: The file is in use.")
        real(move, **kwargs)

    with pytest.raises(steps.FileStepFailed, match=r"^12 - Song 12\.flac could not be moved: The file is in use\.$"):
        store.relocate_many(library_id=1, album_key="ember", moves=moves, reserved=True, files=second_fails)

    assert [Path(move["source"]).read_bytes() for move in moves] == [b"audio-0", b"audio-1"]
    assert not Path(moves[0]["target"]).exists()
    assert store.finished == [(9, "failed", "12 - Song 12.flac could not be moved: The file is in use.")]
    assert store.published == [] and store.counted == []


def test_a_list_moved_outside_the_library_or_while_its_files_are_saved_is_refused(many, monkeypatch, tmp_path):
    store, moves = many
    outside = [{**moves[0], "target": str(tmp_path / "Elsewhere" / "11 - Song 11.flac")}]
    with pytest.raises(steps.FileStepFailed, match="would not be in a library folder, so nothing was moved"):
        store.relocate_many(library_id=1, album_key="ember", moves=outside, reserved=True)
    assert store.recorded == []

    monkeypatch.setattr("music_app.services.save_tasks.acquire_structural_tag_edit_reservation", lambda _keys: None)
    with pytest.raises(steps.FileStepFailed, match="being saved"):
        store.relocate_many(library_id=1, album_key="ember", moves=moves)
    assert store.finished[-1][1] == "failed" and all(Path(move["source"]).exists() for move in moves)


def test_a_list_a_crash_interrupted_keeps_each_file_where_it_is_and_publishes_the_moved_ones(many):
    store, moves = many
    planned = [{**steps.plan_relocation(move["source"], move["target"]), **move, "root_id": "main",
                "relative_path": "x"} for move in moves]
    steps.relocate_file(planned[0], same_device=lambda _a, _b: True)

    store._recover_relocation({"id": 9, "library_id": 1, "moves": planned})

    assert store.published == [(9, [(moves[0]["source"], moves[0]["target"])])]
    assert Path(moves[1]["source"]).exists() and store.counted == [[(moves[0]["source"], moves[0]["target"])]]


def test_a_list_of_files_moved_writes_the_folders_counts_once_whatever_its_length(many, monkeypatch):
    # One FolderFileCountStore write (one transaction) for every folder the list touched, not one per file.
    store, moves = many
    store._count = None
    writes = []
    monkeypatch.setattr("music_app.services.folder_file_counts.FolderFileCountStore.__init__",
                        lambda self, _config: None)
    monkeypatch.setattr("music_app.services.folder_file_counts.FolderFileCountStore.record_request",
                        lambda self, _request, reading: writes.append(dict(reading.changes)))

    store.relocate_many(library_id=1, album_key="ember", moves=moves, reserved=True)

    assert writes == [{**{move["source"]: -1 for move in moves}, **{move["target"]: 1 for move in moves}}]


def test_a_list_of_files_moved_takes_the_sheet_they_play_along_in_the_same_step(many, monkeypatch):
    from music_app.services import moved_cue_sheets

    store, moves = many
    other = Path(moves[0]["source"]).parent
    sheet = other / "11 - Song 11.cue"
    sheet.write_bytes(b'FILE "11 - Song 11.flac" WAVE\r\n  TRACK 01 AUDIO\r\n    INDEX 01 00:00:00\r\n')
    root = store._roots[0]["path"]

    class _Index:
        def execute(self, _sql, params):
            assert params["paths"] == [move["source"] for move in moves]
            return type("R", (), {"fetchall": lambda _self: [
                {"root_path": root, "source_identity": "Ember Season (bonus tracks)/11 - Song 11.cue",
                 "album_key": None, "own_sha256": None, "own_inactive": None}]})()

    def record(*, library_id, album_key, kind, moves, request_id):
        moved_cue_sheets.plan_moved_sheets(_Index(), library_id, moves)
        store.recorded.append((kind, [dict(move) for move in moves]))
        return 9

    store.record = record
    read, indexed = [], []
    monkeypatch.setattr("music_app.services.cue_external_writer.discover_external_cue",
                        lambda _config, *, source_path, **_k: read.append(str(source_path)) or str(source_path))
    monkeypatch.setattr(moved_cue_sheets, "record_moved_sheets",
                        lambda _config, _connection, library_id, carried: indexed.append(
                            (library_id, [(entry["sheet"], entry["target"]) for entry in carried[0]], carried[1])))
    monkeypatch.setattr(steps, "record_moved_sheets", moved_cue_sheets.record_moved_sheets)

    store.relocate_many(library_id=1, album_key="ember", moves=moves, reserved=True)

    kept = Path(moves[0]["target"]).parent
    assert not sheet.exists() and (kept / "11 - Song 11.cue").read_bytes().startswith(b'FILE "11 - Song 11.flac"')
    # Planned with the step's moves (recovery carries it again), read at both places, then indexed and recorded in
    # the step's transaction, before its files are published.
    [(_kind, recorded)] = store.recorded
    assert [plan["target"] for plan in recorded[0]["sheets"]] == [str(kept / "11 - Song 11.cue")]
    assert read == [str(sheet), str(kept / "11 - Song 11.cue")]
    assert indexed == [(1, [(str(sheet), str(kept / "11 - Song 11.cue"))], read)]
    assert store.published == [(9, [(move["source"], move["target"]) for move in moves])]


def test_a_list_whose_sheet_would_replace_another_is_refused_before_any_file_moves(many):
    from music_app.services import moved_cue_sheets

    store, moves = many
    other, kept = Path(moves[0]["source"]).parent, Path(moves[0]["target"]).parent
    (other / "11 - Song 11.cue").write_bytes(b'FILE "11 - Song 11.flac" WAVE\r\n')
    (kept / "11 - Song 11.cue").write_bytes(b"another sheet")

    def record(*, library_id, album_key, kind, moves, request_id):
        index = type("I", (), {"execute": lambda _self, _sql, _params: type("R", (), {"fetchall": lambda _r: [
            {"root_path": None, "source_identity": str(other / "11 - Song 11.cue"), "album_key": None,
             "own_sha256": None, "own_inactive": None}]})()})()
        moved_cue_sheets.plan_moved_sheets(index, library_id, moves)
        return 9

    store.record = record
    with pytest.raises(FileStepFailed, match="^Moving 11 - Song 11.flac would replace another CUE sheet.$"):
        store.relocate_many(library_id=1, album_key="ember", moves=moves, reserved=True)
    assert all(Path(move["source"]).exists() for move in moves) and store.published == []
    assert store.finished == [(9, "failed", "Moving 11 - Song 11.flac would replace another CUE sheet.")]


@pytest.mark.parametrize("with_sheet", [False, True])
def test_a_step_that_moves_files_is_recorded_in_one_statement_unless_a_sheet_goes_along(tmp_path, with_sheet):
    # The sheets are read by the statement that records the step; only a step with a sheet stores its plan after.
    old, new = tmp_path / "Old", tmp_path / "New"
    old.mkdir(), new.mkdir()
    (old / "01 - Song.flac").write_bytes(b"audio")
    (old / "01 - Song.cue").write_bytes(b'FILE "01 - Song.flac" WAVE\r\n  TRACK 01 AUDIO\r\n    INDEX 01 00:00:00\r\n')
    sheet = {"root_path": None, "source_identity": str(old / "01 - Song.cue"), "album_key": None, "own_sha256": None,
             "own_inactive": None} if with_sheet else dict.fromkeys(
                 ("root_path", "source_identity", "album_key", "own_sha256", "own_inactive"))
    statements = []

    class _Connection:
        def execute(self, sql, params):
            statements.append((sql, params))
            return type("R", (), {"fetchall": lambda _self: [{"id": 9, **sheet}]})()

    store = steps.FileStepsPostgres({}, connect=lambda _url: contextlib.nullcontext(_Connection()))
    moves = [steps.plan_relocation(str(old / "01 - Song.flac"), str(new / "01 - Song.flac"))]

    assert store.record(library_id=1, album_key="ember", kind="relocate", moves=moves, request_id=None) == 9

    assert statements[0][1]["paths"] == [str(old / "01 - Song.flac")] and "sheets" not in statements[0][1]["moves"]
    assert len(statements) == (2 if with_sheet else 1)
    if with_sheet:
        import json

        [stored] = json.loads(statements[1][1]["moves"])
        assert statements[1][1]["id"] == 9
        assert [plan["target"] for plan in stored["sheets"]] == [str(new / "01 - Song.cue")]


def test_a_gone_file_whose_track_takes_no_new_file_is_kept_as_gone_and_not_deleted():
    """A split's original belongs to the whole-file track, which none of its songs is: its file row stays, marked
    stale as a scan marks a file that went, so every reader of live files leaves that track out. A file whose own
    track takes the new file (a conversion) has its row deleted, as before."""
    from music_app.services import library_file_changes as changes

    sql = " ".join(changes._RETIRE_GONE_SQL.split())
    assert "private_path = any(%(gone)s::text[])" in sql
    # Deleted only where the row's track is one of the change's (or it has none).
    assert "delete from library.local_track_files" in sql
    assert "gone.track_id is null or gone.track_id = any(%(track_ids)s::bigint[])" in sql
    # Every other gone row is kept and marked as a scan marks a missing file.
    assert "update library.local_track_files" in sql and "'stale', true" in sql
    assert "'stale_marked_at'" in sql and "'missing_reason', 'deleted'" in sql
    assert not hasattr(changes, "_DELETE_GONE_SQL")


def _change_places(tmp_path, one, two):
    os.rename(tmp_path / one, tmp_path / "parked")
    os.rename(tmp_path / two, tmp_path / one)
    os.rename(tmp_path / "parked", tmp_path / two)


def test_files_that_changed_places_after_the_plan_keep_their_names(tmp_path):
    _album(tmp_path, "01.flac", "02.flac")
    moves = plan_moves([(str(tmp_path / "02.flac"), str(tmp_path / "08.flac"))])
    _change_places(tmp_path, "01.flac", "02.flac")
    with pytest.raises(FileStepFailed, match="02.flac is no longer in its folder"):
        execute_renames(moves)
    assert _content(tmp_path) == {"01.flac": "audio of 02.flac", "02.flac": "audio of 01.flac"}


def test_a_file_another_one_replaced_after_the_plan_is_not_moved_to_another_folder(tmp_path):
    _album(tmp_path, "01.flac", "02.flac")
    move = steps.plan_relocation(str(tmp_path / "02.flac"), str(tmp_path / "Found" / "02.flac"))
    _change_places(tmp_path, "01.flac", "02.flac")
    with pytest.raises(FileStepFailed, match="02.flac is no longer in its folder"):
        steps.relocate_file(move)
    assert _content(tmp_path) == {"01.flac": "audio of 02.flac", "02.flac": "audio of 01.flac"}


def _read_by_the_library(path, *, identified=True):
    stat, identity = os.stat(path), steps._identity(str(path))
    return {"path": str(path), "volume_id": identity[0] if identified else None,
            "object_id": identity[1] if identified else None, "size": stat.st_size, "mtime": stat.st_mtime}


@pytest.mark.parametrize("identified", [True, False], ids=["with file numbers", "a drive without them"])
def test_a_file_that_is_no_longer_the_one_the_library_read_is_named(tmp_path, identified):
    _album(tmp_path, "01.flac", "02.flac")
    os.utime(tmp_path / "01.flac", (1000, 1000))
    paths = [str(tmp_path / name) for name in ("01.flac", "02.flac")]
    known = [_read_by_the_library(path, identified=identified) for path in paths]
    assert steps.replaced_file(known, paths) is None
    _change_places(tmp_path, "01.flac", "02.flac")
    assert steps.replaced_file(known, paths) == paths[0]
    assert steps.replaced_file(known, [str(tmp_path / "unknown.flac")]) is None



def test_a_disc_folder_moves_whole_with_its_other_files_as_one_step_and_undo_puts_every_file_back(many):
    from music_app.services.disc_folder_moves import folder_file_moves, remove_emptied, remove_left_disc_folders

    store, _moves = many
    # No album of these songs is stored here: no cover is asked to follow.
    no_rows = type("Rows", (), {"fetchall": lambda self: [], "fetchone": lambda self: None})()
    store._connect = lambda _url: contextlib.nullcontext(type("C", (), {"execute": lambda *_a, **_k: no_rows})())
    root = Path(store._configured_roots()[0]["path"])
    disc, new = root / "Inbox" / "Harbour Nights", root / "Mira Vale" / "2002 - Glass Harbour" / "CD2"
    (disc / "Scans").mkdir(parents=True)
    (root / "Mira Vale").mkdir()
    before = {"01 - Song 21.flac": b"audio-21", "02 - Song 22.flac": b"audio-22", "cover.jpg": b"picture",
              "rip.log": b"log", "list.m3u": b"list", os.path.join("Scans", "booklet 01.png"): b"scan"}
    for name, content in before.items():
        (disc / name).write_bytes(content)
    songs = [{"track_id": 21, "path": str(disc / "01 - Song 21.flac")},
             {"track_id": 22, "path": str(disc / "02 - Song 22.flac")}]
    plan = {"source": str(disc), "target": str(new), "tracks": songs}

    def held(folder):
        return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}

    moves, recorded = folder_file_moves(plan, [song["path"] for song in songs]), []
    store.relocate_many(library_id=1, album_key="glass", moves=moves, reserved=True, recorded=recorded)
    remove_emptied(str(disc))

    assert held(new) == before and not disc.exists()
    assert recorded == [9] and len(store.recorded) == 1, "one recorded step, whose number is its Undo"
    assert sorted(move["track_id"] for move in store.recorded[0][1] if move["track_id"] is not None) == [21, 22]

    # Undo: the step's files back where they were, and the folders made for the disc gone.
    back = [{"source": move["target"], "target": move["source"], "track_id": move["track_id"]} for move in moves]
    store.relocate_many(library_id=1, album_key="glass", moves=back, reserved=True)
    remove_left_disc_folders(move["source"] for move in back)

    assert held(disc) == before
    assert not (root / "Mira Vale" / "2002 - Glass Harbour").exists() and (root / "Mira Vale").exists()


def test_a_disc_folder_holding_another_albums_music_is_refused_before_any_file_moves(many):
    from music_app.services.disc_folder_moves import OTHER_ALBUM, folder_file_moves

    store, _moves = many
    disc = Path(store._configured_roots()[0]["path"]) / "Inbox" / "Harbour Nights"
    disc.mkdir(parents=True)
    for name in ("01 - Song 21.flac", "07 - Someone Else.mp3", "cover.jpg"):
        (disc / name).write_bytes(b"x")
    plan = {"source": str(disc), "target": str(disc.parent / "2002 - Glass Harbour" / "CD2"),
            "tracks": [{"track_id": 21, "path": str(disc / "01 - Song 21.flac")}]}

    with pytest.raises(FileStepFailed, match="another album"):
        folder_file_moves(plan, [str(disc / "01 - Song 21.flac")])
    assert OTHER_ALBUM.startswith("This folder also holds another album")
    assert sorted(path.name for path in disc.iterdir()) == ["01 - Song 21.flac", "07 - Someone Else.mp3", "cover.jpg"]
    assert store.recorded == []


def test_a_disc_that_is_one_file_played_by_its_sheet_moves_with_the_sheet_still_playing_it(many, monkeypatch):
    from music_app.services import moved_cue_sheets
    from music_app.services.disc_folder_moves import folder_file_moves, remove_emptied

    store, _moves = many
    no_rows = type("Rows", (), {"fetchall": lambda self: [], "fetchone": lambda self: None})()
    store._connect = lambda _url: contextlib.nullcontext(type("C", (), {"execute": lambda *_a, **_k: no_rows})())
    root = Path(store._roots[0]["path"])
    disc, new = root / "Inbox" / "Harbour Nights", root / "Mira Vale" / "2002 - Glass Harbour" / "CD2"
    disc.mkdir(parents=True)
    (root / "Mira Vale").mkdir()
    audio, sheet = disc / "Harbour Nights.flac", disc / "Harbour Nights.cue"
    audio.write_bytes(b"one file, two songs")
    sheet.write_bytes(b'FILE "Harbour Nights.flac" WAVE\r\n  TRACK 01 AUDIO\r\n    INDEX 01 00:00:00\r\n'
                      b'  TRACK 02 AUDIO\r\n    INDEX 01 04:10:00\r\n')
    (disc / "cover.jpg").write_bytes(b"picture")
    # Both songs are played from the one file.
    songs = [{"track_id": 21, "path": str(audio)}, {"track_id": 22, "path": str(audio)}]

    def record(*, library_id, album_key, kind, moves, request_id):
        index = type("I", (), {"execute": lambda _self, _sql, _params: type("R", (), {"fetchall": lambda _r: [
            {"root_path": str(root), "source_identity": "Inbox/Harbour Nights/Harbour Nights.cue", "album_key": None,
             "own_sha256": None, "own_inactive": None}]})()})()
        moved_cue_sheets.plan_moved_sheets(index, library_id, moves)
        store.recorded.append((kind, [dict(move) for move in moves]))
        return 9

    store.record = record
    monkeypatch.setattr("music_app.services.cue_external_writer.discover_external_cue",
                        lambda _config, *, source_path, **_k: str(source_path))
    monkeypatch.setattr(steps, "record_moved_sheets", lambda _config, _connection, library_id, carried: None)

    moves = folder_file_moves({"source": str(disc), "target": str(new), "tracks": songs}, [str(audio)])
    assert sorted(Path(move["source"]).name for move in moves) == ["Harbour Nights.flac", "cover.jpg"], \
        "the sheet is the step's to carry"
    store.relocate_many(library_id=1, album_key="glass", moves=moves, reserved=True)
    remove_emptied(str(disc))

    assert sorted(path.name for path in new.iterdir()) == ["Harbour Nights.cue", "Harbour Nights.flac", "cover.jpg"]
    assert (new / "Harbour Nights.cue").read_bytes().startswith(b'FILE "Harbour Nights.flac" WAVE')
    assert (new / "Harbour Nights.flac").read_bytes() == b"one file, two songs"
    assert not disc.exists(), "nothing of the disc stayed behind"
