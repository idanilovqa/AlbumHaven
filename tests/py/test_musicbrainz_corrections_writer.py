"""Edits Queue "Write to files" and the hourly "Auto submit bulks": the MusicBrainz corrections writer.

Nothing is written while ALBUM_HAVEN_MB_FILE_WRITES_ENABLED is off: the route refuses, the hourly run does nothing,
and a run stops before its next album. With it on, each album is one Edit Tags save as the run's actor, and its
written rows leave the queue once the save completes. Fixture files only.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from music_app.routes import musicbrainz_corrections_writer_asgi as writer_module
from music_app.routes.musicbrainz_corrections_writer_asgi import WRITES_OFF, MusicBrainzCorrectionsWriter
from music_app.services import musicbrainz_corrections_write
from music_app.services import musicbrainz_write_tries as write_tries
from music_app.services.musicbrainz_corrections_write import (
    AlbumNotWritable, album_folder_moves, album_updates, broken_files, folder_moves)
from tests.py.test_musicbrainz_corrections_asgi import Corrections, app
from tests.py.test_musicbrainz_enrichment_asgi import actor_with
from tests.py.test_musicbrainz_lookup_asgi import request

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
NEVER = datetime.max.replace(tzinfo=timezone.utc)


def writer_owner():
    # On the web, writing tags takes the administrator capability besides Edit (capability presets).
    return actor_with("library.problems.read", "library.metadata_matches.review", "library.files.edit_tags",
                      "capability.admin")




def _row(field, proposed, disc=0, track=0, current="old"):
    return {"library_id": 1, "album_id": 5, "field": field, "disc_number": disc, "track_number": track,
            "current_value": current, "proposed_value": proposed}


def _track(path, disc, number):
    return {"track_id": number, "path": path, "disc_number": disc, "track_number": number}


ALBUM = {"library_id": 1, "album_id": 5,
         "rows": [_row("album_artist", "Fixture Band"), _row("title", "Lantern Song", 1, 2, "Lantern Sng"),
                  _row("disc_total", "1")],
         "tracks": [_track("/fixture/a/01.flac", 1, 1), _track("/fixture/a/02.flac", 1, 2)]}


def test_a_title_and_an_edition_leave_out_a_joined_disc_with_a_name_of_its_own(monkeypatch, saves, logged):
    """Its files keep the album tag that names the disc; every other change reaches them, and the Log History entry
    and Undo's record name only the files a change was written to."""
    main, disc = "/fixture/a/01.flac", "/fixture/ferry/01.flac"
    tracks = [_track(main, 1, 1), {**_track(disc, 1, 1), "track_id": 9, "named_disc": True}]
    title = [_row("album", "Harbour Field"), _row("edition", "Deluxe Edition")]
    both = {**ALBUM, "tracks": tracks, "rows": [*title, _row("album_artist", "Fixture Band")]}
    named = {"album": "Harbour Field", "edition": "Deluxe Edition"}
    assert album_updates(both) == ({main: {**named, "album_artist": "Fixture Band"}, disc: {"album_artist": "Fixture Band"}}, 3)
    assert album_updates(both, title)[0] == {main: named}, "picked rows alone"
    # A disc without a name of its own is a part of the album under the album's name.
    assert album_updates({**both, "tracks": [tracks[0], {**tracks[1], "named_disc": False}], "rows": title})[0] == {
        main: named, disc: named}

    read, recorded = [], []
    monkeypatch.setattr(writer_module, "read_fields", lambda updates: read.append(set(updates)) or {
        path: {"album": f"{len(read)}"} for path in updates})
    monkeypatch.setattr(writer_module, "record_tag_write", lambda _config, **kwargs: recorded.append(kwargs) or "tags:5")
    repository = Repository({"lumor": {**both, "rows": title}})
    repository.other_edition_holds = lambda **_identity: False
    _run(_writer(monkeypatch, repository), actor_account_id=7, total_rows=2)
    assert [payload["updates"] for payload, _scope in saves] == [{main: named}]
    [(_event, _album, entry)] = logged
    assert (list(entry["files"]), read) == ([main], [{main}, {main}])
    assert {field["path"] for field in recorded[0]["fields"]} == {main}


def test_an_albums_rows_become_one_edit_tags_update_per_file():
    updates, count = album_updates(ALBUM)

    assert count == 3
    assert updates == {
        "/fixture/a/01.flac": {"album_artist": "Fixture Band", "total_discs": "1"},
        "/fixture/a/02.flac": {"album_artist": "Fixture Band", "total_discs": "1", "title": "Lantern Song"},
    }


def test_a_disc_of_a_split_album_writes_its_disc_number_to_each_track_it_names():
    # MBID Info's disc_split rows name each track by its local place (disc 1) and propose the release's disc.
    album = {**ALBUM, "rows": [_row("disc_number", "2", 1, 1, "1"), _row("disc_number", "2", 1, 2, "1")],
             "tracks": [*ALBUM["tracks"], _track("/fixture/a/2-01.flac", 2, 1)]}

    assert album_updates(album) == ({"/fixture/a/01.flac": {"disc_number": "2"},
                                     "/fixture/a/02.flac": {"disc_number": "2"}}, 2)


def test_picked_rows_alone_are_written():
    updates, count = album_updates(ALBUM, [{**ALBUM["rows"][1], "album_key": "lumor"}])

    assert (updates, count) == ({"/fixture/a/02.flac": {"title": "Lantern Song"}}, 1)


@pytest.mark.parametrize("album,reason", [
    ({**ALBUM, "rows": [_row("title", "X", 1, 9)]}, "no disc 1 track 9"),
    ({**ALBUM, "tracks": [{**_track(None, 1, 1), "cue": True}, _track("/fixture/a/02.flac", 1, 2)]}, "CUE"),
    ({**ALBUM, "rows": [_row("title", "X", 1, 2), _row("title", "Y", 1, 2, "other")]}, "different values"),
    ({**ALBUM, "rows": [_row("genre", "Rock")]}, "cannot be written"),
])
def test_an_album_that_cannot_be_written_as_it_is_is_refused_whole(album, reason):
    with pytest.raises(AlbumNotWritable, match=reason):
        album_updates(album)


CUE_ALBUM = {"library_id": 1, "album_id": 5,
             "rows": [_row("album", "Harbor Lights"), _row("year", "1998"), _row("title", "Lantern Song", 1, 2),
                      _row("artist", "Fixture Band", 1, 1)],
             "tracks": [{**_track(None, 1, 1), "cue": True}, {**_track(None, 1, 2), "cue": True}]}


def test_a_cue_albums_corrections_are_its_tracks_own_fields_kept_apart_for_its_sheet():
    cue = {}
    updates, count = album_updates(CUE_ALBUM, cue=cue)
    assert (updates, count) == ({}, 4)
    assert cue == {1: {"album": "Harbor Lights", "year": "1998", "artist": "Fixture Band"},
                   2: {"album": "Harbor Lights", "year": "1998", "title": "Lantern Song"}}


def test_a_track_with_no_file_that_is_not_a_cue_track_and_a_field_a_sheet_cannot_hold_are_refused():
    with pytest.raises(AlbumNotWritable, match="no file"):
        album_updates({**CUE_ALBUM, "tracks": [_track(None, 1, 1), {**_track(None, 1, 2), "cue": True}]}, cue={})
    with pytest.raises(AlbumNotWritable, match="CUE sheet"):
        album_updates({**CUE_ALBUM, "rows": [_row("disc_subtitle", "Live")]}, cue={})


def test_a_cue_albums_corrections_are_written_into_its_sheet_by_the_runs_actor(monkeypatch, saves):
    repository = Repository({"lumor": CUE_ALBUM})
    writer = _writer(monkeypatch, repository)
    written = []
    monkeypatch.setattr(writer_module, "_write_cue_tracks",
                        lambda config, **kwargs: written.append(kwargs) or None)

    async def scenario():
        writer.start_run(actor_account_id=7, total_rows=4)
        await _finish(writer)

    asyncio.run(scenario())
    assert saves == []  # No Edit Tags save of files: the sheet holds the tracks.
    expected = {}
    album_updates(CUE_ALBUM, cue=expected)
    assert written == [{"library_id": 1, "album_key": "lumor", "account_id": 7, "fields_by_track": expected,
                        "recorded": []}]
    assert repository.refreshed == [[5]]
    assert {key: writer.progress()[key] for key in ("written", "failed")} == {"written": 4, "failed": 0}


def test_a_cue_sheet_that_could_not_be_written_fails_the_album(monkeypatch, saves):
    repository = Repository({"lumor": CUE_ALBUM})
    writer = _writer(monkeypatch, repository)
    monkeypatch.setattr(writer_module, "_write_cue_tracks", lambda config, **kwargs: "The CUE program changed.")

    async def scenario():
        writer.start_run(actor_account_id=7, total_rows=4)
        await _finish(writer)

    asyncio.run(scenario())
    assert writer.progress()["failed"] == 1 and writer.progress()["written"] == 0


@pytest.fixture()
def logged(monkeypatch):
    """Every Log History entry the writer records, as (type, album, its fields)."""
    entries = []
    monkeypatch.setattr(writer_module, "record", lambda _config, event, *, album, **entry: entries.append(
        (event, album.get("album_title"), entry)))
    return entries


def test_written_tags_are_recorded_with_each_fields_old_and_new_value(monkeypatch, saves, logged):
    repository = Repository({"lumor": {**ALBUM, "album_title": "Harbor Lights"}})
    _run(_writer(monkeypatch, repository), actor_account_id=7, total_rows=3)

    [(event, album, entry)] = logged
    assert (event, album, entry["account_id"], entry["library_id"]) == ("musicbrainz_correction", "Harbor Lights", 7, 1)
    assert "Disc 1 track 2 title: Lantern Sng → Lantern Song" in entry["message"]
    assert "Album artist: old → Fixture Band" in entry["message"]
    assert sorted(entry["files"]) == ["/fixture/a/01.flac", "/fixture/a/02.flac"]


def test_a_cue_albums_corrections_and_a_failed_album_are_recorded(monkeypatch, saves, logged):
    repository = Repository({"lumor": CUE_ALBUM})
    writer = _writer(monkeypatch, repository)
    outcomes = ["The CUE program changed.", None]
    monkeypatch.setattr(writer_module, "_write_cue_tracks", lambda config, **kwargs: outcomes.pop(0))

    _run(writer, actor_account_id=7, total_rows=4)
    assert [(event, entry.get("reason")) for event, _album, entry in logged] == [
        ("musicbrainz_write_failed", "The CUE program changed.")]
    _run(writer, actor_account_id=7, total_rows=4)
    assert [event for event, _album, _entry in logged][1:] == ["musicbrainz_correction"]
    assert "Disc 1 track 2 title: old → Lantern Song" in logged[1][2]["message"]


@pytest.mark.parametrize("kind,field,event", [("one_file_split", "split", "file_split"),
                                              ("one_file_cue", "cue", "cue_sheet_write"),
                                              ("one_file_cue", "cue_replace", "cue_sheet_replace")])
def test_an_album_in_one_file_records_its_split_or_cue_sheet(monkeypatch, saves, logged, kind, field, event):
    row = {**_row(field, "3", current="Harbor Lights.flac"), "kind": kind}
    repository = Repository({"lumor": {**ALBUM, "rows": [row]}})
    writer = _writer(monkeypatch, repository)
    monkeypatch.setattr(writer, "_write_one_file", lambda album, album_key, rows, recorded, _finished: recorded.append(4))
    monkeypatch.setattr(writer, "_sheet_before_split", lambda album, album_key, rows, recorded: (None, None))
    _run(writer, actor_account_id=7, total_rows=1)
    [(recorded, _album, entry)] = logged
    assert (recorded, entry["files"], entry["count"]) == (event, ["Harbor Lights.flac"], 3)
    # A split's original is gone, so it has no Undo; a written sheet names its record.
    assert entry["undo_ref"] == (None if kind == "one_file_split" else "cue_sheet:4")


def test_a_sheet_that_waits_for_its_files_levels_is_no_failure_and_no_entry(monkeypatch, saves, logged):
    from music_app.services.musicbrainz_one_file_steps import SheetWaits

    row = {**_row("cue", "3", current="Harbor Lights.flac"), "kind": "one_file_cue"}
    repository = Repository({"lumor": {**ALBUM, "rows": [row]}})
    outcomes = []
    repository.record_write_outcome = lambda **kwargs: outcomes.append(kwargs)
    writer = _writer(monkeypatch, repository)
    monkeypatch.setattr(writer, "_write_one_file",
                        lambda album, album_key, rows, recorded, _finished: SheetWaits("Harbor Lights.flac waits."))
    _run(writer, actor_account_id=7, total_rows=1)
    assert logged == [] and outcomes == []


def _convert_row():
    return {**_row("convert", "2", current="WavPack"), "kind": "files_convert"}


def test_an_albums_converted_files_are_one_log_history_entry_without_undo(monkeypatch, saves, logged):
    repository = Repository({"lumor": {**ALBUM, "rows": [_convert_row()]}})
    writer = _writer(monkeypatch, repository)
    plans = []
    repository.conversion_plan = lambda **kwargs: plans.append(kwargs) or {
        "format": "flac", "files": [{"path": r"C:\fixture\Tide Tables\01 - Low Water.wv", "track_id": 1},
                                    {"path": r"C:\fixture\Tide Tables\02 - Slack.wv", "track_id": 2},
                                    {"path": r"C:\fixture\Tide Tables\03 - Spring Tide.flac", "track_id": 3}]}
    converted = []
    monkeypatch.setattr("music_app.services.musicbrainz_one_file_steps.OneFileSteps.convert_files",
                        lambda _steps, plan: converted.append(plan))
    _run(writer, actor_account_id=7, total_rows=1)
    assert plans == [{"library_id": 1, "album_key": "lumor"}] and len(converted) == 1
    [(event, _album, entry)] = logged
    assert (event, entry["count"], entry.get("undo_ref")) == ("files_convert", 2, None)
    assert entry["files"] == ["01 - Low Water.flac", "02 - Slack.flac"]
    assert entry["message"] == "Tide Tables: 2 files → FLAC"


def test_files_that_were_not_converted_fail_the_album_with_the_reason(monkeypatch, saves, logged):
    repository = Repository({"lumor": {**ALBUM, "rows": [_convert_row()]}})
    writer = _writer(monkeypatch, repository)
    repository.conversion_plan = lambda **kwargs: {"format": "flac", "files": [{"path": "/fixture/a/01.wv"}]}
    monkeypatch.setattr("music_app.services.musicbrainz_one_file_steps.OneFileSteps.convert_files",
                        lambda _steps, plan: "01.flac already exists, so the files were not converted.")
    _run(writer, actor_account_id=7, total_rows=1)
    assert [(event, entry.get("reason")) for event, _album, entry in logged] == [
        ("musicbrainz_write_failed", "01.flac already exists, so the files were not converted.")]


def test_a_tag_write_names_its_record_for_undo_each_field_read_before_and_after(monkeypatch, saves, logged):
    reads = [{"/fixture/a/02.flac": {"title": "Lantern Sng", "album_artist": "old", "total_discs": ""}},
             {"/fixture/a/02.flac": {"title": "Lantern Song", "album_artist": "Fixture Band", "total_discs": "1"}}]
    monkeypatch.setattr(writer_module, "read_fields", lambda updates: reads.pop(0))
    recorded = []
    monkeypatch.setattr(writer_module, "record_tag_write", lambda _config, **kwargs: recorded.append(kwargs) or "tags:5")
    _run(_writer(monkeypatch, Repository({"lumor": ALBUM})), actor_account_id=7, total_rows=3)

    [(event, _album, entry)] = logged
    assert (event, entry["undo_ref"]) == ("musicbrainz_correction", "tags:5")
    [kwargs] = recorded
    assert (kwargs["library_id"], kwargs["album_key"]) == (1, "lumor")
    assert {(field["track_id"], field["field"], field["old_value"], field["new_value"]) for field in kwargs["fields"]} \
        == {(2, "title", "Lantern Sng", "Lantern Song"), (2, "album_artist", "old", "Fixture Band"),
            (2, "total_discs", "", "1")}


class Repository:
    def __init__(self, albums=None, *, settings=None, total=4):
        self.albums = albums if albums is not None else {"lumor": ALBUM}
        self.settings = settings or {}
        self.total = total
        self.refreshed = []
        self.picked = []  # Whether each album's read took every row the user may pick.
        self.outcomes = []  # Of each write told of: the album, how many rows it tried and why it failed.
        self.failed_steps = []

    def write_albums(self, *, after, limit):
        keys = sorted(self.albums)
        start = 0 if after is None else keys.index(after[1]) + 1
        return [{"album_key": key, "sort_title": key, "row_count": 3} for key in keys[start:start + limit]]

    def album_write(self, *, album_key, picked=False):
        self.picked.append(picked)
        return self.albums[album_key]

    def refresh(self, *, album_ids):
        self.refreshed.append(list(album_ids))

    def record_write_outcome(self, *, library_id, album_key, rows, reason, observed_at):
        self.outcomes.append((album_key, len(rows), reason))

    def keep_step_failures(self, step_ids):
        self.failed_steps.extend(step_ids)

    def auto_submit(self):
        return self.settings

    def rows_to_write(self):
        return self.total

    # The CUE sheets' catch-up (test_musicbrainz_one_file_sheets): none here.
    def sheet_catch_up(self):
        return None

    def one_file_sheet_albums(self, *, after, limit):
        return []

    def save_sheet_catch_up(self, *, after, observed_at):
        pass


def _app(*, enabled, scanning=False):
    return SimpleNamespace(state=SimpleNamespace(
        config={"ALBUM_HAVEN_MB_FILE_WRITES_ENABLED": enabled}, library_state={"scan_in_progress": scanning}))


@pytest.fixture(autouse=True)
def no_file_steps(monkeypatch):
    """No test reaches a database for file steps unless it gives the writer its own."""
    monkeypatch.setattr(writer_module, "_file_steps", lambda _config: Steps())


class LooseEdits:
    """The stored loose-track titles the writer is owed, and those it reported written."""

    def __init__(self, *due):
        self.owed, self.marked, self.reads, self.steps, self.reasons = list(due), [], [], [], []

    def due(self, *, after, limit, picked, put_backs_only):
        self.reads.append((after, picked, put_backs_only))
        return [row for row in self.owed if row["track_id"] > after
                and (picked is None or row["track_id"] in {change["track_id"] for change in picked})
                and (row["changes"][0]["put_back"] or not put_backs_only)][:limit]

    def keep_loose(self, due):
        self.steps.append(("keep loose", due["track_id"]))

    def failed(self, due, *, now, reason):
        self.steps.append(("failed", due["track_id"]))
        self.reasons.append(reason)

    def written(self, due, *, now, run=None):
        self.steps.append(("written", due["track_id"]))
        self.marked.append((due["track_id"], due["changes"][0]["put_back"]))


class Tries:
    """The stored tries of started writes, as musicbrainz_write_tries keeps them (its own statements run in
    test_musicbrainz_write_tries_live)."""

    def __init__(self, *due):
        self.items = {item["item"]: item for item in due}
        self.started, self.left, self.waits, self.asked = [], [], [], 0

    def start_all(self, *, account_id, anew, now, limit):
        self.started.append((account_id, None, None, anew))
        # None: the writer reads the first page from the test's repository.
        return None, frozenset() if anew else frozenset(key for key, item in self.items.items() if item["attempts"])

    def start(self, *, account_id, albums, loose, now):
        self.started.append((account_id, albums, loose, True))

    def due(self, *, now, limit, done):
        self.asked += 1
        if done:
            self.done(done)
        return [dict(item) for item in self.items.values() if item["next_at"] <= now][:limit]

    def failed(self, *, library_id, account_id, rows, tried, reason, now, album_id=None, track_id=None):
        item = f"album:{album_id}" if album_id is not None else f"track:{track_id}"
        old = self.items.get(item) or {"attempts": 0, "reason": None}
        attempts = min(old["attempts"] + 1, write_tries.TRIES)
        self.items[item] = {**old, "item": item, "album_id": album_id, "track_id": track_id, "account_id": account_id,
                            "rows": rows, "attempts": attempts, "reason": reason, "next_at": now + write_tries.PAUSES[
                                attempts - 1] if attempts < write_tries.TRIES else NEVER}
        return write_tries.told(reason, {"attempts": attempts, "attempts_before": old["attempts"],
                                         "reason_before": old["reason"]})

    def done(self, done):
        self.left.append(dict(done))
        for item in done:
            self.items.pop(item, None)

    def wait(self, items, *, until):
        self.waits.append((list(items), until))
        for item in items:
            self.items[item]["next_at"] = until or NEVER


@pytest.fixture(autouse=True)
def tries(monkeypatch):
    """No test reaches a database for the tries of a started write."""
    stored = Tries()
    monkeypatch.setattr(writer_module, "_write_tries", lambda _config: stored)
    return stored


@pytest.fixture(autouse=True)
def loose_edits(monkeypatch):
    """No test reaches a database for loose tracks: the writer is owed the titles a test adds to ``owed``."""
    edits = LooseEdits()
    monkeypatch.setattr(writer_module, "_loose_edits", lambda _config: edits)
    return edits


@pytest.fixture
def saves(monkeypatch):
    """Every Edit Tags save the writer asks for; it completes at once without touching a file."""
    from music_app.routes import api_wave_a_asgi_routes

    calls = []

    async def run_edit_tags_payload(request, payload, *, history_scope, **_kwargs):
        calls.append((payload, history_scope))
        return {"ok": True}

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", run_edit_tags_payload)
    return calls


class _NoOpenSteps:
    def recover(self, **_options):
        return []


_STORED_FILE_STEPS = writer_module._file_steps


def _writer(monkeypatch, repository, *, enabled=True, now=NOW):
    monkeypatch.setattr(writer_module, "_repository", lambda _config: repository)
    if writer_module._file_steps is _STORED_FILE_STEPS:
        # A test that names no file steps has none open: the writer's retry never reaches a database here.
        monkeypatch.setattr(writer_module, "_file_steps", lambda _config: _NoOpenSteps())
    return MusicBrainzCorrectionsWriter(_app(enabled=enabled), now=lambda: now)


async def _finish(writer):
    await writer.write_requested()


def _run(writer, **kwargs):
    async def go():
        writer.start_run(**kwargs)
        await _finish(writer)

    asyncio.run(go())


def test_a_run_writes_each_album_as_one_save_by_its_actor_and_compares_it_again(monkeypatch, saves):
    repository = Repository({"lumor": ALBUM, "nadir": {**ALBUM, "album_id": 6}})
    writer = _writer(monkeypatch, repository)

    async def scenario():
        started = writer.start_run(actor_account_id=7, total_rows=6)
        assert started["running"] is True and started["rows"] == 6
        await _finish(writer)

    asyncio.run(scenario())

    assert [payload["updates"] for payload, _scope in saves] == [album_updates(ALBUM)[0]] * 2
    assert {(scope.library_id, scope.account_id, scope.origin_kind) for _payload, scope in saves} == {
        (1, 7, "background")}
    assert repository.refreshed == [[5], [6]]
    assert {key: writer.progress()[key] for key in ("written", "albums", "failed", "running")} == {
        "written": 6, "albums": 2, "failed": 0, "running": False}


def test_a_failed_album_keeps_its_rows_and_is_tried_again_once_at_the_next_write(monkeypatch, saves):
    from music_app.routes import api_wave_a_asgi_routes

    attempts, outcomes = [], [({"ok": False, "error": "locked"}, 409)]
    saved = api_wave_a_asgi_routes.run_edit_tags_payload

    async def failing_once(request, payload, *, history_scope, **kwargs):
        attempts.append(payload)
        if outcomes:
            return outcomes.pop()
        return await saved(request, payload, history_scope=history_scope, **kwargs)

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", failing_once)
    repository = Repository()
    writer = _writer(monkeypatch, repository)

    _run(writer, actor_account_id=7, total_rows=3)
    # Once per Write to files: its rows stay as they were (nothing decided, nothing compared again).
    assert len(attempts) == 1 and writer.progress()["failed"] == 1 and repository.refreshed == []

    _run(writer, actor_account_id=7, total_rows=3)
    assert len(attempts) == 2 and repository.refreshed == [[5]]
    assert {key: writer.progress()[key] for key in ("written", "failed")} == {"written": 3, "failed": 0}


def test_with_writing_off_the_route_refuses_and_nothing_starts(monkeypatch, saves):
    corrections = Corrections()
    corrections.write_count = lambda: 9
    built = app(writer_owner(), corrections)
    built.state.config["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED"] = False
    started = []
    built.state.musicbrainz_corrections_writer = SimpleNamespace(
        start_run=lambda **kwargs: started.append(kwargs), progress=lambda: None)

    status, payload = request(built, "POST", "/api/musicbrainz/corrections/write", json_body={"all": True})
    _status, queue = request(built, "GET", "/api/musicbrainz/corrections/edits?section=review")

    assert (status, payload["detail"]) == (409, WRITES_OFF)
    assert started == [] and saves == []
    assert queue["writes_enabled"] is False and queue["write_run"] is None


def test_with_writing_on_the_route_starts_one_run_as_the_session_owner(monkeypatch):
    corrections = Corrections()
    corrections.write_count = lambda: 9
    built = app(writer_owner(), corrections)
    built.state.config["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED"] = True
    started = []

    def start_run(**kwargs):
        started.append(kwargs)
        return {"id": "r1", "rows": kwargs["total_rows"], "running": True} if len(started) == 1 else None

    built.state.musicbrainz_corrections_writer = SimpleNamespace(start_run=start_run, progress=lambda: None)
    picked = {"album_key": "lumor", "field": "album_artist", "disc_number": 0, "track_number": 0,
              "current_value": "Fixture Singer", "proposed_value": "Fixture Band"}

    first = request(built, "POST", "/api/musicbrainz/corrections/write", json_body={"rows": [picked]})
    again = request(built, "POST", "/api/musicbrainz/corrections/write", json_body={"all": True})
    bad = request(built, "POST", "/api/musicbrainz/corrections/write", json_body={"all": False})

    assert first == (202, {"run": {"id": "r1", "rows": 1, "running": True}})
    assert started[0]["actor_account_id"] == 7 and started[0]["rows"] == [picked]
    assert again[0] == 409 and bad[0] == 400


def test_with_writing_off_a_run_stops_before_any_album_and_opens_no_file(monkeypatch, saves, tmp_path):
    fixture = tmp_path / "01.flac"
    fixture.write_bytes(b"fLaC fixture")
    before = (fixture.read_bytes(), fixture.stat().st_mtime_ns)
    opened = []
    real_open = open

    def watching_open(file, mode="r", *args, **kwargs):
        if any(flag in mode for flag in "wax+"):
            opened.append(str(file))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", watching_open)
    album = {**ALBUM, "tracks": [_track(str(fixture), 1, 1), _track(str(fixture), 1, 2)]}
    writer = _writer(monkeypatch, Repository({"lumor": album}), enabled=False)

    _run(writer, actor_account_id=7, total_rows=3)

    assert saves == [] and opened == []
    assert (fixture.read_bytes(), fixture.stat().st_mtime_ns) == before
    assert writer.progress()["albums"] == 0


def test_a_run_waits_while_a_scan_runs(monkeypatch, saves):
    writer = _writer(monkeypatch, Repository())
    writer._app.state.library_state["scan_in_progress"] = True
    monkeypatch.setattr(writer_module, "_SCAN_WAIT_SECONDS", 0.01)

    async def scenario():
        writer.start_run(actor_account_id=7, total_rows=3)
        writing = asyncio.create_task(_finish(writer))
        await asyncio.sleep(0.05)
        assert saves == []
        writer._app.state.library_state["scan_in_progress"] = False
        await writing

    asyncio.run(scenario())
    assert len(saves) == 1


SWITCHED_ON = {"library_id": 1, "auto_submit_bulks": True, "changed_at": NOW - timedelta(minutes=30),
               "changed_by_account_id": 7, "changed_by_owner": True}


def _hourly(monkeypatch, settings, *, enabled=True, **stored):
    clock = {"now": NOW}
    repository = Repository(settings=settings, **stored)
    monkeypatch.setattr(writer_module, "_repository", lambda _config: repository)
    writer = MusicBrainzCorrectionsWriter(_app(enabled=enabled), now=lambda: clock["now"])
    return writer, clock


def test_auto_submit_runs_every_hour_as_whoever_switched_it_on(monkeypatch, saves):
    writer, clock = _hourly(monkeypatch, SWITCHED_ON)

    async def scenario():
        assert await writer.auto_submit_if_due() is None  # Learns the next hour.
        clock["now"] = NOW + timedelta(minutes=29)
        assert await writer.auto_submit_if_due() is None
        clock["now"] = NOW + timedelta(minutes=31)
        run = await writer.auto_submit_if_due()
        await _finish(writer)
        return run

    run = asyncio.run(scenario())
    assert run["origin"] == "auto_submit" and run["rows"] == 4
    assert [scope.account_id for _payload, scope in saves] == [7]


def test_auto_submit_writes_loose_tracks_when_no_album_has_a_row_to_write(monkeypatch, loose_edits):
    # The count holds them too; with nothing at all to write, no run starts.
    writer, clock = _hourly(monkeypatch, SWITCHED_ON, albums={}, total=0)

    async def scenario():
        await writer.auto_submit_if_due()
        clock["now"] = NOW + timedelta(hours=1)
        nothing = await writer.auto_submit_if_due()
        loose_edits.owed.append(_loose_due())
        writer_module._repository(None).total = 1
        clock["now"] = NOW + timedelta(hours=2)
        run = await writer.auto_submit_if_due()
        await _finish(writer)
        return nothing, run

    nothing, run = asyncio.run(scenario())
    assert nothing is None
    assert run["origin"] == "auto_submit" and run["rows"] == 1
    assert (0, None, False) in loose_edits.reads, "every loose change that is owed"


@pytest.mark.parametrize("name", ("auto_submit", "rows_to_write"))
def test_the_stand_in_answers_the_hourly_run_as_the_stored_queue_does(name):
    # A read whose arguments change fails here, and not only in the app.
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository as Stored

    assert inspect.signature(getattr(Repository, name)).parameters.keys() == inspect.signature(
        getattr(Stored, name)).parameters.keys()


def test_picked_rows_are_written_whatever_the_setting_and_a_run_leaves_it_to_the_rows_read(monkeypatch, saves):
    # Picking rows and pressing Write to files is the user's own choice, as Apply is; otherwise each album's read
    # takes what the library's Data Corrections setting writes, read with its rows.
    repository = Repository()
    writer = _writer(monkeypatch, repository)
    _run(writer, actor_account_id=7, rows=[{**ALBUM["rows"][0], "album_key": "lumor"}], total_rows=1)
    _run(writer, actor_account_id=7, total_rows=3)
    assert repository.picked == [True, False] and len(saves) == 2


@pytest.mark.parametrize("settings,enabled,logged", [
    ({**SWITCHED_ON, "changed_by_owner": False}, True, "no longer owns the library"),
    (SWITCHED_ON, False, WRITES_OFF),
])
def test_auto_submit_does_nothing_and_says_why(monkeypatch, saves, caplog, settings, enabled, logged):
    writer, clock = _hourly(monkeypatch, settings, enabled=enabled)

    async def scenario():
        await writer.auto_submit_if_due()
        clock["now"] = NOW + timedelta(hours=2)
        with caplog.at_level(logging.INFO, logger=writer_module.__name__):
            return await writer.auto_submit_if_due()

    assert asyncio.run(scenario()) is None
    assert saves == [] and writer.progress() is None
    assert logged in caplog.text


def test_a_finished_run_is_dismissed_once_and_a_running_one_never(monkeypatch, saves):
    writer = _writer(monkeypatch, Repository())

    async def scenario():
        run = writer.start_run(actor_account_id=7, total_rows=3)
        assert writer.dismiss(run["id"]) is False
        await _finish(writer)
        return run

    run = asyncio.run(scenario())
    assert writer.dismiss(run["id"]) is True and writer.progress() is None
    assert musicbrainz_corrections_write.TAG_FIELDS["disc_total"] == "total_discs"


# A written track order renames each moved file: only its leading number changes, with the same padding.
def _ordered(names, moves, kind="track_order"):
    tracks = [{"path": f"/music/album/{name}", "disc_number": 1, "track_number": number}
              for number, name in enumerate(names, start=1)]
    rows = [{"field": "track_number", "disc_number": 1, "track_number": old, "current_value": str(old),
             "proposed_value": str(new), "kind": kind} for old, new in moves]
    return {"tracks": tracks, "rows": rows}


def _renames(album, existing=()):
    from music_app.services.musicbrainz_corrections_write import file_renames

    return file_renames(album, exists=lambda path: path in existing)


@pytest.mark.parametrize("name,new,renamed", [
    ("02 - Song.flac", 8, "08 - Song.flac"),
    ("2 Song.mp3", 10, "10 Song.mp3"),
    ("007-Song.ogg", 3, "003-Song.ogg"),
    ("02.flac", 1, "01.flac"),
    ("(02) - Song.mp3", 7, "(07) - Song.mp3"),  # a bracketed number keeps its brackets
])
def test_a_written_track_order_renames_only_the_leading_number_with_its_padding(name, new, renamed):
    album = _ordered(["01 - First.flac", name], [(2, new)])
    assert _renames(album) == [(f"/music/album/{name}", f"/music/album/{renamed}")]


def test_a_file_name_without_a_leading_number_is_left_alone():
    assert _renames(_ordered(["01 - First.flac", "Song.flac"], [(2, 3)])) == []


def test_files_that_swap_names_are_both_renamed():
    album = _ordered(["01.flac", "02.flac"], [(1, 2), (2, 1)])
    assert sorted(_renames(album)) == [("/music/album/01.flac", "/music/album/02.flac"),
                                       ("/music/album/02.flac", "/music/album/01.flac")]


def test_a_renumbered_extra_renames_its_file_from_the_number_it_leaves_but_a_disc_split_does_not():
    # The album's own song after a gap (12, then 8) is renamed like a moved track: "12 - Extra" becomes "08 - Extra".
    gap = {"tracks": [{"path": "/music/album/07 - Last.flac", "disc_number": 1, "track_number": 7},
                      {"path": "/music/album/12 - Extra.flac", "disc_number": 1, "track_number": 12}],
           "rows": [{"field": "track_number", "disc_number": 1, "track_number": 12, "current_value": "12",
                     "proposed_value": "8", "kind": "disc_track_number"}]}
    assert _renames(gap) == [("/music/album/12 - Extra.flac", "/music/album/08 - Extra.flac")]
    # A file not named by the number it leaves keeps its name.
    gap["tracks"][1]["path"] = "/music/album/Extra.flac"
    assert _renames(gap) == []
    # A track moving to another disc of the release ("14" is "1" of CD2) keeps its name: both discs share the folder.
    split = {"tracks": [{"path": "/music/album/14 - Second.flac", "disc_number": 1, "track_number": 14}],
             "rows": [{"field": "disc_number", "disc_number": 1, "track_number": 14, "current_value": "1",
                       "proposed_value": "2", "kind": "disc_split"},
                      {"field": "track_number", "disc_number": 1, "track_number": 14, "current_value": "14",
                       "proposed_value": "1", "kind": "disc_track_number"}]}
    assert _renames(split) == []


@pytest.mark.parametrize("names,moves,existing", [
    (["01.flac", "02.flac"], [(2, 3)], {"/music/album/03.flac"}),  # another file already has the name
    (["01 - A.flac", "02 - A.flac"], [(1, 3), (2, 3)], set()),  # two files would take one name
    (["01.flac", "02.flac"], [(1, 2)], set()),  # the file holding the name keeps it
])
def test_a_name_clash_stops_the_albums_write_with_a_readable_reason(names, moves, existing):
    with pytest.raises(AlbumNotWritable, match="would replace another file"):
        _renames(_ordered(names, moves), existing)


def test_a_broken_file_row_writes_no_tag_and_leaves_the_albums_other_rows_written():
    # Its file is removed by the file step, not by a tag: the album's tag rows are written without it.
    album = {**ALBUM, "rows": [*ALBUM["rows"], {**_row("file", "delete", 1, 2, "Lantern Sng"), "kind": "broken_file"}]}
    assert album_updates(album) == album_updates(ALBUM)
    assert album_updates(album, [{**album["rows"][-1], "album_key": "lumor"}]) == ({}, 0)


class Steps:
    """The file steps, with real renames in a throwaway folder and the record kept here."""

    def __init__(self, *, reason=None):
        self.events, self.reason = [], reason

    def record(self, *, library_id, album_key, kind, moves, request_id):
        self.events.append(("record", kind, request_id, [(move["source"], move["target"]) for move in moves]))
        return 1

    def finish(self, step_id, state, reason=None):
        self.events.append(("finish", state))
        return True

    def rename(self, step_id, moves, files=None):
        from music_app.services.musicbrainz_file_steps import execute_renames

        if self.reason:
            return self.reason
        (files or execute_renames)(moves)
        self.events.append(("renamed", step_id))
        return None

    def recover(self, **options):
        self.events.append(("recover", *options.items()))
        return list(getattr(self, "open_steps", ()))

    def relocate(self, *, library_id, album_key, move, recorded=None):
        self.events.append(("relocate", dict(move)))
        return getattr(self, "refusals", {}).get(move["source"])

    def keep_folder(self, *, library_id, album_key, track, reason):
        self.events.append(("keep", track["track_id"], reason))

    def remove_broken(self, *, library_id, album_key, track):
        self.events.append(("remove", track["path"]))
        return self.refusals.get(track["path"]) if hasattr(self, "refusals") else None


def _ordered_album(tmp_path, names=("01 - Opening.flac", "02 - Middle.flac", "12 - Extra.flac")):
    for name in names:
        (tmp_path / name).write_bytes(b"audio")
    tracks = [_track(str(tmp_path / name), 1, number) for number, name in zip((1, 2, 12), names)]
    rows = [{**_row("track_number", "8", 1, 12, "12"), "kind": "disc_track_number"},
            {**_row("track_number", "3", 1, 2, "2"), "kind": "track_order"},
            {**_row("track_number", "2", 1, 1, "1"), "kind": "track_order"}]
    return {"library_id": 1, "album_id": 5, "rows": rows, "tracks": tracks}


def _with_steps(monkeypatch, steps):
    monkeypatch.setattr(writer_module, "_file_steps", lambda _config: steps)
    return steps


def test_unfinished_file_steps_are_tried_again_by_the_writers_task_with_no_run_asked_for(monkeypatch):
    steps = _with_steps(monkeypatch, Steps())
    clock = {"now": NOW}
    monkeypatch.setattr(writer_module, "_repository", lambda _config: Repository({}))
    writer = MusicBrainzCorrectionsWriter(_app(enabled=True), now=lambda: clock["now"])

    def passes(minutes):
        clock["now"] += timedelta(minutes=minutes)
        before = len(steps.events)
        asyncio.run(writer.write_requested())
        return steps.events[before:]

    # At the start, then every five minutes; only steps left alone for two minutes, so none another request is
    # making right now.
    retry = ("recover", ("idle_seconds", 120))
    assert passes(0) == [retry] and passes(1) == [] and passes(4) == [retry]
    # While a step stays open (a locked original, an offline drive) the wait doubles, up to an hour.
    steps.open_steps = [(4, None)]
    assert passes(5) == [retry]
    assert passes(5) == [] and passes(5) == [retry]
    assert passes(19) == [] and passes(1) == [retry]
    assert passes(39) == [] and passes(1) == [retry]
    assert passes(59) == [] and passes(1) == [retry]
    assert passes(59) == [] and passes(1) == [retry], "never longer than an hour"
    # Nothing left open: back to five minutes.
    steps.open_steps = []
    assert passes(60) == [retry] and passes(5) == [retry]


def test_nothing_is_recovered_or_moved_while_writing_to_files_is_off(monkeypatch, saves):
    steps = _with_steps(monkeypatch, Steps())
    writer = _writer(monkeypatch, Repository({"lumor": ALBUM}), enabled=False)

    _run(writer, actor_account_id=7, total_rows=3)
    asyncio.run(writer.write_requested())

    assert steps.events == [] and saves == []


def test_a_written_track_order_renames_its_files_once_the_tags_are_saved(monkeypatch, saves, tmp_path, logged):
    steps = _with_steps(monkeypatch, Steps())
    _run(_writer(monkeypatch, Repository({"lumor": _ordered_album(tmp_path)})), actor_account_id=7, total_rows=3)

    assert sorted(path.name for path in tmp_path.iterdir()) == ["02 - Opening.flac", "03 - Middle.flac",
                                                                "08 - Extra.flac"]
    [(payload, _scope)] = saves
    record = next(event for event in steps.events if event[0] == "record")
    assert record[1] == "rename" and payload["client_request_id"] == record[2], "the step waits on this save"
    assert [event[0] for event in steps.events] == ["recover", "record", "renamed"], \
        "recorded before the tags are written, renamed after"
    renamed = next(entry for event, _album, entry in logged if event == "file_rename")
    assert renamed["count"] == 3 and all("/" not in part and "\\" not in part
                                         for part in renamed["message"].split(" → "))


def test_a_tag_save_that_fails_cancels_its_renames(monkeypatch, tmp_path):
    from music_app.routes import api_wave_a_asgi_routes

    async def failing(request, payload, *, history_scope, **_kwargs):
        return {"ok": False, "error": "refused"}

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", failing)
    steps = _with_steps(monkeypatch, Steps())
    writer = _writer(monkeypatch, Repository({"lumor": _ordered_album(tmp_path)}))
    _run(writer, actor_account_id=7, total_rows=3)

    assert ("finish", "cancelled") in steps.events and not any(event[0] == "renamed" for event in steps.events)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["01 - Opening.flac", "02 - Middle.flac",
                                                                "12 - Extra.flac"]
    assert writer.progress()["failed"] == 1


def test_a_name_clash_stops_the_album_before_any_tag_is_written(monkeypatch, saves, tmp_path):
    steps = _with_steps(monkeypatch, Steps())
    album = _ordered_album(tmp_path)
    (tmp_path / "03 - Middle.flac").write_bytes(b"another song")
    writer = _writer(monkeypatch, Repository({"lumor": album}))
    _run(writer, actor_account_id=7, total_rows=3)

    assert saves == [] and [event[0] for event in steps.events] == ["recover"]
    assert writer.progress()["failed"] == 1


def test_renames_that_fail_after_the_tags_are_saved_count_the_album_as_failed(monkeypatch, saves, tmp_path, caplog):
    _with_steps(monkeypatch, Steps(reason="02 - Middle.flac could not be renamed: in use."))
    writer = _writer(monkeypatch, Repository({"lumor": _ordered_album(tmp_path)}))
    with caplog.at_level(logging.WARNING):
        _run(writer, actor_account_id=7, total_rows=3)

    assert writer.progress()["failed"] == 1
    assert "02 - Middle.flac could not be renamed: in use." in caplog.text


def test_an_album_without_a_track_order_records_no_step(monkeypatch, saves):
    steps = _with_steps(monkeypatch, Steps())
    _run(_writer(monkeypatch, Repository()), actor_account_id=7, total_rows=3)
    assert [event[0] for event in steps.events] == ["recover"] and "client_request_id" not in saves[0][0]


def _broken_album(*, with_tag_change=True):
    tracks = [_track("/fixture/a/01.flac", 1, 1), _track("/fixture/a/02.flac", 1, 2), _track("/fixture/a/03.flac", 1, 3)]
    rows = [{**_row("file", "delete", 1, 2, "Silent"), "kind": "broken_file"},
            {**_row("file", "delete", 1, 3, "Quiet"), "kind": "broken_file"}]
    if with_tag_change:
        rows.append({**_row("title", "Lantern Song", 1, 1, "Lantern"), "kind": "track_title"})
    return {"library_id": 1, "album_id": 5, "rows": rows, "tracks": tracks}


def test_the_broken_files_picked_are_their_tracks_with_files():
    album = _broken_album()
    assert [track["path"] for track in broken_files(album)] == ["/fixture/a/02.flac", "/fixture/a/03.flac"]
    assert [track["path"] for track in broken_files(album, [album["rows"][1]])] == ["/fixture/a/03.flac"]
    assert broken_files({**album, "tracks": [{**_track("", 1, 2)}]}) == []


@pytest.mark.parametrize("with_tag_change", [True, False])
def test_approved_broken_files_are_removed_after_the_albums_tags_are_written(monkeypatch, saves, with_tag_change,
                                                                           logged):
    steps = _with_steps(monkeypatch, Steps())
    repository = Repository({"lumor": _broken_album(with_tag_change=with_tag_change)})
    writer = _writer(monkeypatch, repository)
    _run(writer, actor_account_id=7, total_rows=3)

    assert len(saves) == (1 if with_tag_change else 0)
    assert [event for event in steps.events if event[0] == "remove"] == [
        ("remove", "/fixture/a/02.flac"), ("remove", "/fixture/a/03.flac")]
    assert repository.refreshed == [[5]], "the removed tracks' rows leave the queue"
    assert writer.progress()["failed"] == 0 and writer.progress()["written"] == (3 if with_tag_change else 2)
    assert [entry["files"] for event, _album, entry in logged if event == "file_remove"] == [
        ["/fixture/a/02.flac", "/fixture/a/03.flac"]]


def test_a_broken_file_that_stays_leaves_its_row_waiting_and_the_album_failed(monkeypatch, saves, caplog):
    steps = _with_steps(monkeypatch, Steps())
    steps.refusals = {"/fixture/a/02.flac": "02.flac plays now, so it was not removed."}
    repository = Repository({"lumor": _broken_album()})
    writer = _writer(monkeypatch, repository)
    with caplog.at_level(logging.WARNING):
        _run(writer, actor_account_id=7, total_rows=3)

    assert ("remove", "/fixture/a/03.flac") in steps.events, "one refusal does not stop the album's other removals"
    assert "02.flac plays now, so it was not removed." in caplog.text
    assert repository.refreshed == [[5]] and writer.progress()["failed"] == 1


def _titled(names, titles, moves=()):
    album = _ordered(names, moves)
    album["rows"] += [{"field": "title", "disc_number": 1, "track_number": number, "current_value": "old",
                       "proposed_value": title, "kind": "track_title"} for number, title in titles]
    return album


@pytest.mark.parametrize("name,title,renamed", [
    ("09 -  .mp3", "Amoevha", "09 - Amoevha.mp3"),  # an empty title part takes the written title
    ("01 - Lantern Sng.flac", "Lantern Song", "01 - Lantern Song.flac"),
    ("001 - Old.flac", 'Why? / Because: "Yes"', "001 - Why Because Yes.flac"),  # made safe for the file system
    ("01 - Old.flac", "Trailing dots...", "01 - Trailing dots.flac"),
    ("(01) - Old.mp3", "Lantern Song", "(01) - Lantern Song.mp3"),
])
def test_a_written_title_renames_the_title_part_keeping_the_leading_number(name, title, renamed):
    assert _renames(_titled([name], [(1, title)])) == [(f"/music/album/{name}", f"/music/album/{renamed}")]


@pytest.mark.parametrize("name", ["Old Song.flac", "01 Old Song.flac", "01-Old.flac", "01 - .flac"])
def test_a_name_without_the_number_dash_title_pattern_or_already_right_is_left_alone(name):
    title = "" if name == "01 - .flac" else "New Song"
    assert _renames(_titled([name], [(1, title)] if title else [])) == []


def test_a_written_order_and_title_together_change_both_parts():
    album = _titled(["01 - First.flac", "02 - Secnd.flac"], [(2, "Second")], moves=[(1, 2), (2, 1)])
    assert sorted(_renames(album)) == [("/music/album/01 - First.flac", "/music/album/02 - First.flac"),
                                       ("/music/album/02 - Secnd.flac", "/music/album/01 - Second.flac")]


def test_a_title_that_would_take_another_files_name_stops_the_album():
    from music_app.services.musicbrainz_corrections_write import AlbumNotWritable

    with pytest.raises(AlbumNotWritable, match="would replace another file"):
        _renames(_titled(["01 - Song.flac"], [(1, "Other")]), existing={"/music/album/01 - Other.flac"})


def test_an_unpicked_title_renames_nothing():
    from music_app.services.musicbrainz_corrections_write import file_renames

    album = _titled(["01 - Old.flac"], [(1, "New")])
    assert file_renames(album, [], exists=lambda _path: False) == []


BONUS_ROW = {**_row("bonus_disc", "box:2", current="harbor"), "kind": "bonus_disc_of_album"}


class BonusRepository(Repository):
    """The album "lumor" with its approved bonus-disc item for "harbor", read again by key."""

    def __init__(self, item):
        super().__init__({"lumor": {"library_id": 1, "album_id": 5, "rows": [BONUS_ROW], "tracks": []}})
        self.item, self.item_reads = item, []

    def bonus_disc_item(self, *, album_key, bonus_key, value):
        self.item_reads.append((album_key, bonus_key, value))
        return self.item


def _bonus_item(tmp_path):
    main, bonus = tmp_path / "Ten Floors Below", tmp_path / "Nine Nights After"
    for folder, names in ((main, ("01 - Glass Stairwell.flac",)), (bonus, ("01 - Night One.flac",))):
        folder.mkdir()
        for name in names:
            (folder / name).write_bytes(b"audio")
    return {"library_id": 1, "main_album_id": 5, "bonus_album_id": 6, "disc_position": 2,
            "media": [{"position": 1, "title": None}, {"position": 2, "title": None}],
            "main": {"title": "Ten Floors Below", "album_artist": "Lanternfish Orchard", "year": 2008, "genres": [],
                     "folder": str(main), "tracks": [{"track_id": 1, "path": str(main / "01 - Glass Stairwell.flac")}]},
            "bonus": {"title": "Nine Nights After", "folder": str(bonus),
                      "tracks": [{"track_id": 10, "path": str(bonus / "01 - Night One.flac")}]}}


def test_an_approved_bonus_disc_item_saves_both_albums_then_moves_their_files_into_disc_folders(
        monkeypatch, saves, tmp_path, logged):
    steps = _with_steps(monkeypatch, Steps())
    repository = BonusRepository(_bonus_item(tmp_path))
    _run(_writer(monkeypatch, repository), actor_account_id=7, total_rows=1)

    main = tmp_path / "Ten Floors Below"
    assert repository.item_reads == [("lumor", "harbor", "box:2")]
    # The main album's disc tags first, then the bonus album's: its save is the one the moves wait on.
    assert [payload["album"]["key"] for payload, _scope in saves] == ["lumor", "harbor"]
    assert saves[1][0]["updates"] == {str(tmp_path / "Nine Nights After" / "01 - Night One.flac"): {
        "album": "Ten Floors Below", "album_artist": "Lanternfish Orchard", "year": "2008", "disc_number": "2",
        "total_discs": "2", "disc_subtitle": "Nine Nights After"}}
    record = next(event for event in steps.events if event[0] == "record")
    assert record[1] == "move" and saves[1][0]["client_request_id"] == record[2]
    assert [event[0] for event in steps.events] == ["recover", "record", "renamed"]
    assert sorted(str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*.flac")) == [
        str(main.relative_to(tmp_path) / "CD1 - Ten Floors Below" / "01 - Glass Stairwell.flac"),
        str(main.relative_to(tmp_path) / "CD2 - Nine Nights After" / "01 - Night One.flac")]
    assert not (tmp_path / "Nine Nights After").exists(), "the emptied bonus folder is removed"
    assert repository.refreshed == [[6], [5]]
    [(event, _album, entry)] = [item for item in logged if item[0] == "file_move"]
    assert entry["message"] == ("01 - Glass Stairwell.flac → CD1 - Ten Floors Below; "
                                "01 - Night One.flac → CD2 - Nine Nights After") and entry["count"] == 2


def test_a_bonus_disc_item_that_cannot_move_cleanly_writes_nothing(monkeypatch, saves, tmp_path, caplog):
    steps = _with_steps(monkeypatch, Steps())
    item = _bonus_item(tmp_path)
    (tmp_path / "Nine Nights After" / "album.cue").write_text("FILE")
    _run(_writer(monkeypatch, BonusRepository(item)), actor_account_id=7, total_rows=1)

    assert saves == [] and [event[0] for event in steps.events] == ["recover"]
    assert "CUE sheet" in caplog.text
    assert (tmp_path / "Nine Nights After" / "01 - Night One.flac").exists()


def test_a_bonus_disc_item_that_no_longer_holds_writes_nothing_and_is_compared_again(monkeypatch, saves):
    repository = BonusRepository(None)
    _run(_writer(monkeypatch, repository), actor_account_id=7, total_rows=1)

    assert saves == [] and repository.refreshed == [[5]]


def test_a_bonus_disc_row_writes_no_tag_of_its_own():
    album = {**ALBUM, "rows": [*ALBUM["rows"], BONUS_ROW]}
    assert album_updates(album) == album_updates(ALBUM)


def _shared_place(extra_file):
    """Track 1 held twice on an untagged disc: the release song (id 1) and the album's own song (id 11)."""
    tracks = [_track("/fixture/a/01 Opening.mp3", 1, 1), {**_track(f"/fixture/a/{extra_file}", 1, 1), "track_id": 11}]
    rows = [{**_row("track_number", "11", 1, 1, "1"), "kind": "disc_track_number", "local_track_id": 11},
            {**_row("title", "Opening", 1, 1, "opening"), "kind": "case", "local_track_id": 1}]
    return {"library_id": 1, "album_id": 5, "rows": rows, "tracks": tracks}


def test_a_row_naming_its_track_writes_that_track_alone_where_two_share_a_place():
    updates, count = album_updates(_shared_place("11 Night One.mp3"))
    assert (updates, count) == ({"/fixture/a/01 Opening.mp3": {"title": "Opening"},
                                 "/fixture/a/11 Night One.mp3": {"track_number": "11"}}, 2)


@pytest.mark.parametrize("extra_file,renamed", [
    ("11 Night One.mp3", None),  # the file already says its new number
    ("01 Night One.mp3", "11 Night One.mp3"),  # the file says the number it leaves
    ("Night One.mp3", None),
])
def test_a_renumbered_track_at_a_shared_place_renames_its_file_only_from_its_old_number(extra_file, renamed):
    renames = _renames(_shared_place(extra_file))
    assert renames == ([] if renamed is None else [(f"/fixture/a/{extra_file}", f"/fixture/a/{renamed}")])


def _untagged_reordered():
    """Three files with no disc or track tags, numbered by their names; the track order swaps the first two, each
    row naming its file."""
    tracks = [{"track_id": track_id, "path": f"/fixture/a/({number:02d}) - {title}.mp3", "disc_number": None,
               "track_number": None} for track_id, number, title in ((21, 1, "Moon Road"), (22, 2, "Harbor Lights"),
                                                                    (23, 3, "Low Tide"))]
    rows = [{**_row("track_number", proposed, 1, place, ""), "kind": "track_order", "local_track_id": track_id}
            for place, proposed, track_id in ((1, "2", 21), (2, "1", 22), (3, "3", 23))]
    return {"library_id": 1, "album_id": 5, "rows": rows, "tracks": tracks}


def test_an_untagged_files_track_order_tags_and_renames_the_file_its_row_names():
    updates, count = album_updates(_untagged_reordered())
    assert (updates, count) == ({"/fixture/a/(01) - Moon Road.mp3": {"track_number": "2"},
                                 "/fixture/a/(02) - Harbor Lights.mp3": {"track_number": "1"},
                                 "/fixture/a/(03) - Low Tide.mp3": {"track_number": "3"}}, 3)
    assert sorted(_renames(_untagged_reordered())) == [
        ("/fixture/a/(01) - Moon Road.mp3", "/fixture/a/(02) - Moon Road.mp3"),
        ("/fixture/a/(02) - Harbor Lights.mp3", "/fixture/a/(01) - Harbor Lights.mp3")]


def test_an_artist_rename_writes_the_album_artist_and_each_track_artist_under_the_old_name():
    tracks = [{**_track("/fixture/a/01 Song.mp3", 1, 1), "artist": "LMN"},
              {**_track("/fixture/a/02 Duet.mp3", 1, 2), "artist": "Guest Singer"}]
    rows = [{**_row("album_artist", "Lund Moor Nash", current="LMN"), "kind": "artist_rename"}]
    updates, count = album_updates({"library_id": 1, "album_id": 5, "rows": rows, "tracks": tracks})
    assert (updates, count) == ({"/fixture/a/01 Song.mp3": {"album_artist": "Lund Moor Nash", "artist": "Lund Moor Nash"},
                                 "/fixture/a/02 Duet.mp3": {"album_artist": "Lund Moor Nash"}}, 1)


def test_an_artist_rename_matches_the_old_name_in_any_case_as_the_shown_value_does():
    # The store shows the rename on a track by SQL lower(); the writer matches the same tracks, so what the queue
    # shows is what is written: a case-only difference matches, a spelling the lower case keeps apart ("ß", "ss")
    # does not.
    tracks = [{**_track("/fixture/a/01 Song.mp3", 1, 1), "artist": "lmn"},
              {**_track("/fixture/a/02 Street.mp3", 1, 2), "artist": "Straße Band"}]
    rows = [{**_row("album_artist", "Lund Moor Nash", current="LMN"), "kind": "artist_rename"}]
    updates, _count = album_updates({"library_id": 1, "album_id": 5, "rows": rows, "tracks": tracks})
    assert updates["/fixture/a/01 Song.mp3"]["artist"] == "Lund Moor Nash"
    renamed = [{**_row("album_artist", "Avenue Band", current="STRASSE BAND"), "kind": "artist_rename"}]
    updates, _count = album_updates({"library_id": 1, "album_id": 5, "rows": renamed, "tracks": tracks})
    assert "artist" not in updates["/fixture/a/02 Street.mp3"]


def _found_album(*, parent="X:\\Library\\Scores", with_tag_change=False):
    tracks = [{**_track("/fixture/shared/05 - Lantern.flac", 1, 1), "title": "Lantern Song"}]
    rows = [{**_row("folder", "1:7", 1, 1, "shared"), "kind": "release_folder", "local_track_id": 1,
             "move_parent": parent, "move_folder": "2019 - Various Artists - Northern Tales"}]
    if with_tag_change:
        rows.append({**_row("title", "Lantern Song", 1, 1, "Lantern"), "kind": "track_title"})
    return {"library_id": 1, "album_id": 5, "rows": rows, "tracks": tracks}


def test_a_found_tracks_move_is_its_file_into_the_named_folder_as_the_releases_track():
    album = _found_album()
    assert folder_moves(album) == [{"track_id": 1, "source": "/fixture/shared/05 - Lantern.flac",
                                    "parent_path": "X:\\Library\\Scores",
                                    "folder_name": "2019 - Various Artists - Northern Tales",
                                    "file_name": "07 - Lantern Song.flac"}]
    assert folder_moves(_found_album(parent=None)) == [], "no folder named: nothing moves"
    assert folder_moves(album, [{**album["rows"][0], "proposed_value": "other"}]) == [], "not picked"


@pytest.mark.parametrize("with_tag_change", [True, False])
def test_an_approved_found_track_moves_after_its_albums_tags_are_written(monkeypatch, saves, with_tag_change, logged):
    steps = _with_steps(monkeypatch, Steps())
    repository = Repository({"lumor": _found_album(with_tag_change=with_tag_change)})
    writer = _writer(monkeypatch, repository)
    _run(writer, actor_account_id=7, total_rows=2 if with_tag_change else 1)

    assert len(saves) == (1 if with_tag_change else 0)
    assert [event[1]["file_name"] for event in steps.events if event[0] == "relocate"] == ["07 - Lantern Song.flac"]
    assert repository.refreshed == [[5]], "its folder row leaves the queue once its folder is its own"
    assert writer.progress()["failed"] == 0
    [entry] = [entry for event, _album, entry in logged if event == "file_move"]
    assert entry["files"][0].endswith("07 - Lantern Song.flac") and " → " in entry["message"]


def test_a_found_track_that_stays_leaves_its_album_failed_with_why(monkeypatch, saves, caplog):
    steps = _with_steps(monkeypatch, Steps())
    steps.refusals = {"/fixture/shared/05 - Lantern.flac": "That folder doesn't exist"}
    writer = _writer(monkeypatch, Repository({"lumor": _found_album()}))
    with caplog.at_level(logging.WARNING):
        _run(writer, actor_account_id=7, total_rows=1)

    assert writer.progress()["failed"] == 1
    assert "That folder doesn't exist" in caplog.text


def _spread_album(*, parent=None):
    def track(track_id, number, folder):
        return {"track_id": track_id, "disc_number": 1, "track_number": number, "title": f"Song {number}",
                "path": f"{folder}/0{number} - Song {number}.flac", "folder": folder, "root_kind": "main_library"}
    tracks = [track(1, 1, "X:/Music/Ember"), track(2, 2, "X:/Music/Ember"), track(3, 3, "X:/Music/Ember"),
              track(4, 4, "X:/Inbox/Ember extra"), track(5, 5, "X:/Inbox/Ember extra/CD2")]
    rows = [{**_row("folder", "Ember", 0, 0, "Ember extra"), "kind": "album_folder", "local_track_id": 4,
             "move_parent": parent, "move_folder": None}]
    return {"library_id": 1, "album_id": 5, "rows": rows, "tracks": tracks}


def test_an_outside_folders_files_move_into_the_album_folder_keeping_their_names_and_disc_folders():
    assert album_folder_moves(_spread_album()) == [
        {"track_id": 4, "source": "X:/Inbox/Ember extra/04 - Song 4.flac", "parent_path": "X:/Music/Ember",
         "folder_name": "", "file_name": "04 - Song 4.flac"},
        {"track_id": 5, "source": "X:/Inbox/Ember extra/CD2/05 - Song 5.flac", "parent_path": "X:/Music/Ember",
         "folder_name": "CD2", "file_name": "05 - Song 5.flac"}]
    named = album_folder_moves(_spread_album(parent="X:/Music/Ember (Deluxe)"))
    assert {move["parent_path"] for move in named} == {"X:/Music/Ember (Deluxe)"}, "the folder the user named"
    album = _spread_album()
    assert album_folder_moves(album, [{**album["rows"][0], "proposed_value": "other"}]) == [], "not picked"


@pytest.mark.parametrize("custom", [False, True])
def test_the_folder_a_found_tracks_row_shows_is_the_one_its_file_goes_to(custom):
    from music_app.services.musicbrainz_corrections_postgres import _page_album

    album = _found_album()
    album["rows"][0].update(move_folder="2019 - - Northern Tales", move_folder_custom=custom, folder_year=2019,
                            folder_artist=None, folder_album="Northern Tales", folder_edition=None, folder_compilation=True)
    page = _page_album({"album_title": "Northern Tales", "tag_title": "Northern Tales", **album["rows"][0], "rows": album["rows"]}, None)
    [row] = page["rows"]
    shown = row["move_folder"] if row["move_folder_custom"] else page["folder_name"]
    assert shown == ("2019 - - Northern Tales" if custom else "2019 - Various Artists - Northern Tales")
    assert folder_moves(album)[0]["folder_name"] == shown, "a name stored before is not the user's own"


@pytest.mark.parametrize("current", ["Ember extra", "Ember"])
def test_the_folder_an_outside_folders_row_shows_is_the_one_its_files_go_to(current):
    # Two folders may have one name: they are told apart by the folders above them, and the smaller one's files move.
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    album = _spread_album()
    for track in album["tracks"][3:]:
        track.update(folder=track["folder"].replace("Ember extra", current), path=track["path"].replace("Ember extra", current))
    album["rows"][0]["current_value"] = current
    moves = album_folder_moves(album)
    assert [(move["source"], move["parent_path"]) for move in moves] == [
        (f"X:/Inbox/{current}/04 - Song 4.flac", "X:/Music/Ember"), (f"X:/Inbox/{current}/CD2/05 - Song 5.flac", "X:/Music/Ember")]

    class Files:
        def execute(self, _statement, _params):
            return self

        def fetchall(self):
            return [{"album_key": "lumor", **track} for track in album["tracks"]]

    repository = MusicBrainzCorrectionsPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "unused"}, connect=lambda _url: None)
    repository._add_move_homes(Files(), [{"album_key": "lumor", "rows": album["rows"]}])
    [row] = album["rows"]
    assert row["move_home"] == moves[0]["parent_path"]
    assert row["move_from"] == ("Inbox/Ember" if current == "Ember" else current)


def test_an_outside_folder_already_moved_or_renamed_moves_nothing():
    album = _spread_album()
    for track in album["tracks"]:
        track.update(folder="X:/Music/Ember", path=track["path"].replace("X:/Inbox/Ember extra", "X:/Music/Ember"))
    assert album_folder_moves(album) == []


def _stayed(change):
    """The album's approved outside folder after ``change`` to its songs since the row was stored."""
    album = _spread_album()
    for track in album["tracks"][3:]:
        track.update({key: value(track) for key, value in change.items()})
    return album


_NO_LONGER_A_MOVE = [
    ({"title": lambda track: f"Song {track['track_number'] - 3}"}, "FOLDER_HOLDS_COPIES"),
    ({"track_number": lambda track: track["track_number"] - 3}, "FOLDER_PLACE_TAKEN"),
    ({"disc_number": lambda _track: 2}, "FOLDER_IS_A_DISC"),
    # The disc folders of one album folder.
    ({"disc_number": lambda _track: 2, "folder": lambda _track: "X:/Music/Ember extra"}, "FOLDER_IS_A_DISC"),
]


@pytest.mark.parametrize(("change", "why"), _NO_LONGER_A_MOVE)
def test_an_approved_row_of_copies_a_disc_or_a_taken_place_moves_nothing_and_says_why(monkeypatch, saves, logged, change, why):
    from music_app.services import album_separation

    steps, repository = _with_steps(monkeypatch, Steps()), Repository({"lumor": _stayed(change)})
    writer = _writer(monkeypatch, repository)
    _run(writer, actor_account_id=7, total_rows=1)

    reason = getattr(album_separation, why)
    assert steps.events and [event for event in steps.events if event[0] in ("relocate", "keep")] == [("keep", 4, reason)]
    assert writer.progress()["failed"] == 1 and repository.refreshed == [], "its row stays, with the reason"
    assert [entry["reason"] for event, _album, entry in logged if event == "musicbrainz_write_failed"] == [reason]
    assert repository.outcomes == [("lumor", len(repository.albums["lumor"]["rows"]), reason)], "and its rows say so"


def test_an_approved_row_of_two_discs_side_by_side_moves_nothing():
    album = _spread_album()
    for track, folder in zip(album["tracks"][3:], ("X:/Inbox/Ember CD1", "X:/Inbox/Ember CD2")):
        track.update(folder=folder, path=f"{folder}/0{track['track_id']} - Song.flac")
    album["rows"][0].update(current_value="Ember CD1")
    assert album_folder_moves(album) == [], "the second disc would land beside the album folder"


def test_an_approved_outside_folder_moves_its_files_and_writes_no_tag(monkeypatch, saves):
    steps = _with_steps(monkeypatch, Steps())
    writer = _writer(monkeypatch, Repository({"lumor": _spread_album()}))
    _run(writer, actor_account_id=7, total_rows=1)

    assert saves == []
    assert [event[1]["source"] for event in steps.events if event[0] == "relocate"] == [
        "X:/Inbox/Ember extra/04 - Song 4.flac", "X:/Inbox/Ember extra/CD2/05 - Song 5.flac"]
    assert writer.progress()["failed"] == 0


@pytest.mark.parametrize(("field", "kind", "step", "when"), [("split", "one_file_split", "split", "before"),
                                                       ("cue", "one_file_cue", "cue", "before"),
                                                       ("split", "one_file_split", "split", "during")])
def test_an_approval_whose_file_changed_writes_nothing_and_its_row_waits_for_approval_again(monkeypatch, field, kind,
                                                                                            step, when):
    from music_app.services import musicbrainz_one_file_steps
    from music_app.services.musicbrainz_one_file_steps import ApprovalOutdated

    changed = ApprovalOutdated("Harbor Lights.iso.wv changed after it was approved, so nothing was written. "
                               "Approve it again.")

    class Repository:
        decided = []

        def one_file_plan(self, *, library_id, album_key, part=0):
            return {"library_id": library_id, "album_key": album_key, "path": "X:/Album/Harbor Lights.iso.wv"}

        def decide(self, **kwargs):
            self.decided.append(kwargs)
            return 1

    checked = []

    class ChangedFileSteps:
        def __init__(self, _config):
            pass

        def outdated(self, plan, kind):
            checked.append(kind)
            return changed if when == "before" else None

        def split(self, plan):
            # The file changed while it was being converted: the step wrote nothing and says so.
            assert when == "during", "nothing is split"
            return changed

        def write_cue(self, plan, **_kwargs):
            raise AssertionError("no CUE sheet is written")

    repository = Repository()
    writer = _writer(monkeypatch, repository)
    monkeypatch.setattr(musicbrainz_one_file_steps, "OneFileSteps", ChangedFileSteps)
    row = {"kind": kind, "field": field, "disc_number": 0, "track_number": 0, "current_value": "Harbor Lights.iso.wv",
           "proposed_value": "3"}

    reason = writer._write_one_file({"library_id": 7}, "harbor", [row])

    assert reason.endswith("Approve it again.") and checked == [step]
    [decided] = repository.decided
    assert (decided["decision"], decided["from_states"]) == (None, ("approved",)), "its approval is cleared"
    assert decided["rows"] == [{"album_key": "harbor", "field": field, "disc_number": 0, "track_number": 0,
                                "current_value": "Harbor Lights.iso.wv", "proposed_value": "3"}]


def test_a_split_that_fails_for_another_reason_keeps_its_approval(monkeypatch):
    from music_app.services import musicbrainz_one_file_steps

    class Repository:
        decided = []

        def one_file_plan(self, *, library_id, album_key, part=0):
            return {"library_id": library_id, "album_key": album_key, "path": "X:/Album/Harbor Lights.iso.wv"}

        def decide(self, **kwargs):
            self.decided.append(kwargs)
            return 1

    class FailingSteps:
        def __init__(self, _config):
            pass

        def outdated(self, plan, kind):
            return None

        def split(self, plan):
            return "There is not enough free disk space to convert this album."

    repository = Repository()
    writer = _writer(monkeypatch, repository)
    monkeypatch.setattr(musicbrainz_one_file_steps, "OneFileSteps", FailingSteps)
    row = {"kind": "one_file_split", "field": "split", "disc_number": 0, "track_number": 0,
           "current_value": "Harbor Lights.iso.wv", "proposed_value": "3"}
    assert writer._write_one_file({"library_id": 7}, "harbor", [row]).startswith("There is not enough")
    assert repository.decided == [], "it stays approved and is tried again"


class _SheetFirstSteps:
    """OneFileSteps for an album in one file whose split needs its sheet's songs first: what each file lacks
    (``needed``: None, "write" or "replace" by part) and the reasons its writes give, with every call in order."""

    calls: list = []

    def __init__(self, needed, write_reasons=None):
        self.needed, self.write_reasons = needed, dict(write_reasons or {})

    def __call__(self, _config):
        return self

    def outdated(self, plan, kind):
        return None

    def sheet_needed(self, plan):
        return self.needed.get(int(plan["part"]))

    def write_cue(self, plan, *, replace=False, recorded=None):
        self.calls.append(("write_cue", int(plan["part"]), replace))
        reason = self.write_reasons.get(int(plan["part"]))
        if reason is None and recorded is not None:
            recorded.append(40 + int(plan["part"]))
        if reason is None:
            self.needed[int(plan["part"])] = None  # Written, indexed and published.
        return reason

    def split(self, plan):
        assert self.needed.get(int(plan["part"])) is None, "a file is cut only once its sheet's songs are published"
        self.calls.append(("split", int(plan["part"])))
        return None


def _one_file_split(monkeypatch, steps, parts, *, kinds=("one_file_split",)):
    from music_app.services import musicbrainz_one_file_steps

    fields = {"one_file_cue": "cue", "one_file_split": "split"}
    rows = [{**_row(fields[kind], "3", track=part, current=f"Side {part}.mp3"), "kind": kind}
            for part in parts for kind in kinds]
    repository = Repository({"lumor": {**ALBUM, "rows": rows}})
    repository.one_file_plan = lambda *, library_id, album_key, part=0: {
        "library_id": library_id, "album_key": album_key, "part": part, "path": f"X:/Album/Side {part}.mp3"}
    steps.calls = []
    monkeypatch.setattr(musicbrainz_one_file_steps, "OneFileSteps", steps)
    return _writer(monkeypatch, repository)


@pytest.mark.parametrize("needed", ["write", "replace"])
def test_a_split_whose_file_lacks_its_sheets_songs_writes_the_sheet_as_its_own_step_first(monkeypatch, saves, logged,
                                                                                          needed):
    steps = _SheetFirstSteps({1: needed})
    _run(_one_file_split(monkeypatch, steps, [1]), actor_account_id=7, total_rows=1)

    # The sheet written (a broken sheet or another file's set aside as the replacement does), indexed and published,
    # then the file split at its songs; both steps in Log History with their own texts, the sheet with its Undo.
    assert steps.calls == [("write_cue", 1, needed == "replace"), ("split", 1)]
    assert [(event, entry["undo_ref"], entry["message"]) for event, _album, entry in logged] == [
        ("cue_sheet_replace" if needed == "replace" else "cue_sheet_write", "cue_sheet:41", "Side 1.mp3 → 3 tracks"),
        ("file_split", None, "Side 1.mp3 → 3 files")]


def test_a_file_with_its_sheet_row_and_its_approved_split_gets_one_sheet_step_and_one_entry_each(
        monkeypatch, saves, logged):
    steps = _SheetFirstSteps({1: "write"})
    _run(_one_file_split(monkeypatch, steps, [1], kinds=("one_file_cue", "one_file_split")), actor_account_id=7,
         total_rows=2)

    # The split's own sheet step stands for the sheet row: one sheet, then the cut, each logged once.
    assert steps.calls == [("write_cue", 1, False), ("split", 1)]
    assert [(event, entry["message"]) for event, _album, entry in logged] == [
        ("cue_sheet_write", "Side 1.mp3 → 3 tracks"), ("file_split", "Side 1.mp3 → 3 files")]


def test_a_sheet_row_is_written_on_its_own_while_its_files_split_waits(monkeypatch, saves, logged):
    steps = _SheetFirstSteps({1: "write"})
    _run(_one_file_split(monkeypatch, steps, [1], kinds=("one_file_cue",)), actor_account_id=7, total_rows=1)

    assert steps.calls == [("write_cue", 1, False)]
    assert [(event, entry["undo_ref"]) for event, _album, entry in logged] == [("cue_sheet_write", "cue_sheet:41")]


def test_every_file_of_an_album_gets_its_sheets_songs_before_any_file_is_cut(monkeypatch, saves, logged):
    steps = _SheetFirstSteps({1: "write", 2: None, 3: "write"})
    _run(_one_file_split(monkeypatch, steps, [1, 2, 3]), actor_account_id=7, total_rows=3)

    assert steps.calls == [("write_cue", 1, False), ("write_cue", 3, False), ("split", 1), ("split", 2), ("split", 3)]


def test_a_file_whose_sheet_cannot_be_written_stops_every_cut_of_its_album_with_its_reason(monkeypatch, saves,
                                                                                           logged):
    reason = "Side 3.mp3 has not been measured yet, so its CUE sheet waits."
    steps = _SheetFirstSteps({1: "write", 3: "write"}, write_reasons={3: reason})
    _run(_one_file_split(monkeypatch, steps, [1, 2, 3]), actor_account_id=7, total_rows=3)

    # The sheet written for file 1 stays, complete on its own; nothing is cut, and the album says why.
    assert steps.calls == [("write_cue", 1, False), ("write_cue", 3, False)]
    assert [event for event, _album, _entry in logged] == ["cue_sheet_write", "musicbrainz_write_failed"]
    assert logged[-1][2]["reason"] == reason


def _edition_album(*rows, **extra):
    return {**ALBUM, "album_title": "Quiet Harbour (Deluxe Edition)", "edition": None, "year": 1994, "rows": list(rows), **extra}


DROPPED = _row("album", "Quiet Harbour", current="Quiet Harbour (Deluxe Edition)")
MOVED = _row("edition", "Deluxe Edition", current="")


def test_a_title_and_its_edition_are_written_in_one_save_whichever_was_picked():
    from music_app.services.musicbrainz_corrections_write import with_joined_rows

    album = _edition_album(DROPPED, MOVED, _row("album_artist", "Fixture Band"))
    for picked in ([DROPPED], [MOVED]):
        updates, count = album_updates(album, with_joined_rows(album, picked))
        assert count == 2
        assert list(updates.values()) == [{"album": "Quiet Harbour", "edition": "Deluxe Edition"}] * 2
    other = [_row("album_artist", "Fixture Band")]
    assert with_joined_rows(album, other) == other and with_joined_rows(album, None) is None


def _swapped_album():
    return {**ALBUM, "rows": [{**_row("title", "Night Tide", 1, 1, "Copper Bay"), "kind": "track_order"},
                              {**_row("title", "Copper Bay", 1, 2, "Night Tide"), "kind": "track_order"}]}


@pytest.mark.parametrize("picked", [None, 0, 1])
def test_titles_that_change_places_are_written_whole_or_not_at_all_whichever_was_picked(monkeypatch, picked):
    from music_app.routes import api_wave_a_asgi_routes

    asked = []

    async def save(request, payload, *, history_scope, **options):
        asked.append((payload["updates"], options["all_or_nothing"]))
        return {"ok": True}

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)
    album = _swapped_album()
    rows = {} if picked is None else {"rows": [{**album["rows"][picked], "album_key": "lumor"}]}
    _run(_writer(monkeypatch, Repository({"lumor": album})), actor_account_id=7, total_rows=2, **rows)

    assert asked == [({"/fixture/a/01.flac": {"title": "Night Tide"}, "/fixture/a/02.flac": {"title": "Copper Bay"}}, True)]


def test_a_swap_that_one_moved_file_stops_is_a_failed_album_that_says_so(monkeypatch, logged):
    from music_app.routes import api_wave_a_asgi_routes

    moved = ("These files are no longer in this album, so nothing was changed: 02.flac. Reopen the album to edit them.")

    async def save(request, payload, *, history_scope, **options):
        return {"ok": False, "error_code": "tag_edit_files_moved", "moved_files": ["02.flac"], "error": moved}, 409

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)
    writer = _writer(monkeypatch, Repository({"lumor": _swapped_album()}))
    _run(writer, actor_account_id=7, total_rows=2)

    assert writer.progress()["failed"] == 1 and writer.progress()["written"] == 0
    assert [(event, entry["reason"]) for event, _album, entry in logged] == [("musicbrainz_write_failed", moved)]


def test_an_album_whose_song_another_file_replaced_says_so_is_not_written_and_can_be_tried_again(monkeypatch, logged):
    from music_app.routes import api_wave_a_asgi_routes
    from music_app.services.media_write_reservations import REPLACED_ERROR

    answers = [({"ok": False, "code": "file_replaced", "error": REPLACED_ERROR}, 409), {"ok": True}]
    asked = []

    async def save(request, payload, *, history_scope, **options):
        asked.append(payload["updates"])
        return answers.pop(0)

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)
    repository = Repository()
    writer = _writer(monkeypatch, repository)
    _run(writer, actor_account_id=7, total_rows=3)

    assert (writer.progress()["written"], writer.progress()["failed"]) == (0, 1)
    assert [(event, entry["reason"]) for event, _album, entry in logged] == [("musicbrainz_write_failed", REPLACED_ERROR)]
    assert repository.outcomes == [("lumor", 3, REPLACED_ERROR)], "its rows stay to be written and say why they are not"

    # Read again, its rows say that the last write left them.
    repository.albums["lumor"] = {**ALBUM, "rows": [{**row, "failed": True} for row in ALBUM["rows"]]}
    _run(writer, actor_account_id=7, total_rows=3)

    assert asked == [asked[0]] * 2, "the next run asks for the same changes"
    assert (writer.progress()["written"], writer.progress()["failed"]) == (3, 0)
    assert repository.outcomes[1:] == [("lumor", 3, None)], "and its rows no longer say that they could not be written"


def test_a_save_is_told_what_each_file_held_when_its_changes_were_approved(
        monkeypatch, loose_edits, loose_history):
    """An album's files by the library's reading of them; a loose track by its own change, and an Undo of one by the
    value the app wrote."""
    from music_app.routes import api_wave_a_asgi_routes

    over = {}

    async def save(request, payload, *, history_scope, **options):
        over.update(options["approved_over"])
        return {"ok": True}

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)
    read = {"title": "Lantern Sng", "year": 1998}
    first, *rest = ALBUM["rows"]
    known = [{"path": "/fixture/a/02.flac", "tags": read}, {"path": "/fixture/a/01.flac"}]
    loose_edits.owed += [_loose_due(), _loose_due(9, put_back=True, path="/fixture/loose/Undone.mp3")]
    repository = Repository({"lumor": {**ALBUM, "rows": [{**first, "known_files": known}, *rest]}})
    _run(_writer(monkeypatch, repository), actor_account_id=7, total_rows=5)

    assert over == {"/fixture/a/02.flac": read, "/fixture/loose/Harbuor Glass.mp3": {"title": "Harbuor Glass"},
                    "/fixture/loose/Undone.mp3": {"title": "Harbour Glass"}}


def test_an_album_whose_tag_was_changed_elsewhere_says_so_and_its_file_is_read_again(monkeypatch, logged):
    from music_app.routes import api_wave_a_asgi_routes

    reason = "02.flac is no longer the file the library read, so nothing of this album was written."

    async def save(request, payload, *, history_scope, **options):
        return {"ok": False, "code": "tags_changed", "changed_files": ["/fixture/a/02.flac"], "error": reason}, 409

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)
    writer = _writer(monkeypatch, repository := Repository())
    _run(writer, actor_account_id=7, total_rows=3)

    assert repository.outcomes == [("lumor", 3, reason)] and writer.progress()["failed"] == 1
    assert [(event, entry["reason"]) for event, _album, entry in logged] == [("musicbrainz_write_failed", reason)]


def _failing_saves(monkeypatch, *failing):
    """Saves of which those numbered ``failing`` (from 1) meet an error; the payloads of all."""
    from music_app.routes import api_wave_a_asgi_routes

    asked = []

    async def save(request, payload, *, history_scope, **_options):
        asked.append(payload)
        if len(asked) in failing:
            raise ConnectionError("the database is away")
        return {"ok": True}

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)
    return asked


FOUR_ALBUMS = {key: ALBUM for key in ("harbor", "lumor", "nadir", "tide")}


def test_an_album_that_meets_an_error_counts_as_not_written_and_the_run_goes_on(monkeypatch, loose_edits, loose_history):
    asked = _failing_saves(monkeypatch, 2, 5)
    loose_edits.owed += [_loose_due(7), _loose_due(8)]
    writer = _writer(monkeypatch, Repository(FOUR_ALBUMS))
    _run(writer, actor_account_id=7, total_rows=14)

    assert len(asked) == 6 and loose_edits.marked == [(8, False)]
    assert {key: writer.progress()[key] for key in ("written", "failed", "broke_off", "running")} == {
        "written": 10, "failed": 2, "broke_off": False, "running": False}


def test_a_run_that_breaks_off_says_so(monkeypatch):
    """Three errors in a row: the database is away, and the albums left are not each tried in vain."""
    asked = _failing_saves(monkeypatch, 2, 3, 4)
    writer = _writer(monkeypatch, Repository({**FOUR_ALBUMS, "umber": ALBUM}))
    _run(writer, actor_account_id=7, total_rows=15)

    assert len(asked) == 4
    assert (writer.progress()["written"], writer.progress()["broke_off"], writer.progress()["running"]) == (3, True, False)


def test_a_run_whose_list_cannot_be_read_says_that_it_broke_off(monkeypatch, saves):
    repository = Repository()
    repository.write_albums = lambda **_page: (_ for _ in ()).throw(ConnectionError("the database is away"))
    writer = _writer(monkeypatch, repository)
    _run(writer, actor_account_id=7, total_rows=3)
    assert (writer.progress()["written"], writer.progress()["failed"], writer.progress()["broke_off"]) == (0, 0, True)


def _saved_in_part(monkeypatch, *names, moved=()):
    """Every save leaves the files ``names`` as they were, as Edit Tags answers it, and skips the ``moved`` ones."""
    from music_app.routes import api_wave_a_asgi_routes

    async def save(request, payload, *, history_scope, **_options):
        return {"ok": True, **({"moved_files": list(moved)} if moved else {}), "unsaved_tracks": [
            {"path": path, "title": "", "file_name": path.rpartition("/")[2], "reason": "the file could not be written"}
            for path in payload["updates"] if path.rpartition("/")[2] in names]}

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)


TWO_TITLES = {**ALBUM, "rows": [_row("title", "Copper Bay", 1, 1, "Coper Bay"),
                                _row("title", "Lantern Song", 1, 2, "Lantern Sng")]}


@pytest.mark.parametrize("left_out,why", [
    ({"names": ["02.flac"]}, "02.flac: the file could not be written."),
    ({"names": [], "moved": ["02.flac"]}, "02.flac is no longer in this album.")], ids=["read-only", "moved away"])
def test_a_song_a_save_left_out_stays_to_be_written_and_nothing_says_it_was(monkeypatch, logged, left_out, why):
    _saved_in_part(monkeypatch, *left_out["names"], moved=left_out.get("moved", ()))
    marked = []
    monkeypatch.setattr(writer_module, "read_fields", lambda updates: {path: {"title": "x"} for path in updates})
    monkeypatch.setattr(writer_module, "record_tag_write", lambda _config, **_kwargs: "tags:5")
    monkeypatch.setattr(writer_module, "record_write_rows", lambda _config, **kwargs: marked.extend(kwargs["rows"]))
    writer = _writer(monkeypatch, repository := Repository({"lumor": TWO_TITLES}))

    _run(writer, actor_account_id=7, total_rows=2)

    written, failed = logged
    assert (written[0], list(written[2]["files"]), written[2]["count"], written[2]["message"]) == (
        "musicbrainz_correction", ["/fixture/a/01.flac"], 1, "Disc 1 track 1 title: Coper Bay → Copper Bay")
    assert [row["proposed_value"] for row in marked] == ["Copper Bay"], "an Undo takes back what was written alone"
    assert (failed[0], failed[2]["reason"]) == ("musicbrainz_write_failed", why)
    assert repository.outcomes == [("lumor", 1, why)]
    assert {name: writer.progress()[name] for name in ("written", "failed")} == {"written": 1, "failed": 1}


def test_an_albums_change_that_missed_one_file_is_recorded_for_the_others_and_stays(monkeypatch, logged):
    _saved_in_part(monkeypatch, "02.flac")
    album = {**ALBUM, "rows": [_row("disc_subtitle", "Night", 1, 0, "Nite")]}
    writer = _writer(monkeypatch, repository := Repository({"lumor": album}))
    _run(writer, actor_account_id=7, total_rows=1)

    assert [(event, list(entry.get("files", ()))) for event, _album, entry in logged] == [
        ("musicbrainz_correction", ["/fixture/a/01.flac"]), ("musicbrainz_write_failed", [])]
    assert repository.outcomes == [("lumor", 1, "02.flac: the file could not be written.")]
    assert (writer.progress()["written"], writer.progress()["failed"]) == (0, 1)


def test_a_song_that_was_not_saved_keeps_its_file_name_too(monkeypatch, logged):
    _saved_in_part(monkeypatch, "02 - Lantern Sng.flac")
    album = {**TWO_TITLES, "tracks": [_track("/fixture/a/01 - Coper Bay.flac", 1, 1),
                                      _track("/fixture/a/02 - Lantern Sng.flac", 1, 2)]}
    renamed, steps = [], []

    class Steps(_NoOpenSteps):
        def record(self, *, moves, **_kwargs):
            steps.append([move["source"] for move in moves])
            return len(steps)

        def finish(self, step, state, reason=None):
            steps.append((step, state))

        def rename(self, step, moves):
            renamed.extend(move["target"] for move in moves)

    monkeypatch.setattr(writer_module, "_file_steps", lambda _config: Steps())
    _run(_writer(monkeypatch, Repository({"lumor": album})), actor_account_id=7, total_rows=2)

    assert renamed == ["/fixture/a/01 - Copper Bay.flac"]
    assert steps[1:] == [(1, "cancelled"), ["/fixture/a/01 - Coper Bay.flac"]], "a crash renames no other either"
    [names] = [list(entry["files"]) for event, _album, entry in logged if event == "file_rename"]
    assert names == ["/fixture/a/01 - Copper Bay.flac"]


def test_an_undo_that_missed_a_file_is_not_done(monkeypatch):
    _saved_in_part(monkeypatch, "02.flac")
    writer = _writer(monkeypatch, Repository())
    assert asyncio.run(writer.put_back_tags(ALBUM, "lumor", {
        path: {"title": "Copper Bay"} for path in ("/fixture/a/01.flac", "/fixture/a/02.flac")}, 7)) is False


@pytest.mark.parametrize("whole", [True, False])
def test_an_undo_asked_for_whole_is_saved_whole(monkeypatch, whole):
    from music_app.routes import api_wave_a_asgi_routes

    asked = []

    async def save(request, payload, *, history_scope, **options):
        asked.append(options["all_or_nothing"])
        return {"ok": True}

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)
    writer = _writer(monkeypatch, Repository())
    assert asyncio.run(writer.put_back_tags(ALBUM, "lumor", {"/fixture/a/01.flac": {"title": "Copper Bay"}}, 7,
                                            all_or_nothing=whole)) is True
    assert asked == [whole]


def test_an_album_whose_order_stays_is_still_saved_as_far_as_its_files_allow(monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes

    asked = []

    async def save(request, payload, *, history_scope, **options):
        asked.append(options["all_or_nothing"])
        return {"ok": True}

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)
    _run(_writer(monkeypatch, Repository({"lumor": ALBUM})), actor_account_id=7, total_rows=3)
    assert asked == [False]


def test_a_title_never_loses_an_edition_its_tag_does_not_say():
    from music_app.services.musicbrainz_corrections_write import written_identity

    with pytest.raises(AlbumNotWritable, match="Deluxe Edition"):
        written_identity(_edition_album(DROPPED))
    with pytest.raises(AlbumNotWritable, match="Deluxe Edition"):
        written_identity(_edition_album(DROPPED, edition="2011 Remaster"))
    assert written_identity(_edition_album(DROPPED, edition="deluxe edition")) == {
        "title": "Quiet Harbour", "edition": "deluxe edition", "year": 1994}
    assert written_identity(_edition_album(DROPPED, MOVED, _row("year", "1987", current="1994"))) == {
        "title": "Quiet Harbour", "edition": "Deluxe Edition", "year": 1987}
    assert written_identity(_edition_album(_row("title", "Lantern Song", 1, 2))) is None, "no album field changes"
    assert written_identity(_edition_album(_row("year", "1987"), album_title="Quiet Harbour")) is None, "no edition"


def test_an_album_that_would_take_another_editions_place_is_not_written(monkeypatch, saves, logged):
    asked = []

    class Editions(Repository):
        taken = True

        def other_edition_holds(self, **identity):
            asked.append(identity)
            return self.taken

    repository = Editions({"lumor": _edition_album(DROPPED, MOVED)})
    writer = _writer(monkeypatch, repository)

    _run(writer, actor_account_id=7, total_rows=2)
    assert saves == [] and writer.progress()["failed"] == 1
    assert asked == [{"album_key": "lumor", "title": "Quiet Harbour", "edition": "Deluxe Edition", "year": 1994}]
    assert [event for event, _album, _entry in logged] == ["musicbrainz_write_failed"]
    [(album_key, tried, reason)] = repository.outcomes
    assert (album_key, tried, reason) == ("lumor", 2, logged[0][2]["reason"])

    # Saved by the next run: only an album with a change marked as not written is told of.
    repository.taken = False
    for row in repository.albums["lumor"]["rows"]:
        row["failed"] = True
    _run(writer, actor_account_id=7, total_rows=2)
    assert [set(map(tuple, map(dict.items, payload["updates"].values()))) for payload, _scope in saves] == [
        {(("album", "Quiet Harbour"), ("edition", "Deluxe Edition"))}]
    assert repository.outcomes[1:] == [("lumor", 2, None)]


def _loose_due(track_id=7, *, put_back=False, path="/fixture/loose/Harbuor Glass.mp3"):
    return {"library_id": 1, "track_id": track_id, "compared_title": "Harbuor Glass", "compared_artist": "Copper Tide",
            "compared_album": "", "file_id": track_id, "path": path, "changes": [
                {"field": "title", "current_value": "Harbuor Glass", "proposed_value": "Harbour Glass",
                 "put_back": put_back}]}


@pytest.fixture
def loose_history(monkeypatch):
    from music_app.services import log_history

    entries = []
    monkeypatch.setattr(log_history, "append_log_history",
                        lambda _config, entry, *, scope: entries.append((entry, scope.account_id)))
    return entries


def test_a_run_saves_each_loose_tracks_title_to_its_one_file_records_it_and_marks_it_written(
        monkeypatch, saves, loose_edits, loose_history):
    loose_edits.owed.append(_loose_due())
    writer = _writer(monkeypatch, Repository({}))

    _run(writer, actor_account_id=7, total_rows=1)

    [(payload, scope)] = saves
    assert payload["updates"] == {"/fixture/loose/Harbuor Glass.mp3": {"title": "Harbour Glass"}}
    assert payload["album"]["tracks"] == [{"path": "/fixture/loose/Harbuor Glass.mp3"}]
    assert (scope.account_id, scope.origin_kind) == (7, "background")
    [(entry, account)] = loose_history
    assert (entry["event_type"], entry["message"], account) == (
        "musicbrainz_correction", "Title: Harbuor Glass → Harbour Glass", 7)
    assert loose_edits.marked == [(7, False)]
    assert writer.progress()["written"] == 1 and writer.progress()["failed"] == 0


def test_a_loose_tracks_tags_are_saved_together_and_its_album_is_kept_loose_first(
        monkeypatch, loose_edits, loose_history):
    from music_app.routes import api_wave_a_asgi_routes

    async def save(request, payload, *, history_scope, **_kwargs):
        loose_edits.steps.append(payload["updates"])
        return {"ok": True}

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)
    due = _loose_due()
    due["changes"].append({"field": "album", "current_value": "", "proposed_value": "Salt Roads", "put_back": False})
    loose_edits.owed.append(due)
    writer = _writer(monkeypatch, Repository({}))

    _run(writer, actor_account_id=7, total_rows=2)

    assert loose_edits.steps == [
        ("keep loose", 7), {due["path"]: {"title": "Harbour Glass", "album": "Salt Roads"}}, ("written", 7)]
    assert writer.progress()["written"] == 2


def test_picked_loose_rows_alone_are_written_and_no_album_is_looked_for(monkeypatch, saves, loose_edits, loose_history):
    loose_edits.owed.extend([_loose_due(7), _loose_due(8, path="/fixture/loose/Other.mp3")])
    repository = Repository({})
    picked = [{"album_key": "loose-track:8", "field": "title", "disc_number": 0, "track_number": 0,
               "current_value": "Harbuor Glass", "proposed_value": "Harbour Glass"}]

    _run(_writer(monkeypatch, repository), actor_account_id=7, rows=picked, total_rows=1)

    assert [list(payload["updates"]) for payload, _scope in saves] == [["/fixture/loose/Other.mp3"]]
    assert loose_edits.marked == [(8, False)]
    assert [(change["track_id"], change["field"]) for change in loose_edits.reads[0][1]] == [(8, "title")]


def test_a_run_of_picked_album_rows_reads_no_loose_track(monkeypatch, saves, loose_edits):
    row = ALBUM["rows"][0]
    picked = [{"album_key": "lumor", **{name: row[name] for name in (
        "field", "disc_number", "track_number", "current_value", "proposed_value")}}]

    _run(_writer(monkeypatch, Repository({"lumor": ALBUM})), actor_account_id=7, rows=picked, total_rows=1)

    assert loose_edits.reads == []


def test_a_loose_track_whose_file_is_gone_or_is_not_saved_stays_owed(monkeypatch, loose_edits, loose_history):
    from music_app.routes import api_wave_a_asgi_routes

    async def refused(request, payload, *, history_scope, **_kwargs):
        return {"ok": False, "error": "locked"}

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", refused)
    loose_edits.owed.extend([_loose_due(7, path=None), _loose_due(8)])
    writer = _writer(monkeypatch, Repository({}))

    _run(writer, actor_account_id=7, total_rows=2)

    assert loose_edits.marked == [] and writer.progress()["failed"] == 2
    # A refused save has its own entry; for a file that is gone nothing was saved, so the writer tells of it.
    [(entry, account)] = loose_history
    assert (entry["event_type"], entry["message"], entry["file_names"], account) == (
        "musicbrainz_write_failed", "Title: Harbuor Glass → Harbour Glass", [], 7)


def test_an_undo_puts_the_old_title_back_and_writes_nothing_else(monkeypatch, saves, loose_edits, loose_history):
    loose_edits.owed.extend([_loose_due(7), _loose_due(8, put_back=True)])
    writer = _writer(monkeypatch, Repository({}))

    async def scenario():
        writer.request_loose_put_backs(actor_account_id=7)
        await _finish(writer)

    asyncio.run(scenario())

    assert [payload["updates"] for payload, _scope in saves] == [
        {"/fixture/loose/Harbuor Glass.mp3": {"title": "Harbuor Glass"}}]
    assert loose_edits.marked == [(8, True)]
    assert loose_history[0][0]["event_type"] == "musicbrainz_correction_undo"


def test_with_writing_off_no_loose_track_is_written_or_put_back(monkeypatch, saves, loose_edits):
    loose_edits.owed.extend([_loose_due(7), _loose_due(8, put_back=True)])
    writer = _writer(monkeypatch, Repository({}), enabled=False)

    async def scenario():
        writer.request_loose_put_backs(actor_account_id=7)
        writer.start_run(actor_account_id=7, total_rows=1)
        await _finish(writer)

    asyncio.run(scenario())

    assert saves == [] and loose_edits.reads == []


# A failed write is tried again by itself (0972).


def _again(item="album:5", *, album_key="lumor", rows=ALBUM["rows"], attempts=1, next_at=NOW, **values):
    return {"item": item, "album_id": 5, "track_id": None, "account_id": 7, "started_at": NOW, "owned": True,
            "rows": rows and write_tries.named(rows), "attempts": attempts, "next_at": next_at, "reason": "Its file is in use.",
            "album_key": album_key, "path": "/fixture/a/01.flac", **values}


def _retry(writer):
    asyncio.run(writer._retry_writes_if_due())


@pytest.fixture
def drives(monkeypatch):
    """The library's folders, and whether each can be read."""
    from music_app.services import library_reachability, library_roots

    state = {"/fixture": True}
    looked = []
    monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [{"path": path} for path in state])
    monkeypatch.setattr(library_roots, "root_definition_for_path", lambda roots, path: next(
        (root for root in roots if path.startswith(root["path"])), None))
    monkeypatch.setattr(library_reachability, "folder_is_readable", lambda path: looked.append(path) or state[path])
    state_and_looks = SimpleNamespace(state=state, looked=looked)
    return state_and_looks


def _refusing(monkeypatch, *reasons):
    """Each save is refused with the next of ``reasons`` (None: saved); the scopes they were asked with."""
    from music_app.routes import api_wave_a_asgi_routes

    left, scopes = list(reasons), []

    async def save(request, payload, *, history_scope, **_options):
        scopes.append(history_scope)
        reason = left.pop(0)
        return {"ok": True} if reason is None else (
            {"ok": False, "code": "file_replaced", "error": reason}, 409)

    monkeypatch.setattr(api_wave_a_asgi_routes, "run_edit_tags_payload", save)
    return scopes


def test_a_failed_album_is_tried_again_after_growing_pauses_and_history_hears_of_the_first_the_last_and_a_new_reason(
        monkeypatch, logged, tries, drives):
    busy, locked = "Its file is in use.", "Its file is read-only."
    scopes = _refusing(monkeypatch, busy, busy, locked, locked, locked, locked)
    clock = {"now": NOW}
    writer = _writer(monkeypatch, repository := Repository())
    writer._now = lambda: clock["now"]
    _run(writer, actor_account_id=7, total_rows=3)
    tries.items["album:5"].update(album_key="lumor", path="/fixture/a/01.flac", owned=True, started_at=NOW)

    for pause in write_tries.PAUSES:
        clock["now"] += pause - timedelta(seconds=1)
        asked = len(scopes)
        _retry(writer)
        assert len(scopes) == asked, "not before its pause is over"
        clock["now"] += timedelta(seconds=1)
        _retry(writer)
        assert len(scopes) == asked + 1
    clock["now"] += timedelta(days=30)
    _retry(writer)

    assert len(scopes) == write_tries.TRIES, "after the last try it waits for the next Write to files"
    assert [entry["reason"] for event, _album, entry in logged if event == "musicbrainz_write_failed"] == [
        busy, locked, f"{locked} Tried 6 times. It goes with the next Write to files."]
    assert [scope.quiet_failures for scope in scopes] == [False] + [True] * 5
    assert {scope.account_id for scope in scopes} == {7}
    assert repository.outcomes[-1] == ("lumor", 3, locked), "its rows keep saying why"
    assert writer.progress()["failed"] == 1, "a try by itself is no run of its own"


def test_a_try_that_succeeds_writes_the_changes_and_ends_the_tries(monkeypatch, logged, tries, drives, saves):
    tries.items["album:5"] = _again(rows=ALBUM["rows"][1:2])
    writer = _writer(monkeypatch, Repository())
    _retry(writer)
    assert [payload["updates"] for payload, _scope in saves] == [{"/fixture/a/02.flac": {"title": "Lantern Song"}}]
    assert tries.items == {} and [event for event, _album, _entry in logged] == ["musicbrainz_correction"]


@pytest.mark.parametrize("standing", [[], [_row("title", "Lantern Songs", 1, 2, "Lantern Sng")]],
                         ids=["undone or no longer approved", "another value"])
def test_only_a_change_that_still_stands_is_tried_again(monkeypatch, tries, drives, saves, standing):
    tries.items["album:5"] = _again(rows=ALBUM["rows"][1:2])
    _retry(_writer(monkeypatch, Repository({"lumor": {**ALBUM, "rows": standing}})))
    assert saves == [] and tries.items == {}


def test_moves_splits_conversions_and_removals_are_never_made_by_a_try(monkeypatch, tries, drives, saves):
    others = [_row("folder", "x"), {**_row("title", "", 1, 1), "kind": "broken_file"}, _row("bonus_disc", "x"),
              {**_row("one_file", "3"), "kind": writer_module.SPLIT_KIND},
              {**_row("format", "flac"), "kind": writer_module.CONVERT_KIND}]
    tries.items["album:5"] = _again(rows=None, attempts=0)
    _retry(_writer(monkeypatch, Repository({"lumor": {**ALBUM, "rows": others}})))
    assert saves == [] and tries.items == {}


def test_what_a_stopped_write_never_came_to_goes_on_with_what_was_approved_when_it_started(
        monkeypatch, tries, drives, saves):
    before, after, automatic = ALBUM["rows"]
    rows = [{**before, "decided_at": NOW - timedelta(minutes=1)}, {**after, "decided_at": NOW + timedelta(minutes=1)},
            automatic]
    tries.items["album:5"] = _again(rows=None, attempts=0)
    _retry(_writer(monkeypatch, Repository({"lumor": {**ALBUM, "rows": rows}})))
    [(payload, scope)] = saves
    assert payload["updates"]["/fixture/a/02.flac"] == {"album_artist": "Fixture Band", "total_discs": "1"}
    assert (scope.account_id, scope.quiet_failures) == (7, False), "its first try, told as any other"


def test_a_started_write_is_kept_before_its_first_file_and_a_run_that_breaks_off_leaves_the_rest_to_it(
        monkeypatch, tries):
    order = []
    tries.start_all = lambda **started: order.append(started) or (None, frozenset())
    asked = _failing_saves(monkeypatch, 1, 2, 3)
    monkeypatch.setattr(tries, "done", lambda done: order.append(done))
    _run(_writer(monkeypatch, Repository(FOUR_ALBUMS)), actor_account_id=7, total_rows=12)
    assert order == [{"account_id": 7, "anew": True, "now": NOW, "limit": writer_module._PAGE}]
    assert len(asked) == 3


@pytest.mark.parametrize("state", ["scan", "off", "asked for"])
def test_no_try_is_made_or_counted_while_a_scan_runs_writing_is_off_or_a_write_is_asked_for(
        monkeypatch, tries, drives, saves, state):
    tries.items["album:5"] = _again()
    writer = _writer(monkeypatch, Repository(), enabled=state != "off")
    if state == "scan":
        writer._app.state.library_state["scan_in_progress"] = True
    if state == "asked for":
        writer._requested = (None, 7, None)
    _retry(writer)
    assert (saves, tries.asked, tries.items["album:5"]["attempts"]) == ([], 0, 1)


def test_a_drive_that_is_away_is_looked_at_once_and_counts_no_try(monkeypatch, tries, drives, saves):
    drives.state["/fixture"] = False
    albums = {key: {**ALBUM, "album_id": number} for number, key in enumerate(FOUR_ALBUMS, start=5)}
    for key, album in albums.items():
        item = f"album:{album['album_id']}"
        tries.items[item] = _again(item, album_key=key, album_id=album["album_id"])
    clock = {"now": NOW}
    writer = _writer(monkeypatch, Repository(albums))
    writer._now = lambda: clock["now"]
    _retry(writer)
    assert (saves, drives.looked) == ([], ["/fixture"])
    assert {(item["attempts"], item["next_at"]) for item in tries.items.values()} == {(1, NOW + timedelta(minutes=5))}

    drives.state["/fixture"] = True
    clock["now"] += timedelta(minutes=5)
    _retry(writer)
    assert len(saves) == 4 and tries.items == {}


def test_a_write_is_not_tried_again_for_an_account_that_no_longer_owns_the_library(monkeypatch, tries, drives, saves):
    tries.items["album:5"] = _again(owned=False)
    _retry(_writer(monkeypatch, Repository()))
    assert (saves, tries.waits) == ([], [(["album:5"], None)])


def test_the_hourly_run_counts_on_and_a_write_started_by_hand_counts_anew(monkeypatch, tries, logged):
    tries.items["album:5"] = _again(attempts=3)
    scopes = _refusing(monkeypatch, "Its file is in use.", "Its file is in use.")
    writer = _writer(monkeypatch, Repository())
    _run(writer, actor_account_id=7, total_rows=3, origin="auto_submit")
    assert (tries.items["album:5"]["attempts"], logged) == (4, [])
    _run(writer, actor_account_id=7, total_rows=3)
    assert [started[-1] for started in tries.started] == [False, True]
    assert [scope.quiet_failures for scope in scopes] == [True, False]


def test_a_song_left_out_of_a_save_is_the_only_one_tried_again(monkeypatch, tries, logged):
    _saved_in_part(monkeypatch, "02.flac")
    monkeypatch.setattr(writer_module, "read_fields", lambda updates: {path: {"title": "x"} for path in updates})
    _run(_writer(monkeypatch, Repository({"lumor": TWO_TITLES})), actor_account_id=7, total_rows=2)
    assert [row["proposed_value"] for row in tries.items["album:5"]["rows"]] == ["Lantern Song"]


def test_a_loose_track_is_tried_again_and_says_why_it_was_not_written(
        monkeypatch, tries, drives, loose_edits, logged, loose_history):
    busy = "Its file is in use."
    scopes = _refusing(monkeypatch, busy, busy, "Its file is read-only.", None)
    loose_edits.owed.append(_loose_due())
    clock = {"now": NOW}
    writer = _writer(monkeypatch, Repository({}))
    writer._now = lambda: clock["now"]
    _run(writer, actor_account_id=7, total_rows=1)
    tries.items["track:7"].update(path="/fixture/loose/x.mp3", owned=True, started_at=NOW)
    assert logged == [], "the save itself told of it"
    for pause in write_tries.PAUSES[:3]:
        clock["now"] += pause
        _retry(writer)
    assert loose_edits.reasons == [busy, busy, "Its file is read-only."]
    assert [(event, entry["reason"]) for event, _album, entry in logged] == [
        ("musicbrainz_write_failed", "Its file is read-only.")]
    assert loose_edits.marked == [(7, False)] and tries.items == {}
    assert [scope.quiet_failures for scope in scopes] == [False, True, True, True]


def test_an_undone_loose_change_is_not_tried_again(monkeypatch, tries, drives, loose_edits, saves):
    tries.items["track:7"] = _again("track:7", album_id=None, track_id=7, rows=None) | {
        "rows": [{"field": "title", "current_value": "Harbuor Glass", "proposed_value": "Harbour Glass"}]}
    loose_edits.owed.append(_loose_due(put_back=True))
    _retry(_writer(monkeypatch, Repository({})))
    assert saves == [] and tries.items == {}


def test_what_a_write_wrote_is_taken_off_with_the_next_look_or_before_the_next_write_starts(
        monkeypatch, tries, drives, saves):
    writer = _writer(monkeypatch, Repository())
    _run(writer, actor_account_id=7, total_rows=3)
    assert tries.left == [], "no statement of its own"
    _retry(writer)
    _retry(writer)
    assert tries.left == [{"album:5": None}]

    _run(writer, actor_account_id=7, total_rows=3)
    order = []
    tries.done, tries.start_all = order.append, lambda **_started: order.append("start") or (None, frozenset())
    _run(writer, actor_account_id=7, total_rows=3)
    assert order == [{"album:5": None}, "start"]


@pytest.mark.parametrize("compared", [True, False], ids=["compared again", "stopped before it was compared again"])
def test_an_app_that_stops_before_the_next_look_writes_nothing_twice_and_takes_the_written_album_off(
        monkeypatch, tries, drives, saves, logged, compared):
    repository = Repository()
    _run(_writer(monkeypatch, repository), actor_account_id=7, total_rows=3)
    assert len(saves) == 1 and tries.left == []
    told = list(logged)

    # The start kept the album and nothing took it off. Its rows left the queue with the write's own comparison, or do
    # with the one its changed files ask for.
    tries.items["album:5"] = _again(rows=None, attempts=0)
    written = {**ALBUM, "rows": []}
    repository.albums["lumor"] = written if compared else {
        **ALBUM, "rows": [{**row, "marked": True} for row in ALBUM["rows"]]}
    refresh = repository.refresh

    def compare(*, album_ids):
        refresh(album_ids=album_ids)
        repository.albums["lumor"] = written

    monkeypatch.setattr(repository, "refresh", compare)
    restarted = _writer(monkeypatch, repository)
    _retry(restarted)
    assert (len(saves), logged, tries.items) == (1, told, {})
    assert tries.left == [{"album:5": None}]


def test_an_app_that_stops_before_the_next_look_writes_no_loose_track_twice(
        monkeypatch, tries, drives, loose_edits, saves):
    loose_edits.owed.append(_loose_due())
    _run(_writer(monkeypatch, Repository({})), actor_account_id=7, total_rows=1)
    assert len(saves) == 1 and tries.left == []
    tries.items["track:7"] = _again("track:7", album_id=None, track_id=7, attempts=0, rows=None) | {
        "rows": [{"field": "title", "current_value": "Harbuor Glass", "proposed_value": "Harbour Glass"}]}
    loose_edits.owed.clear()  # Written: nothing is owed.
    _retry(_writer(monkeypatch, Repository({})))
    assert len(saves) == 1 and tries.items == {}


def test_the_writers_minute_asks_for_due_tries_once_and_reads_nothing_of_the_queue(monkeypatch, tries, drives):
    repository = Repository()
    _retry(_writer(monkeypatch, repository))
    assert tries.asked == 1 and repository.picked == [] and drives.looked == []


def test_history_takes_no_failure_of_a_quiet_save(monkeypatch):
    from music_app.services import log_history

    kept = []
    monkeypatch.setattr(log_history, "LogHistoryPostgresAdapter", lambda _config: SimpleNamespace(
        append=lambda entry, *, scope: kept.append(entry["action"])))
    for quiet in (False, True):
        for action in ("Tag edit failed", "Tag edit"):
            log_history.append_log_history({}, {"action": action}, scope=log_history.HistoryScope(
                library_id=1, quiet_failures=quiet))
    assert kept == ["Tag edit failed", "Tag edit", "Tag edit"]



def _joined_album(*, approved=True):
    """Glass Harbour with a joined second disc in a folder of its own; both disc folder rows approved."""
    def track(track_id, folder):
        return {"track_id": track_id, "disc_number": 1, "track_number": track_id % 10, "title": f"Song {track_id}",
                "path": f"{folder}/0{track_id % 10} - Song {track_id}.flac", "folder": folder,
                "root_kind": "main_library"}
    first, second = "X:/Music/Mira Vale/Glass Harbour", "X:/Inbox/Harbour Nights"
    rows = [{**_row("folder", f"2002 - Glass Harbour/CD{disc}", 0, 0, folder.rpartition("/")[2]),
             "kind": "album_folder", "local_track_id": track_id, "move_parent": None, "move_folder": None}
            for disc, folder, track_id in ((1, first, 11), (2, second, 21))]
    return {"library_id": 1, "album_id": 5, "rows": rows,
            "tracks": [track(11, first), track(12, first), track(21, second), track(22, second)]}


class _DiscSteps(Steps):
    def relocate_many(self, *, library_id, album_key, moves, recorded=None):
        self.events.append(("many", [(move["source"], move["target"], move["track_id"]) for move in moves]))
        if recorded is not None:
            recorded.append(40 + len(recorded) + sum(event[0] == "many" for event in self.events))


def _disc_writer(monkeypatch, listed, emptied):
    from music_app.routes import musicbrainz_corrections_writer_asgi as writer_module

    def files(plan, known):
        if plan["source"] in listed.get("refused", ()):
            raise writer_module.FileStepFailed("This folder also holds another album's files, so the disc stays "
                                               "where it is.")
        return [{"source": track["path"], "target": f"{plan['target']}/{track['path'].rpartition('/')[2]}",
                 "track_id": track["track_id"]} for track in plan["tracks"]] + [
            {"source": f"{plan['source']}/cover.jpg", "target": f"{plan['target']}/cover.jpg", "track_id": None}]
    monkeypatch.setattr(writer_module, "folder_file_moves", files)
    monkeypatch.setattr(writer_module, "remove_emptied", emptied.append)


def test_an_approved_disc_folder_moves_whole_as_one_recorded_step_with_its_other_files_and_writes_no_tag(
        monkeypatch, saves):
    steps, emptied = _with_steps(monkeypatch, _DiscSteps()), []
    _disc_writer(monkeypatch, {}, emptied)
    writer = _writer(monkeypatch, Repository({"lumor": _joined_album()}))
    _run(writer, actor_account_id=7, total_rows=2)

    assert saves == [] and writer.progress()["failed"] == 0
    assert [event[1] for event in steps.events if event[0] == "many"] == [
        [("X:/Music/Mira Vale/Glass Harbour/01 - Song 11.flac",
          "X:/Music/Mira Vale/2002 - Glass Harbour/CD1/01 - Song 11.flac", 11),
         ("X:/Music/Mira Vale/Glass Harbour/02 - Song 12.flac",
          "X:/Music/Mira Vale/2002 - Glass Harbour/CD1/02 - Song 12.flac", 12),
         ("X:/Music/Mira Vale/Glass Harbour/cover.jpg", "X:/Music/Mira Vale/2002 - Glass Harbour/CD1/cover.jpg", None)],
        [("X:/Inbox/Harbour Nights/01 - Song 21.flac", "X:/Music/Mira Vale/2002 - Glass Harbour/CD2/01 - Song 21.flac", 21),
         ("X:/Inbox/Harbour Nights/02 - Song 22.flac", "X:/Music/Mira Vale/2002 - Glass Harbour/CD2/02 - Song 22.flac", 22),
         ("X:/Inbox/Harbour Nights/cover.jpg", "X:/Music/Mira Vale/2002 - Glass Harbour/CD2/cover.jpg", None)]]
    assert not any(event[0] == "relocate" for event in steps.events), "never file by file into a folder of that name"
    assert emptied == ["X:/Music/Mira Vale/Glass Harbour", "X:/Inbox/Harbour Nights"]


def _under_another_title(album):
    return {**album, "rows": [{**row, "proposed_value": row["proposed_value"].replace("Glass Harbour", "Glass Harbours")}
                              for row in album["rows"]]}


def _disc_targets(steps):
    return [event[1][0][1].rpartition("/")[0] for event in steps.events if event[0] == "many"]


def test_a_running_move_keeps_the_folder_it_started_with_when_the_albums_title_is_decided_meanwhile(monkeypatch, saves):
    repository = Repository({"lumor": _joined_album()})

    class Decided(_DiscSteps):
        def relocate_many(self, **step):
            # The first disc is on its way: from here on the queue names both folders anew.
            repository.albums["lumor"] = _under_another_title(_joined_album())
            super().relocate_many(**step)

    steps = _with_steps(monkeypatch, Decided())
    _disc_writer(monkeypatch, {}, [])
    _run(_writer(monkeypatch, repository), actor_account_id=7, total_rows=2)

    assert _disc_targets(steps) == ["X:/Music/Mira Vale/2002 - Glass Harbour/CD1",
                                    "X:/Music/Mira Vale/2002 - Glass Harbour/CD2"], "both discs in one album folder"


def test_picked_disc_folders_still_move_when_the_title_was_decided_before_their_album_had_its_turn(monkeypatch, saves):
    steps = _with_steps(monkeypatch, _DiscSteps())
    _disc_writer(monkeypatch, {}, [])
    picked = [{**row, "album_key": "lumor"} for row in _joined_album()["rows"]]
    writer = _writer(monkeypatch, Repository({"lumor": _under_another_title(_joined_album())}))
    _run(writer, actor_account_id=7, rows=picked[1:], total_rows=1)

    assert _disc_targets(steps) == ["X:/Music/Mira Vale/2002 - Glass Harbours/CD2"], "the picked disc alone, as shown now"
    assert writer.progress()["failed"] == 0


def test_a_disc_folder_that_must_stay_moves_nothing_and_its_reason_is_kept_for_its_row(monkeypatch, saves):
    steps, emptied = _with_steps(monkeypatch, _DiscSteps()), []
    _disc_writer(monkeypatch, {"refused": ["X:/Inbox/Harbour Nights"]}, emptied)
    writer = _writer(monkeypatch, Repository({"lumor": _joined_album()}))
    _run(writer, actor_account_id=7, total_rows=2)

    assert [event[1][0][0] for event in steps.events if event[0] == "many"] == [
        "X:/Music/Mira Vale/Glass Harbour/01 - Song 11.flac"], "the other disc still moves"
    assert [event for event in steps.events if event[0] == "keep"] == [
        ("keep", 21, "This folder also holds another album's files, so the disc stays where it is.")]
    assert emptied == ["X:/Music/Mira Vale/Glass Harbour"] and writer.progress()["failed"] == 1
