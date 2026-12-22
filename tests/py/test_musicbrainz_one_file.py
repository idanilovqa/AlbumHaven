"""An album held as one file of its whole release: its CUE sheet written (and undone), and its MP3 split.

Files are made at test time (an invented release, a synthetic tone through ffmpeg); nothing reads private media and
nothing connects to a database: a recording connection stands in for Postgres."""
from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest

from music_app.services.cue_external_writer import (
    CueExternalWriteConflict, create_external_cue, remove_external_cue, replace_external_cue)
from music_app.services.cue_program import decode_cue_text, parse_cue_program
from music_app.services.musicbrainz_corrections_write import album_updates
from music_app.services.musicbrainz_evidence import album_level, album_signals
from music_app.services.musicbrainz_one_file import (
    CUE_EXISTS, CUE_KIND, CUE_REPLACE_FIELD, SPLIT_FORMATS, SPLIT_KIND, cue_path_for, one_file_rows, part_names, render_release_cue,
    track_starts)
from music_app.services.musicbrainz_one_file_steps import CUE_FAILED, OneFileSteps
from music_app.services.musicbrainz_release_identity import _decision
from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
from tests.py.lossless_formats_testing import wrap_in_iso_image, write_tagged_track
from tests.py.test_musicbrainz_whole_release_one_file import GROUP, RELEASE, TOTAL, _album, _remote

TRACKS = [{"disc_number": 1, "track_number": 1, "title": "Harbor Gate", "artist": "", "length_ms": 2000},
          {"disc_number": 1, "track_number": 2, "title": "Low Tide: Signal", "artist": "", "length_ms": 2000},
          {"disc_number": 1, "track_number": 3, "title": "Copper Morning", "artist": "", "length_ms": 2000}]


# -- Which albums ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title", ["fuzzy", "typo", "partial"])
def test_a_one_file_album_under_a_title_not_exactly_the_releases_is_never_its_whole_release_in_one_file(title):
    """The CUE sheet and split rows trust a 'release' decision carrying the signal: the matcher only decides a whole
    release in one file under the release's exact title. A one-file album's own signals, with any extra signal the
    matcher may add, never make a near title such a decision."""
    album = _album(TOTAL + 1)
    signals = album_signals(album, _remote())
    assert "whole_release_in_one_file" in signals
    extras = ["year", "durations", "incomplete", "bonus_extras", "album_version", "lengths_proven"]
    for count in range(len(extras) + 1):
        for extra in itertools.combinations(extras, count):
            found = signals | set(extra)
            decision = _decision(album, {"title": title, "group": {"id": GROUP, "title": "Azure Gate"},
                                         "signals": sorted(found), "level": album_level(title, found),
                                         "release_id": RELEASE, "disc": None})
            assert not (decision["state"] == "release" and "whole_release_in_one_file" in decision["signals"])


def test_the_exact_title_decides_the_whole_release_in_one_file():
    album = _album(TOTAL + 1)
    signals = album_signals(album, _remote())
    decision = _decision(album, {"title": "exact", "group": {"id": GROUP, "title": "Azure Gate"},
                                 "signals": sorted(signals), "level": album_level("exact", signals),
                                 "release_id": RELEASE, "disc": None})
    assert decision["state"] == "release" and "whole_release_in_one_file" in decision["signals"]


# -- Rows ------------------------------------------------------------------------------------------------------------

def test_an_mp3_album_in_one_file_gets_one_split_row_waiting():
    rows = one_file_rows({"one_file": {"file_name": "Tidewater Hours.mp3", "track_count": 11}}, source="musicbrainz",
                         exceptions={})
    # One row, waiting for approval: the file the app can cut is split, nothing written until approved.
    assert [(row["kind"], row["field"], row["mode"], row["current_value"], row["proposed_value"]) for row in rows] == [
        (SPLIT_KIND, "split", "review", "Tidewater Hours.mp3", "11")]


@pytest.mark.parametrize("name", ["Album.flac", "Album.wav", "Album.wv", "Album.tta", "Album.ape"])
def test_formats_the_app_does_not_cut_get_the_cue_sheet_alone_waiting_for_approval(name):
    rows = one_file_rows({"one_file": {"file_name": name, "track_count": 9}}, source="musicbrainz", exceptions={})
    assert [(row["kind"], row["field"], row["mode"]) for row in rows] == [(CUE_KIND, "cue", "review")]


def test_the_split_formats_are_one_table_mp3_copied_and_a_wavpack_disc_image_encoded_to_mp3():
    assert SPLIT_FORMATS == {".mp3": "copy", ".iso.wv": "mp3"}
    assert [row["kind"] for row in one_file_rows({"one_file": {"file_name": "Album.ISO.wv", "track_count": 9}},
                                                 source="musicbrainz", exceptions={})] == [SPLIT_KIND]


def test_a_written_cue_sheet_keeps_its_row_while_the_album_shows_as_its_tracks():
    rows = one_file_rows({"written_cue": {"file_name": "Northbound Static.flac", "track_count": 12}},
                         source="musicbrainz", exceptions={})
    assert [(row["kind"], row["proposed_value"], row["mode"]) for row in rows] == [(CUE_KIND, "12", "review")]


def test_a_written_cue_sheet_is_listed_with_its_undo_whatever_its_recorded_track_count():
    rows = one_file_rows({"written_cue": {"file_name": "Northbound Static.flac", "track_count": 0, "replaced": True}},
                         source="musicbrainz", exceptions={})
    assert [(row["kind"], row["field"]) for row in rows] == [(CUE_KIND, CUE_REPLACE_FIELD)]


def test_a_removed_row_stays_removed_and_a_one_track_release_gets_nothing():
    album = {"one_file": {"file_name": "Salt and Cedar.flac", "track_count": 10}}
    assert one_file_rows(
        album, source="musicbrainz", exceptions={("cue", 0, 0, "Salt and Cedar.flac", "10"): "removed_correction"}) \
        == []
    assert one_file_rows({"one_file": {"file_name": "Single.mp3", "track_count": 1}}, source="musicbrainz",
                         exceptions={}) == []
    assert one_file_rows({}, source="musicbrainz", exceptions={}) == []


def test_a_cue_sheet_already_there_that_the_app_does_not_play_waits_as_its_replacement():
    rows = one_file_rows({"one_file": {"file_name": "Salt and Cedar.flac", "track_count": 10, "cue_present": True}},
                         source="musicbrainz", exceptions={})
    assert [(row["kind"], row["field"], row["mode"]) for row in rows] == [(CUE_KIND, CUE_REPLACE_FIELD, "review")]
    # Written over the old sheet, it keeps its field: its Undo puts the old sheet back.
    written = one_file_rows({"written_cue": {"file_name": "Salt and Cedar.flac", "track_count": 10, "replaced": True}},
                            source="musicbrainz", exceptions={})
    assert [(row["field"], row["mode"]) for row in written] == [(CUE_REPLACE_FIELD, "review")]


def test_no_cue_sheet_row_when_the_release_lengths_do_not_fit_the_file():
    rows = one_file_rows({"one_file": {"file_name": "Tidewater Hours.mp3", "track_count": 11, "fits": False}},
                         source="musicbrainz", exceptions={})
    assert [row["kind"] for row in rows] == [SPLIT_KIND]
    assert one_file_rows({"one_file": {"file_name": "Album.flac", "track_count": 11, "fits": False}},
                         source="musicbrainz", exceptions={}) == []


class _PlanRepository:
    def __init__(self, path):
        self.path = path

    def one_file_plan(self, *, library_id, album_key):
        return {"path": self.path, "tracks": TRACKS, "written": None}


def test_the_split_dialog_of_a_file_the_app_cuts_lists_its_new_files_and_of_any_other_its_cue_sheets_tracks():
    from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService

    split = MusicBrainzCorrectionService(_PlanRepository("X:/Album/Harbor Lights.mp3")).split_plan(album_key="a")
    assert (split["cue"], split["reencoded"], [part["name"] for part in split["parts"]]) == (
        False, False, part_names(TRACKS))
    image = MusicBrainzCorrectionService(_PlanRepository("X:/Album/Harbor Lights.iso.wv")).split_plan(album_key="a")
    assert (image["cue"], image["reencoded"], [part["name"] for part in image["parts"]]) == (
        False, True, ["01 - Harbor Gate.mp3", "02 - Low Tide Signal.mp3", "03 - Copper Morning.mp3"])
    cue = MusicBrainzCorrectionService(_PlanRepository("X:/Album/Harbor Lights.flac")).split_plan(album_key="a")
    assert cue == {"file_name": "Harbor Lights.flac", "cue": True, "reencoded": False,
                   "parts": [{"name": "Harbor Gate", "length_seconds": 2}, {"name": "Low Tide: Signal", "length_seconds": 2},
                             {"name": "Copper Morning", "length_seconds": 2}]}


def test_the_rows_write_no_tags():
    rows = one_file_rows({"one_file": {"file_name": "Paper Lanterns.mp3", "track_count": 9}}, source="musicbrainz",
                         exceptions={})
    assert album_updates({"rows": rows, "tracks": [{"track_id": 1, "disc_number": 1, "track_number": 1,
                                                    "path": "X:/Paper Lanterns.mp3"}]}) == ({}, 0)


# -- The CUE sheet ---------------------------------------------------------------------------------------------------

def test_the_cue_sheet_plays_the_file_as_the_releases_tracks():
    starts = track_starts(TRACKS, 6.2)
    payload = render_release_cue(audio_name="Tidewater Hours.mp3", album_title="Tidewater Hours",
                                 album_artist="Marlow Kite", tracks=TRACKS, starts=starts)
    program = parse_cue_program(decode_cue_text(payload), source_name="Tidewater Hours.cue")
    assert not program.problems
    assert program.files == ("Tidewater Hours.mp3",)
    assert [track.title for track in program.tracks] == ["Harbor Gate", "Low Tide: Signal", "Copper Morning"]
    assert starts == [0, 150, 300]
    assert payload.startswith(b"\xef\xbb\xbf") and b"\r\n" in payload


def test_no_cue_sheet_when_a_length_is_unknown_or_the_tracks_do_not_fit_the_file():
    assert track_starts([{**TRACKS[0], "length_ms": 0}, TRACKS[1]], 10) == []
    assert track_starts(TRACKS, 3.9) == []


def test_the_cue_sheet_is_named_as_its_file():
    assert cue_path_for("X:\\Music\\Marlow Kite\\Tidewater Hours.mp3") == "X:\\Music\\Marlow Kite\\Tidewater Hours.cue"
    assert cue_path_for("/music/Tidewater Hours.flac") == "/music/Tidewater Hours.cue"


def test_a_new_cue_sheet_never_replaces_one_and_is_removed_only_as_written(tmp_path):
    sheet = tmp_path / "Album.cue"
    create_external_cue(sheet, b"written")
    assert sheet.read_bytes() == b"written"
    with pytest.raises(CueExternalWriteConflict, match="already exists"):
        create_external_cue(sheet, b"other")
    assert sheet.read_bytes() == b"written"
    assert list(tmp_path.iterdir()) == [sheet]  # No temporary file is left.
    sheet.write_bytes(b"edited")
    with pytest.raises(CueExternalWriteConflict, match="changed since it was written"):
        remove_external_cue(sheet, expected_source=b"written")
    assert sheet.exists()
    assert remove_external_cue(sheet, expected_source=b"edited") is True
    assert remove_external_cue(sheet, expected_source=b"edited") is False


def test_a_replaced_cue_sheet_is_written_over_only_as_read_and_its_read_only_flag_cleared(tmp_path):
    import os
    import stat

    sheet = tmp_path / "Album.cue"
    sheet.write_bytes(b"old")
    os.chmod(sheet, stat.S_IREAD)  # Windows' read-only flag, as on files copied from a CD.
    replace_external_cue(sheet, expected_source=b"old", replacement=b"new")
    assert sheet.read_bytes() == b"new" and os.access(sheet, os.W_OK)
    with pytest.raises(CueExternalWriteConflict, match="changed"):
        replace_external_cue(sheet, expected_source=b"old", replacement=b"newer")
    assert sheet.read_bytes() == b"new"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["Album.cue"]  # No temporary or backup file.


def test_a_read_only_cue_sheet_is_removed_as_written(tmp_path):
    import os
    import stat

    sheet = tmp_path / "Album.cue"
    sheet.write_bytes(b"written")
    os.chmod(sheet, stat.S_IREAD)
    assert remove_external_cue(sheet, expected_source=b"written") is True
    assert not sheet.exists()


class _Result:
    def __init__(self, row=None, rowcount=1):
        self._row, self.rowcount = row, rowcount

    def fetchone(self):
        return self._row


class _Database:
    """Records each statement; answers the step and written-sheet reads from what it holds."""

    def __init__(self, written=None):
        self.statements, self.steps, self.written = [], {}, written

    def __call__(self, _url):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if "insert into library.musicbrainz_file_steps" in sql:
            step = len(self.steps) + 1
            self.steps[step] = {**params, "state": "planned", "moves": json.loads(params["moves"])}
            return _Result({"id": step})
        if "update library.musicbrainz_file_steps" in sql:
            self.steps[params["id"]].update(state=params["state"], reason=params["reason"])
            return _Result()
        if "insert into library.musicbrainz_written_cue_sheets" in sql:
            self.written = {**params, "id": 3, "library_id": params["library_id"],
                            "tracks": json.loads(params["tracks"])}
            return _Result({"id": 3})
        if "select" in sql and "musicbrainz_written_cue_sheets" in sql:
            return _Result(self.written)
        if "delete from library.musicbrainz_written_cue_sheets" in sql:
            self.written = None
        return _Result()

    def undone(self):
        return [params for sql, params in self.statements if "'undone'" in sql]


def _plan(folder: Path, name="Tidewater Hours.mp3", **extra):
    return {"library_id": 7, "album_key": "marlow kite|tidewater hours", "path": str(folder / name),
            "duration_seconds": 6.0, "root_path": str(folder), "root_id": "root-1", "album_title": "Tidewater Hours",
            "album_artist": "Marlow Kite", "year": "2014", "release_mbid": RELEASE, "release_group_mbid": GROUP,
            "tracks": TRACKS, "written": None, **extra}


def _steps(database, **options):
    reconciled = []
    options.setdefault("reconcile_cue", lambda **kwargs: reconciled.append(kwargs))
    steps = OneFileSteps({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, connect=database,
                         queue_reconcile=lambda path: reconciled.append({"queued": path}), **options)
    return steps, reconciled


def test_the_cue_sheet_is_written_beside_the_file_indexed_and_recorded_with_its_bytes(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path)) is None
    sheet = tmp_path / "Tidewater Hours.cue"
    assert database.written["content"] == sheet.read_bytes()
    assert [step["state"] for step in database.steps.values()] == ["done"]
    assert reconciled[0]["source_path"] == sheet and reconciled[0]["root_id"] == "root-1"
    assert (tmp_path / "Tidewater Hours.mp3").read_bytes() == b"audio"  # The audio is never touched.


def test_an_existing_cue_sheet_is_kept_and_the_row_says_why(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    (tmp_path / "Tidewater Hours.cue").write_bytes(b"the user's own")
    database = _Database()
    steps, reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path)) == CUE_EXISTS
    assert (tmp_path / "Tidewater Hours.cue").read_bytes() == b"the user's own"
    assert [(step["state"], step["reason"]) for step in database.steps.values()] == [("failed", CUE_EXISTS)]
    assert database.written is None and reconciled == []


def test_an_approved_replacement_keeps_the_old_sheet_in_postgres_and_undo_puts_it_back_byte_for_byte(tmp_path):
    import os
    import stat

    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    old = b"\xef\xbb\xbfFILE \"Another Name.wav\" WAVE\r\n"
    sheet = tmp_path / "Tidewater Hours.cue"
    sheet.write_bytes(old)
    os.chmod(sheet, stat.S_IREAD)
    database = _Database()
    steps, reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path), replace=True) is None
    assert sheet.read_bytes() == database.written["content"] != old
    assert database.written["previous"] == old
    assert [step["state"] for step in database.steps.values()] == ["done"]
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None
    assert sheet.read_bytes() == old
    assert database.written is None
    assert [row["field"] for row in database.undone()] == [CUE_REPLACE_FIELD]
    # The old sheet is indexed again as it is, not as a removed one.
    assert reconciled[-2]["source_path"] == sheet and reconciled[-2]["checked"] is False


def test_undo_of_a_replacement_keeps_a_sheet_edited_since(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet = tmp_path / "Tidewater Hours.cue"
    sheet.write_bytes(b"old")
    database = _Database()
    steps, _reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path), replace=True) is None
    sheet.write_bytes(b"edited by hand")
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    assert "changed since it was written" in steps.undo_cue(album_key="marlow kite|tidewater hours",
                                                            actor_account_id=3)
    assert sheet.read_bytes() == b"edited by hand" and database.written is not None


def test_a_replacement_the_app_cannot_index_puts_the_old_sheet_back(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet = tmp_path / "Tidewater Hours.cue"
    sheet.write_bytes(b"old")
    database = _Database()

    def refuse(**_kwargs):
        raise CueExternalWriteConflict("The corrected CUE program could not be reconciled.")

    steps, _reconciled = _steps(database, reconcile_cue=refuse)
    assert steps.write_cue(_plan(tmp_path), replace=True) == CUE_FAILED
    assert sheet.read_bytes() == b"old" and database.written is None


def test_a_replacement_whose_sheet_is_gone_writes_a_new_one(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, _reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path), replace=True) is None
    assert database.written["previous"] is None
    assert (tmp_path / "Tidewater Hours.cue").read_bytes() == database.written["content"]


def test_a_cue_sheet_that_is_not_indexed_is_removed_again(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()

    def refuse(**_kwargs):
        raise CueExternalWriteConflict("The corrected CUE program could not be reconciled.")

    steps, _reconciled = _steps(database, reconcile_cue=refuse)
    assert steps.write_cue(_plan(tmp_path)) == CUE_FAILED
    assert not (tmp_path / "Tidewater Hours.cue").exists()
    assert database.written is None


def test_undo_removes_the_written_cue_sheet_and_records_the_row_undone(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, reconciled = _steps(database)
    recorded = []
    steps.write_cue(_plan(tmp_path), recorded=recorded)
    assert recorded == [3], "the write's record names it in its Log History entry"
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None
    assert not (tmp_path / "Tidewater Hours.cue").exists()
    assert database.written is None
    assert [(row["field"], row["current"], row["proposed"]) for row in database.undone()] == [
        ("cue", "Tidewater Hours.mp3", "3")]
    assert {"queued": str(tmp_path / "Tidewater Hours.mp3")} in reconciled


@pytest.mark.parametrize("replaced,event_type", [(False, "cue_sheet_write_undo"), (True, "cue_sheet_replace_undo")])
def test_undo_records_its_log_history_entry_in_the_statement_that_records_the_row_undone(tmp_path, replaced, event_type):
    # No undo without its entry: one statement, inside the undo's own lease and transaction.
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    if replaced:
        (tmp_path / "Tidewater Hours.cue").write_bytes(b"old sheet")
    database = _Database()
    steps, _reconciled = _steps(database)
    steps.write_cue(_plan(tmp_path), replace=replaced)
    database.written.update(album_title="Tidewater Hours", artist_name="Marlow Kite")
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    before = len(database.statements)

    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None

    [(sql, params)] = [(sql, params) for sql, params in database.statements if "'undone'" in sql]
    assert "insert into ops.log_history_events" in sql and "ops.log_history_heads" in sql
    entry = params["log_payload"].obj
    assert (entry["event_type"], entry["album"], entry["artist"], entry["file_names"]) == (
        event_type, "Tidewater Hours", "Marlow Kite", ["Tidewater Hours.cue"])
    assert params["log_library_id"] == 7 and params["log_event_id"] == entry["id"]
    # The write's undone mark goes with them: its Log History entry then reads Undone.
    assert "insert into library.musicbrainz_undone_writes" in sql and params["undo_ref"] == "cue_sheet:3"
    assert len(database.statements) - before == 3, "the read, the forget and the undone row: no statement more"


def test_undo_keeps_a_cue_sheet_edited_since_it_was_written(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, _reconciled = _steps(database)
    steps.write_cue(_plan(tmp_path))
    (tmp_path / "Tidewater Hours.cue").write_bytes(b"edited by hand")
    reason = steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3)
    assert reason == "The CUE sheet was changed since it was written, so it was kept."
    assert (tmp_path / "Tidewater Hours.cue").read_bytes() == b"edited by hand"
    assert database.written is not None and database.undone() == []


# -- The split -------------------------------------------------------------------------------------------------------

def test_parts_are_named_as_combine_names_them():
    assert part_names(TRACKS) == ["01 - Harbor Gate.mp3", "02 - Low Tide Signal.mp3", "03 - Copper Morning.mp3"]
    two_discs = [TRACKS[0], {**TRACKS[1], "disc_number": 2, "track_number": 1}]
    assert part_names(two_discs) == ["1-01 - Harbor Gate.mp3", "2-01 - Low Tide Signal.mp3"]


@pytest.fixture
def one_file_album(tmp_path):
    write_tagged_track(tmp_path / "Tidewater Hours.mp3", seconds=6, tags={"title": "Tidewater Hours"},
                       encoder="libmp3lame")
    return tmp_path


def _split_steps(database, removed):
    return _steps(database, remove_original=lambda removal: (removed.append(removal),
                                                              Path(removal["source"]).unlink()))[0]


def test_an_mp3_is_cut_into_its_tracks_tagged_and_only_then_its_original_removed(one_file_album):
    from mutagen import File as MutagenFile

    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(one_file_album))
    assert steps.split(_plan(one_file_album)) is None
    names = sorted(path.name for path in one_file_album.iterdir())
    assert names == ["01 - Harbor Gate.mp3", "02 - Low Tide Signal.mp3", "03 - Copper Morning.mp3"]
    for number, name in enumerate(names, start=1):
        audio = MutagenFile(one_file_album / name, easy=True)
        assert abs(audio.info.length - 2.0) <= 1.0
        assert audio["tracknumber"] == [str(number)] and audio["album"] == ["Tidewater Hours"]
        assert audio["artist"] == ["Marlow Kite"]
    assert len(removed) == 1
    assert [step["state"] for step in database.steps.values()] == ["done"]


def test_a_part_of_the_wrong_length_stops_the_split_and_keeps_the_original(one_file_album):
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(one_file_album))
    steps._length = lambda _path: 0.5
    reason = steps.split(_plan(one_file_album))
    assert "came out 0 s long instead of 2 s" in reason
    assert sorted(path.name for path in one_file_album.iterdir()) == ["Tidewater Hours.mp3"]
    assert removed == [] and [step["state"] for step in database.steps.values()] == ["failed"]


def test_a_part_name_already_taken_stops_the_split_before_any_file_is_touched(one_file_album):
    (one_file_album / "02 - Low Tide Signal.mp3").write_bytes(b"someone else's")
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(one_file_album))
    reason = "02 - Low Tide Signal.mp3 already exists, so Tidewater Hours.mp3 was not split."
    assert steps.split(_plan(one_file_album)) == reason
    assert (one_file_album / "02 - Low Tide Signal.mp3").read_bytes() == b"someone else's"
    assert sorted(path.name for path in one_file_album.iterdir()) == ["02 - Low Tide Signal.mp3", "Tidewater Hours.mp3"]
    assert [(step["state"], step["reason"]) for step in database.steps.values()] == [("failed", reason)], \
        "the row shows why"
    assert removed == []


@pytest.mark.parametrize("name", ["Album.flac", "Album.wv"])
def test_other_formats_are_never_split(tmp_path, name):
    database = _Database()
    steps, _reconciled = _steps(database)
    assert steps.split(_plan(tmp_path, name=name)) == f"{name} is not a file the app can split."
    assert database.steps == {}


def test_a_split_after_a_written_cue_sheet_cuts_by_its_tracks_and_removes_it(one_file_album):
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(one_file_album))
    steps.write_cue(_plan(one_file_album))
    written = dict(database.written)
    plan = _plan(one_file_album, tracks=[], written={"cue_path": written["cue_path"], "content": written["content"],
                                                     "tracks": written["tracks"]})
    assert steps.split(plan) is None
    assert not (one_file_album / "Tidewater Hours.cue").exists() and database.written is None
    assert len(list(one_file_album.glob("0*.mp3"))) == 3


def test_recovery_puts_back_a_split_the_original_survived(one_file_album):
    database = _Database()
    steps, _reconciled = _steps(database)
    part = one_file_album / "01 - Harbor Gate.mp3"
    part.write_bytes(b"not this split's")
    step = {"id": 1, "kind": "split", "library_id": 7, "album_key": "k",
            "moves": [{"source": str(one_file_album / "Tidewater Hours.mp3"),
                       "parts": [{"temp": str(one_file_album / ".album-haven-split-x.mp3"), "target": str(part),
                                  "length": 2.0}]}]}
    database.steps[1] = {"state": "planned"}
    steps._length = lambda _path: 9.0
    steps.recover(step)
    assert part.read_bytes() == b"not this split's"  # Not as long as its slot: not this split's part.
    assert database.steps[1]["state"] == "cancelled"


# -- A WavPack disc image (".iso.wv"), PCM or DSD: its parts are MP3 files at 320 kbps -------------------------------

def _image_album(folder: Path, stream: Path) -> Path:
    wrap_in_iso_image(stream, folder / "Tidewater Hours.iso.wv")
    stream.unlink()
    return folder


@pytest.fixture
def disc_image_album(tmp_path):
    return _image_album(tmp_path, write_tagged_track(tmp_path / "stream.wv", seconds=6, tags={}))


def _split_image(folder: Path) -> list[Path]:
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(folder))
    assert steps.split(_plan(folder, name="Tidewater Hours.iso.wv")) is None
    assert len(removed) == 1 and [step["state"] for step in database.steps.values()] == ["done"]
    return sorted(folder.iterdir())


def _samples(path: Path, rate: int) -> list[int]:
    """The part decoded as players decode it (its LAME header's delay and padding left out), mono, 16-bit."""
    import array
    import subprocess

    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable

    decoded = subprocess.run([resolve_ffmpeg_executable(), "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(rate),
                              "-f", "s16le", "-"], check=True, capture_output=True, timeout=60)
    return list(array.array("h", decoded.stdout))


def _rms(samples: list[int]) -> float:
    return (sum(sample * sample for sample in samples) / len(samples)) ** 0.5


def test_a_pcm_wavpack_disc_image_is_split_into_mp3_files_at_320_kbps_each_decoded_and_tagged(disc_image_album):
    from mutagen.mp3 import MP3

    from music_app.services.musicbrainz_one_file_steps import decoded_length

    parts = _split_image(disc_image_album)
    assert [part.name for part in parts] == ["01 - Harbor Gate.mp3", "02 - Low Tide Signal.mp3", "03 - Copper Morning.mp3"]
    for number, part in enumerate(parts, start=1):
        audio = MP3(part)
        assert (audio.info.bitrate, audio.info.sample_rate, audio.info.channels) == (320000, 44100, 2)
        assert abs(decoded_length(str(part)) - 2.0) <= 0.05, "every sample of its slot"
        assert str(audio.tags["TIT2"]) == TRACKS[number - 1]["title"] and str(audio.tags["TRCK"]) == str(number)
        assert str(audio.tags["TALB"]) == "Tidewater Hours" and str(audio.tags["TPE1"]) == "Marlow Kite"


def test_mp3_parts_that_follow_each_other_play_on_without_an_added_gap(disc_image_album):
    first, second = (_samples(part, 44100) for part in _split_image(disc_image_album)[:2])
    # Each decodes to exactly its slot: the encoder's delay and padding are in the LAME header, not in the audio.
    assert [len(first), len(second)] == [88200, 88200]
    # Across the join the tone runs on: no 5 ms stretch near it is quieter than half the tone.
    tone, join = _rms(first), first[-2205:] + second[:2205]
    assert min(_rms(join[start:start + 220]) for start in range(0, len(join) - 220, 110)) > tone / 2


@pytest.mark.parametrize(("source_rate", "part_rate"), [(96000, 48000), (88200, 44100), (48000, 48000)])
def test_a_high_sample_rate_disc_image_makes_mp3_parts_at_its_familys_rate(tmp_path, source_rate, part_rate):
    from mutagen.mp3 import MP3

    from music_app.services.musicbrainz_one_file_steps import decoded_length

    folder = _image_album(tmp_path, write_tagged_track(tmp_path / "stream.wv", seconds=6, tags={},
                                                      sample_rate=source_rate))
    for part in _split_image(folder):
        assert (MP3(part).info.sample_rate, MP3(part).info.bitrate) == (part_rate, 320000)
        assert abs(decoded_length(str(part)) - 2.0) <= 0.05


def test_a_dsd_wavpack_disc_image_is_decoded_at_its_speed_low_passed_and_split_into_mp3_files(tmp_path):
    from mutagen.mp3 import MP3

    from music_app.services.musicbrainz_one_file_steps import decoded_length, mp3_encoding, source_rate
    from music_app.services.playback_own_lossless import wavpack_holds_dsd
    from tests.py.lossless_formats_testing import DSD_TONE_HZ, write_dsd_wavpack

    folder = _image_album(tmp_path, write_dsd_wavpack(tmp_path / "stream.wv", seconds=6))
    image = str(folder / "Tidewater Hours.iso.wv")
    ffmpeg = resolve_ffmpeg_executable()
    # A real DSD stream, decoded at its own rate (DSD64 / 8), low-passed and resampled to 44.1 kHz.
    assert wavpack_holds_dsd(Path(image)) and source_rate(ffmpeg, image) == 352800
    assert mp3_encoding(ffmpeg, image)[:2] == ["-af", "lowpass=f=20000,aresample=44100"]
    for part in _split_image(folder):
        assert (MP3(part).info.sample_rate, MP3(part).info.bitrate) == (44100, 320000)
        assert abs(decoded_length(str(part)) - 2.0) <= 0.05, "decoded at its speed: as long as its slot"
        middle = _samples(part, 44100)[11025:-11025]
        crossings = sum(1 for before, after in zip(middle, middle[1:]) if (before < 0) != (after < 0))
        assert abs(crossings / 2 / (len(middle) / 44100) - DSD_TONE_HZ) < 2, "the tone at its own pitch"


def test_a_part_that_does_not_decode_to_its_length_deletes_every_part_and_keeps_the_image(disc_image_album):
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(disc_image_album))
    from music_app.services.musicbrainz_one_file_steps import decoded_length

    lengths = iter([2.0, 0.0])
    steps._length = lambda path: next(lengths, decoded_length(path))
    image = (disc_image_album / "Tidewater Hours.iso.wv").read_bytes()
    reason = steps.split(_plan(disc_image_album, name="Tidewater Hours.iso.wv"))
    assert reason == "A part of Tidewater Hours.iso.wv came out 0 s long instead of 2 s, so Tidewater Hours.iso.wv was " \
                     "not split."
    assert [path.name for path in disc_image_album.iterdir()] == ["Tidewater Hours.iso.wv"]
    assert (disc_image_album / "Tidewater Hours.iso.wv").read_bytes() == image and removed == []


@pytest.mark.parametrize("suffix", [".mp3", ".wv"])
def test_recovery_finishes_a_disc_image_split_past_its_last_check_whatever_names_it_planned(disc_image_album, suffix):
    # A crash after the image went to the Recycle Bin: its parts are named, and recovery finishes the step. A split
    # planned before its parts became MP3 files recorded WavPack names (".wv"); recovery goes by the recorded names.
    database = _Database()
    steps, reconciled = _steps(database)
    image = disc_image_album / "Tidewater Hours.iso.wv"
    image.unlink()
    part = disc_image_album / f"01 - Harbor Gate{suffix}"
    part.write_bytes(b"a part")
    step = {"id": 1, "kind": "split", "library_id": 7, "album_key": "k",
            "moves": [{"source": str(image), "parts": [{"temp": str(disc_image_album / f".album-haven-split-x{suffix}"),
                                                        "target": str(part), "length": 2.0}]}]}
    database.steps[1] = {"state": "planned"}
    steps.recover(step)
    assert database.steps[1]["state"] == "done" and part.read_bytes() == b"a part"
    assert [entry["queued"] for entry in reconciled] == [str(image), str(part)]


@pytest.mark.parametrize("suffix", [".mp3", ".wv"])
def test_recovery_puts_back_a_disc_image_split_the_image_survived_whatever_names_it_planned(disc_image_album, suffix):
    database = _Database()
    steps, _reconciled = _steps(database)
    temp = disc_image_album / f".album-haven-split-x{suffix}"
    temp.write_bytes(b"half a part")
    step = {"id": 1, "kind": "split", "library_id": 7, "album_key": "k",
            "moves": [{"source": str(disc_image_album / "Tidewater Hours.iso.wv"),
                       "parts": [{"temp": str(temp), "target": str(disc_image_album / f"01 - Harbor Gate{suffix}"),
                                  "length": 2.0}]}]}
    database.steps[1] = {"state": "planned"}
    steps._length = lambda _path: 0.0
    steps.recover(step)
    assert [path.name for path in disc_image_album.iterdir()] == ["Tidewater Hours.iso.wv"]
    assert database.steps[1]["state"] == "cancelled"
