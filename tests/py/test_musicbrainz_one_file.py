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
    CUE_EXISTS, CUE_KIND, CUE_REPLACE_FIELD, SPLIT_FORMATS, SPLIT_KIND, SongStarts, cue_path_for, one_file_rows, part_names,
    render_release_cue)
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

def test_an_mp3_album_in_one_file_gets_its_cue_sheet_applied_and_a_split_row_waiting():
    rows = one_file_rows({"one_file": {"file_name": "Tidewater Hours.mp3", "track_count": 11}}, source="musicbrainz",
                         exceptions={})
    # The sheet applies by itself, so the album shows as its songs at once; the split waits for approval.
    assert [(row["kind"], row["field"], row["mode"], row["current_value"], row["proposed_value"]) for row in rows] == [
        (CUE_KIND, "cue", "auto", "Tidewater Hours.mp3", "11"),
        (SPLIT_KIND, "split", "review", "Tidewater Hours.mp3", "11")]


@pytest.mark.parametrize("name", ["Album.flac", "Album.wav", "Album.m4a", "Album.ogg"])
def test_formats_the_app_does_not_cut_get_the_cue_sheet_alone_applied(name):
    rows = one_file_rows({"one_file": {"file_name": name, "track_count": 9}}, source="musicbrainz", exceptions={})
    assert [(row["kind"], row["field"], row["mode"]) for row in rows] == [(CUE_KIND, "cue", "auto")]


def test_the_split_formats_are_one_table_mp3_copied_and_every_rare_lossless_format_converted():
    assert SPLIT_FORMATS == {".mp3": "copy", **{ending: "convert" for ending in (
        ".iso.wv", ".wv", ".ape", ".tta", ".dsf", ".mdf")}}


@pytest.mark.parametrize("name", ["Album.ISO.wv", "Album.wv", "Album.APE", "Album.tta", "Album.dsf", "Album.mdf"])
def test_a_rare_lossless_file_gets_its_sheet_applied_and_its_split_waiting(name):
    rows = one_file_rows({"one_file": {"file_name": name, "track_count": 9}}, source="musicbrainz", exceptions={})
    assert [(row["kind"], row["mode"]) for row in rows] == [(CUE_KIND, "auto"), (SPLIT_KIND, "review")]


def test_a_written_cue_sheet_keeps_its_row_while_the_album_shows_as_its_tracks():
    rows = one_file_rows({"written_cues": [{"file_name": "Northbound Static.flac", "track_count": 12}]},
                         source="musicbrainz", exceptions={})
    assert [(row["kind"], row["proposed_value"], row["mode"]) for row in rows] == [(CUE_KIND, "12", "auto")]


def test_a_written_sheet_of_a_file_the_app_cuts_keeps_its_split_row_under_the_same_key():
    before = one_file_rows({"one_file": {"file_name": "Tidewater Hours.mp3", "track_count": 11}},
                           source="musicbrainz", exceptions={})
    # Once the sheet is written the album has several songs: its written sheet still ties the file to its rows, so
    # the split row stays, with the key it was approved under.
    after = one_file_rows({"written_cues": [{"part": 0, "file_part": 0, "file_name": "Tidewater Hours.mp3",
                                             "shown_name": "Tidewater Hours.mp3", "track_count": 11}]},
                          source="musicbrainz", exceptions={})
    assert after == before
    # A sheet whose file is no longer the album's file keeps only its own row, with its Undo.
    apart = one_file_rows({"written_cues": [{"part": 0, "file_part": None, "file_name": "Tidewater Hours.mp3",
                                             "track_count": 11}]}, source="musicbrainz", exceptions={})
    assert [row["kind"] for row in apart] == [CUE_KIND]


def test_an_undone_sheet_hides_only_its_own_row_and_the_split_row_waits_on():
    rows = one_file_rows({"one_file": {"file_name": "Tidewater Hours.mp3", "track_count": 11}}, source="musicbrainz",
                         exceptions={("cue", 0, 0, "Tidewater Hours.mp3", "11"): "removed_correction"})
    assert [(row["kind"], row["mode"]) for row in rows] == [(SPLIT_KIND, "review")]


def test_a_written_cue_sheet_is_listed_with_its_undo_whatever_its_recorded_track_count():
    rows = one_file_rows({"written_cues": [{"file_name": "Northbound Static.flac", "track_count": 0, "replaced": True}]},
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


def test_a_cue_sheet_already_there_that_the_app_does_not_play_is_replaced_by_itself():
    rows = one_file_rows({"one_file": {"file_name": "Salt and Cedar.flac", "track_count": 10, "cue_present": True}},
                         source="musicbrainz", exceptions={})
    # Applied by itself as any sheet; its Undo puts the old sheet back.
    assert [(row["kind"], row["field"], row["mode"]) for row in rows] == [(CUE_KIND, CUE_REPLACE_FIELD, "auto")]
    # Written over the old sheet, it keeps its field: its Undo puts the old sheet back.
    written = one_file_rows({"written_cues": [{"file_name": "Salt and Cedar.flac", "track_count": 10, "replaced": True}]},
                            source="musicbrainz", exceptions={})
    assert [(row["field"], row["mode"]) for row in written] == [(CUE_REPLACE_FIELD, "auto")]


def test_no_cue_sheet_row_when_the_release_lengths_do_not_fit_the_file():
    rows = one_file_rows({"one_file": {"file_name": "Tidewater Hours.mp3", "track_count": 11, "fits": False}},
                         source="musicbrainz", exceptions={})
    assert [row["kind"] for row in rows] == [SPLIT_KIND]
    assert one_file_rows({"one_file": {"file_name": "Album.flac", "track_count": 11, "fits": False}},
                         source="musicbrainz", exceptions={}) == []


# Several long files, each holding a run of the release's tracks: two MP3s of 1412 s and 611 s for a release of 7
# songs, 5 of 281 s and 2 of 304.5 s.
_HEADINGS = [{"position": 1, "tracks": [
    *({"position": n, "title": f"Lantern Suite {n}", "length": 281_000, "artist_credit": []} for n in range(1, 6)),
    *({"position": n, "title": f"Ferry Song {n - 5}", "length": 304_500, "artist_credit": []} for n in range(6, 8))]}]
_RUNS = [{"local_track_id": 501, "release_disc": 1, "release_position": 1, "count": 5,
          "file_name": "Side A.mp3", "duration_seconds": 1412},
         {"local_track_id": 502, "release_disc": 1, "release_position": 6, "count": 2,
          "file_name": "Side B.mp3", "duration_seconds": 611}]


def test_several_files_each_get_their_own_row_numbered_by_their_part():
    from music_app.services.musicbrainz_one_file import file_parts

    parts = file_parts(_RUNS, _HEADINGS)
    assert [(part["part"], part["file_name"], part["track_count"], part["fits"]) for part in parts] == [
        (1, "Side A.mp3", 5, True), (2, "Side B.mp3", 2, True)]
    rows = one_file_rows({"several_files": parts}, source="discogs", exceptions={})
    assert [(row["kind"], row["track_number"], row["current_value"], row["proposed_value"], row["mode"])
            for row in rows] == [(CUE_KIND, 1, "Side A.mp3", "5", "auto"), (SPLIT_KIND, 1, "Side A.mp3", "5", "review"),
                                 (CUE_KIND, 2, "Side B.mp3", "2", "auto"), (SPLIT_KIND, 2, "Side B.mp3", "2", "review")]
    # The same name in two folders is two rows: each file is its part.
    flacs = [{**part, "file_name": "image.flac", "shown_name": f"CD{part['part']}/image.flac"} for part in parts]
    assert [(row["kind"], row["track_number"]) for row in one_file_rows(
        {"several_files": flacs, "written_cues": [{"part": 2, "file_part": 2, "file_name": "image.flac",
                                                   "shown_name": "CD2/image.flac", "track_count": 2}]},
        source="discogs", exceptions={})] == [(CUE_KIND, 1), (CUE_KIND, 2)]
    # One removed from the queue stays removed; the other stays.
    assert [row["track_number"] for row in one_file_rows(
        {"several_files": flacs}, source="discogs",
        exceptions={("cue", 0, 1, "CD1/image.flac", "5"): "removed"})] == [2]


def test_a_written_sheet_stays_with_its_own_file_when_the_runs_change_order():
    from music_app.services.musicbrainz_one_file import file_parts

    # Side B's sheet was written as part 2; a later match lists Side B first. The sheet is Side B's row, now part 1,
    # and Side A (part 2) waits for its own: neither is taken for the other's.
    swapped = file_parts([{**_RUNS[1], "release_position": 6}, _RUNS[0]], _HEADINGS)
    sheet = {"part": 2, "file_part": 1, "file_name": "Side B.mp3", "track_count": 2}
    rows = one_file_rows({"several_files": swapped, "written_cues": [sheet]}, source="musicbrainz", exceptions={})
    assert [(row["kind"], row["track_number"], row["current_value"]) for row in rows] == [
        (CUE_KIND, 1, "Side B.mp3"), (SPLIT_KIND, 1, "Side B.mp3"), (CUE_KIND, 2, "Side A.mp3"),
        (SPLIT_KIND, 2, "Side A.mp3")]
    # Removed from the queue at its old place, the row of that file stays removed at its new one; the other file's
    # rows stay.
    removed = {("split", 0, 2, "Side B.mp3", "2"): "removed"}
    assert [(row["kind"], row["current_value"]) for row in one_file_rows(
        {"several_files": swapped}, source="musicbrainz", exceptions=removed)] == [
        (CUE_KIND, "Side B.mp3"), (CUE_KIND, "Side A.mp3"), (SPLIT_KIND, "Side A.mp3")]


def test_two_files_of_one_album_with_the_same_name_are_removed_one_at_a_time_by_their_folder():
    from music_app.services.musicbrainz_one_file import file_parts

    runs = [{**_RUNS[0], "count": 2, "file_name": "Image.mp3", "shown_name": f"{disc}/Image.mp3",
             "release_position": position} for disc, position in (("CD1", 1), ("CD2", 3))]
    parts = file_parts(runs, _HEADINGS)

    def splits(exceptions):
        return [row["current_value"] for row in one_file_rows({"several_files": parts}, source="musicbrainz",
                                                              exceptions=exceptions) if row["kind"] == SPLIT_KIND]

    assert splits({}) == ["CD1/Image.mp3", "CD2/Image.mp3"]
    # Removing one, at either place, leaves the other.
    for part in (1, 2):
        assert splits({("split", 0, part, "CD1/Image.mp3", "2"): "removed"}) == ["CD2/Image.mp3"]
    # A written sheet of one keeps its own row, written, and both files keep their split.
    sheet = {"part": 2, "file_part": 2, "file_name": "Image.mp3", "shown_name": "CD2/Image.mp3", "track_count": 2}
    rows = one_file_rows({"several_files": parts, "written_cues": [sheet]}, source="musicbrainz", exceptions={})
    assert [(row["kind"], row["current_value"]) for row in rows] == [
        (CUE_KIND, "CD1/Image.mp3"), (SPLIT_KIND, "CD1/Image.mp3"), (CUE_KIND, "CD2/Image.mp3"),
        (SPLIT_KIND, "CD2/Image.mp3")]


def test_a_sheet_of_the_album_s_one_file_keeps_its_undo_once_the_album_is_several_files():
    from music_app.services.musicbrainz_one_file import file_parts

    parts = file_parts(_RUNS, _HEADINGS)
    # The sheet of a file now among the runs is that file's row; one whose file is not, a row of its own (part 0).
    each = [(CUE_KIND, 1, "Side A.mp3"), (SPLIT_KIND, 1, "Side A.mp3"), (CUE_KIND, 2, "Side B.mp3"),
            (SPLIT_KIND, 2, "Side B.mp3")]
    for file_part, expected in ((1, each), (None, [*each, (CUE_KIND, 0, "Whole Album.mp3")])):
        name = "Side A.mp3" if file_part else "Whole Album.mp3"
        sheet = {"part": 0, "file_part": file_part, "file_name": name, "track_count": 7}
        rows = one_file_rows({"several_files": parts, "written_cues": [sheet]}, source="musicbrainz", exceptions={})
        assert [(row["kind"], row["track_number"], row["current_value"]) for row in rows] == expected


def test_several_files_get_no_rows_unless_every_run_names_tracks_of_the_release():
    from music_app.services.musicbrainz_one_file import file_parts

    assert file_parts([_RUNS[0], {**_RUNS[1], "count": 3}], _HEADINGS) == []  # Past the release's end.
    assert file_parts([_RUNS[0], {**_RUNS[1], "release_disc": 2}], _HEADINGS) == []  # No such disc.
    assert file_parts([_RUNS[0], {**_RUNS[1], "file_name": None}], _HEADINGS) == []  # Its file is gone.
    assert file_parts([], _HEADINGS) == [] and file_parts(None, _HEADINGS) == []
    # Lengths that do not reach the second file's last song: its sheet waits; it can still be split.
    short = file_parts([_RUNS[0], {**_RUNS[1], "duration_seconds": 300}], _HEADINGS)
    assert [part["fits"] for part in short] == [True, False]


class _PlanRepository:
    def __init__(self, path, made=None):
        self.path, self.made = path, made

    def one_file_plan(self, *, library_id, album_key, part=0):
        return {"path": self.path, "tracks": TRACKS, "written": None, "format": self.made, "duration_seconds": 6.5}


def test_the_split_dialog_of_a_file_the_app_cuts_lists_its_new_files_and_of_any_other_its_cue_sheets_tracks():
    from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService

    split = MusicBrainzCorrectionService(_PlanRepository("X:/Album/Harbor Lights.mp3")).split_plan(album_key="a")
    assert (split["cue"], split["format"], [part["name"] for part in split["parts"]]) == (
        False, "copy", part_names(TRACKS, ".mp3"))
    image = MusicBrainzCorrectionService(_PlanRepository("X:/Album/Harbor Lights.iso.wv")).split_plan(album_key="a")
    # A converted file's parts are in the library's choice: FLAC when none is stored, else what it says.
    assert (image["cue"], image["format"], [part["name"] for part in image["parts"]]) == (
        False, "flac", ["01 - Harbor Gate.flac", "02 - Low Tide Signal.flac", "03 - Copper Morning.flac"])
    mp3 = MusicBrainzCorrectionService(_PlanRepository("X:/Album/Harbor Lights.iso.wv", "mp3")).split_plan(album_key="a")
    assert (mp3["format"], mp3["parts"][0]["name"]) == ("mp3", "01 - Harbor Gate.mp3")
    # Each song's start in CUE frames as the sheet write places them, a cut where no gap was found marked.
    placed = lambda _plan, _tracks: SongStarts([0, 150, 300], [False, True, False])  # noqa: E731
    cue = MusicBrainzCorrectionService(_PlanRepository("X:/Album/Harbor Lights.flac"),
                                       song_starts=placed).split_plan(album_key="a")
    assert cue == {"file_name": "Harbor Lights.flac", "cue": True, "format": None, "dsd": False,
                   "parts": [{"name": "Harbor Gate", "length_seconds": 2, "start": 0, "note": None},
                             {"name": "Low Tide: Signal", "length_seconds": 2, "start": 150, "note": "best_guess"},
                             {"name": "Copper Morning", "length_seconds": 2, "start": 300, "note": None}]}
    # None placed (not measured yet, say): no starts and no notes, never the release's lengths summed.
    unplaced = MusicBrainzCorrectionService(_PlanRepository("X:/Album/Harbor Lights.flac"),
                                            song_starts=lambda _plan, _tracks: SongStarts([], [], "not_measured"))
    assert [(part["start"], part["note"]) for part in unplaced.split_plan(album_key="a")["parts"]] == [(None, None)] * 3


def test_the_split_dialog_says_whether_a_disc_image_is_dsd(tmp_path):
    from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
    from tests.py.lossless_formats_testing import write_dsd_wavpack

    for name in ("pcm", "dsd"):
        (tmp_path / name).mkdir()
    pcm = _image_album(tmp_path / "pcm", write_tagged_track(tmp_path / "pcm" / "stream.wv", seconds=6, tags={}))
    dsd = _image_album(tmp_path / "dsd", write_dsd_wavpack(tmp_path / "dsd" / "stream.wv", seconds=6))
    plans = {name: MusicBrainzCorrectionService(_PlanRepository(str(folder / "Tidewater Hours.iso.wv")))
             .split_plan(album_key="a") for name, folder in (("pcm", pcm), ("dsd", dsd))}
    assert (plans["pcm"]["format"], plans["pcm"]["dsd"]) == ("flac", False)
    assert (plans["dsd"]["format"], plans["dsd"]["dsd"]) == ("flac", True)
    mp3 = MusicBrainzCorrectionService(_PlanRepository("X:/Album/Harbor Lights.mp3")).split_plan(album_key="a")
    assert mp3["dsd"] is False


def test_the_rows_write_no_tags():
    rows = one_file_rows({"one_file": {"file_name": "Paper Lanterns.mp3", "track_count": 9}}, source="musicbrainz",
                         exceptions={})
    assert album_updates({"rows": rows, "tracks": [{"track_id": 1, "disc_number": 1, "track_number": 1,
                                                    "path": "X:/Paper Lanterns.mp3"}]}) == ({}, 0)


# -- The CUE sheet ---------------------------------------------------------------------------------------------------

def test_the_cue_sheet_plays_the_file_as_the_releases_tracks():
    starts = [0, 150, 300]
    payload = render_release_cue(audio_name="Tidewater Hours.mp3", album_title="Tidewater Hours",
                                 album_artist="Marlow Kite", tracks=TRACKS, starts=starts)
    program = parse_cue_program(decode_cue_text(payload), source_name="Tidewater Hours.cue")
    assert not program.problems
    assert program.files == ("Tidewater Hours.mp3",)
    assert [track.title for track in program.tracks] == ["Harbor Gate", "Low Tide: Signal", "Copper Morning"]
    assert [track.indexes[0].frame for track in program.tracks] == starts
    assert payload.startswith(b"\xef\xbb\xbf") and b"\r\n" in payload


_F = 75
LONG_TRACKS = [{**track, "length_ms": 30000} for track in TRACKS]


def _songs(*, gaps: bool, seconds: int = 90) -> "Levels":
    from music_app.services.one_file_gaps import Levels

    if not gaps:
        return Levels(bytes([160]) * (_F * seconds))
    # Three 30 s songs at -20 dB, each ending in 1 s of silence.
    return Levels((bytes([160]) * (_F * 29) + bytes(_F)) * 3)


def _starts(plan=None, *, sheet=None, levels=None, tracks=LONG_TRACKS):
    from music_app.services.musicbrainz_one_file import song_starts

    asked = []

    def measured():
        asked.append(1)
        return levels

    return song_starts(plan or {}, tracks, sheet=lambda: sheet, levels=measured), len(asked)


def test_songs_are_placed_at_the_gaps_of_the_measured_file_and_the_cuts_without_one_are_best_guesses():
    found, asked = _starts(levels=_songs(gaps=True))
    assert (found.starts, found.best_guess, found.refusal, asked) == ([0, 2231, 4481], [False] * 3, None, 1)
    # No gap between the songs, the file as long as the release: placed at the release's lengths, each a best guess.
    found, _asked = _starts(levels=_songs(gaps=False))
    assert (found.starts, found.best_guess) == ([0, 2250, 4500], [False, True, True])


def test_no_start_is_written_from_lengths_alone_or_from_a_file_that_does_not_fit():
    from music_app.services.musicbrainz_one_file import NOT_MEASURED

    # Not measured: nothing is placed, and that is why.
    found, _asked = _starts(levels=None)
    assert (found.starts, found.refusal) == ([], NOT_MEASURED)
    # A file much shorter than the release, or a length unknown: nothing either.
    assert _starts(levels=_songs(gaps=False, seconds=40))[0].starts == []
    assert _starts(levels=_songs(gaps=True), tracks=[{**LONG_TRACKS[0], "length_ms": 0}, *LONG_TRACKS[1:]])[0].starts == []


def test_the_starts_kept_at_an_approval_then_those_the_app_wrote_win_over_any_measuring():
    unmeasured = lambda: pytest.fail("measured")  # noqa: E731
    from music_app.services.musicbrainz_one_file import song_starts

    approved = {"approved": {"approved_starts": [0, 2000, 4000]},
                "written": {"tracks": [{"start": 0}, {"start": 2100, "best_guess": True}, {"start": 4200}]}}
    found = song_starts(approved, LONG_TRACKS, sheet=lambda: [0, 9, 99], levels=unmeasured)
    assert (found.starts, found.best_guess) == ([0, 2000, 4000], [False] * 3)
    found = song_starts({"written": approved["written"]}, LONG_TRACKS, sheet=lambda: [0, 9, 99], levels=unmeasured)
    assert (found.starts, found.best_guess) == ([0, 2100, 4200], [False, True, False])
    # Starts out of order are no starts: the next source is asked.
    found = song_starts({"approved": {"approved_starts": [0, 4000, 2000]}}, LONG_TRACKS, sheet=lambda: [0, 2050, 4100],
                        levels=unmeasured)
    assert found.starts == [0, 2050, 4100]


def test_a_sheet_beside_the_file_keeps_its_own_starts_its_lead_in_joining_the_first_song():
    from music_app.services.musicbrainz_one_file import HIDDEN_TRACK
    from music_app.services.one_file_gaps import Levels

    # Under 2 s before song 1: it joins song 1, and nothing is measured.
    found, asked = _starts(sheet=[100, 2050, 4100])
    assert (found.starts, found.best_guess, asked) == ([0, 2050, 4100], [False] * 3, 0)
    # 4 s of silence: measured once, and joined.
    found, asked = _starts(sheet=[300, 2050, 4100], levels=Levels(bytes(300) + bytes(_songs(gaps=True).values)[300:]))
    assert (found.starts, asked) == ([0, 2050, 4100], 1)
    # Music there is a hidden track: no starts at all, and that is why.
    found, _asked = _starts(sheet=[300, 2050, 4100], levels=_songs(gaps=False))
    assert (found.starts, found.refusal) == ([], HIDDEN_TRACK)
    # A sheet of another track count says nothing about these songs: the levels place them.
    assert _starts(sheet=[0, 2050], levels=_songs(gaps=True))[0].starts == [0, 2231, 4481]


def test_only_a_readable_sheet_of_the_file_itself_gives_its_starts(tmp_path):
    from music_app.services.musicbrainz_one_file_steps import sheet_starts

    audio = tmp_path / "Tidewater Hours.flac"
    audio.write_bytes(b"audio")
    sheet = tmp_path / "Tidewater Hours.cue"
    assert sheet_starts(str(audio), TRACKS, 6) is None
    sheet.write_bytes(render_release_cue(audio_name="Tidewater Hours.flac", album_title="Tidewater Hours",
                                         album_artist="Marlow Kite", tracks=TRACKS, starts=[0, 160, 310]))
    assert sheet_starts(str(audio), TRACKS, 6) == [0, 160, 310]
    sheet.write_bytes(render_release_cue(audio_name="Another Name.flac", album_title="Tidewater Hours",
                                         album_artist="Marlow Kite", tracks=TRACKS, starts=[0, 160, 310]))
    assert sheet_starts(str(audio), TRACKS, 6) is None
    sheet.write_bytes(b'FILE "Tidewater Hours.flac" WAVE\r\n  TRACK 01 AUDIO\r\n    INDEX 01 xx:yy:zz\r\n')
    assert sheet_starts(str(audio), TRACKS, 6) is None


@pytest.mark.parametrize(("named", "starts", "kept"), [
    ("Tidewater Hours.wav", [0, 2250, 4500], True),  # The original rip's sheet: its starts are the songs'.
    ("tidewater hours.APE", [0, 2250, 4500], True),
    ("Tidewater Hours.wav", [0, 1125, 4500], False),  # Its songs' lengths are not the release's.
    ("Tidewater Hours.wav", [0, 2250, 7000], False),  # A start past the end of the file.
    ("Tidewater Hours.wav", [0, 2250], False),  # Not the release's track count.
    ("Harbor Session.wav", [0, 2250, 4500], False),  # Another file's.
    ("Tidewater Hours.log", [0, 2250, 4500], False),  # Not audio.
])
def test_a_sheet_of_the_original_rip_gives_its_starts_while_it_plays_the_release(tmp_path, named, starts, kept):
    from music_app.services.musicbrainz_one_file_steps import sheet_starts

    audio = tmp_path / "Tidewater Hours.flac"
    audio.write_bytes(b"audio")
    (tmp_path / "Tidewater Hours.cue").write_bytes(render_release_cue(
        audio_name=named, album_title="Tidewater Hours", album_artist="Marlow Kite", tracks=LONG_TRACKS[:len(starts)],
        starts=starts))
    assert sheet_starts(str(audio), LONG_TRACKS, 90) == (starts if kept else None)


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

    def fetchall(self):
        return list(self._row or ())


# The published sheet's songs of the album's file: (track id, start frame), as its segments hold them.
SEGMENTS = [(11, 0), (12, 150), (13, 300)]


class _Database:
    """Records each statement; answers the step, written-sheet and segment reads from what it holds."""

    def __init__(self, written=None, segments=SEGMENTS):
        self.statements, self.steps, self.written = [], {}, written
        self.segments = list(segments)
        # A handed-off split's parts still waiting for their apply, and whether it was published (its original's
        # path handed off by the apply). Each transaction is numbered, with the one each statement ran in.
        self.waiting, self.published = False, True
        self.transactions, self.ran_in, self.open = 0, [], 0

    def __call__(self, _url):
        return self

    def __enter__(self):
        import copy

        self._before = copy.deepcopy((self.steps, self.written))
        self.transactions += 1
        self.open += 1
        return self

    def __exit__(self, kind, *_exc):
        self.open -= 1
        # A transaction that raised keeps nothing it wrote, as Postgres rolls it back.
        if kind is not None:
            self.steps, self.written = self._before
        return False

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        self.ran_in.append(self.transactions)
        if "insert into library.musicbrainz_file_steps" in sql:
            step = len(self.steps) + 1
            self.steps[step] = {**params, "state": "planned", "moves": json.loads(params["moves"])}
            return _Result({"id": step})
        if "update library.musicbrainz_file_steps set reason" in sql:
            # An open step's reason: noted once, answered only when it changed.
            step = self.steps[params["id"]]
            if step["state"] != "planned" or step.get("reason") == params["reason"]:
                return _Result()
            step["reason"] = params["reason"]
            return _Result({"id": params["id"]})
        if "update library.musicbrainz_file_steps" in sql:
            self.steps[params["id"]].update(state=params["state"], reason=params["reason"])
            return _Result()
        if "insert into library.musicbrainz_written_cue_sheets" in sql:
            self.written = {**params, "id": 3, "library_id": params["library_id"],
                            "tracks": json.loads(params["tracks"])}
            return _Result({"id": 3})
        # A delete (on its own, or with the undone row) forgets the sheet.
        if "delete from library.musicbrainz_written_cue_sheets" in sql:
            self.written = None
            return _Result()
        if "select" in sql and "musicbrainz_written_cue_sheets" in sql:
            return _Result(self.written)
        if "cue_track_segments" in sql:
            return _Result([{"track_id": track, "start_frame": start} for track, start in self.segments])
        if "track_file_handoffs" in sql and "'new'" in sql:
            return _Result({"waiting": self.waiting, "published": self.published})
        return _Result()

    def undone(self):
        return [params for sql, params in self.statements if "'undone'" in sql]


def _plan(folder: Path, name="Tidewater Hours.mp3", **extra):
    return {"library_id": 7, "album_key": "marlow kite|tidewater hours", "path": str(folder / name),
            "duration_seconds": 6.0, "root_path": str(folder), "root_id": "root-1", "album_title": "Tidewater Hours",
            "album_artist": "Marlow Kite", "year": "2014", "release_mbid": RELEASE, "release_group_mbid": GROUP,
            "tracks": TRACKS, "written": None, **extra}


def _measured_six_seconds(_path):
    from music_app.services.one_file_gaps import Levels

    # The file's stored levels: three 2 s songs, placed at 0, 2 and 4 s.
    return Levels((bytes([160]) * 140 + bytes(10)) * 3)


class _Changes:
    """library_file_changes as a split uses it, recording each call with the files on disk at that moment."""

    def __init__(self, events=None, playing=False):
        self.events = [] if events is None else events
        self.playing = playing

    def hand_off(self, _connection, _library_id, step_id, album_id, tracks):
        self.events.append(("hand_off", step_id, album_id, [
            (track, Path(path).name, offset, Path(original).name, Path(path).exists())
            for track, path, offset, original in tracks]))

    def prove_handoff(self, _connection, _library_id, step_id):
        self.events.append(("prove", step_id))

    def apply_handed_off(self, _connection, _library_id, step_id, entries, *, action, config=None, checked=False):
        self.events.append(("apply", step_id, sorted(Path(path).name for path in entries), action))
        return None if self.playing else {"tracks": len(entries)}

    def release_step(self, connection, _library_id, step_id):
        self.events.append(("release_step", step_id))
        self.released_in = getattr(connection, "transactions", None)

    def release_originals(self, _connection, _library_id, step_id):
        self.events.append(("release_originals", step_id))

    def originals_playing(self, _connection, _library_id, originals, *, config=None):
        return set(originals) if self.playing else set()


class _OldFiles:
    """replaced_files_postgres as a split uses it: what became of the original as given (the file itself stays), and
    each outcome recorded, in ``recorded``."""

    def __init__(self, recorded, outcome=("in_bin", None), listed=False):
        self.recorded, self.outcome, self.listed = recorded, outcome, listed

    def move_to_bin(self, _config, _file):
        return self.outcome

    def record(self, _connection, **record):
        self.recorded.append(record)
        return self.listed


def _steps(database, **options):
    reconciled = []
    options.setdefault("old_files", _OldFiles([]))
    options.setdefault("file_changes", _Changes())
    options.setdefault("read_entry", lambda path, _root: {"path": str(path)})
    options.setdefault("stored_levels", _measured_six_seconds)
    options.setdefault("reconcile_cue", lambda **kwargs: reconciled.append(kwargs) or "the sheet as read")
    # Indexed in the step's transaction: True when it changed a library row.
    options.setdefault("publish_cue", lambda _connection, _found: True)
    # The file change begun and the album published in the step's transaction (library_file_changes), recorded with
    # the statements so far.
    options.setdefault("begin_change", lambda connection, library_id: connection.execute("select begin_file_change"))
    options.setdefault("publish_change", lambda connection, library_id, album_key, action, _album_id=None: reconciled.append(
        {"published": album_key, "action": action, "after": len(connection.statements)}))
    options.setdefault("queue_drain", lambda: None)
    # The server's configured roots, as it holds them: none here, so each Undo's root is looked up (``_root_of``).
    steps = OneFileSteps({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused",
                          "_library_root_paths_snapshot": (), "_library_roots_snapshot": ()}, connect=database,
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


def test_the_cue_sheet_is_written_under_the_albums_reservation_as_a_split_is(tmp_path, monkeypatch):
    """A tag save of the album holds the same reservation: the sheet waits for it, and no save starts beside it."""
    from music_app.services import save_tasks

    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet = tmp_path / "Tidewater Hours.cue"
    seen = []

    class _Reservation:
        def release(self):
            seen.append(("released", sheet.exists()))

    def acquire(keys):
        seen.append(("reserved", sheet.exists(), keys))
        return _Reservation()

    monkeypatch.setattr(save_tasks, "acquire_structural_tag_edit_reservation", acquire)
    database = _Database()
    steps, _reconciled = _steps(database)
    plan = _plan(tmp_path)
    assert steps.write_cue(plan) is None
    assert seen == [("reserved", False, save_tasks.structural_tag_edit_resource_keys(plan["album_key"], {plan["path"]})),
                    ("released", True)]
    assert [step["state"] for step in database.steps.values()] == ["done"]


def test_a_file_rewritten_by_the_save_the_sheet_waited_for_records_nothing_and_waits(tmp_path, monkeypatch):
    """Its levels were read for the file as it was: the sheet waits for them to be read again, with no step and
    no failure, like any album not measured yet."""
    from music_app.services import save_tasks
    from music_app.services.musicbrainz_one_file_steps import SheetWaits

    audio = tmp_path / "Tidewater Hours.mp3"
    audio.write_bytes(b"audio")
    released = []

    def acquire(_keys):
        audio.write_bytes(b"audio with other tags")  # The save that held the reservation wrote the file.
        return type("Reservation", (), {"release": lambda self: released.append(True)})()

    monkeypatch.setattr(save_tasks, "acquire_structural_tag_edit_reservation", acquire)
    database = _Database()
    steps, reconciled = _steps(database)
    waits = steps.write_cue(_plan(tmp_path))
    assert isinstance(waits, SheetWaits) and released == [True]
    assert not database.steps and not reconciled and not (tmp_path / "Tidewater Hours.cue").exists()


def test_a_cue_sheet_that_fails_gives_the_albums_reservation_back(tmp_path, monkeypatch):
    from music_app.services import save_tasks

    released = []
    monkeypatch.setattr(save_tasks, "acquire_structural_tag_edit_reservation",
                        lambda _keys: type("Reservation", (), {"release": lambda self: released.append(True)})())
    steps, _reconciled = _steps(_Database())
    assert steps.write_cue(_plan(tmp_path)) is not None  # No file to write a sheet for.
    assert released == [True]


def _kept_tracks(database):
    tracks = database.written["tracks"]
    return tracks if isinstance(tracks, list) else json.loads(tracks)


def test_the_written_sheet_keeps_each_songs_start_and_whether_it_is_a_best_guess(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, _reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path)) is None
    kept = _kept_tracks(database)
    # The measured file has no real gaps: songs 2 and 3 sit where the release's lengths put them, as best guesses.
    assert [(track["title"], track["start"], track["best_guess"]) for track in kept] == [
        ("Harbor Gate", 0, False), ("Low Tide: Signal", 150, True), ("Copper Morning", 300, True)]


def test_no_sheet_is_written_for_a_file_not_measured_yet_and_its_row_says_why(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, reconciled = _steps(database, stored_levels=lambda _path: None)
    reason = "Tidewater Hours.mp3 has not been measured yet, so its CUE sheet waits."
    assert steps.write_cue(_plan(tmp_path)) == reason
    assert not (tmp_path / "Tidewater Hours.cue").exists() and database.written is None and reconciled == []
    assert [(step["state"], step["reason"]) for step in database.steps.values()] == [("failed", reason)]


def test_no_sheet_is_written_when_the_file_changes_while_its_songs_are_placed(tmp_path):
    audio = tmp_path / "Tidewater Hours.mp3"
    audio.write_bytes(b"audio")
    database = _Database()

    def levels_then_changed(path):
        audio.write_bytes(b"audio, still being copied")
        return _measured_six_seconds(path)

    steps, reconciled = _steps(database, stored_levels=levels_then_changed)
    reason = "Tidewater Hours.mp3 changed while its songs were being placed, so its CUE sheet was not written."
    assert steps.write_cue(_plan(tmp_path)) == reason
    assert not (tmp_path / "Tidewater Hours.cue").exists() and database.written is None and reconciled == []


def test_a_broken_sheet_beside_the_file_is_replaced_with_songs_placed_from_its_levels(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    broken = b'FILE "Tidewater Hours.mp3" MP3\r\n  TRACK 01 AUDIO\r\n    INDEX 01 nonsense\r\n'
    (tmp_path / "Tidewater Hours.cue").write_bytes(broken)
    database = _Database()
    steps, _reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path), replace=True) is None
    assert (tmp_path / "Tidewater Hours.cue.inactive").read_bytes() == broken
    assert [track["start"] for track in _kept_tracks(database)] == [0, 150, 300]


def test_an_existing_cue_sheet_is_kept_and_the_row_says_why(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    (tmp_path / "Tidewater Hours.cue").write_bytes(b"the user's own")
    database = _Database()
    steps, reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path)) == CUE_EXISTS
    assert (tmp_path / "Tidewater Hours.cue").read_bytes() == b"the user's own"
    assert [(step["state"], step["reason"]) for step in database.steps.values()] == [("failed", CUE_EXISTS)]
    assert database.written is None and reconciled == []


def test_a_file_of_several_records_its_sheet_under_its_part_and_undo_finds_it_by_its_file(tmp_path):
    (tmp_path / "Side B.mp3").write_bytes(b"audio")
    database = _Database()
    steps, _reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path, name="Side B.mp3", part=2)) is None
    assert (tmp_path / "Side B.cue").read_bytes() == database.written["content"]
    assert database.written["part"] == 2 and database.written["cue_path"] == str(tmp_path / "Side B.cue")
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    # A later match lists Side B first: its row is now part 1, and its Undo names its file.
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3, part=1,
                          file="Side B.mp3") is None
    assert not (tmp_path / "Side B.cue").exists() and database.written is None
    # The sheet of that file is read by its file's name and forgotten, and the row it shows now (track number 1)
    # marked undone.
    reads = [params for sql, params in database.statements if "order by (written.part" in sql]
    forgets = [params for sql, params in database.statements if "delete from library.musicbrainz_written_cue_sheets" in sql]
    assert (reads[-1]["file"], reads[-1]["part"]) == ("Side B.mp3", 1)
    assert [(params["album_key"], params["cue_path"]) for params in forgets] == [
        ("marlow kite|tidewater hours", str(tmp_path / "Side B.cue"))]
    assert [(row["field"], row["part"], row["current"]) for row in database.undone()] == [("cue", 1, "Side B.mp3")]


def test_the_undo_of_one_of_two_files_with_the_same_name_marks_only_the_row_it_shows(tmp_path):
    (tmp_path / "CD2").mkdir()
    (tmp_path / "CD2" / "Image.mp3").write_bytes(b"audio")
    database = _Database()
    steps, _reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path / "CD2", name="Image.mp3", part=2)) is None
    database.written["shown"] = "CD2/Image.mp3"  # As the read gives it: another file of the album is Image.mp3.
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3, part=2,
                          file="CD2/Image.mp3") is None
    assert not (tmp_path / "CD2" / "Image.cue").exists() and database.written is None
    reads = [params for sql, params in database.statements if "order by (written.part" in sql]
    assert reads[-1]["file"] == "CD2/Image.mp3"
    # Marked undone by the name its row shows, so CD1's row of the same name stays as it is.
    assert [(row["field"], row["part"], row["current"]) for row in database.undone()] == [("cue", 2, "CD2/Image.mp3")]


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
    # The old sheet is set aside as it was, as an inactive copy no scanner or player reads as a sheet.
    inactive = tmp_path / "Tidewater Hours.cue.inactive"
    assert inactive.read_bytes() == old and not os.access(inactive, os.W_OK)
    assert [step["state"] for step in database.steps.values()] == ["done"]
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None
    assert sheet.read_bytes() == old and not inactive.exists()
    assert database.written is None
    assert [row["field"] for row in database.undone()] == [CUE_REPLACE_FIELD]
    # The old sheet is indexed again as it is, not as a removed one.
    [indexed] = [entry for entry in reconciled[-3:] if "source_path" in entry]
    assert indexed["source_path"] == sheet and indexed["checked"] is False


def test_a_copy_already_there_is_kept_and_the_old_sheet_is_set_aside_under_the_next_free_name(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet = tmp_path / "Tidewater Hours.cue"
    sheet.write_bytes(b"old")
    (tmp_path / "Tidewater Hours.cue.inactive").write_bytes(b"kept by hand")
    database = _Database()
    steps, _reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path), replace=True) is None
    assert (tmp_path / "Tidewater Hours.cue.inactive").read_bytes() == b"kept by hand"
    assert (tmp_path / "Tidewater Hours.cue.2.inactive").read_bytes() == b"old"
    assert database.written["inactive_path"] == str(tmp_path / "Tidewater Hours.cue.2.inactive")
    [step] = database.steps.values()
    assert step["moves"][0]["inactive"] == database.written["inactive_path"]
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None
    assert sheet.read_bytes() == b"old" and not (tmp_path / "Tidewater Hours.cue.2.inactive").exists()
    assert (tmp_path / "Tidewater Hours.cue.inactive").read_bytes() == b"kept by hand"


def test_an_album_is_replaced_again_after_undo_left_an_edited_copy(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet = tmp_path / "Tidewater Hours.cue"
    sheet.write_bytes(b"old")
    database = _Database()
    steps, _reconciled = _steps(database)
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    assert steps.write_cue(_plan(tmp_path), replace=True) is None
    (tmp_path / "Tidewater Hours.cue.inactive").write_bytes(b"edited copy")
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None
    assert sheet.read_bytes() == b"old"
    # Replaced again: the edited copy stays, the old sheet goes to the next name, and Undo uses exactly that one.
    assert steps.write_cue(_plan(tmp_path), replace=True) is None
    assert (tmp_path / "Tidewater Hours.cue.inactive").read_bytes() == b"edited copy"
    assert (tmp_path / "Tidewater Hours.cue.2.inactive").read_bytes() == b"old"
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None
    assert sheet.read_bytes() == b"old" and not (tmp_path / "Tidewater Hours.cue.2.inactive").exists()
    assert (tmp_path / "Tidewater Hours.cue.inactive").read_bytes() == b"edited copy"


def test_undo_of_a_replacement_writes_the_old_sheet_back_when_its_inactive_copy_is_gone_or_changed(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet, inactive = tmp_path / "Tidewater Hours.cue", tmp_path / "Tidewater Hours.cue.inactive"
    for change in ("gone", "changed"):
        sheet.write_bytes(b"old")
        database = _Database()
        steps, _reconciled = _steps(database)
        assert steps.write_cue(_plan(tmp_path), replace=True) is None
        inactive.unlink() if change == "gone" else inactive.write_bytes(b"edited copy")
        steps._root_of = lambda _path: ("root-1", str(tmp_path))
        assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None
        assert sheet.read_bytes() == b"old", change
        # A copy edited by hand is left as it is.
        assert (inactive.read_bytes() == b"edited copy") if change == "changed" else not inactive.exists()
        inactive.unlink(missing_ok=True)


@pytest.mark.parametrize("crash", ["after setting aside", "after writing"])
def test_recovery_of_a_replacement_a_crash_interrupted_makes_the_old_sheet_active_again(tmp_path, crash):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet, inactive = tmp_path / "Tidewater Hours.cue", tmp_path / "Tidewater Hours.cue.inactive"
    sheet.write_bytes(b"old")
    database = _Database()
    steps, _reconciled = _steps(database)
    # The crash: everything up to its point is done, nothing is recorded as written.
    steps._reconcile_cue = lambda **_kwargs: (_ for _ in ()).throw(SystemExit("crash"))
    with pytest.raises(SystemExit):
        steps.write_cue(_plan(tmp_path), replace=True)
    if crash == "after setting aside":
        sheet.unlink()
    [step_id] = database.steps
    step = {"id": step_id, "kind": "cue", "library_id": 7, "album_key": "k", "moves": database.steps[step_id]["moves"]}
    steps.recover(step)
    assert sheet.read_bytes() == b"old" and not inactive.exists()
    assert database.steps[step_id]["state"] == "cancelled"


def test_the_sheet_its_record_its_step_and_its_album_publication_commit_together(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, reconciled = _steps(database)
    published = []
    steps._publish_cue = lambda connection, found: published.append(("indexed", len(connection.statements)))
    steps._reconcile_cue = lambda **kwargs: reconciled.append(kwargs) or {"read": kwargs["source_path"]}
    assert steps.write_cue(_plan(tmp_path)) is None
    statements = [sql for sql, _params in database.statements]
    lock = next(index for index, sql in enumerate(statements) if "begin_file_change" in sql)
    record = next(index for index, sql in enumerate(statements) if "insert into library.musicbrainz_written_cue_sheets" in sql)
    # The file change begun first (both publication locks, the inventory revision): the sheet indexed, then
    # recorded, its step done, then the album published.
    assert published == [("indexed", lock + 1)] and lock < record
    assert reconciled[-1] == {"published": "marlow kite|tidewater hours", "action": "CUE sheet written",
                              "after": len(database.statements)}
    assert "update library.musicbrainz_file_steps" in statements[-1]


def test_the_sheets_log_history_entry_commits_with_it(tmp_path):
    # Written after the commit, the entry was lost for good when the app stopped between the two.
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, _reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path), log=lambda sheet_id: {
        "action": "Sheet written", "event_type": "cue_sheet_write", "undo_ref": f"cue_sheet:{sheet_id}"}) is None
    sheet, history = (next(index for index, (sql, _params) in enumerate(database.statements) if table in sql)
                      for table in ("insert into library.musicbrainz_written_cue_sheets", "insert into ops.log_history_events"))
    assert database.ran_in[sheet] == database.ran_in[history], "one transaction"
    params = database.statements[history][1]
    assert params["library_id"] == 7 and [payload.obj["undo_ref"] for payload in params["payloads"]] == ["cue_sheet:3"]


def test_a_sheet_whose_entry_cannot_be_stored_is_not_written(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, _reconciled = _steps(database)

    def refuse(_sheet_id):
        raise RuntimeError("no entry")

    assert steps.write_cue(_plan(tmp_path), log=refuse) == CUE_FAILED
    assert database.written is None and not (tmp_path / "Tidewater Hours.cue").exists()
    assert [step["state"] for step in database.steps.values()] == ["failed"]


@pytest.mark.parametrize("replace", [False, True])
def test_a_failure_after_the_sheet_is_on_disk_and_before_the_commit_leaves_the_old_state(tmp_path, replace):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet, inactive = tmp_path / "Tidewater Hours.cue", tmp_path / "Tidewater Hours.cue.inactive"
    if replace:
        sheet.write_bytes(b"old")
    database = _Database()

    def refuse(connection, library_id, album_key, action, _album_id=None):
        assert sheet.read_bytes() != b"old"  # The new sheet is on disk, recorded in the open transaction.
        raise RuntimeError("the publication failed")

    steps, _reconciled = _steps(database, publish_change=refuse)
    assert steps.write_cue(_plan(tmp_path), replace=replace) == CUE_FAILED
    # Nothing of the transaction is kept, and the files are as they were.
    assert database.written is None
    assert (sheet.read_bytes() == b"old" and not inactive.exists()) if replace else not sheet.exists()
    assert [step["state"] for step in database.steps.values()] == ["failed"]


def test_a_crash_after_the_sheet_is_on_disk_and_before_the_commit_is_settled_by_the_next_run(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet = tmp_path / "Tidewater Hours.cue"
    database = _Database()

    def crash(connection, library_id, album_key, action, _album_id=None):
        raise SystemExit("crash")

    steps, _reconciled = _steps(database, publish_change=crash)
    with pytest.raises(SystemExit):
        steps.write_cue(_plan(tmp_path))
    # The old state: no record, the step still planned, the unrecorded sheet on disk.
    [step_id] = database.steps
    assert database.written is None and database.steps[step_id]["state"] == "planned" and sheet.exists()
    steps.recover({"id": step_id, "kind": "cue", "library_id": 7, "album_key": "k",
                   "moves": database.steps[step_id]["moves"]})
    assert not sheet.exists() and database.steps[step_id]["state"] == "cancelled"


def test_an_undo_whose_commit_failed_keeps_the_write_recorded_and_undo_again_finishes_it(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet = tmp_path / "Tidewater Hours.cue"
    database = _Database()
    steps, _reconciled = _steps(database)
    assert steps.write_cue(_plan(tmp_path)) is None
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    steps._publish_change = lambda *_args: (_ for _ in ()).throw(RuntimeError("the publication failed"))
    with pytest.raises(RuntimeError):
        steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3)
    # Rolled back: the write is still recorded (the fake keeps its statements, not their rows).
    assert not sheet.exists() and database.written is not None
    database.statements.clear()
    steps._publish_change = lambda *_args: None
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None
    assert database.written is None and [row["field"] for row in database.undone()] == ["cue"]


@pytest.mark.parametrize("copy", ["holds the old sheet", "is gone"])
def test_undo_of_a_replacement_swaps_the_old_sheet_in_in_one_step_and_a_failed_swap_keeps_the_new_one(tmp_path,
                                                                                                   monkeypatch, copy):
    import os

    from music_app.services import cue_external_writer, musicbrainz_one_file_steps

    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet, inactive = tmp_path / "Tidewater Hours.cue", tmp_path / "Tidewater Hours.cue.inactive"
    sheet.write_bytes(b"old")
    database = _Database()
    steps, _reconciled = _steps(database)
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    assert steps.write_cue(_plan(tmp_path), replace=True) is None
    written = sheet.read_bytes()
    if copy == "is gone":
        inactive.unlink()
    # The disk refuses the swap once: the album keeps its new sheet, and the next Undo puts the old one back.
    for module in (musicbrainz_one_file_steps.os, cue_external_writer.os):
        monkeypatch.setattr(module, "replace", lambda *_args: (_ for _ in ()).throw(OSError("disk full")))
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is not None
    assert sheet.read_bytes() == written and database.written is not None
    monkeypatch.undo()
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None
    assert sheet.read_bytes() == b"old" and not inactive.exists()
    assert os.path.exists(sheet)


def test_undo_of_a_replacement_whose_new_sheet_is_gone_still_puts_the_old_one_back(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet, inactive = tmp_path / "Tidewater Hours.cue", tmp_path / "Tidewater Hours.cue.inactive"
    for copy in ("kept", "gone"):
        sheet.write_bytes(b"old")
        database = _Database()
        steps, _reconciled = _steps(database)
        steps._root_of = lambda _path: ("root-1", str(tmp_path))
        assert steps.write_cue(_plan(tmp_path), replace=True) is None
        sheet.unlink()
        if copy == "gone":
            inactive.unlink()
        assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None, copy
        assert sheet.read_bytes() == b"old" and not inactive.exists(), copy


def test_a_failed_replacement_that_cannot_put_the_old_sheet_back_is_left_open_for_recovery(tmp_path, monkeypatch):
    import os

    from music_app.services import musicbrainz_one_file_steps

    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    sheet, inactive = tmp_path / "Tidewater Hours.cue", tmp_path / "Tidewater Hours.cue.inactive"
    sheet.write_bytes(b"old")
    database = _Database()
    steps, _reconciled = _steps(database)
    steps._reconcile_cue = lambda **_kwargs: (_ for _ in ()).throw(CueExternalWriteConflict("not indexed"))
    renames, real_rename = [], os.rename

    def rename_failing_once_back(source, target):
        renames.append((source, target))
        if str(source).endswith(".inactive") and len([1 for s, _t in renames if str(s).endswith(".inactive")]) == 1:
            raise OSError("the copy is locked")
        real_rename(source, target)

    monkeypatch.setattr(musicbrainz_one_file_steps.os, "rename", rename_failing_once_back)
    assert steps.write_cue(_plan(tmp_path), replace=True) == CUE_FAILED
    assert not sheet.exists() and inactive.read_bytes() == b"old"
    [(step_id, step)] = database.steps.items()
    assert step["state"] == "planned", "left for recovery, not ended as failed"
    steps.recover({"id": step_id, "kind": "cue", "library_id": 7, "album_key": "k", "moves": step["moves"]})
    assert sheet.read_bytes() == b"old" and not inactive.exists()
    assert database.steps[step_id]["state"] == "cancelled"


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
    steps.write_cue(_plan(tmp_path))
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
    steps, reconciled = _steps(database)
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
    assert len(database.statements) - before == 3, \
        "the read, then in one transaction the lock and the undone row with its sheet forgotten: no statement more"
    # The album is published in that transaction, after its undone row.
    assert reconciled[-2] == {"published": "marlow kite|tidewater hours", "action": "CUE sheet undone",
                              "after": len(database.statements)}


def _drains(database, reconciled):
    """The step's drain, recorded with what was published by then and whether a transaction was still open."""
    return lambda: reconciled.append({"drained_after": [entry["action"] for entry in reconciled if "action" in entry],
                                      "open": database.open})


def test_a_sheet_and_its_undo_bring_their_album_to_the_gallery_once_committed(tmp_path):
    """Published before the Gallery took in a scan, the album stays journaled: only the queued drain brings it there."""
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database, told = _Database(), []
    steps, _reconciled = _steps(
        database, queue_drain=_drains(database, told), publish_change=lambda _connection, _library_id, _album_key,
        action, _album_id=None: told.append({"action": action}))
    steps._root_of = lambda _path: ("root-1", str(tmp_path))

    assert steps.write_cue(_plan(tmp_path)) is None
    assert told == [{"action": "CUE sheet written"}, {"drained_after": ["CUE sheet written"], "open": 0}]
    told.clear()
    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None
    assert told == [{"action": "CUE sheet undone"}, {"drained_after": ["CUE sheet undone"], "open": 0}]


def test_a_sheet_that_was_not_published_queues_nothing_for_the_gallery(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database, told = _Database(), []

    def refused(*_args):
        raise RuntimeError("not published")

    steps, _reconciled = _steps(database, queue_drain=_drains(database, told), publish_change=refused)
    assert steps.write_cue(_plan(tmp_path)) is not None
    assert told == []


def test_undo_of_a_sheet_the_library_never_indexed_records_it_undone_and_publishes_nothing(tmp_path):
    """Indexing changed no library row (the sheet was never in the index): the album is not published and no
    relation pass starts; the row is still recorded undone, with its Log History entry."""
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    drained = []
    steps, reconciled = _steps(database, publish_cue=lambda _connection, _found: False,
                               queue_drain=lambda: drained.append(True))
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    steps.write_cue(_plan(tmp_path))
    reconciled.clear()
    drained.clear()

    assert steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3) is None

    assert not (tmp_path / "Tidewater Hours.cue").exists()
    assert len([sql for sql, _params in database.statements if "'undone'" in sql]) == 1
    assert [entry for entry in reconciled if "published" in entry] == [] == drained


def test_undo_keeps_a_cue_sheet_edited_since_it_was_written(tmp_path):
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, _reconciled = _steps(database)
    steps.write_cue(_plan(tmp_path))
    (tmp_path / "Tidewater Hours.cue").write_bytes(b"edited by hand")
    steps._root_of = lambda _path: ("root-1", str(tmp_path))
    reason = steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3)
    assert reason == "The CUE sheet was changed since it was written, so it was kept."
    assert (tmp_path / "Tidewater Hours.cue").read_bytes() == b"edited by hand"
    assert database.written is not None and database.undone() == []


# -- The split -------------------------------------------------------------------------------------------------------

def test_parts_are_named_as_combine_names_them():
    assert part_names(TRACKS, ".mp3") == ["01 - Harbor Gate.mp3", "02 - Low Tide Signal.mp3", "03 - Copper Morning.mp3"]
    two_discs = [TRACKS[0], {**TRACKS[1], "disc_number": 2, "track_number": 1}]
    assert part_names(two_discs, ".flac") == ["1-01 - Harbor Gate.flac", "2-01 - Low Tide Signal.flac"]


@pytest.fixture
def one_file_album(tmp_path):
    write_tagged_track(tmp_path / "Tidewater Hours.mp3", seconds=6, tags={"title": "Tidewater Hours"},
                       encoder="libmp3lame")
    return tmp_path


def _split_steps(database, removed):
    """What became of its originals is told in ``removed``."""
    return _steps(database, old_files=_OldFiles(removed))[0]


def test_an_mp3_is_cut_into_its_tracks_tagged_and_only_then_its_original_removed(one_file_album):
    from mutagen import File as MutagenFile

    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(one_file_album))
    assert steps.split(_plan(one_file_album)) is None
    names = sorted(path.name for path in one_file_album.iterdir())
    # The original stays in its folder, recorded for the Recycle Bin.
    assert names == ["01 - Harbor Gate.mp3", "02 - Low Tide Signal.mp3", "03 - Copper Morning.mp3",
                     "Tidewater Hours.mp3"]
    for number, name in enumerate(names[:3], start=1):
        audio = MutagenFile(one_file_album / name, easy=True)
        assert abs(audio.info.length - 2.0) <= 1.0
        assert audio["tracknumber"] == [str(number)] and audio["album"] == ["Tidewater Hours"]
        assert audio["artist"] == ["Marlow Kite"]
    assert len(removed) == 1
    assert [step["state"] for step in database.steps.values()] == ["done"]


def test_an_mp3_cut_into_its_tracks_keeps_its_embedded_cover_on_every_part(one_file_album):
    import io

    from mutagen.id3 import APIC, ID3
    from PIL import Image

    made_cover = io.BytesIO()
    Image.new("RGB", (16, 16), (200, 120, 40)).save(made_cover, "JPEG")
    source = one_file_album / "Tidewater Hours.mp3"
    tags = ID3(source)
    tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=made_cover.getvalue()))
    tags.save(source)
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(one_file_album))
    assert steps.split(_plan(one_file_album)) is None
    parts = sorted(one_file_album.glob("0*.mp3"))
    assert len(parts) == 3
    for part in parts:
        assert [bytes(frame.data) for frame in ID3(part).getall("APIC")] == [made_cover.getvalue()]


def test_an_mp3_cut_into_its_tracks_carries_its_album_tags_with_every_value(one_file_album):
    from mutagen.easyid3 import EasyID3
    from mutagen.id3 import ID3, TXXX

    source = one_file_album / "Tidewater Hours.mp3"
    tags = EasyID3(source)
    tags.update({"genre": ["Ambient", "Field Recording"], "organization": "Tidal Records", "composer": "Ines Varga",
                 "isrc": "XX0000000001"})
    tags.save()
    frames = ID3(source)
    frames.add(TXXX(encoding=3, desc="discogs_release_id", text=["4471"]))
    frames.save(source)
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(one_file_album))
    assert steps.split(_plan(one_file_album)) is None
    parts = sorted(one_file_album.glob("0*.mp3"))
    assert len(parts) == 3
    for part in parts:
        easy = EasyID3(part)
        assert easy["genre"] == ["Ambient", "Field Recording"] and easy["organization"] == ["Tidal Records"]
        assert easy["composer"] == ["Ines Varga"] and "isrc" not in easy
        assert ID3(part).getall("TXXX:discogs_release_id")[0].text == ["4471"]


def test_an_mp3_that_changes_while_it_is_cut_writes_nothing_and_its_approval_is_outdated(one_file_album):
    from music_app.services.musicbrainz_one_file_steps import ApprovalOutdated, cut_mp3

    source = one_file_album / "Tidewater Hours.mp3"
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(one_file_album))
    cuts = []

    def cut_then_changed(ffmpeg, original, target, start, end):
        cut_mp3(ffmpeg, original, target, start, end)
        cuts.append(target)
        if len(cuts) == 3:  # Another program writes the MP3 once its last part is cut.
            with source.open("ab") as written:
                written.write(b"changed")

    steps._cut = cut_then_changed
    reason = steps.split(_plan(one_file_album))
    assert reason == "Tidewater Hours.mp3 changed after it was approved, so nothing was written. Approve it again."
    assert isinstance(reason, ApprovalOutdated) and removed == []
    assert [path.name for path in one_file_album.iterdir()] == ["Tidewater Hours.mp3"]
    assert source.read_bytes().endswith(b"changed")


def test_an_mp3s_own_comment_goes_to_its_parts_but_no_itunes_player_data(one_file_album):
    from mutagen.id3 import COMM, ID3

    source = one_file_album / "Tidewater Hours.mp3"
    frames = ID3(source)
    frames.add(COMM(encoding=3, lang="eng", desc="", text=["Recorded at the harbor"]))
    frames.add(COMM(encoding=3, lang="eng", desc="iTunNORM", text=[" 00000301 000002E0"]))
    frames.add(COMM(encoding=3, lang="eng", desc="iTunSMPB", text=[" 00000000 00000210 0000075C"]))
    frames.add(COMM(encoding=3, lang="eng", desc="Liner Notes", text=["Pressed on blue vinyl"]))
    frames.save(source)
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(one_file_album))
    assert steps.split(_plan(one_file_album)) is None
    for part in sorted(one_file_album.glob("0*.mp3")):
        tags = ID3(part)
        texts = [str(text) for frame in tags.getall("COMM") for text in frame.text]
        assert "Recorded at the harbor" in texts and not any(text.startswith(" 0000") for text in texts)
        assert not any("itun" in str(key).casefold() for key in tags.keys())
        described = tags.getall("TXXX:liner notes") or [frame for frame in tags.getall("COMM") if frame.desc == "liner notes"]
        assert [str(text) for frame in described for text in frame.text] == ["Pressed on blue vinyl"]


def test_a_converted_split_records_its_temporary_cover_and_recovery_removes_it(disc_image_album):
    from music_app.services.audio_conversion import ConversionResult

    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(disc_image_album))
    steps._convert = lambda _plan, **_kwargs: ConversionResult(False, "x", code="not_proven")
    steps.split(_plan(disc_image_album, name="Tidewater Hours.iso.wv", format="flac"))
    [move] = database.steps[max(database.steps)]["moves"]
    covers = [Path(path) for path in move["covers"]]
    assert {path.suffix for path in covers} == {".jpg", ".png"}
    assert all(path.parent == disc_image_album and path.name.startswith(".album-haven-convert-") for path in covers)
    # A crash left the converter's cover behind: recovery removes it with the parts.
    for state in ("source kept", "source gone"):
        covers[0].write_bytes(b"cover")
        if state == "source gone":
            (disc_image_album / "Tidewater Hours.iso.wv").rename(disc_image_album / "elsewhere.bin")
        database.steps[1], database.waiting = {"state": "planned"}, True  # A crash before its apply.
        steps.recover({"id": 1, "kind": "split", "library_id": 7, "album_key": "k", "moves": [move]})
        assert not covers[0].exists(), state


def _lead_in_levels(lead_in: bytes, seconds: int = 60) -> "Levels":
    from music_app.services.one_file_gaps import Levels

    # Music at -20 dB with a 1 s pause at 20 s, after the given lead-in (one value per CUE frame).
    return Levels(lead_in + bytes([160]) * (75 * 20) + bytes(75) + bytes([160]) * (75 * (seconds - 21)))


@pytest.mark.parametrize("lead_in, first", [
    (bytes(75 * 5), "silence"),                         # digital silence
    (bytes([60]) * (75 * 5), "hiss"),                   # an old recording's hiss, 50 dB under the music
    (bytes([160]) * 112, "under 2 s of music"),         # too short to be a song
    (bytes(75 * 2) + bytes([160]) + bytes(75 * 3), "a click"),
    (bytes(75 * 2) + bytes([160]) * 37 + bytes(75 * 3), "half a second of sound"),
])
def test_audio_before_the_first_songs_index_that_is_silent_or_short_joins_the_first_song(lead_in, first):
    from music_app.services.musicbrainz_one_file import first_song_starts

    levels = _lead_in_levels(lead_in)
    assert first_song_starts([len(lead_in), len(lead_in) + 75 * 21], lambda: levels) == [0, len(lead_in) + 75 * 21], first


def test_music_before_the_first_songs_index_is_a_hidden_track():
    from music_app.services.musicbrainz_one_file import HIDDEN_TRACK, NOT_MEASURED, first_song_starts

    lead_in = bytes([160]) * (75 * 4) + bytes(75)
    assert first_song_starts([len(lead_in), len(lead_in) + 75 * 21], lambda: _lead_in_levels(lead_in)) == HIDDEN_TRACK
    # A file that cannot be measured is not cut either, and says so.
    assert first_song_starts([len(lead_in), len(lead_in) + 75 * 21], lambda: None) == NOT_MEASURED
    # A first song from 0, or after a lead-in under 2 s, needs no measuring.
    unmeasured = lambda: pytest.fail("measured")  # noqa: E731
    assert first_song_starts([0, 75 * 21], unmeasured) == [0, 75 * 21]
    assert first_song_starts([149, 75 * 21], unmeasured) == [0, 75 * 21]


def test_a_file_with_a_hidden_track_before_its_first_song_is_not_split(one_file_album, monkeypatch):
    from music_app.services import musicbrainz_one_file_steps

    lead_in = bytes([160]) * (75 * 2) + bytes(75)
    # The sheet beside the file starts its first song after 3 s.
    monkeypatch.setattr(musicbrainz_one_file_steps, "sheet_starts", lambda *_args: [225, 300, 375])
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(one_file_album))
    for levels, sentence in [(_lead_in_levels(lead_in, seconds=6),
                              "Tidewater Hours.mp3 has a hidden track before its first song, so it was not split."),
                             (None, "The start of Tidewater Hours.mp3 could not be checked, so it was not split.")]:
        database.steps.clear()
        steps._levels = lambda _path, _ffmpeg, levels=levels: levels
        assert steps.split(_plan(one_file_album)) == sentence
        assert [path.name for path in one_file_album.iterdir()] == ["Tidewater Hours.mp3"] and removed == []
        assert [(step["state"], step["reason"]) for step in database.steps.values()] == [("failed", sentence)]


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


@pytest.mark.parametrize("name", ["Album.flac", "Album.wav"])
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



# -- An approval keeps the plan its dialog showed (0467) ---------------------------------------------------------------

class _ApprovingRepository:
    def __init__(self, path, setting=None):
        self.path, self.setting, self.decided = path, setting, []

    def one_file_plan(self, *, library_id, album_key, part=0):
        return {"path": str(self.path), "tracks": TRACKS, "written": None, "format": self.setting}

    def decide(self, **kwargs):
        self.decided.append(kwargs)
        return 1


def _approve(path, field, chosen, setting=None, rows=None):
    from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService

    repository = _ApprovingRepository(path, setting)
    picked = rows or [{"album_key": "a", "field": field, "disc_number": 0, "track_number": 0,
                       "current_value": "One file", "proposed_value": "3"}]
    MusicBrainzCorrectionService(repository).decide_rows(action="approve", section="review", rows=picked,
                                                         actor_account_id=3, split_format=chosen)
    return repository.decided[0]["plan"]


@pytest.mark.parametrize(("chosen", "setting", "kept"), [
    ("mp3", None, "mp3"), ("flac", "mp3", "flac"),
    # Nothing but the two formats is trusted; an older client sends none: the library's choice, FLAC by default.
    ("wav", "mp3", "mp3"), (None, "mp3", "mp3"), (None, None, "flac")])
def test_a_disc_images_approval_keeps_its_format_and_the_file_it_was_made_for(tmp_path, chosen, setting, kept):
    image = tmp_path / "Tidewater Hours.iso.wv"
    image.write_bytes(b"image")
    stat = image.stat()
    assert _approve(image, "split", chosen, setting) == {
        "split_format": kept, "approved_starts": None, "file_size_bytes": 5, "file_mtime_ns": stat.st_mtime_ns}


@pytest.mark.parametrize(("name", "field"), [("Tidewater Hours.mp3", "split"), ("Tidewater Hours.flac", "cue"),
                                             ("Tidewater Hours.iso.wv", "cue")])
def test_an_mp3_only_cut_and_a_cue_sheet_keep_no_format_but_their_file(tmp_path, name, field):
    audio = tmp_path / name
    audio.write_bytes(b"audio!")
    plan = _approve(audio, field, "mp3")
    assert (plan["split_format"], plan["file_size_bytes"]) == (None, 6)


def test_any_other_approval_keeps_no_plan(tmp_path):
    image = tmp_path / "Tidewater Hours.iso.wv"
    image.write_bytes(b"image")
    row = {"album_key": "a", "field": "title", "disc_number": 1, "track_number": 1, "current_value": "x",
           "proposed_value": "X"}
    assert _approve(image, "split", "mp3", rows=[row]) is None
    assert _approve(image, "split", "mp3", rows=[row, {**row, "track_number": 2}]) is None


def test_starts_are_one_per_song_from_0_rising():
    from music_app.services.musicbrainz_one_file import valid_starts

    assert valid_starts([0, 150, 300], 3)
    assert not valid_starts([10, 150, 300], 3) and not valid_starts([0, 300, 150], 3)
    assert not valid_starts([0, 150, 150], 3) and not valid_starts([0, 150], 3) and not valid_starts(None, 3)


@pytest.mark.parametrize("change", ["same", "written", "touched", "gone"])
def test_a_file_changed_after_its_approval_is_not_written_and_its_row_says_why(tmp_path, change):
    import os

    image = tmp_path / "Tidewater Hours.iso.wv"
    image.write_bytes(b"image")
    stat = image.stat()
    if change == "written":
        image.write_bytes(b"other bytes")
    elif change == "touched":
        os.utime(image, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    elif change == "gone":
        image.unlink()
    database = _Database()
    steps, _reconciled = _steps(database)
    plan = _plan(tmp_path, name=image.name, approved={"approved_starts": None, "file_size_bytes": stat.st_size,
                                                      "file_mtime_ns": stat.st_mtime_ns})
    reason = steps.outdated(plan, "split")
    if change == "same":
        assert reason is None and database.steps == {}
        return
    assert reason == "Tidewater Hours.iso.wv changed after it was approved, so nothing was written. Approve it again."
    assert [(step["kind"], step["state"], step["reason"]) for step in database.steps.values()] == [
        ("split", "failed", reason)], "its row shows why"
    assert steps.outdated({**plan, "approved": None}, "split") is None, "an approval that kept no file is not checked"

# -- A WavPack disc image (".iso.wv"), PCM or DSD: its parts are MP3 files at 320 kbps -------------------------------

def _image_album(folder: Path, stream: Path) -> Path:
    wrap_in_iso_image(stream, folder / "Tidewater Hours.iso.wv")
    stream.unlink()
    return folder


@pytest.fixture
def disc_image_album(tmp_path):
    return _image_album(tmp_path, write_tagged_track(tmp_path / "stream.wv", seconds=6, tags={}))


def _split_image(folder: Path, made: str, name: str = "Tidewater Hours.iso.wv") -> list[Path]:
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(folder))
    assert steps.split(_plan(folder, name=name, format=made)) is None
    assert len(removed) == 1 and [step["state"] for step in database.steps.values()] == ["done"]
    # The step records the format its parts were made in: recovery never reads the setting.
    assert [move["format"] for step in database.steps.values() for move in step["moves"]] == [made]
    [original] = [Path(handed["file"]["source"]) for handed in removed]
    assert original == folder / name and original.exists(), "recorded for the Recycle Bin, never taken out by the app"
    return sorted(path for path in folder.iterdir() if path != original)


def _samples(path: Path, rate: int) -> list[int]:
    """The part decoded as players decode it (its LAME header's delay and padding left out), mono, 16-bit."""
    import array
    import subprocess

    decoded = subprocess.run([resolve_ffmpeg_executable(), "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(rate),
                              "-f", "s16le", "-"], check=True, capture_output=True, timeout=60)
    return list(array.array("h", decoded.stdout))


def _pcm(path: str, sample_format: str) -> bytes:
    """Every sample of ``path`` as ffmpeg decodes it, at its own rate and channels."""
    import subprocess

    return subprocess.run([resolve_ffmpeg_executable(), "-v", "error", "-i", path, "-f", sample_format, "-"],
                          check=True, capture_output=True, timeout=60).stdout


def _rms(samples: list[int]) -> float:
    return (sum(sample * sample for sample in samples) / len(samples)) ** 0.5


def _tone_pitch(samples: list[int], rate: int) -> float:
    crossings = sum(1 for before, after in zip(samples, samples[1:]) if (before < 0) != (after < 0))
    return crossings / 2 / (len(samples) / rate)


# A converted file's parts are FLAC by default: without loss, at the source's sample rate and bits per sample.
@pytest.mark.parametrize(("rate", "depth", "pcm", "bits"),
                         [(44100, (), "s16le", 16),
                          (96000, ("-sample_fmt", "s32p", "-bits_per_raw_sample", "24"), "s32le", 24),
                          (48000, ("-sample_fmt", "s32p"), "s32le", 32)])
def test_a_pcm_wavpack_disc_image_splits_into_flac_files_that_joined_are_its_every_sample(tmp_path, rate, depth, pcm,
                                                                                        bits):
    from mutagen.flac import FLAC

    from music_app.services.musicbrainz_one_file_steps import decoded_length

    folder = _image_album(tmp_path, write_tagged_track(tmp_path / "stream.wv", seconds=6, tags={}, sample_rate=rate,
                                                       encoder_args=depth))
    image = str(folder / "Tidewater Hours.iso.wv")
    from music_app.services.playback_own_lossless import ffmpeg_input

    samples = _pcm(ffmpeg_input(Path(image)), pcm)
    parts = _split_image(folder, "flac")
    assert [part.name for part in parts] == ["01 - Harbor Gate.flac", "02 - Low Tide Signal.flac",
                                             "03 - Copper Morning.flac"]
    for number, part in enumerate(parts, start=1):
        audio = FLAC(part)
        assert (audio.info.sample_rate, audio.info.bits_per_sample, audio.info.channels) == (rate, bits, 2)
        assert abs(decoded_length(str(part)) - 2.0) <= 0.05
        assert audio["title"] == [TRACKS[number - 1]["title"]] and audio["tracknumber"] == [str(number)]
        assert audio["album"] == ["Tidewater Hours"] and audio["artist"] == ["Marlow Kite"]
    # No loss: the parts decoded one after another are the image's samples, every one, none repeated.
    assert b"".join(_pcm(str(part), pcm) for part in parts) == samples


@pytest.mark.parametrize("made", ["flac", "mp3"])
def test_a_converted_disc_images_parts_carry_its_album_tags_and_cover_and_nothing_writes_to_them_after(disc_image_album,
                                                                                                    made):
    from mutagen import File as MutagenFile
    from mutagen.apev2 import APEv2, APEValue, BINARY

    image = disc_image_album / "Tidewater Hours.iso.wv"
    tags = APEv2()
    tags["Genre"] = "Ambient\0Field Recording"
    # Album-wide tags under the names a WavPack file stores them, and tags that belong to one track or the release.
    for key, value in {"Label": "Tidal Records\0Shore Sound", "CATALOG": "TR-014", "Barcode": "0123456789012",
                       "Comment": "Recorded at the harbor", "Composer": "Ines Varga", "Copyright": "2014 Tidal Records",
                       "Album Artist Sort": "Kite, Marlow", "Media": "CD", "DISCOGS_RELEASE_ID": "4471",
                       "ISRC": "XX0000000001", "Lyrics": "la la", "REPLAYGAIN_ALBUM_GAIN": "-6.0 dB",
                       "Title": "Whole Disc", "MUSICBRAINZ_ALBUMID": "not-this-one"}.items():
        tags[key] = value
    import io

    from PIL import Image

    made_cover = io.BytesIO()
    Image.new("RGB", (16, 16), (40, 90, 160)).save(made_cover, "JPEG")
    cover = made_cover.getvalue()
    tags["Cover Art (Front)"] = APEValue(b"cover.jpg\0" + cover, BINARY)
    tags.save(image)
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(disc_image_album))
    steps._tag = lambda *_args: (_ for _ in ()).throw(AssertionError("nothing writes to a converted part"))
    two_discs = [TRACKS[0], {**TRACKS[1], "disc_number": 2, "track_number": 1},
                 {**TRACKS[2], "disc_number": 2, "track_number": 2}]
    assert steps.split(_plan(disc_image_album, name="Tidewater Hours.iso.wv", format=made, tracks=two_discs)) is None
    parts = sorted(path for path in disc_image_album.iterdir() if path.suffix == f".{made}")
    assert len(parts) == 3
    for part, track in zip(parts, two_discs):
        easy = MutagenFile(part, easy=True)
        assert easy["genre"] == ["Ambient", "Field Recording"], "every value of the album's genre"
        assert easy["discnumber"] == [f"{track['disc_number']}/2"] and easy["title"] == [track["title"]]
        assert easy["musicbrainz_albumid"] == [RELEASE] and easy["albumartist"] == ["Marlow Kite"]
        assert easy["organization"] == ["Tidal Records", "Shore Sound"] and easy["catalognumber"] == ["TR-014"]
        assert (easy["barcode"], easy["composer"], easy["copyright"]) == (
            ["0123456789012"], ["Ines Varga"], ["2014 Tidal Records"])
        assert (easy["albumartistsort"], easy["media"]) == (["Kite, Marlow"], ["CD"])
        assert "isrc" not in easy and "lyrics" not in easy and not any(key.startswith("replaygain") for key in easy)
        if made == "flac":
            assert easy["comment"] == ["Recorded at the harbor"] and easy["discogs_release_id"] == ["4471"]
        else:
            # An MP3 holds them too: the comment as COMM, the custom tag as a TXXX frame of its name.
            frames = MutagenFile(part).tags
            assert [str(text) for frame in frames.getall("COMM") for text in frame.text] == ["Recorded at the harbor"]
            assert frames.getall("TXXX:discogs_release_id")[0].text == ["4471"]
        full = MutagenFile(part)
        pictures = full.pictures if made == "flac" else full.tags.getall("APIC")
        assert [bytes(picture.data) for picture in pictures] == [cover], "the original's cover on every part"


def test_a_disc_image_of_floating_point_audio_is_not_split_into_flac_and_is_kept(tmp_path):
    from music_app.services.audio_conversion import FLOAT_AUDIO

    folder = _image_album(tmp_path, write_tagged_track(tmp_path / "stream.wv", seconds=6, tags={},
                                                       encoder_args=("-sample_fmt", "fltp")))
    image = (folder / "Tidewater Hours.iso.wv").read_bytes()
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(folder))
    assert steps.split(_plan(folder, name="Tidewater Hours.iso.wv", format="flac")) == FLOAT_AUDIO
    assert [path.name for path in folder.iterdir()] == ["Tidewater Hours.iso.wv"]
    assert (folder / "Tidewater Hours.iso.wv").read_bytes() == image and removed == []


def test_a_pcm_wavpack_disc_image_is_split_into_mp3_files_at_320_kbps_each_decoded_and_tagged(disc_image_album):
    from mutagen.mp3 import MP3

    from music_app.services.musicbrainz_one_file_steps import decoded_length

    parts = _split_image(disc_image_album, "mp3")
    assert [part.name for part in parts] == ["01 - Harbor Gate.mp3", "02 - Low Tide Signal.mp3", "03 - Copper Morning.mp3"]
    for number, part in enumerate(parts, start=1):
        audio = MP3(part)
        assert (audio.info.bitrate, audio.info.sample_rate, audio.info.channels) == (320000, 44100, 2)
        assert abs(decoded_length(str(part)) - 2.0) <= 0.05, "every sample of its slot"
        assert str(audio.tags["TIT2"]) == TRACKS[number - 1]["title"] and str(audio.tags["TRCK"]) == str(number)
        assert str(audio.tags["TALB"]) == "Tidewater Hours" and str(audio.tags["TPE1"]) == "Marlow Kite"


def test_mp3_parts_that_follow_each_other_play_on_without_an_added_gap(disc_image_album):
    first, second = (_samples(part, 44100) for part in _split_image(disc_image_album, "mp3")[:2])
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
    for part in _split_image(folder, "mp3"):
        assert (MP3(part).info.sample_rate, MP3(part).info.bitrate) == (part_rate, 320000)
        assert abs(decoded_length(str(part)) - 2.0) <= 0.05


# Every rare lossless format the library holds is converted the same way, not only a disc image.
@pytest.mark.parametrize("ending", [".wv", ".tta"])
def test_a_rare_lossless_album_file_splits_into_flac_files_that_joined_are_its_every_sample(tmp_path, ending):
    source = write_tagged_track(tmp_path / f"Tidewater Hours{ending}", seconds=6, tags={"genre": "Shoegaze"})
    samples = _pcm(str(source), "s16le")

    parts = _split_image(tmp_path, "flac", source.name)

    assert [part.name for part in parts] == ["01 - Harbor Gate.flac", "02 - Low Tide Signal.flac",
                                             "03 - Copper Morning.flac"]
    assert b"".join(_pcm(str(part), "s16le") for part in parts) == samples


def test_a_cd_image_with_its_table_of_contents_splits_into_flac_files_of_its_audio(tmp_path):
    from music_app.services.musicbrainz_one_file_steps import decoded_length
    from tests.py.lossless_formats_testing import ImageTrack, write_cd_image

    image = write_cd_image(tmp_path, "Tidewater Hours", [ImageTrack(150), ImageTrack(150), ImageTrack(150)])

    parts = [part for part in _split_image(tmp_path, "flac", image.name) if part.suffix == ".flac"]

    assert [part.name for part in parts] == ["01 - Harbor Gate.flac", "02 - Low Tide Signal.flac",
                                             "03 - Copper Morning.flac"]
    assert all(abs(decoded_length(str(part)) - 2.0) <= 0.05 for part in parts)


def test_a_cd_image_without_its_table_of_contents_is_not_split_and_is_kept(tmp_path):
    from tests.py.lossless_formats_testing import ImageTrack, write_cd_image

    image = write_cd_image(tmp_path, "Tidewater Hours", [ImageTrack(150)] * 3, descriptor=False)
    kept = image.read_bytes()
    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(tmp_path))

    reason = steps.split(_plan(tmp_path, name=image.name, format="flac"))

    # Raw CD sectors are audio only by their table of contents: without it nothing is guessed.
    assert reason == "This album's audio could not be read, so nothing was converted."
    assert removed == [] and [path.name for path in tmp_path.iterdir()] == [image.name]
    assert image.read_bytes() == kept


def test_a_dsd_stream_file_splits_into_24_bit_flac_at_half_its_decoded_rate_with_its_tags_and_cover(tmp_path):
    from mutagen import id3
    from mutagen.dsf import DSF
    from mutagen.flac import FLAC

    from music_app.services.musicbrainz_one_file_steps import decoded_length
    from tests.py.lossless_formats_testing import dsf_audio

    source = tmp_path / "Tidewater Hours.dsf"
    source.write_bytes(dsf_audio(6, whole=True))
    import io

    from PIL import Image

    picture = io.BytesIO()
    Image.new("RGB", (8, 8), (40, 90, 140)).save(picture, format="PNG")
    cover = picture.getvalue()
    tagged = DSF(source)
    tagged.add_tags()
    tagged.tags.add(id3.TCON(text="Shoegaze"))
    tagged.tags.add(id3.APIC(mime="image/png", type=3, data=cover))
    tagged.save()

    for part in _split_image(tmp_path, "flac", source.name):
        audio = FLAC(part)
        # DSD64 has no PCM form to keep: 24-bit PCM at 176.4 kHz, as a disc image's DSD.
        assert (audio.info.sample_rate, audio.info.bits_per_sample) == (176400, 24)
        assert abs(decoded_length(str(part)) - 2.0) <= 0.05
        assert audio["genre"] == ["Shoegaze"] and [found.data for found in audio.pictures] == [cover]


@pytest.mark.parametrize("made", ["flac", "mp3"])
def test_a_dsd_wavpack_disc_image_is_decoded_at_its_speed_and_split(tmp_path, made):
    from mutagen import File as MutagenFile

    from music_app.services.musicbrainz_one_file_steps import decoded_length
    from tests.py.lossless_formats_testing import DSD_TONE_HZ, write_dsd_wavpack

    folder = _image_album(tmp_path, write_dsd_wavpack(tmp_path / "stream.wv", seconds=6))
    # A real DSD64 stream through the shared converter: 24-bit PCM at 176.4 kHz for FLAC (DSD has no PCM form to
    # keep), 44.1 kHz for MP3.
    rate, bits = (176400, 24) if made == "flac" else (44100, None)
    for part in _split_image(folder, made):
        info = MutagenFile(part).info
        assert (info.sample_rate, getattr(info, "bits_per_sample", None)) == (rate, bits)
        assert abs(decoded_length(str(part)) - 2.0) <= 0.05, "decoded at its speed: as long as its slot"
        assert abs(_tone_pitch(_samples(part, 44100)[11025:-11025], 44100) - DSD_TONE_HZ) < 2, "the tone at its pitch"


@pytest.mark.parametrize("made", ["flac", "mp3"])
def test_a_conversion_that_is_not_proven_keeps_the_image_and_says_why(disc_image_album, made):
    from music_app.services.audio_conversion import NOT_PROVEN, ConversionResult

    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(disc_image_album))
    asked = []
    steps._convert = lambda plan, **_kwargs: (asked.append(plan), ConversionResult(False, NOT_PROVEN))[1]
    image = (disc_image_album / "Tidewater Hours.iso.wv").read_bytes()
    assert steps.split(_plan(disc_image_album, name="Tidewater Hours.iso.wv", format=made)) == NOT_PROVEN
    # One call for the album: every part, cut at the plan's CUE frames, of the approved file.
    [plan] = asked
    assert plan.target == made and [part.start_frame for part in plan.parts] == [0, 150, 300]
    assert [part.end_frame for part in plan.parts] == [150, 300, None]
    assert [part.final_path.name for part in plan.parts] == [f"01 - Harbor Gate.{made}", f"02 - Low Tide Signal.{made}",
                                                             f"03 - Copper Morning.{made}"]
    assert [path.name for path in disc_image_album.iterdir()] == ["Tidewater Hours.iso.wv"]
    assert (disc_image_album / "Tidewater Hours.iso.wv").read_bytes() == image and removed == []
    assert database.steps[max(database.steps)]["state"] == "failed"


def test_a_disc_image_that_changes_during_its_split_writes_nothing_and_its_approval_is_outdated(disc_image_album):
    from music_app.services.audio_conversion import SOURCE_CHANGED, SOURCE_CHANGED_TEXT, ConversionResult
    from music_app.services.musicbrainz_one_file_steps import ApprovalOutdated

    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(disc_image_album))
    image = disc_image_album / "Tidewater Hours.iso.wv"

    def changed_meanwhile(_plan, **_kwargs):
        # Another program writes the image while it is being converted; the converter says so by its code.
        with image.open("ab") as written:
            written.write(b"changed")
        return ConversionResult(False, SOURCE_CHANGED_TEXT.format(name=image.name), code=SOURCE_CHANGED)

    steps._convert = changed_meanwhile
    reason = steps.split(_plan(disc_image_album, name="Tidewater Hours.iso.wv", format="flac"))
    assert reason == "Tidewater Hours.iso.wv changed after it was approved, so nothing was written. Approve it again."
    assert isinstance(reason, ApprovalOutdated), "the writer clears its approval"
    changed = image.read_bytes()
    assert [path.name for path in disc_image_album.iterdir()] == ["Tidewater Hours.iso.wv"] and removed == []
    assert image.read_bytes() == changed and changed.endswith(b"changed"), "the original is left as it is"
    assert database.steps[max(database.steps)]["state"] == "failed"


def test_only_the_converters_code_makes_a_refusal_outdate_the_approval(disc_image_album):
    from music_app.services.audio_conversion import ConversionResult
    from music_app.services.musicbrainz_one_file_steps import ApprovalOutdated

    database, removed = _Database(), []
    steps = _split_steps(database, removed)
    steps._root_of = lambda _path: ("root-1", str(disc_image_album))
    sentence = "Tidewater Hours.iso.wv changed after it was approved, so nothing was written. Approve it again."
    steps._convert = lambda _plan, **_kwargs: ConversionResult(False, sentence, code="not_proven")
    reason = steps.split(_plan(disc_image_album, name="Tidewater Hours.iso.wv", format="flac"))
    assert reason == sentence and not isinstance(reason, ApprovalOutdated)


@pytest.mark.parametrize("suffix", [".flac", ".mp3", ".wv"])
def test_recovery_finishes_a_disc_image_split_past_its_last_check_whatever_names_it_planned(disc_image_album, suffix):
    # A crash after the image went to the Recycle Bin: its parts are named, and recovery finishes the step. Recovery
    # goes by the names the step recorded, so a split planned with WavPack names (".wv"), before its parts became
    # FLAC or MP3 files, finishes too.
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


@pytest.mark.parametrize("suffix", [".flac", ".mp3", ".wv"])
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


@pytest.mark.parametrize("copy", ["kept", "edited", "gone", "none recorded"])
def test_undo_of_corrections_written_into_a_sheet_makes_its_inactive_copy_active_again(tmp_path, copy):
    """A sheet the Edits Queue wrote corrections into (cue_corrections) is put back byte for byte: its unchanged
    inactive copy takes the corrected sheet's place in one step; a copy edited by hand stays, and the old bytes from
    Postgres are written back instead."""
    sheet, inactive = tmp_path / "Tidewater Hours.cue", tmp_path / "Tidewater Hours.cue.inactive"
    old, corrected = b'FILE "Tidewater Hours.flac" WAVE\r\n', b'FILE "Tidewater Hours.flac" WAVE\r\nREM fixed\r\n'
    sheet.write_bytes(corrected)
    if copy != "gone":
        inactive.write_bytes(b"edited by hand" if copy == "edited" else old)
    steps, _reconciled = _steps(_Database())
    steps._root_of = lambda _path: None
    record = {"cue_path": str(sheet), "previous": old, "expected": corrected,
              "inactive_path": None if copy == "none recorded" else str(inactive)}
    assert steps.put_back_sheets([record]) is None
    assert sheet.read_bytes() == old
    remaining = sorted(path.name for path in tmp_path.iterdir())
    assert remaining == (["Tidewater Hours.cue"] if copy in ("kept", "gone")
                         else ["Tidewater Hours.cue", "Tidewater Hours.cue.inactive"])
    if copy == "edited":
        assert inactive.read_bytes() == b"edited by hand"


def test_undo_of_corrections_keeps_a_sheet_changed_since_and_its_copy(tmp_path):
    sheet, inactive = tmp_path / "Tidewater Hours.cue", tmp_path / "Tidewater Hours.cue.inactive"
    old = b'FILE "Tidewater Hours.flac" WAVE\r\n'
    sheet.write_bytes(b"changed since")
    inactive.write_bytes(old)
    steps, _reconciled = _steps(_Database())
    steps._root_of = lambda _path: None
    reason = steps.put_back_sheets([{"cue_path": str(sheet), "previous": old, "expected": b"as written",
                                     "inactive_path": str(inactive)}])
    assert reason == "The CUE sheet was changed since it was written, so it was kept."
    assert (sheet.read_bytes(), inactive.read_bytes()) == (b"changed since", old)


# -- A split published as one file change (library_file_changes) ----------------------------------------------------

class _TellsEvents(_OldFiles):
    def move_to_bin(self, _config, file):
        self.recorded.append(("to_bin", Path(file["source"]).name))
        return self.outcome

    def record(self, _connection, **record):
        self.recorded.append(("recorded", record["kind"], record["state"]))
        return False


def _publishing_split(folder, events, **database):
    database = _Database(**database)
    # Queued with no transaction open: the drain waits for the locks the publication holds.
    steps, reconciled = _steps(database, file_changes=_Changes(events), old_files=_TellsEvents(events),
                               queue_drain=lambda: events.append(("to_gallery", database.open)))
    steps._root_of = lambda _path: ("root-1", str(folder))
    return database, steps, reconciled


def test_a_split_hands_its_parts_to_their_tracks_before_writing_and_publishes_them_before_the_original_goes(
        one_file_album):
    events = []
    database, steps, reconciled = _publishing_split(one_file_album, events)

    assert steps.split(_plan(one_file_album, album_id=5)) is None

    parts = ["01 - Harbor Gate.mp3", "02 - Low Tide Signal.mp3", "03 - Copper Morning.mp3"]
    # Each part to the track whose song starts where it does, handed off before any part is written; proven once
    # all are written; published with their entries; only then the original goes, and its path is read again.
    assert events == [
        ("hand_off", 1, 5, [(11, parts[0], 0.0, "Tidewater Hours.mp3", False),
                            (12, parts[1], 2.0, "Tidewater Hours.mp3", False),
                            (13, parts[2], 4.0, "Tidewater Hours.mp3", False)]),
        ("prove", 1), ("apply", 1, parts, "Split"), ("to_gallery", 0), ("to_bin", "Tidewater Hours.mp3"),
        ("recorded", "split", "in_bin")]
    assert [step["state"] for step in database.steps.values()] == ["done"]
    # The library knows the parts at once: nothing waits for a scan of them.
    assert not [item for item in reconciled if str(item.get("queued", "")).endswith(".mp3")]


def test_a_split_cuts_at_the_published_sheets_song_starts(one_file_album):
    events = []
    database, steps, _reconciled = _publishing_split(one_file_album, events, segments=[(11, 0), (12, 140), (13, 300)])

    assert steps.split(_plan(one_file_album, album_id=5)) is None

    [step] = database.steps.values()
    assert [part["start_frame"] for part in step["moves"][0]["parts"]] == [0, 140, 300]


@pytest.mark.parametrize("segments", [[(11, 0), (12, 150)], [(11, 0), (12, 0), (13, 150), (14, 300)]],
                         ids=["a song without its track", "two tracks at one start"])
def test_a_part_without_one_track_at_its_start_is_refused_before_the_original_is_touched(one_file_album, segments):
    events = []
    database, steps, _reconciled = _publishing_split(one_file_album, events, segments=segments)

    reason = "The songs of Tidewater Hours.mp3 do not match its CUE sheet, so it was not split."
    assert steps.split(_plan(one_file_album, album_id=5)) == reason
    assert [path.name for path in one_file_album.iterdir()] == ["Tidewater Hours.mp3"] and events == []
    assert [(step["state"], step["reason"]) for step in database.steps.values()] == [("failed", reason)]


def test_a_split_whose_original_is_playing_waits_proven_and_recovery_finishes_it(one_file_album):
    events = []
    database, steps, _reconciled = _publishing_split(one_file_album, events)
    steps._file_changes.playing = True

    assert steps.split(_plan(one_file_album, album_id=5)) is None

    # Proven and not applied: the original stays and plays on, the parts wait, and the step is not done.
    assert [event[0] for event in events] == ["hand_off", "prove", "apply"]
    assert (one_file_album / "Tidewater Hours.mp3").exists() and len(list(one_file_album.glob("0*.mp3"))) == 3
    [(step_id, step)] = database.steps.items()
    assert step["state"] == "planned"

    events.clear()
    steps._file_changes.playing, database.waiting = False, True  # Not applied: its parts still wait.
    steps.recover({"id": step_id, "kind": "split", "library_id": 7, "album_key": step["album_key"],
                   "moves": step["moves"]})
    # Every part named: proven again (it is idempotent), published, and only then the original out.
    assert [event[0] for event in events] == ["prove", "apply", "to_gallery", "to_bin", "recorded"]
    assert database.steps[step_id]["state"] == "done"


def test_recovery_of_a_handed_off_split_not_proven_removes_its_parts_and_releases_its_paths(one_file_album):
    events = []
    database, steps, _reconciled = _publishing_split(one_file_album, events)
    steps._length = lambda _path: 0.5  # A part of the wrong length: the step fails before it is proven.

    assert "came out 0 s long" in steps.split(_plan(one_file_album, album_id=5))

    assert [event[0] for event in events] == ["hand_off", "release_step"]
    assert [path.name for path in one_file_album.iterdir()] == ["Tidewater Hours.mp3"]
    # Released and failed in one transaction: no crash can leave the step open with its paths released, which
    # would read as a split published.
    [failed_in] = [database.ran_in[index] for index, (sql, params) in enumerate(database.statements)
                   if "update library.musicbrainz_file_steps" in sql and (params or {}).get("state") == "failed"]
    assert steps._file_changes.released_in == failed_in


def test_a_split_refused_because_its_album_is_being_saved_releases_its_paths_with_its_failure(one_file_album,
                                                                                              monkeypatch):
    from music_app.services import save_tasks

    monkeypatch.setattr(save_tasks, "acquire_structural_tag_edit_reservation", lambda _keys: None)
    events = []
    database, steps, _reconciled = _publishing_split(one_file_album, events)

    assert steps.split(_plan(one_file_album, album_id=5)) == "Tidewater Hours.mp3 is being saved, so it was not split."

    # Its parts' paths are free again, so a later split of the album is not refused by its own leftovers.
    assert [event[0] for event in events] == ["hand_off", "release_step"]
    [failed_in] = [database.ran_in[index] for index, (sql, params) in enumerate(database.statements)
                   if "update library.musicbrainz_file_steps" in sql and (params or {}).get("state") == "failed"]
    assert steps._file_changes.released_in == failed_in


def test_a_split_moves_its_exact_original_once_its_parts_are_published_with_no_connection_held(one_file_album):
    status = (one_file_album / "Tidewater Hours.mp3").stat()
    database, recorded, given = _Database(), [], []
    row = {"field": "split", "run_id": "run"}

    class Bin(_OldFiles):
        def move_to_bin(self, config, file):
            given.append((file, sorted(path.name for path in one_file_album.glob("0*.mp3")), database.open))
            return super().move_to_bin(config, file)

    steps = _steps(database, old_files=Bin(recorded, listed=True), recount=lambda key: recorded.append(key))[0]
    steps._root_of = lambda _path: ("root-1", str(one_file_album))

    assert steps.split(_plan(one_file_album, album_id=5, queue_row=row)) is None

    [(file, parts, connections)] = given
    assert (file["root_id"], file["root_path"], file["size"], file["mtime_ns"]) == (
        "root-1", str(one_file_album), status.st_size, status.st_mtime_ns)
    assert parts == ["01 - Harbor Gate.mp3", "02 - Low Tide Signal.mp3", "03 - Copper Morning.mp3"]
    assert connections == 0
    [stored, counted] = recorded
    assert (stored["library_id"], stored["album_key"], stored["kind"], stored["step_id"], stored["file"], stored["state"],
            stored["reason"], stored["queue_row"]) == (
        7, "marlow kite|tidewater hours", "split", 1, file, "in_bin", None, row)
    assert counted == "marlow kite|tidewater hours", "its finished row is counted once the step is done"


@pytest.mark.parametrize("outcome,state", [
    (("in_bin", None), "done"), (("not_moved", "too_large"), "done"), (("not_moved", "unsupported"), "done"),
    (("unknown", None), "done"), (("not_moved", "in_use"), "planned"), (None, "planned")])
def test_a_split_stands_whatever_becomes_of_its_original_and_only_one_to_try_again_keeps_its_step_open(
        one_file_album, outcome, state):
    database, recorded = _Database(), []
    steps = _steps(database, old_files=_OldFiles(recorded, outcome))[0]
    steps._root_of = lambda _path: ("root-1", str(one_file_album))

    assert steps.split(_plan(one_file_album, album_id=5)) is None

    assert len(list(one_file_album.glob("0*.mp3"))) == 3
    assert [(stored["state"], stored["reason"]) for stored in recorded] == ([] if outcome is None else [outcome])
    assert [step["state"] for step in database.steps.values()] == [state]
    if state == "planned":  # The writer's next pass over the open steps tries again, and ends it.
        [(step_id, step)] = database.steps.items()
        steps._old_files.outcome, steps._length, database.published = ("in_bin", None), lambda _path: 2.0, True
        steps.recover({"id": step_id, "kind": "split", "library_id": 7, "album_key": step["album_key"],
                       "moves": step["moves"]})
        assert recorded[-1]["state"] == "in_bin" and step["state"] == "done"


@pytest.mark.parametrize("platform,enabled,reason", [
    ("win32", False, "switched_off"), ("win32", None, "switched_off"), ("linux", True, "unsupported"),
    ("darwin", True, "unsupported")])
def test_where_the_app_uses_no_recycle_bin_the_old_file_stays_with_its_reason(tmp_path, platform, enabled, reason):
    from music_app.services.musicbrainz_file_steps import plan_removal
    from music_app.services.replaced_files_postgres import move_to_bin

    path = tmp_path / "Tidewater Hours.ape"
    path.write_bytes(b"the whole album")
    file = {**plan_removal(str(path)), "root_id": "root-1", "root_path": str(tmp_path)}
    config = {} if enabled is None else {"ALBUM_HAVEN_RECYCLE_BIN_ENABLED": enabled}

    assert move_to_bin(config, file, platform=platform) == ("not_moved", reason)
    path.write_bytes(b"another album under its name")
    assert move_to_bin(config, file, platform=platform) == ("kept", None)
    path.unlink()
    assert move_to_bin(config, file, platform=platform) == ("gone", None)


def _handed_off_split(folder, *, parts_there):
    """A split step recorded with its parts handed off, its original gone from its folder, and the named parts."""
    names = ["01 - Harbor Gate.mp3", "02 - Low Tide Signal.mp3", "03 - Copper Morning.mp3"]
    for name in names[:parts_there]:
        (folder / name).write_bytes(b"part")
    source = folder / "Tidewater Hours.mp3"
    source.unlink()
    return {"id": 1, "kind": "split", "library_id": 7, "album_key": "marlow kite|tidewater hours", "moves": [{
        "source": str(source), "handed_off": True, "album_id": 5, "root": ["root-1", str(folder)], "cue": None,
        "removal": {"source": str(source)},
        "parts": [{"temp": str(folder / f".album-haven-split-{index}.mp3"), "target": str(folder / name),
                   "length": 2.0} for index, name in enumerate(names)]}]}


def test_recovery_publishes_a_proven_split_whose_original_went_before_its_apply(one_file_album):
    events = []
    database, steps, _reconciled = _publishing_split(one_file_album, events)
    step = _handed_off_split(one_file_album, parts_there=3)
    database.steps[1], database.waiting = {"state": "planned"}, True

    steps.recover(step)

    # Every part there: proven and published first, so the tracks play them; then the original, gone from its folder, is
    # looked for in the bin, where a stopped server may have put it.
    assert [event[0] for event in events] == ["prove", "apply", "to_gallery", "to_bin", "recorded"]
    assert database.steps[1]["state"] == "done"


def test_recovery_of_a_split_applied_before_its_original_went_only_finishes_it(one_file_album):
    events = []
    database, steps, _reconciled = _publishing_split(one_file_album, events)
    step = _handed_off_split(one_file_album, parts_there=3)
    database.steps[1] = {"state": "planned"}

    steps.recover(step)

    assert [event[0] for event in events] == ["to_bin", "recorded"] and database.steps[1]["state"] == "done"


def test_recovery_of_a_split_whose_original_and_a_part_are_gone_says_so_and_releases_its_paths(one_file_album):
    events = []
    database, steps, _reconciled = _publishing_split(one_file_album, events)
    step = _handed_off_split(one_file_album, parts_there=2)
    database.steps[1], database.waiting = {"state": "planned"}, True

    steps.recover(step)

    reason = ("Tidewater Hours.mp3 was gone before its split was published, and 03 - Copper Morning.mp3 is missing, "
              "so the split was not finished.")
    assert [event[0] for event in events] == ["release_step"]
    assert (database.steps[1]["state"], database.steps[1]["reason"]) == ("failed", reason)
    [entry] = [payload.obj for _sql, params in database.statements if isinstance(params, dict)
               for payload in params.get("payloads") or ()]
    assert entry["message"] == reason


def test_a_scan_leaves_an_open_splits_original_out():
    from music_app.services.file_lock_keys import local_path_key
    from music_app.services.library_file_changes import handed_off

    kept, other = "X:/Album/Tidewater Hours.mp3", "X:/Album/01 - Harbor Gate.mp3"

    class Connection:
        def execute(self, _sql, _params=None):
            return _Result([{"library_id": 7, "path_key": local_path_key(kept), "path": kept, "kind": "original",
                             "step_id": 1, "proven": False, "original_key": None, "original_path": None}])

    found = handed_off(Connection(), {kept: {"path": kept}, other: {"path": other}})
    assert found.skip == frozenset({kept}) and found.ready == ()


def _messages(database):
    return [payload.obj["message"] for _sql, params in database.statements if isinstance(params, dict)
            for payload in params.get("payloads") or ()]


@pytest.mark.parametrize("waiting,parts_there", [(True, 0), (True, 2), (False, 3)])
def test_recovery_leaves_a_split_as_it_is_while_its_root_cannot_be_read(one_file_album, monkeypatch, waiting,
                                                                         parts_there):
    from music_app.services import musicbrainz_one_file_steps

    # The drive or share dropped out: what is not there is not gone.
    monkeypatch.setattr(musicbrainz_one_file_steps, "missing_reason_for_path", lambda _root, _path: "unreachable")
    events = []
    database, steps, _reconciled = _publishing_split(one_file_album, events)
    step = _handed_off_split(one_file_album, parts_there=parts_there)
    database.steps[1], database.waiting = {"state": "planned"}, waiting

    assert steps.recover(step) is None
    assert events == [] and database.steps[1]["state"] == "planned" and _messages(database) == []


def _published_split(folder, events, **removal):
    """A split published and still open: its parts on disk, its original in its folder."""
    database, steps, _reconciled = _publishing_split(folder, events)
    source = folder / "Tidewater Hours.mp3"
    audio = source.read_bytes()
    step = _handed_off_split(folder, parts_there=3)
    source.write_bytes(audio)
    step["moves"][0]["removal"].update(removal)
    database.steps[1], database.waiting, database.published = {"state": "planned"}, False, True
    steps._length = lambda _path: 2.0
    return database, steps, step, source


def test_recovery_never_takes_out_the_original_of_a_split_that_was_not_published(one_file_album):
    events = []
    database, steps, step, source = _published_split(one_file_album, events)
    # A failed split whose paths were released, its failure never recorded (a crash between the two, as older
    # versions could leave it): no part waits, and nothing says it was published.
    database.published = False
    for part in step["moves"][0]["parts"]:
        Path(part["target"]).unlink()

    assert steps.recover(step) is None

    assert source.exists() and events == [], "the only copy stays where it is"
    assert database.steps[1]["state"] == "cancelled"


def test_recovery_keeps_the_original_of_a_published_split_while_a_part_is_missing_or_wrong(one_file_album):
    for wrong in ("missing", "short"):
        events = []
        database, steps, step, source = _published_split(one_file_album, events)
        if wrong == "missing":
            Path(step["moves"][0]["parts"][1]["target"]).unlink()
        else:
            steps._length = lambda _path: 0.5

        assert steps.recover(step) is None

        # The original is the only whole copy of that song: it stays, and scans read it again.
        assert source.exists() and events == [("recorded", "split", "kept")]
        assert database.steps[1]["state"] == "done"
        assert _messages(database) == [
            "Tidewater Hours.mp3 was kept in its folder: 02 - Low Tide Signal.mp3 of its split is missing."
            if wrong == "missing" else
            "Tidewater Hours.mp3 was kept in its folder: 01 - Harbor Gate.mp3 of its split does not play as cut."]


def test_another_file_under_the_originals_name_is_never_taken_out(one_file_album):
    replaced = "Tidewater Hours.mp3 has been replaced by another file, so it was left where it is."
    events = []
    database, steps, step, source = _published_split(one_file_album, events)
    steps._old_files.outcome = ("kept", None)

    assert steps.recover(step) is None

    # Nothing moved; the step ends with one plain line, and the file there is read by scans as any other.
    assert source.exists() and events == [("to_bin", "Tidewater Hours.mp3"), ("recorded", "split", "kept")]
    assert database.steps[1]["state"] == "done" and _messages(database) == [replaced]


def test_recovery_takes_no_original_out_while_its_album_is_being_saved(one_file_album, monkeypatch):
    from music_app.services import save_tasks

    events = []
    database, steps, step, source = _published_split(one_file_album, events)
    monkeypatch.setattr(save_tasks, "acquire_structural_tag_edit_reservation", lambda _keys: None)

    assert steps.recover(step) is None
    assert source.exists() and events == [] and database.steps[1]["state"] == "planned"


def test_an_original_the_user_took_away_finishes_its_split_without_a_retry_line(one_file_album):
    events = []
    database, steps, step, source = _published_split(one_file_album, events)
    source.unlink()
    steps._old_files.outcome = ("gone", None)

    assert steps.recover(step) is None
    assert events == [("to_bin", "Tidewater Hours.mp3"), ("recorded", "split", "gone")] and database.steps[1]["state"] == "done"
    assert _messages(database) == []


@pytest.mark.parametrize("case", ["held", "written before the root was kept", "root removed", "root's path changed"])
def test_an_undo_uses_its_sheets_root_only_while_the_server_holds_it_and_touches_no_file_under_no_root(tmp_path, case):
    """The sheet keeps the root it was written under. Undo uses it with no lookup while the server holds that root
    at that path; any other sheet's root is looked up among the configured roots, and a sheet under none of them is
    neither removed nor indexed."""
    from music_app.services import musicbrainz_one_file_steps as one_file_steps

    sql = " ".join(one_file_steps._ACTIVE_WRITTEN_CUE_SQL.split())
    assert "written.root_id, written.root_path," in sql and "library.library_roots" not in sql
    assert "tracks, root_id, root_path, written_at)" in " ".join(one_file_steps._RECORD_CUE_SQL.split())

    held = {"held": (("root-1", tmp_path),), "written before the root was kept": (("root-1", tmp_path),),
            "root removed": (), "root's path changed": (("root-1", tmp_path / "moved"),)}[case]
    (tmp_path / "Tidewater Hours.mp3").write_bytes(b"audio")
    database = _Database()
    steps, reconciled = _steps(database)
    steps._config.update({"_library_root_paths_snapshot": tuple(path for _, path in held),
                          "_library_roots_snapshot": held})
    assert steps.write_cue(_plan(tmp_path)) is None
    assert (database.written["root_id"], database.written["root_path"]) == ("root-1", str(tmp_path))
    if case == "written before the root was kept":
        database.written.update(root_id=None, root_path=None)
    lookups = []
    # The configured roots, as the lookup finds them: the held ones.
    steps._root_of = lambda path: lookups.append(path) or next(
        ((root_id, str(root)) for root_id, root in held if str(path).startswith(str(root))), None)
    sheet, before = tmp_path / "Tidewater Hours.cue", len(reconciled)
    reason = steps.undo_cue(album_key="marlow kite|tidewater hours", actor_account_id=3)
    assert len(lookups) == (0 if case == "held" else 1)
    if case in ("held", "written before the root was kept"):
        assert reason is None and not sheet.exists()
        assert [entry["root_id"] for entry in reconciled[before:] if "root_id" in entry] == ["root-1"]
    else:
        assert reason == "The CUE sheet could not be removed." and sheet.exists()
        assert reconciled[before:] == [] and database.written is not None
