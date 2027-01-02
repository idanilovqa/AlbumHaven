"""Undo from Log History of an Edits Queue write: tags put back per field, files moved back, CUE sheets put back.

Files are made at test time under tmp_path with invented names; nothing reads private media and nothing connects to a
database: a recording connection answers the write's record and keeps the undone marks."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services.musicbrainz_file_steps import UNDO_RENAME, FileStepsPostgres, execute_renames, relocate_file
from music_app.services.musicbrainz_history_undo import (
    NOT_RECORDED, HistoryUndo, parse_ref, ref, tag_write_fields)

ALBUM = {"album_title": "Harbor Lights", "artist_name": "Fixture Band"}


class _Result:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Database:
    """The write's record by its kind, the moved files' tracks, and each undone mark with its Log History entry."""

    def __init__(self, kind, rows, *, track_paths=None, written_rows=None, fail_mark=False):
        self.kind, self.rows, self.track_paths = kind, rows, track_paths or {}
        self.written_rows = written_rows or []
        self.fail_mark = fail_mark
        self.undone, self.statements = [], []

    def __call__(self, _url):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=None):
        self.statements.append(sql)
        if "insert into library.musicbrainz_undone_writes" in sql:
            assert "insert into ops.log_history_events" in sql, "no undo without its entry"
            if self.fail_mark:
                raise RuntimeError("the database went away")
            self.undone.append({"undo_ref": params["undo_ref"], "entry": params["log_payload"].obj,
                                "actor": params["actor"]})
            return _Result()
        if "from library.musicbrainz_write_rows" in sql:
            return _Result(self.written_rows)
        if "distinct on (files.track_id)" in sql:
            return _Result([{"track_id": key, "private_path": value} for key, value in self.track_paths.items()
                            if key in params["track_ids"]])
        undone = any(mark["undo_ref"] == params["undo_ref"] for mark in self.undone)
        return _Result([{**ALBUM, "library_id": 7, "album_key": "fixture band|harbor lights", "undone": undone, **row}
                        for row in self.rows])


def _tags(tmp_path, values):
    """Each file's tags as a reader of the files sees them now ({name: {field: value}})."""
    for name in values:
        (tmp_path / name).write_bytes(b"audio")

    def read(path, fields):
        return {field: values[Path(path).name].get(field, "") for field in fields}

    return read


def _field(tmp_path, name, field, old, new, track_id=1):
    path = str(tmp_path / name)
    return {"track_id": track_id, "path": path, "field": field, "old_value": old, "new_value": new,
            "current_path": path}


class _Repository:
    """The Edits Queue's repository: each comparison and decision the undo asks for."""

    def __init__(self):
        self.calls = []

    def undo_written(self, *, library_id, rows, actor_account_id, observed_at, undo_ref, held):
        self.calls.append(("undo_written", library_id, rows))
        self.held = held


def _undo(database, **options):
    saved = []
    options.setdefault("repository", _Repository())

    async def write_tags(album, album_key, updates, actor_account_id, *, all_or_nothing=False):
        saved.append({"album_key": album_key, "updates": updates, "actor": actor_account_id})
        return True

    options.setdefault("write_tags", write_tags)
    undo = HistoryUndo({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, connect=database, **options)
    return undo, saved


async def _inline(function, *args, **kwargs):
    return function(*args, **kwargs)


def _run(undo, undo_ref, confirm=None, unasked=False):
    return asyncio.run(undo.undo(undo_ref, actor_account_id=3, confirm=confirm, unasked=unasked, run=_inline))


# -- The write's reference -------------------------------------------------------------------------------------------

def test_an_entry_names_its_write_by_kind_and_ids_and_nothing_else_reads_as_one():
    assert parse_ref("tags:12") == ("tags", [12]) and parse_ref("steps:4,5") == ("steps", [4, 5])
    assert parse_ref("bonus_join:7") == ("bonus_join", [7])
    assert parse_ref("bonus_join:7,8") is None, "a join is one record"
    assert parse_ref("release_choice:7") == ("release_choice", [7]) and parse_ref("release_choice:7,8") is None
    assert ref("cue_sheet", [3]) == "cue_sheet:3" and ref("steps", []) is None
    for value in ("tags:", "split:4", "tags:1;drop", "steps:4,", None, 12):
        assert parse_ref(value) is None


# -- A bonus-only join -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("state", "reason", "applied", "shown"), [
    ("joined", None, True, "ready"),
    ("apart", "user_apart", False, "undone"),
    ("apart", "songs_overlap", False, "refused"),
    ("joined", None, False, "refused"),
])
def test_a_bonus_join_goes_back_while_applied_reads_undone_once_taken_apart_and_otherwise_is_refused(
        state, reason, applied, shown):
    from music_app.services.musicbrainz_history_undo import HistoryUndo

    record = {"kind": "bonus_join", "ids": [7], "undo_ref": "bonus_join:7", "undone": False,
              "rows": [{"state": state, "reason": reason, "applied": applied}]}

    plan = HistoryUndo({}).plan(record)

    assert plan["state"] == shown
    if shown == "ready":
        assert plan["questions"] == [], "it moves no file, so it asks nothing"


_DISC_APART = "This disc is already back on its own album."
_BONUS_APART = "These bonus songs are already back on their own album."
_DISC_GONE = "Cannot undo: the disc's own album is no longer in the library. Nothing was changed."
_BONUS_GONE = "Cannot undo: the bonus album is no longer in the library. Nothing was changed."


@pytest.mark.parametrize(("key", "title", "edition", "disc_of_release", "apart", "gone"), [
    ("band::harbor lights (cd 2)", "Harbor Lights (CD 2)", None, True, _DISC_APART, _DISC_GONE),
    ("band::harbor lights (cd 2)", None, None, True, _DISC_APART, _DISC_GONE),
    ("band::harbor lights extras", "Harbor Lights Extras", None, False, _BONUS_APART, _BONUS_GONE),
    ("band::harbor lights", "Harbor Lights", "Bonus Disc", True, _BONUS_APART, _BONUS_GONE),
    ("band::harbor lights bonus disc", None, None, True, _BONUS_APART, _BONUS_GONE),
], ids=["a full disc", "a full disc whose album is gone", "bonus songs", "a bonus disc by its edition",
        "a bonus disc whose album is gone"])
def test_an_undo_that_cannot_be_done_speaks_of_a_full_disc_as_a_disc_and_of_bonus_songs_as_such(
        key, title, edition, disc_of_release, apart, gone):
    from music_app.services.musicbrainz_history_undo import _TAKE_APART_SQL, HistoryUndo
    from music_app.services.scoped_relation_projection import _CONTEXT

    row = {"id": 7, "state": "apart", "reason": "album_changed", "applied": False, "album_key": key, "album_title": title,
           "edition": edition, "disc_of_release": disc_of_release}
    record = {"kind": "bonus_join", "ids": [7], "undo_ref": "bonus_join:7", "undone": False, "library_id": 1,
              "album_key": key, "album": {"album_title": title, "artist_name": "Band"}, "rows": [row]}
    assert HistoryUndo({}).plan(record) == {"state": "refused", "reason": apart}

    class Connection:
        rolled_back, taken = 0, None

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, sql, _params=None):
            self.sql = sql
            return self

        def fetchone(self):
            return {_CONTEXT: {"library_id": 1}, _TAKE_APART_SQL: self.taken}.get(self.sql)

        def rollback(self):
            self.rolled_back += 1

    connection = Connection()
    undo = HistoryUndo({}, connect=lambda _url: connection)
    assert undo._take_apart(record, None) == apart, "ended between the look and the undo"
    connection.taken = {"away": [11], "bonus_exists": False, "album_ids": [1], "main_title": "Harbor Lights"}
    assert undo._take_apart(record, None) == gone
    assert connection.rolled_back == 2


def test_a_join_taken_apart_queues_the_drain_of_what_it_left_for_the_gallery_once_it_is_committed(monkeypatch):
    from music_app.services import album_bonus_join_apply, gallery_projection_postgres, scoped_relation_projection
    from music_app.services.musicbrainz_history_undo import _GIVEN_BACK_SQL, _TAKE_APART_SQL

    done, config = [], {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}
    rows = {scoped_relation_projection._CONTEXT: {"library_id": 1},
            _TAKE_APART_SQL: {"away": [11], "bonus_exists": True, "album_ids": [1, 2], "main_title": "Harbor Lights"},
            _GIVEN_BACK_SQL: {"paths": ["/a/01.flac"], "songs": 1, "elsewhere": []}}

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, sql, _params=None):
            return SimpleNamespace(fetchone=lambda: rows.get(sql), fetchall=lambda: [{"id": 1}, {"id": 2}])

        def commit(self):
            done.append("committed")

    monkeypatch.setattr(scoped_relation_projection, "publish_affected_relation_projection",
                        lambda _connection, **_options: done.append("published"))
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain",
                        lambda used: done.append(("drain", used)))
    record = {"kind": "bonus_join", "ids": [7], "undo_ref": "bonus_join:7", "undone": False, "library_id": 1,
              "album_key": "fixture band|harbor lights extras",
              "rows": [{"id": 7, "album_title": "Harbor Lights Extras"}],
              "album": {"album_title": "Harbor Lights Extras"}}

    for changed, expected in ((("a", "b"), ["published", "committed", ("drain", config)]), ((), ["committed"])):
        done.clear()
        monkeypatch.setattr(album_bonus_join_apply, "apply_bonus_joins", lambda *_args, changed=changed: changed)
        assert HistoryUndo(config, connect=lambda _url: Connection())._take_apart(record, None) is None
        assert done == expected


# -- Tags ------------------------------------------------------------------------------------------------------------

def test_a_tag_write_records_only_the_fields_it_changed_per_file_of_a_known_track():
    before = {"/a/01.flac": {"title": "Lantern Sng", "album": "Harbor Lights"}, "/a/02.flac": {"title": "Same"}}
    after = {"/a/01.flac": {"title": "Lantern Song", "album": "Harbor Lights"}, "/a/02.flac": {"title": "Same"}}
    assert tag_write_fields(before, after, {"/a/01.flac": 11, "/a/02.flac": 12}) == [
        {"track_id": 11, "path": "/a/01.flac", "field": "title", "old_value": "Lantern Sng",
         "new_value": "Lantern Song"}]
    assert tag_write_fields(before, after, {}) == []


def test_a_field_that_still_holds_the_written_value_goes_back_and_the_files_other_changes_stay(tmp_path):
    # The album title changed by hand since: not this write's field, so it stays; the title goes back.
    read = _tags(tmp_path, {"01.flac": {"title": "Lantern Song", "album": "Edited Later"}})
    database = _Database("tags", [_field(tmp_path, "01.flac", "title", "Lantern Sng", "Lantern Song")])
    undo, saved = _undo(database, read=read)

    assert undo.assess("tags:12") == {"state": "ready", "questions": [], "token": undo.plan(undo.load("tags:12"))["token"]}
    assert _run(undo, "tags:12") == {"undone": True}
    assert saved == [{"album_key": "fixture band|harbor lights", "actor": 3,
                      "updates": {str(tmp_path / "01.flac"): {"title": "Lantern Sng"}}}]
    [mark] = database.undone
    assert mark["undo_ref"] == "tags:12" and mark["entry"]["event_type"] == "musicbrainz_correction_undo"
    assert mark["entry"]["message"] == "Title: Lantern Song → Lantern Sng"
    assert mark["entry"]["file_names"] == ["01.flac"], "Log History names files, never folders"


@pytest.mark.parametrize(("field", "first", "second", "whole"), [
    # Titles, or numbers, that changed places: put back in part, two files would hold one.
    ("title", ("Copper Bay", "Night Tide"), ("Night Tide", "Copper Bay"), True),
    ("title", ("night tide", "Copper Bay"), ("copper bay", "Night Tide"), True),
    ("title", ("Old Name", "Night Tide"), ("Night Tide", "Copper Bay"), True),
    ("track_number", ("2", "3"), ("3", "2"), True),
    # Two songs of one title, each spelled right; two titles new to the album; another field.
    ("title", ("intro", "Intro"), ("intro", "Intro"), False),
    ("title", ("Old Name", "Copper Bay"), ("Older Name", "Night Tide"), False),
    ("genre", ("Rock", "Folk"), ("Folk", "Rock"), False),
])
def test_an_order_goes_back_whole_or_not_at_all_and_other_tags_as_far_as_the_files_allow(
        tmp_path, field, first, second, whole):
    asked = []

    async def write_tags(album, album_key, updates, actor_account_id, *, all_or_nothing=False):
        asked.append((len(updates), all_or_nothing))
        return False  # A file could not be written.

    database = _Database("tags", [_field(tmp_path, "01.flac", field, *first), _field(tmp_path, "02.flac", field, *second, 2)])
    undo, _saved = _undo(database, write_tags=write_tags, read=_tags(tmp_path, {
        "01.flac": {field: first[1]}, "02.flac": {field: second[1]}}))

    assert _run(undo, "tags:5") == {"refused": "The tags could not be put back."}
    assert asked == [(2, whole)] and database.undone == [], "not recorded undone: it can be tried again"


def test_a_field_changed_again_asks_first_naming_its_value_now_and_the_old_one(tmp_path):
    read = _tags(tmp_path, {"01.flac": {"title": "Changed By Hand"}})
    database = _Database("tags", [_field(tmp_path, "01.flac", "title", "Lantern Sng", "Lantern Song")])
    undo, saved = _undo(database, read=read)

    answer = _run(undo, "tags:12")
    assert answer["ask"]["questions"] == [{
        "label": "Title", "message": "Title was changed to 'Changed By Hand' after this. Put back 'Lantern Sng'?"}]
    assert saved == [] and database.undone == []
    # Cancel sends nothing; Undo sends the answer back.
    assert _run(undo, "tags:12", confirm=answer["ask"]["token"]) == {"undone": True}
    assert saved[0]["updates"] == {str(tmp_path / "01.flac"): {"title": "Lantern Sng"}}


def test_as_part_of_a_whole_writes_undo_nothing_is_asked_and_each_tag_changed_since_stays_and_is_told(tmp_path):
    read = _tags(tmp_path, {"01.flac": {"title": "Changed By Hand", "artist": "Fixture Band"}, "02.flac": {"title": ""}})
    database = _Database("tags", [
        _field(tmp_path, "01.flac", "title", "Old One", "New One"),
        _field(tmp_path, "01.flac", "artist", "Fixture Bnd", "Fixture Band"),
        _field(tmp_path, "02.flac", "title", "Old Two", "New Two", track_id=2)])
    undo, saved = _undo(database, read=read)

    answer = _run(undo, "tags:12", unasked=True)
    assert answer["undone"] is True and answer["stays"] == [
        "01.flac: the title was changed to 'Changed By Hand' afterwards", "02.flac: the title was cleared afterwards"]
    assert saved[0]["updates"] == {str(tmp_path / "01.flac"): {"artist": "Fixture Bnd"}}


def test_one_entry_over_several_changed_fields_asks_once_listing_each(tmp_path):
    read = _tags(tmp_path, {"01.flac": {"title": "Hand One", "artist": "Fixture Band"},
                            "02.flac": {"title": "Hand Two"}})
    database = _Database("tags", [
        _field(tmp_path, "01.flac", "title", "Old One", "New One"),
        _field(tmp_path, "01.flac", "artist", "Fixture Bnd", "Fixture Band"),
        _field(tmp_path, "02.flac", "title", "Old Two", "New Two", track_id=2)])
    undo, _saved = _undo(database, read=read)

    answer = _run(undo, "tags:12")
    assert [question["label"] for question in answer["ask"]["questions"]] == ["01.flac: Title", "02.flac: Title"], \
        "the artist still holds the written value: it goes back without a question"


def test_a_value_that_changed_between_the_question_and_the_click_is_asked_again(tmp_path):
    values = {"01.flac": {"title": "First Edit"}}
    database = _Database("tags", [_field(tmp_path, "01.flac", "title", "Lantern Sng", "Lantern Song")])
    undo, saved = _undo(database, read=_tags(tmp_path, values))

    first = _run(undo, "tags:12")["ask"]
    values["01.flac"]["title"] = "Second Edit"
    again = _run(undo, "tags:12", confirm=first["token"])
    assert again["ask"]["questions"][0]["message"].startswith("Title was changed to 'Second Edit'")
    assert again["ask"]["token"] != first["token"] and saved == []


def test_a_tag_undo_is_refused_only_when_its_file_is_gone(tmp_path):
    row = {**_field(tmp_path, "01.flac", "title", "Old", "New"), "current_path": None}
    undo, saved = _undo(_Database("tags", [row]), read=_tags(tmp_path, {}))
    assert _run(undo, "tags:12") == {"refused": "01.flac is no longer in the library, so no tags were put back."}
    assert saved == []


def test_a_write_already_undone_reads_undone_and_is_never_undone_twice(tmp_path):
    read = _tags(tmp_path, {"01.flac": {"title": "New"}})
    database = _Database("tags", [_field(tmp_path, "01.flac", "title", "Old", "New")])
    undo, saved = _undo(database, read=read)
    assert _run(undo, "tags:12") == {"undone": True}
    assert undo.assess("tags:12") == {"state": "undone"}
    assert _run(undo, "tags:12") == {"undone": True} and len(saved) == 1 and len(database.undone) == 1


def test_a_write_no_longer_recorded_cannot_be_undone(tmp_path):
    undo, _saved = _undo(_Database("cue_sheet", []))
    assert undo.assess("cue_sheet:3") == {"state": "refused", "reason": NOT_RECORDED}


# -- File names and moves --------------------------------------------------------------------------------------------

class _Steps:
    """The file steps' own moves on real files; the step records kept here."""

    def __init__(self):
        self.recorded = []

    def record(self, *, library_id, album_key, kind, moves, request_id):
        self.recorded.append((kind, moves))
        return len(self.recorded)

    def rename(self, step_id, moves):
        execute_renames(moves)
        return None

    def relocate_many(self, *, library_id, album_key, moves):
        from music_app.services.musicbrainz_file_steps import plan_relocation

        for move in moves:
            relocate_file(plan_relocation(move["source"], move["target"]))


def _step(kind, moves, step_id=4):
    return {"id": step_id, "kind": kind, "state": "done", "moves": json.dumps(moves)}


def test_renamed_files_go_back_whatever_was_edited_in_them_since(tmp_path):
    (tmp_path / "02 - Lantern Song.flac").write_bytes(b"tags edited since")
    steps = _Steps()
    database = _Database("steps", [_step("rename", [{"source": str(tmp_path / "01 - Lantern Song.flac"),
                                                     "target": str(tmp_path / "02 - Lantern Song.flac"),
                                                     "track_id": 9}])],
                         track_paths={9: str(tmp_path / "02 - Lantern Song.flac")})
    undo, _saved = _undo(database, file_steps=steps)

    assert _run(undo, "steps:4") == {"undone": True}
    assert (tmp_path / "01 - Lantern Song.flac").read_bytes() == b"tags edited since"
    assert not (tmp_path / "02 - Lantern Song.flac").exists()
    assert steps.recorded[0][0] == UNDO_RENAME, "a recorded step of its own, finished by recovery after a crash"
    [mark] = database.undone
    assert mark["entry"]["event_type"] == "file_rename_undo"
    assert mark["entry"]["message"] == "02 - Lantern Song.flac → 01 - Lantern Song.flac"


def test_files_that_swapped_names_swap_back(tmp_path):
    (tmp_path / "01.flac").write_bytes(b"was two")
    (tmp_path / "02.flac").write_bytes(b"was one")
    database = _Database("steps", [_step("rename", [
        {"source": str(tmp_path / "01.flac"), "target": str(tmp_path / "02.flac")},
        {"source": str(tmp_path / "02.flac"), "target": str(tmp_path / "01.flac")}])])
    undo, _saved = _undo(database, file_steps=_Steps())
    assert _run(undo, "steps:4") == {"undone": True}
    assert (tmp_path / "01.flac").read_bytes() == b"was one" and (tmp_path / "02.flac").read_bytes() == b"was two"


def test_another_song_that_took_a_renamed_files_place_is_not_moved_back(tmp_path):
    from music_app.services.musicbrainz_file_steps import _identity

    renamed, other = tmp_path / "02 - Lantern Song.flac", tmp_path / "03 - Harbour Song.flac"
    renamed.write_bytes(b"lantern")
    other.write_bytes(b"harbour")
    volume, number = _identity(str(renamed))
    database = _Database("steps", [_step("rename", [{"source": str(tmp_path / "01 - Lantern Song.flac"),
                                                     "target": str(renamed), "volume_id": volume,
                                                     "object_id": number}])])
    renamed.rename(tmp_path / "parked")
    other.rename(renamed)
    undo, _saved = _undo(database, file_steps=_Steps())

    answer = _run(undo, "steps:4")

    assert "02 - Lantern Song.flac can no longer be found" in str(answer)
    assert renamed.read_bytes() == b"harbour" and not (tmp_path / "01 - Lantern Song.flac").exists()


def test_a_file_moved_again_since_asks_first_and_goes_back_from_where_it_is_now(tmp_path):
    later = tmp_path / "Elsewhere"
    later.mkdir()
    (later / "Lantern Song.flac").write_bytes(b"audio")
    database = _Database("steps", [_step("relocate", [{"source": str(tmp_path / "Found" / "Lantern Song.flac"),
                                                       "target": str(tmp_path / "Album" / "Lantern Song.flac"),
                                                       "track_id": 9}])],
                         track_paths={9: str(later / "Lantern Song.flac")})
    undo, _saved = _undo(database, file_steps=_Steps())

    answer = _run(undo, "steps:4")
    assert answer["ask"]["questions"] == [{
        "label": "Lantern Song.flac",
        "message": "Lantern Song.flac was moved or renamed again after this, to Elsewhere. Move it back from there?"}]
    assert _run(undo, "steps:4", confirm=answer["ask"]["token"]) == {"undone": True}
    assert (tmp_path / "Found" / "Lantern Song.flac").exists() and not (later / "Lantern Song.flac").exists()
    assert database.undone[0]["entry"]["event_type"] == "file_move_undo"


def test_a_move_back_never_replaces_a_file_that_took_the_old_name(tmp_path):
    (tmp_path / "01.flac").write_bytes(b"another file")
    (tmp_path / "02.flac").write_bytes(b"audio")
    database = _Database("steps", [_step("rename", [{"source": str(tmp_path / "01.flac"),
                                                     "target": str(tmp_path / "02.flac")}])])
    undo, _saved = _undo(database, file_steps=_Steps())
    assert _run(undo, "steps:4") == {"refused": "Another file is already named 01.flac, so nothing was moved back."}
    assert (tmp_path / "01.flac").read_bytes() == b"another file" and (tmp_path / "02.flac").exists()
    assert database.undone == []


def test_a_file_that_can_no_longer_be_found_is_not_moved_back(tmp_path):
    database = _Database("steps", [_step("rename", [{"source": str(tmp_path / "01.flac"),
                                                     "target": str(tmp_path / "02.flac"), "track_id": 9}])])
    undo, _saved = _undo(database, file_steps=_Steps())
    assert _run(undo, "steps:4") == {"refused": "02.flac can no longer be found, so nothing was moved back."}


@pytest.mark.parametrize("kind", ["trash", "split", "cue"])
def test_removed_broken_files_splits_and_cue_steps_never_move_back(tmp_path, kind):
    undo, _saved = _undo(_Database("steps", [_step(kind, [])]), file_steps=_Steps())
    assert _run(undo, "steps:4")["refused"].startswith("These files were not moved by a finished step")


def test_recovery_finishes_a_rename_back_a_crash_interrupted(monkeypatch):
    from music_app.services import tag_edit_intents_postgres

    steps = FileStepsPostgres({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    planned = [{"id": 8, "kind": UNDO_RENAME, "moves": [{"source": "a", "target": "b"}], "request_id": None}]
    monkeypatch.setattr("music_app.services.musicbrainz_file_steps.planned_steps", lambda _connection, **_options: planned)
    monkeypatch.setattr(steps, "_connect", lambda _url: _Database("steps", []))
    monkeypatch.setattr(tag_edit_intents_postgres.PostgresTagEditIntentRepository, "request_statuses",
                        lambda _self, _ids: {})
    finished = []
    monkeypatch.setattr(steps, "rename", lambda step, moves, files: finished.append((step, files.__name__)))
    steps.recover()
    assert finished == [(8, "roll_forward")]


# -- CUE sheets ------------------------------------------------------------------------------------------------------

class _OneFile:
    def __init__(self):
        self.calls = []

    def undo_cue_write(self, written, *, actor_account_id, undo_ref):
        from music_app.services.cue_external_writer import remove_external_cue

        remove_external_cue(Path(written["cue_path"]), expected_source=written["expected"])
        self.calls.append(undo_ref)
        return None

    def put_back_sheets(self, sheets):
        from music_app.services.cue_external_writer import replace_external_cue

        for sheet in sheets:
            replace_external_cue(Path(sheet["cue_path"]), expected_source=sheet["expected"],
                                 replacement=sheet["previous"])
        return None


def test_a_written_cue_sheet_edited_since_asks_first_as_its_later_edits_are_lost(tmp_path):
    sheet = tmp_path / "Harbor Lights.cue"
    sheet.write_bytes(b"edited by hand")
    database = _Database("cue_sheet", [{"id": 3, "cue_path": str(sheet), "audio_path": str(tmp_path / "a.flac"),
                                        "content": b"as written", "previous": None, "tracks": "[]"}])
    one_file = _OneFile()
    undo, _saved = _undo(database, one_file=one_file)

    answer = _run(undo, "cue_sheet:3")
    assert answer["ask"]["questions"] == [{
        "label": "Harbor Lights.cue", "message": "Harbor Lights.cue was edited after this. Putting it back loses "
                                                 "those edits."}]
    assert sheet.exists()
    assert _run(undo, "cue_sheet:3", confirm=answer["ask"]["token"]) == {"undone": True}
    assert not sheet.exists() and one_file.calls == ["cue_sheet:3"]


def test_a_sheet_corrections_were_written_into_goes_back_byte_for_byte(tmp_path):
    sheet = tmp_path / "Harbor Lights.cue"
    sheet.write_bytes(b"corrected")
    database = _Database("cue_tags", [{"id": 8, "cue_path": str(sheet), "content": b"corrected",
                                       "previous": b"\xef\xbb\xbfbefore\r\n"}])
    undo, _saved = _undo(database, one_file=_OneFile())
    assert _run(undo, "cue_tags:8") == {"undone": True}
    assert sheet.read_bytes() == b"\xef\xbb\xbfbefore\r\n"
    assert database.undone[0]["entry"]["event_type"] == "musicbrainz_correction_undo"


class _Cue:
    """The images' album as its fields read now, and each put back (failing while ``fail``)."""

    def __init__(self, now, *, fail=False):
        self.now, self.fail, self.saved, self.reads = dict(now), fail, [], []

    def image_sheet_fields(self, images):
        self.reads.append(images)
        return {image: dict(self.now) for image in images}

    def put_back_sheet_fields(self, *, library_id, images, sheet_fields):
        if self.fail:
            raise RuntimeError("the inventory went away")
        self.saved.append((library_id, images, dict(sheet_fields)))
        self.now.update(sheet_fields)


_IMAGE = "/fixture/Harbor Lights/image.flac"
_ALBUM_FIELDS = {"album": {"old": "Harbor Light", "new": "Harbor Lights"}, "genre": {"old": "", "new": "Ambient"}}
_ALBUM_ROWS = [{"album_key": "fixture band|harbor lights", "field": "album", "disc_number": 0, "track_number": 0,
                "current_value": "Harbor Light", "proposed_value": "Harbor Lights"}]


def _album_sheet(tmp_path, on_disk=b"corrected"):
    sheet = tmp_path / "Harbor Lights.cue"
    sheet.write_bytes(on_disk)
    return sheet, {"id": 8, "cue_path": str(sheet), "content": b"corrected", "previous": b"before",
                   "images": [_IMAGE], "album_fields": _ALBUM_FIELDS}


def test_a_sheet_write_puts_back_the_album_fields_it_saved_an_empty_one_to_empty_and_records_them_undone(tmp_path):
    sheet, row = _album_sheet(tmp_path)
    repository = _Repository()
    cue = _Cue({"album": "Harbor Lights", "album_artist": "Fixture Band", "year": "1998", "genre": "Ambient"})
    database = _Database("cue_tags", [row], written_rows=_ALBUM_ROWS)
    undo, _saved = _undo(database, one_file=_OneFile(), cue=cue, repository=repository)

    assert _run(undo, "cue_tags:8") == {"undone": True}
    assert sheet.read_bytes() == b"before"
    assert cue.saved == [(7, [_IMAGE], {"album": "Harbor Light", "genre": ""})]
    assert cue.reads == [[_IMAGE]], "one keyed read of the write's images, checked at the click"
    assert database.undone[0]["entry"]["message"] == (
        "Harbor Lights.cue put back; Album: Harbor Lights → Harbor Light; Genre: Ambient → (empty)")
    # The next comparison and write leave the old values: the album rows the write wrote are recorded undone.
    assert repository.calls == [("undo_written", 7, _ALBUM_ROWS)]


def test_an_album_field_changed_again_since_the_sheet_write_goes_back_only_once_asked(tmp_path):
    sheet, row = _album_sheet(tmp_path)
    cue = _Cue({"album": "Edited Later", "genre": ""})
    undo, _saved = _undo(_Database("cue_tags", [row]), one_file=_OneFile(), cue=cue)

    answer = _run(undo, "cue_tags:8")
    assert answer["ask"]["questions"] == [{
        "label": "Album", "message": "Album was changed to 'Edited Later' after this. Put back 'Harbor Light'?"}]
    assert sheet.read_bytes() == b"corrected" and cue.saved == []
    assert _run(undo, "cue_tags:8", confirm=answer["ask"]["token"]) == {"undone": True}
    assert cue.saved == [(7, [_IMAGE], {"album": "Harbor Light"})], "the genre already holds its old (empty) value"


def test_a_second_undo_after_the_album_fields_or_the_record_failed_changes_nothing_twice(tmp_path):
    sheet, row = _album_sheet(tmp_path)
    cue = _Cue({"album": "Harbor Lights", "genre": "Ambient"}, fail=True)
    one_file = _OneFile()
    database = _Database("cue_tags", [row], fail_mark=True)
    undo, _saved = _undo(database, one_file=one_file, cue=cue)

    assert _run(undo, "cue_tags:8") == {"refused": "The CUE sheet was put back, but its album fields could not be."}
    assert sheet.read_bytes() == b"before"
    # Again: the sheet is already back (not written twice); the fields go back; then the record fails.
    cue.fail = False
    with pytest.raises(RuntimeError, match="the database went away"):
        _run(undo, "cue_tags:8")
    assert cue.saved == [(7, [_IMAGE], {"album": "Harbor Light", "genre": ""})]
    # A third click finds everything as before: nothing is saved again and only the undo is recorded.
    database.fail_mark = False
    assert _run(undo, "cue_tags:8") == {"undone": True}
    assert len(cue.saved) == 1 and sheet.read_bytes() == b"before"
    assert database.undone[0]["entry"]["message"] == "Harbor Lights.cue put back"


def test_a_cue_sheet_that_is_gone_is_not_put_back(tmp_path):
    database = _Database("cue_tags", [{"id": 8, "cue_path": str(tmp_path / "Gone.cue"), "content": b"x",
                                       "previous": b"y"}])
    undo, _saved = _undo(database, one_file=_OneFile())
    assert _run(undo, "cue_tags:8") == {"refused": "Gone.cue is no longer there, so it was not put back."}


# -- What the browser reads ------------------------------------------------------------------------------------------

def test_the_browser_reads_no_path_and_no_stored_value_but_the_question(tmp_path):
    later = tmp_path / "Private Folder Name"
    later.mkdir()
    (later / "Song.flac").write_bytes(b"audio")
    database = _Database("steps", [_step("relocate", [{"source": str(tmp_path / "A" / "Song.flac"),
                                                       "target": str(tmp_path / "B" / "Song.flac"), "track_id": 9}])],
                         track_paths={9: str(later / "Song.flac")})
    undo, _saved = _undo(database, file_steps=_Steps())
    shown = json.dumps(undo.assess("steps:4"))
    assert str(tmp_path) not in shown and "work" not in shown


# -- An undo sticks --------------------------------------------------------------------------------------------------

ROW = {"album_key": "fixture band|harbor lights", "field": "title", "disc_number": 1, "track_number": 1,
       "current_value": "Lantern Sng", "proposed_value": "Lantern Song"}


def test_an_undo_ends_as_the_queues_undo_its_written_rows_recorded_undone(tmp_path):
    # Without it the next comparison shows the row applied again, and the next Write to files writes it back.
    read = _tags(tmp_path, {"01.flac": {"title": "Lantern Song"}})
    database = _Database("tags", [_field(tmp_path, "01.flac", "title", "Lantern Sng", "Lantern Song")],
                         written_rows=[ROW])
    repository = _Repository()
    undo, _saved = _undo(database, read=read, repository=repository)

    assert _run(undo, "tags:12") == {"undone": True}
    assert repository.calls == [("undo_written", 7, [ROW])]
    assert len(database.undone) == 1, "then its entry and mark"


# One write of two songs' titles, each a row of the queue with its own file.
OTHER_ROW = {**ROW, "track_number": 2, "current_value": "Quiet Wter", "proposed_value": "Quiet Water"}
OWN_FILES = [{**ROW, "track_ids": [1], "tags": ["title"], "undone": False},
             {**OTHER_ROW, "track_ids": [2], "tags": ["title"], "undone": False}]


def _two_titles(tmp_path, now, written_rows=OWN_FILES):
    fields = [{**_field(tmp_path, "01.flac", "title", ROW["current_value"], ROW["proposed_value"]), "track_id": 1},
              {**_field(tmp_path, "02.flac", "title", OTHER_ROW["current_value"], OTHER_ROW["proposed_value"]),
               "track_id": 2}]
    database, repository = _Database("tags", fields, written_rows=written_rows), _Repository()
    undo, saved = _undo(database, read=_tags(tmp_path, {name: {"title": title} for name, title in now.items()}),
                        repository=repository)
    return database, repository, undo, saved


@pytest.mark.parametrize("held", [False, True])
def test_one_row_of_a_write_goes_back_alone(tmp_path, held):
    _database, repository, undo, saved = _two_titles(
        tmp_path, {"01.flac": "Lantern Song", "02.flac": "Quiet Water"})
    # The queue names it by the key its album has now: the written title gave it another.
    picked = [{**ROW, "album_key": "fixture band|harbor lights restored"}]

    assert asyncio.run(undo.undo("tags:12", actor_account_id=5, rows=picked, held=held)) == {"undone": True}

    [save] = saved
    assert {Path(path).name: values for path, values in save["updates"].items()} == {
        "01.flac": {"title": "Lantern Sng"}}, "the other song's file is left alone"
    assert repository.calls == [("undo_written", 7, [ROW])] and repository.held is held


def test_a_write_with_one_row_undone_already_takes_back_only_the_others(tmp_path):
    # The first song's title was written anew since: its own undo has nothing to do with it any more.
    _database, repository, undo, saved = _two_titles(
        tmp_path, {"01.flac": "Lantern Song", "02.flac": "Quiet Water"},
        [{**OWN_FILES[0], "undone": True}, OWN_FILES[1]])

    assert _run(undo, "tags:12") == {"undone": True}

    assert [sorted(Path(path).name for path in save["updates"]) for save in saved] == [["02.flac"]]
    assert repository.calls == [("undo_written", 7, [OTHER_ROW])]


def test_a_row_of_a_write_that_kept_no_files_of_its_rows_is_not_undone_alone(tmp_path):
    before = [{**row, "track_ids": None, "tags": None} for row in OWN_FILES]
    database, repository, undo, saved = _two_titles(
        tmp_path, {"01.flac": "Lantern Song", "02.flac": "Quiet Water"}, before)
    assert "refused" in asyncio.run(undo.undo("tags:12", actor_account_id=5, rows=[ROW]))
    assert (saved, repository.calls, database.undone) == ([], [], [])


def test_the_writer_records_the_rows_each_write_wrote_under_its_reference(tmp_path):
    from music_app.services.musicbrainz_history_undo import record_write_rows

    class _Recorder(_Database):
        def execute(self, sql, params=None):
            self.statements.append((sql, params))
            return _Result()

    database = _Recorder("tags", [])
    record_write_rows({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, library_id=7, undo_ref="tags:12",
                      rows=[{**ROW, "kind": "case", "mode": "auto", "album_key": None}],
                      album_key="fixture band|harbor lights", connect=database)
    [(sql, params)] = database.statements
    assert "insert into library.musicbrainz_write_rows" in sql and params["undo_ref"] == "tags:12"
    [recorded] = json.loads(params["rows"])
    assert {name: recorded[name] for name in ROW} == ROW, "each row named by its change and album"
    assert (recorded["track_ids"], recorded["tags"]) == (None, None), "no files of its own: it is not listed as written"
    record_write_rows({}, library_id=7, undo_ref=None, rows=[ROW], album_key="x", connect=database)
    assert len(database.statements) == 1, "a write with no reference records no rows"


# -- Only what cannot be done is left out ----------------------------------------------------------------------------

def test_a_missing_file_leaves_only_its_own_tags_and_the_others_go_back_once_asked(tmp_path):
    read = _tags(tmp_path, {"01.flac": {"title": "New One"}})
    gone = {**_field(tmp_path, "02.flac", "title", "Old Two", "New Two", track_id=2), "current_path": None}
    database = _Database("tags", [_field(tmp_path, "01.flac", "title", "Old One", "New One"), gone])
    undo, saved = _undo(database, read=read)

    answer = _run(undo, "tags:12")
    assert answer["ask"]["questions"] == [{
        "label": "02.flac", "message": "02.flac is no longer in the library, so its tags stay as they are. Put back "
                                       "the other files' tags?"}]
    assert _run(undo, "tags:12", confirm=answer["ask"]["token"]) == {"undone": True}
    assert saved[0]["updates"] == {str(tmp_path / "01.flac"): {"title": "Old One"}}


def test_a_missing_or_blocked_file_stays_and_the_others_move_back_once_asked(tmp_path):
    for name in ("02.flac", "04.flac", "05.flac", "03.flac"):
        (tmp_path / name).write_bytes(b"audio")
    database = _Database("steps", [_step("rename", [
        {"source": str(tmp_path / "01.flac"), "target": str(tmp_path / "02.flac")},
        {"source": str(tmp_path / "03.flac"), "target": str(tmp_path / "04.flac")},  # 03.flac is another file now
        {"source": str(tmp_path / "06.flac"), "target": str(tmp_path / "07.flac"), "track_id": 9}])])
    undo, _saved = _undo(database, file_steps=_Steps())

    answer = _run(undo, "steps:4")
    assert [question["message"] for question in answer["ask"]["questions"]] == [
        "07.flac can no longer be found. Move the other files back?",
        "04.flac stays where it is, as another file is already named 03.flac. Move the other files back?"]
    assert _run(undo, "steps:4", confirm=answer["ask"]["token"]) == {"undone": True}
    assert (tmp_path / "01.flac").exists() and (tmp_path / "04.flac").exists() and (tmp_path / "03.flac").exists()


def test_files_that_depend_on_one_that_cannot_move_stay_with_it(tmp_path):
    # 02 would go to 03, whose name another file holds; 01's old name is 02's place, which then stays taken.
    for name in ("02.flac", "03.flac", "Other.flac"):
        (tmp_path / name).write_bytes(b"audio")
    (tmp_path / "03.flac").write_bytes(b"another file")
    database = _Database("steps", [_step("rename", [
        {"source": str(tmp_path / "02.flac"), "target": str(tmp_path / "Other.flac")},
        {"source": str(tmp_path / "03.flac"), "target": str(tmp_path / "02.flac")}])])
    undo, _saved = _undo(database, file_steps=_Steps())
    assert _run(undo, "steps:4") == {"refused": "Another file is already named 03.flac, so nothing was moved back."}
    assert (tmp_path / "03.flac").read_bytes() == b"another file"


def test_a_cue_sheet_gone_leaves_only_itself_and_the_other_sheets_go_back_once_asked(tmp_path):
    sheet = tmp_path / "Disc 1.cue"
    sheet.write_bytes(b"corrected")
    database = _Database("cue_tags", [{"id": 8, "cue_path": str(sheet), "content": b"corrected", "previous": b"before"},
                                      {"id": 9, "cue_path": str(tmp_path / "Disc 2.cue"), "content": b"x",
                                       "previous": b"y"}])
    undo, _saved = _undo(database, one_file=_OneFile())
    answer = _run(undo, "cue_tags:8,9")
    assert answer["ask"]["questions"][0]["message"] == "Disc 2.cue is no longer there. Put back the other CUE sheets?"
    assert _run(undo, "cue_tags:8,9", confirm=answer["ask"]["token"]) == {"undone": True}
    assert sheet.read_bytes() == b"before"


# -- A field that was empty ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("now,old,message,change", [
    ("Changed By Hand", "", "Title was changed to 'Changed By Hand' after this. Put it back to empty?",
     "Title: Changed By Hand → (empty)"),
    ("", "Lantern Sng", "Title was cleared after this. Put back 'Lantern Sng'?", "Title: (empty) → Lantern Sng"),
])
def test_an_empty_value_reads_as_empty_in_the_question_and_the_entry(tmp_path, now, old, message, change):
    read = _tags(tmp_path, {"01.flac": {"title": now}})
    database = _Database("tags", [_field(tmp_path, "01.flac", "title", old, "Lantern Song")])
    undo, _saved = _undo(database, read=read)
    answer = _run(undo, "tags:12")
    assert answer["ask"]["questions"][0]["message"] == message
    assert _run(undo, "tags:12", confirm=answer["ask"]["token"]) == {"undone": True}
    assert database.undone[0]["entry"]["message"] == change


# -- A second click after the record failed --------------------------------------------------------------------------

def test_tags_already_put_back_are_not_written_again_and_the_undo_is_recorded(tmp_path):
    values = {"01.flac": {"title": "Lantern Song"}}
    database = _Database("tags", [_field(tmp_path, "01.flac", "title", "Lantern Sng", "Lantern Song")],
                         written_rows=[ROW], fail_mark=True)
    repository = _Repository()
    undo, saved = _undo(database, read=_tags(tmp_path, values), repository=repository)
    with pytest.raises(RuntimeError):
        _run(undo, "tags:12")
    values["01.flac"]["title"] = "Lantern Sng"  # As the first click's save left it.
    database.fail_mark = False
    assert undo.assess("tags:12")["state"] == "ready", "the entry still offers Undo"
    assert _run(undo, "tags:12") == {"undone": True}
    assert len(saved) == 1, "no second save: the file already holds the old value"
    assert [call[0] for call in repository.calls] == ["undo_written", "undo_written"], "recorded again: idempotent"
    assert database.undone[0]["entry"]["message"] == ""


def test_files_already_moved_back_are_not_moved_again_and_the_undo_is_recorded(tmp_path):
    (tmp_path / "02.flac").write_bytes(b"audio")
    database = _Database("steps", [_step("rename", [{"source": str(tmp_path / "01.flac"),
                                                     "target": str(tmp_path / "02.flac"), "track_id": 9}])],
                         track_paths={9: str(tmp_path / "02.flac")}, fail_mark=True)
    steps = _Steps()
    undo, _saved = _undo(database, file_steps=steps)
    with pytest.raises(RuntimeError):
        _run(undo, "steps:4")
    database.track_paths[9] = str(tmp_path / "01.flac")  # Repointed by the first click.
    database.fail_mark = False
    assert _run(undo, "steps:4") == {"undone": True}
    assert len(steps.recorded) == 1 and (tmp_path / "01.flac").exists()


def test_a_file_without_its_track_counts_as_back_only_when_it_is_the_same_file(tmp_path):
    from music_app.services.musicbrainz_file_steps import _identity

    (tmp_path / "01.flac").write_bytes(b"audio")
    volume, object_id = _identity(str(tmp_path / "01.flac"))
    move = {"source": str(tmp_path / "01.flac"), "target": str(tmp_path / "02.flac"), "volume_id": volume,
            "object_id": object_id}
    undo, _saved = _undo(_Database("steps", [_step("rename", [move])]), file_steps=_Steps())
    assert _run(undo, "steps:4") == {"undone": True}
    other = {**move, "object_id": object_id + 1}
    undo, _saved = _undo(_Database("steps", [_step("rename", [other])]), file_steps=_Steps())
    assert _run(undo, "steps:4") == {"refused": "02.flac can no longer be found, so nothing was moved back."}


@pytest.mark.parametrize("previous,on_disk", [(None, None), (b"the user's own", b"the user's own")])
def test_a_written_sheet_already_as_before_only_records_the_undo(tmp_path, previous, on_disk):
    sheet = tmp_path / "Harbor Lights.cue"
    if on_disk is not None:
        sheet.write_bytes(on_disk)

    class _Recorded(_OneFile):
        def undo_cue_write(self, written, *, actor_account_id, undo_ref):
            self.calls.append((undo_ref, written["expected"]))
            return None

    one_file = _Recorded()
    database = _Database("cue_sheet", [{"id": 3, "cue_path": str(sheet), "audio_path": str(tmp_path / "a.flac"),
                                        "content": b"as written", "previous": previous, "tracks": "[]"}])
    undo, _saved = _undo(database, one_file=one_file)
    assert _run(undo, "cue_sheet:3") == {"undone": True}
    assert one_file.calls == [("cue_sheet:3", None)], "no file step: only the row undone, the entry and the mark"


def test_corrections_already_out_of_a_sheet_only_record_the_undo(tmp_path):
    sheet = tmp_path / "Harbor Lights.cue"
    sheet.write_bytes(b"before")
    database = _Database("cue_tags", [{"id": 8, "cue_path": str(sheet), "content": b"corrected",
                                       "previous": b"before"}])
    one_file = _OneFile()
    undo, _saved = _undo(database, one_file=one_file)
    assert _run(undo, "cue_tags:8") == {"undone": True}
    assert sheet.read_bytes() == b"before" and database.undone[0]["entry"]["file_names"] == ["Harbor Lights.cue"]
