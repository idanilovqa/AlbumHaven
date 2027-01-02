"""A file whose tag write broke off, or may have, is left alone by the recovery and named, and its record stays open."""
from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import (
    cache, library_roots, log_history, metadata, scan_cache_persistence, tag_edit_catch_up, tag_edit_intents_postgres,
)
from music_app.services.tag_edit_recovery import reconcile_unfinished_tag_edit_intents_on_startup

BROKE_OFF = "the app could not finish writing the file"
UNPROVEN = "the app was stopped while it wrote this file; check that it still plays"


class _Library:
    """Files on disk, one stored record, and a recovery that must say what it did to them."""

    def __init__(self, monkeypatch, tmp_path, names, *, field="title", status="prepared"):
        self.root, self.field = tmp_path / "media", field
        self.root.mkdir()
        self.tags, self.written, self.history, self.calls, self.persisted = {}, [], [], [], []
        self.paths = [self.root / name for name in names]
        for path in self.paths:
            path.write_bytes(b"old bytes")
            self.tags[path.name] = "Old"
        from music_app.services.edited_songs import file_number
        from music_app.services.storage_devices import file_identity
        from music_app.services.tag_edit_left_alone import file_stamp

        self.record = {"id": "intent-1", "status": status, "changes": [
            {"path": str(path), "old_values": {field: "Old"}, "requested_values": {field: "New"},
             "file_before": file_stamp(str(path)), "file_number": file_number(file_identity(path, path.stat()))}
            for path in self.paths
        ]}
        self.saved_since = {}
        library = self

        class Repository:
            def __init__(self, _config):
                pass

            def load_unfinished_intents(self, **_kwargs):
                return [library.record]

            def claim_unfinished_intent(self, _intent_id, **_kwargs):
                return nullcontext(library.record)

            def files_saved_since(self, _intent_id):
                return {str(library.root / name): whole for name, whole in library.saved_since.items()}

            def files_known_at(self, _numbers, *, also_missed):
                assert not also_missed, "at a start"
                return set()  # the library has missed the files too

            def complete_in_transaction(self, _connection, _intent_id, **kwargs):
                library.calls.append((kwargs["status"], kwargs.get("unsaved_paths")))

            def mark_terminal(self, _intent_id, **kwargs):
                library.calls.append((kwargs["status"], kwargs.get("unsaved_paths")))

            def mark_recovery_failed(self, _intent_id, error, **_kwargs):
                library.calls.append(("recovery_failed", type(error).__name__))

            def leave_files_alone(self, _intent_id, reasons):
                library.calls.append(("left_alone", reasons))
                library.record = {**library.record, "status": "recovery_failed", "changes": [
                    {**change, "left_alone": reasons[change["path"]]}
                    for change in library.record["changes"] if change["path"] in reasons
                ]}

        def write(path, values):
            self.written.append((Path(path).name, dict(values)))
            self.tags[Path(path).name] = values[field]

        def persist(*_args, before_commit, **kwargs):
            self.persisted.append(kwargs)
            before_commit(object())

        entry = {"title": "Old", "album": "Old"}
        monkeypatch.setattr(tag_edit_intents_postgres, "PostgresTagEditIntentRepository", Repository)
        monkeypatch.setattr(library_roots, "library_root_cache_identity", lambda _config: "root")
        monkeypatch.setattr(library_roots, "iter_library_root_paths", lambda _config: [self.root.resolve()])
        monkeypatch.setattr(scan_cache_persistence, "select_scan_cache_adapter", lambda _config: SimpleNamespace(
            load_file_entries=lambda paths: {path: {"path": path, **entry} for path in paths}))
        monkeypatch.setattr(metadata, "read_editable_tag_values", lambda path, _fields: self._read(Path(path)))
        monkeypatch.setattr(metadata, "read_metadata_for_file", lambda path: {**entry, field: self.tags[Path(path).name]})
        monkeypatch.setattr(metadata, "apply_text_repairs_to_file", write)
        monkeypatch.setattr(cache, "persist_structural_tag_edit_for_config", persist)
        monkeypatch.setattr(log_history, "resolve_media_host_history_scope", lambda _config: "library")
        monkeypatch.setattr(log_history, "append_log_history", self._append)

    def _read(self, path):
        value = self.tags[path.name]
        if isinstance(value, Exception):
            raise value
        return {self.field: value}

    def _append(self, _config, entry, *, scope):
        assert scope == "library"
        self.history.append(entry)

    def stopped_while_writing(self, name, tags):
        """The process died after this file's first new byte; [tags]: what its tags read as now."""
        (self.root / name).write_bytes(b"other bytes, more of them")
        self.tags[name] = tags

    def recover(self):
        return reconcile_unfinished_tag_edit_intents_on_startup(SimpleNamespace(config={}, logger=SimpleNamespace(
            info=lambda *_a: None, error=lambda *_a, **_k: None)))

    def named(self):
        return [entry["failed_files"] for entry in self.history]


def _broken_read():
    return RuntimeError("no frame found")


@pytest.mark.parametrize("name, tags, reason", [
    ("01.mp3", "Old", BROKE_OFF),  # the audio is moved first: the tags still read as before
    ("01.mp3", "Ol", BROKE_OFF),
    ("01.mp3", _broken_read(), BROKE_OFF),
    ("01.m4a", "Old", BROKE_OFF),
    ("01.m4a", "New", UNPROVEN),  # the tag is there, but what follows it is written after it
    ("01.ogg", "New", UNPROVEN),
    ("01.opus", "New", UNPROVEN),
])
def test_a_file_the_save_was_stopped_in_is_left_alone_and_named(monkeypatch, tmp_path, name, tags, reason):
    library = _Library(monkeypatch, tmp_path, [name])
    library.stopped_while_writing(name, tags)

    summary = library.recover()

    assert library.written == [] and library.persisted == [], "nothing is written, nothing is taken over"
    assert summary["left_alone"] == 1 and summary["completed"] == summary["rolled_back"] == summary["failed"] == 0
    assert library.calls == [("left_alone", {str(library.paths[0]): reason})]
    assert library.named() == [[{"name": name, "reason": reason}]]
    assert library.history[0]["action"] == "Tag edit failed" and library.history[0]["album"] == "Old"
    assert str(tmp_path) not in str(library.history)


def test_the_next_start_says_nothing_new_and_writes_nothing(monkeypatch, tmp_path):
    library = _Library(monkeypatch, tmp_path, ["01.mp3"])
    library.stopped_while_writing("01.mp3", "Old")
    library.recover()

    summary = library.recover()

    assert summary["left_alone"] == 1
    assert len(library.history) == 1 and len(library.calls) == 1 and library.written == []


def test_the_files_beside_it_that_were_written_whole_are_put_back(monkeypatch, tmp_path):
    library = _Library(monkeypatch, tmp_path, ["01.mp3", "02.mp3", "03.mp3"])
    library.stopped_while_writing("01.mp3", "New")
    library.stopped_while_writing("02.mp3", "Old")

    library.recover()

    assert library.written == [("01.mp3", {"title": "Old"})]
    assert library.calls == [("left_alone", {str(library.paths[1]): BROKE_OFF})]


def test_a_later_good_save_of_the_files_beside_it_is_never_undone(monkeypatch, tmp_path):
    """The failed save itself named the file; its record still lists the other one, which was put back."""
    library = _Library(monkeypatch, tmp_path, ["01.mp3", "02.mp3"])
    for change in library.record["changes"]:
        del change["file_before"]
    library.record["changes"][1]["left_alone"] = BROKE_OFF
    library.recover()
    library.stopped_while_writing("01.mp3", "New")  # saved again since, this time to the end

    library.recover()

    assert library.written == [] and library.history == []


@pytest.mark.parametrize("name", ["01.mp3", "01.flac"])
def test_a_file_written_whole_is_finished_as_before(monkeypatch, tmp_path, name):
    library = _Library(monkeypatch, tmp_path, [name])
    library.stopped_while_writing(name, "New")

    assert library.recover()["completed"] == 1
    assert library.calls == [("completed", None)] and library.history == []


def test_files_the_save_never_reached_are_rolled_back_as_before(monkeypatch, tmp_path):
    library = _Library(monkeypatch, tmp_path, ["01.m4a", "02.mp3"])

    assert library.recover()["rolled_back"] == 1
    assert library.written == [] and library.history == []


def test_a_half_written_album_move_still_goes_back_whole(monkeypatch, tmp_path):
    library = _Library(monkeypatch, tmp_path, ["01.mp3", "02.mp3"], field="album")
    library.stopped_while_writing("01.mp3", "New")

    assert library.recover()["rolled_back"] == 1
    assert [name for name, _values in library.written] == ["01.mp3", "02.mp3"]


def test_verified_files_are_finished_whatever_their_format(monkeypatch, tmp_path):
    """Verified before the stop: every write was complete."""
    library = _Library(monkeypatch, tmp_path, ["01.m4a"], status="files_verified")
    library.stopped_while_writing("01.m4a", "New")

    assert library.recover()["completed"] == 1


def test_a_record_from_before_this_version_is_handled_as_before(monkeypatch, tmp_path):
    library = _Library(monkeypatch, tmp_path, ["01.m4a"])
    library.stopped_while_writing("01.m4a", "New")
    del library.record["changes"][0]["file_before"]

    assert library.recover()["completed"] == 1


def test_a_file_that_cannot_be_opened_now_is_judged_at_a_later_start(monkeypatch, tmp_path):
    library = _Library(monkeypatch, tmp_path, ["01.mp3"])
    library.stopped_while_writing("01.mp3", PermissionError(13, "held"))

    assert library.recover()["failed"] == 1
    assert library.history == [] and library.calls == [("recovery_failed", "PermissionError")]


@pytest.mark.parametrize("told", [False, True])
def test_a_drive_that_is_away_never_closes_the_record(monkeypatch, tmp_path, told):
    library = _Library(monkeypatch, tmp_path, ["01.mp3"])
    if told:
        library.record["changes"][0]["left_alone"] = BROKE_OFF
    library.root.rename(tmp_path / "unplugged")

    summary = library.recover()

    assert summary["rolled_back"] == summary["completed"] == 0
    assert [call[0] for call in library.calls] == ["recovery_failed"]


def test_a_left_alone_file_that_was_removed_leaves_the_record(monkeypatch, tmp_path):
    library = _Library(monkeypatch, tmp_path, ["01.mp3"])
    library.record["changes"][0]["left_alone"] = BROKE_OFF
    library.paths[0].unlink()

    assert library.recover()["rolled_back"] == 1


def test_a_file_saved_again_since_does_not_get_its_old_tags_back_beside_one_left_alone(monkeypatch, tmp_path):
    library = _Library(monkeypatch, tmp_path, ["01.mp3", "02.mp3", "03.mp3"])
    library.stopped_while_writing("01.mp3", "New")
    library.stopped_while_writing("02.mp3", "New")
    library.stopped_while_writing("03.mp3", "Ol")
    library.saved_since = {"01.mp3": False}

    assert library.recover()["left_alone"] == 1
    assert [name for name, _values in library.written] == ["02.mp3"]


@pytest.mark.parametrize("whole", [True, False])
def test_a_later_save_that_wrote_the_file_whole_ends_the_question_of_a_broken_write(monkeypatch, tmp_path, whole):
    library = _Library(monkeypatch, tmp_path, ["01.mp3"])
    library.stopped_while_writing("01.mp3", "Newer")
    library.saved_since = {"01.mp3": whole}

    summary = library.recover()

    assert library.written == []
    assert (summary["reconciled_external"], summary.get("left_alone", 0)) == ((1, 0) if whole else (0, 1))


def test_the_catch_up_after_a_failed_save_does_not_try_again_and_again(monkeypatch):
    monkeypatch.setattr(tag_edit_catch_up, "_reconcile_intent", lambda *_a, **_k: {
        "completed": 0, "rolled_back": 0, "reconciled_external": 0, "failed": 0, "left_alone": 1})

    tag_edit_catch_up.queue_tag_edit_catch_up({}, "left-alone").result(timeout=10)

    assert "left-alone" not in tag_edit_catch_up._WAITING
