"""An album held as one file gets its CUE sheet without a click, as Write to files writes it.

The corrections writer is handed an album once its file is measured or its rows are refreshed after a new decision,
and at its start walks the CUE sheet rows for any measured while nobody listened. It writes only while writing to
files is on, only a sheet row that waits or is applied (never one the user undid, which the album's read leaves
out), and only once the album's songs can be placed; a try is not repeated while its row and file are unchanged.
Fakes stand in for Postgres and the file steps; nothing is written to a file."""
from __future__ import annotations

import asyncio
import threading

import pytest

from music_app.routes import musicbrainz_corrections_writer_asgi as writer_module
from music_app.services import one_file_sheet_requests
from music_app.services.musicbrainz_one_file import SongStarts
from music_app.services.musicbrainz_one_file_steps import OneFileSteps
from tests.py.test_musicbrainz_corrections_writer import Repository, _row, _writer

CUE_ROW = {**_row("cue", "3", current="Harbor Lights.flac"), "kind": "one_file_cue"}


def _album(album_id=5, rows=(CUE_ROW,)):
    return {"library_id": 1, "album_id": album_id, "album_title": "Harbor Lights", "rows": list(rows), "tracks": []}


class SheetRepository(Repository):
    def __init__(self, albums, *, rows_after=None):
        super().__init__(albums)
        self.catch_up, self.saved, self.pages = None, [], []
        self.rows_after = rows_after

    def one_file_plan(self, *, library_id, album_key, part=0):
        return {"path": f"X:/{album_key}/Harbor Lights.flac", "tracks": [{}, {}, {}]}

    def sheet_catch_up(self):
        return self.catch_up

    def one_file_sheet_albums(self, *, after, limit):
        self.pages.append(after)
        keys = sorted(key for key in self.albums if key > after)
        return keys[:limit]

    def save_sheet_catch_up(self, *, after, observed_at):
        self.catch_up = after
        self.saved.append(after)


@pytest.fixture
def placed(monkeypatch):
    """Every album's songs can be placed, and its file is as it was; a test changes either."""
    state = {"starts": SongStarts([0, 150, 300], [False] * 3), "identity": {"file_size_bytes": 1, "modified_at_ns": 1}}
    monkeypatch.setattr(OneFileSteps, "song_starts", lambda self, plan, tracks, **_options: state["starts"])
    from music_app.services import one_file_levels_postgres

    monkeypatch.setattr(one_file_levels_postgres, "file_identity", lambda _path: dict(state["identity"]))
    return state


@pytest.fixture
def written(monkeypatch):
    """Each album the writer writes, with the rows and actor it writes them as; refreshed as Write to files does."""
    calls = []

    async def write_album(self, album_key, picked, actor_account_id):
        calls.append((album_key, [row["field"] for row in picked], actor_account_id))
        return 1

    monkeypatch.setattr(writer_module.MusicBrainzCorrectionsWriter, "_write_album", write_album)
    return calls


def _drain(writer, *keys):
    async def go():
        writer.request_sheets(list(keys))
        await writer.write_requested()

    asyncio.run(go())


def test_a_measured_album_gets_its_cue_sheet_written_as_write_to_files_writes_it_with_no_actor(
        monkeypatch, placed, written):
    repository = SheetRepository({"harbor": _album()})
    writer = _writer(monkeypatch, repository)
    _drain(writer, "harbor")
    assert written == [("harbor", ["cue"], None)]
    # Its read took the waiting sheet row as a picked one.
    assert repository.picked[0] is True


def test_each_file_of_several_gets_its_sheet_and_a_file_not_placed_yet_waits_alone(monkeypatch, placed):
    side_a = {**_row("cue", "5", track=1, current="Side A.mp3"), "kind": "one_file_cue"}
    side_b = {**_row("cue", "2", track=2, current="Side B.mp3"), "kind": "one_file_cue"}
    repository = SheetRepository({"harbor": _album(rows=(side_a, side_b))})
    asked = []
    plan = repository.one_file_plan

    def one_file_plan(*, library_id, album_key, part=0):
        asked.append(part)
        return plan(library_id=library_id, album_key=album_key, part=part)

    repository.one_file_plan = one_file_plan
    unplaced = {2}
    monkeypatch.setattr(OneFileSteps, "song_starts", lambda self, plan, tracks, **_options: SongStarts([], [])
                        if plan.get("part") in unplaced else placed["starts"])
    original = repository.one_file_plan
    repository.one_file_plan = lambda **key: {**original(**key), "part": key.get("part", 0)}
    parts = []

    async def write_album(self, album_key, picked, actor_account_id):
        parts.append([row["track_number"] for row in picked])
        return 1

    monkeypatch.setattr(writer_module.MusicBrainzCorrectionsWriter, "_write_album", write_album)
    writer = _writer(monkeypatch, repository)
    writer._catching_up = False  # The hand-over alone.
    _drain(writer, "harbor")
    # Each file is read as its own part; the one placed is written, the other waits without a failure.
    assert asked == [1, 2] and parts == [[1]]
    # Once the second can be placed it is written alone: the first, tried as it is, is not written again.
    unplaced.clear()
    _drain(writer, "harbor")
    assert asked == [1, 2, 1, 2] and parts == [[1], [2]]


def test_a_replacement_row_is_written_too_and_an_album_without_a_sheet_row_is_left_alone(
        monkeypatch, placed, written):
    split = {**_row("split", "3", current="Harbor Lights.mp3"), "kind": "one_file_split"}
    replace = {**CUE_ROW, "field": "cue_replace"}
    repository = SheetRepository({"harbor": _album(rows=[replace]), "lumor": _album(6, rows=[split]),
                                  "nadir": _album(7, rows=[])})
    writer = _writer(monkeypatch, repository)
    _drain(writer, "harbor", "lumor", "nadir")
    assert written == [("harbor", ["cue_replace"], None)]


def test_nothing_is_written_while_writing_to_files_is_off_and_the_next_start_catches_up(monkeypatch, placed, written):
    repository = SheetRepository({"harbor": _album()})
    _drain(_writer(monkeypatch, repository, enabled=False), "harbor")
    assert written == [] and repository.picked == [] and repository.pages == []
    # Switched on, the writer's start walks the sheet rows and writes the sheet.
    _drain(_writer(monkeypatch, repository))
    assert written == [("harbor", ["cue"], None)]


def test_an_album_whose_songs_cannot_be_placed_waits_without_a_failure(monkeypatch, placed, written):
    placed["starts"] = SongStarts([], [], "not_measured")
    repository = SheetRepository({"harbor": _album()})
    writer = _writer(monkeypatch, repository)
    _drain(writer, "harbor")
    assert written == []
    # Measured, it is handed over again and written.
    placed["starts"] = SongStarts([0, 150, 300], [False, True, True])
    _drain(writer, "harbor")
    assert written == [("harbor", ["cue"], None)]


def test_a_try_is_not_repeated_until_its_row_or_its_file_changes(monkeypatch, placed, written):
    repository = SheetRepository({"harbor": _album()})
    writer = _writer(monkeypatch, repository)
    for _turn in range(3):
        _drain(writer, "harbor")  # A failed try's refresh hands it over again.
    assert len(written) == 1
    placed["identity"] = {"file_size_bytes": 2, "modified_at_ns": 2}
    _drain(writer, "harbor")
    repository.albums["harbor"] = _album(rows=[{**CUE_ROW, "proposed_value": "4"}])
    _drain(writer, "harbor")
    assert len(written) == 3


def test_a_redone_sheet_is_tried_again_though_its_row_and_file_are_as_before(monkeypatch, placed, written):
    repository = SheetRepository({"harbor": _album(), "lumor": _album(6)})
    writer = _writer(monkeypatch, repository)
    _drain(writer, "harbor", "lumor")
    writer.retry_sheets(["harbor"])
    _drain(writer, "lumor")
    assert [key for key, _fields, _actor in written] == ["harbor", "lumor", "harbor"]


def test_one_albums_error_is_logged_and_the_next_album_is_still_written(monkeypatch, placed, written, caplog):
    repository = SheetRepository({"harbor": _album(), "lumor": _album(6)})
    original = repository.album_write

    def album_write(*, album_key, picked=False):
        if album_key == "harbor":
            raise RuntimeError("unreadable")
        return original(album_key=album_key, picked=picked)

    repository.album_write = album_write
    _drain(_writer(monkeypatch, repository), "harbor", "lumor")
    assert written == [("lumor", ["cue"], None)]
    assert "was not written" in caplog.text


def test_the_catch_up_walks_the_sheet_rows_a_page_at_a_time_and_goes_on_from_where_it_stopped(
        monkeypatch, placed, written):
    monkeypatch.setattr(writer_module, "_SHEET_PAGE", 2)
    repository = SheetRepository({key: _album(album_id) for album_id, key in enumerate("abcde", start=1)})
    repository.catch_up = "b"  # A pass stopped after b.
    writer = _writer(monkeypatch, repository)

    async def go():
        while writer._catching_up:
            await writer.write_requested()

    asyncio.run(go())
    assert [key for key, _fields, _actor in written] == ["c", "d", "e"]
    assert repository.pages == ["b", "d"] and repository.saved == ["d", None]


@pytest.mark.parametrize("keys", ["", "a"])
def test_a_catch_up_that_ends_on_its_first_page_changes_no_kept_place(monkeypatch, placed, written, keys):
    repository = SheetRepository({key: _album(album_id) for album_id, key in enumerate(keys, start=1)})
    writer = _writer(monkeypatch, repository)
    asyncio.run(writer.write_requested())
    assert writer._catching_up is False and repository.saved == []
    assert [key for key, _fields, _actor in written] == list(keys)


def test_a_failed_catch_up_goes_on_from_its_kept_place_an_hour_later_once_each_hour(monkeypatch, placed, written,
                                                                                   caplog):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(writer_module, "_SHEET_PAGE", 2)
    repository = SheetRepository({key: _album(album_id) for album_id, key in enumerate("abcd", start=1)})
    repository.catch_up = "a"
    failing = {"left": 2}
    pages = repository.one_file_sheet_albums

    def one_file_sheet_albums(*, after, limit):
        if failing["left"]:
            failing["left"] -= 1
            raise RuntimeError("database away")
        return pages(after=after, limit=limit)

    repository.one_file_sheet_albums = one_file_sheet_albums
    writer = _writer(monkeypatch, repository)
    clock = {"now": datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)}
    writer._now = lambda: clock["now"]

    def run(minutes):
        clock["now"] += timedelta(minutes=minutes)
        asyncio.run(writer.write_requested())

    run(0)  # Fails: no traceback, only the error's type.
    assert writer._catching_up is False and "could not be caught up: RuntimeError." in caplog.text
    assert "Traceback" not in caplog.text
    run(30)  # Not tried again within the hour.
    assert failing["left"] == 1
    run(31)  # The hour's one try, which fails again.
    assert failing["left"] == 0 and writer._catching_up is False
    run(61)  # From the kept place on.
    while writer._catching_up:
        run(0)
    assert [key for key, _fields, _actor in written] == ["b", "c", "d"] and repository.saved == ["c", None]


def test_an_album_handed_over_from_another_thread_wakes_the_writer(monkeypatch, placed, written):
    repository = SheetRepository({"harbor": _album()})
    writer = _writer(monkeypatch, repository, enabled=True)
    writer._catching_up = False

    async def go():
        writer._loop = asyncio.get_running_loop()
        one_file_sheet_requests.listen(writer.request_sheets)
        try:
            thread = threading.Thread(target=one_file_sheet_requests.request_sheets, args=(["harbor"],))
            thread.start()
            thread.join()
            await asyncio.wait_for(writer._wake.wait(), 5)
            await writer.write_requested()
        finally:
            one_file_sheet_requests.listen(None)

    asyncio.run(go())
    assert written == [("harbor", ["cue"], None)]


def test_handing_over_with_nobody_listening_or_a_failing_listener_never_raises():
    one_file_sheet_requests.listen(None)
    one_file_sheet_requests.request_sheets(["harbor"])

    def broken(_keys):
        raise RuntimeError("closed")

    one_file_sheet_requests.listen(broken)
    try:
        one_file_sheet_requests.request_sheets(["harbor"])
    finally:
        one_file_sheet_requests.listen(None)
