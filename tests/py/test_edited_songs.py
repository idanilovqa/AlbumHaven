"""Which file at a path is still the song a tag edit was made for (`edited_songs`)."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import edited_songs, metadata
from music_app.services.utils import repair_display_text

SONG = {"title": "First Song", "track_number": 1, "duration_seconds": 200}
OTHER = {"title": "Second Song", "track_number": 2, "duration_seconds": 200}
PATH = "X:/Fictional/01.mp3"
MISREAD = "\u00cf\u00e5\u00f1\u00ed\u00ff \u00ee \u00e4\u00ee\u00ec\u00e5"  # Cyrillic read as Western


@pytest.fixture
def disk(monkeypatch):
    """One path: the number and the tags of the file lying there, and how often it was read."""
    monkeypatch.setenv("ALBUM_HAVEN_AUTH_HMAC_SECRET", "a made-up key of a test, long enough to sign with")
    state = {"identity": (7, 100), "tags": SONG, "reads": 0, "stat": Path(__file__).stat()}

    def read(_path):
        state["reads"] += 1
        return state["tags"]

    monkeypatch.setattr(edited_songs, "os", SimpleNamespace(environ=os.environ, stat=lambda _path: state["stat"]))
    monkeypatch.setattr(edited_songs, "file_identity", lambda _path, _stat: state["identity"])
    monkeypatch.setattr(metadata, "read_metadata_for_file", read)
    return state


def _shown(number, song=SONG, **fields):
    return {**song, "file_mark": edited_songs.file_mark(PATH, number), **fields}


def _check(track, *, entry=SONG, noted=(7, 100)):
    checked, replaced, stale = edited_songs.check_edited_songs(
        {PATH: entry}, {PATH: track}, lambda _path: noted, workers=4)
    assert replaced in ([], [PATH]) and bool(replaced) is (PATH not in checked) and set(stale) <= set(checked)
    return not replaced


def test_a_mark_says_neither_path_nor_number_and_belongs_to_its_path(disk):
    mark = edited_songs.file_mark(PATH, "7:100")
    assert len(mark) == 20 and "100" not in mark and "Fictional" not in mark
    assert mark == edited_songs.file_mark(PATH.replace("/", "\\").upper(), "7:100")
    assert len({mark, edited_songs.file_mark(PATH, "7:200"), edited_songs.file_mark("X:/Other/01.mp3", "7:100")}) == 3


def test_a_row_shows_a_mark_only_where_its_number_was_read():
    assert edited_songs.shown_file_mark({}, PATH) == {}
    assert edited_songs.shown_file_mark({"file_number": None}, PATH) == {"file_mark": "none"}
    assert edited_songs.shown_file_mark({"file_number": "7:100"}, None) == {}


def test_the_shown_file_is_written_unread_whatever_its_tags_became(disk):
    disk["tags"] = OTHER
    assert _check(_shown("7:100", OTHER), entry=OTHER) and disk["reads"] == 0


def test_another_song_is_refused_though_the_library_knows_it_by_now(disk):
    disk.update(identity=(7, 200), tags=OTHER)
    assert not _check(_shown("7:100"), entry=OTHER, noted=(7, 200))


@pytest.mark.parametrize("changed, written", [
    ({}, True), ({"duration_seconds": 201}, True), ({"track_number": "1/12"}, True),
    ({"title": "Renamed"}, False), ({"track_number": 2}, False), ({"duration_seconds": 240}, False),
    ({"duration_seconds": None}, False),
])
def test_a_new_file_must_agree_in_everything(disk, changed, written):
    disk.update(identity=(7, 200), tags={**SONG, **changed})
    assert _check(_shown("7:100")) is written and disk["reads"] == 1


@pytest.mark.parametrize("lying_there, written", [(SONG, True), (OTHER, False)], ids=["same-song", "other-song"])
def test_after_the_key_was_replaced_the_shown_song_decides(disk, monkeypatch, lying_there, written):
    shown = _shown("7:100")
    monkeypatch.setenv("ALBUM_HAVEN_AUTH_HMAC_SECRET", "another made-up key of a test, long enough to sign with")
    disk["tags"] = lying_there
    assert shown["file_mark"] != edited_songs.file_mark(PATH, "7:100")
    assert _check(shown, entry=lying_there) is written and disk["reads"] == 1


@pytest.mark.parametrize("changed, written", [
    ({"title": "Renamed"}, True), ({"track_number": 2}, True), ({"title": "Renamed", "track_number": 2}, False),
])
def test_without_numbers_only_another_title_and_track_is_another_song(disk, changed, written):
    disk.update(identity=None, tags={**SONG, **changed})
    assert _check(_shown(None), noted=None) is written


@pytest.mark.parametrize("shown, lying_there, written", [
    ({}, {}, True),  # the stored length alone was wrong
    ({"genre": "Rock"}, {"genre": "Rock", "composer": "Not On The Page", "album_rating": 5}, True),
    ({"genre": "Rock"}, {}, True),  # a tag one side does not hold cannot tell
    ({"composer": "Only On The Page"}, {}, True),  # nor one the file is not read for
    ({"year": 2026, "disc_number": "1"}, {"year": "2026", "disc_number": 1}, True),
    ({"genre": "Rock; Jazz"}, {"genre": ["Rock", "Jazz"]}, True), ({"artist": "One;Two"}, {"artist": "One; Two"}, True),
    ({"album": "one album"}, {"album": "One  Album"}, True),  # letter case and spaces
    ({"artist": "Caf\u00e9"}, {"artist": "Cafe\u0301"}, True),  # one letter, or a letter and its accent
    # A misread text, as the file holds it, and its readable form are one value: a repair is made for such a song.
    ({"artist": MISREAD}, {"artist": MISREAD}, True),
    ({"artist": repair_display_text(MISREAD)}, {"artist": MISREAD}, True),
    ({"genre": "Rock; Jazz"}, {"genre": "Rock"}, False),
    ({"title": ""}, {}, False), ({}, {"title": None}, False),  # without a title on both sides the length decides
    ({}, {"title": "Renamed"}, False), ({}, {"track_number": 2}, False),
    ({"genre": "Rock"}, {"genre": "Jazz"}, False), ({"year": 2026}, {"year": 2025}, False),
    ({"album": "One Album"}, {"album": "Another Album"}, False),
])
def test_without_numbers_and_with_another_length_the_files_tags_decide(disk, shown, lying_there, written):
    """The stored length may be wrong. The save is written when no tag the page showed has another value in the
    file, and the library is asked to read the file again."""
    disk.update(identity=None, tags={**SONG, "duration_seconds": 240, **lying_there})
    checked, replaced, stale = edited_songs.check_edited_songs(
        {PATH: SONG}, {PATH: _shown(None, **shown)}, lambda _path: None, workers=1)
    assert (list(checked), replaced, stale) == (([PATH], [], [PATH]) if written else ([], [PATH], []))


def test_a_file_with_another_number_is_never_written_for_its_tags_alone(disk):
    disk.update(identity=(7, 200), tags={**SONG, "duration_seconds": 240})
    assert not _check(_shown("7:100"))


@pytest.mark.parametrize("track, entry, noted, written", [
    (SONG, SONG, (7, 200), True),
    (SONG, OTHER, (7, 100), False),  # renamed while the save waited
    (SONG, {**OTHER, "duration_seconds": 300}, (7, 200), False),  # renamed before it, and the lengths tell
])
def test_a_page_without_marks_goes_by_the_number_noted_in_the_queue(disk, track, entry, noted, written):
    disk.update(identity=(7, 200), tags=SONG if written else entry)
    assert _check(track, entry=entry, noted=noted) is written


def test_a_missing_file_is_left_to_its_write(disk, monkeypatch):
    def gone(_path):
        raise FileNotFoundError

    monkeypatch.setattr(edited_songs.os, "stat", gone)  # the module's own stand-in of the fixture, not the real one
    assert edited_songs.check_edited_songs({PATH: SONG}, {PATH: _shown("7:100")}, None, workers=4) == ({}, [], [])


def test_a_folder_in_the_files_place_is_left_to_its_write(disk, tmp_path):
    """The write then says that the file cannot be written. "Replaced" would send the user to reopen for nothing."""
    disk.update(identity=(7, 200), stat=tmp_path.stat())
    assert edited_songs.check_edited_songs({PATH: SONG}, {PATH: _shown("7:100")}, lambda _path: (7, 100), workers=1) == (
        {}, [], [])


def test_without_a_reservation_only_marked_songs_are_compared_and_every_number_is_noted(disk):
    disk.update(identity=(7, 200), tags=OTHER)
    assert edited_songs.check_edited_songs({PATH: SONG}, {PATH: SONG}, None, workers=4) == ({PATH: (7, 200)}, [], [])
    assert edited_songs.check_edited_songs({PATH: SONG}, {PATH: _shown("7:100")}, None, workers=4) == ({}, [PATH], [])


def test_a_track_of_a_cue_sheet_shows_its_own_length_not_its_files(disk):
    disk["identity"] = (7, 200)
    assert _check(_shown("7:100", duration_seconds=30, cue_segment_ref="made-up"))


READ = {"title": "Harbour Glass", "artist": "Copper Tide", "album": "Low Water", "year": 1998,
        "release_date": "1998-05-01", "track_number": 3, "disc_subtitle": None}


@pytest.mark.parametrize("held,written,changed", [
    ({}, {"title": "Harbor Glass"}, False),
    ({"title": "Harbor Glass"}, {"title": "Harbor Glass"}, False),
    ({"title": "Harbour Glass (Live)"}, {"title": "Harbor Glass"}, True),
    ({"title": "harbour glass"}, {"title": "Harbor Glass"}, True),
    ({"title": "Harbour Glass (Live)"}, {"artist": "Copper Tides"}, False),
    ({"disc_subtitle": "Night"}, {"disc_subtitle": "Day"}, True),
    ({"track_number": 4}, {"track_number": "5"}, True),
    ({"track_number": 5}, {"track_number": "05"}, False),
    ({"year": 1999, "release_date": "1999"}, {"year": "2001"}, True),
    ({"release_date": "1998-06-02"}, {"year": "2001"}, True),
    ({"year": 2001, "release_date": "2001"}, {"year": "2001"}, False),
    ({"year": 2001, "release_date": "2001-06-02"}, {"year": "2001"}, True),
    ({"title": ""}, {"title": "Harbor Glass"}, True),
    # A file without an album tag is listed under the name its folder gives it: nothing stands there to lose.
    ({"album": ""}, {"album": "High Water"}, False),
    ({"artist": "Copper Tide feat. Reed"}, {"artist": "Copper Tides"}, True),
], ids=str)
def test_a_tag_changed_since_it_was_read_is_told_by_its_value(held, written, changed):
    assert edited_songs.tags_changed({**READ, **held}, READ, written) is changed


def test_the_readers_word_for_a_missing_artist_is_no_other_artist():
    assert not edited_songs.tags_changed({"artist": "Unknown Artist"}, {"artist": ""}, {"artist": "Copper Tide"})


def test_a_field_whose_reading_is_not_known_is_not_compared():
    assert not edited_songs.tags_changed({"title": "Other"}, {}, {"title": "Harbor Glass"})
