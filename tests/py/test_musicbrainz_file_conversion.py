"""An album whose songs are separate files in a rare lossless format: its Edits Queue conversion row and the plan its
Convert dialog reads. No file and no database is touched here."""
from __future__ import annotations

import pytest

from music_app.services import musicbrainz_file_conversion as file_conversion
from music_app.services.musicbrainz_file_conversion import (
    CONVERT_FIELD, CONVERT_KIND, conversion_rows, format_name, new_file_name, shown_formats)


def _tracks(*names, cue=False):
    return [{"track_id": index, "file_name": name, "cue": cue} for index, name in enumerate(names, 1)]


@pytest.fixture(autouse=True)
def rows_shown(monkeypatch):
    monkeypatch.setattr(file_conversion, "CONVERT_ROWS_SHOWN", True)


def test_no_album_gets_the_row_while_its_switch_is_off(monkeypatch):
    listed = {"tracks": _tracks("01 - Tide.wv", "02 - Reef.wv")}
    assert len(conversion_rows(listed, source="musicbrainz", exceptions={})) == 1
    monkeypatch.setattr(file_conversion, "CONVERT_ROWS_SHOWN", False)
    assert conversion_rows(listed, source="musicbrainz", exceptions={}) == []


def test_the_row_is_hidden_as_shipped():
    from pathlib import Path

    assert "\nCONVERT_ROWS_SHOWN = False\n" in Path(file_conversion.__file__).read_text(encoding="utf-8")


def test_only_single_song_files_in_a_rare_lossless_format_are_converted():
    assert [format_name(name) for name in ("01 - Tide.wv", "02 - Reef.APE", "03.tta", "04.dsf")] == [
        "WavPack", "Monkey's Audio", "TTA", "DSD"]
    # A disc image is cut by its split; the common formats stay as they are.
    assert [format_name(name) for name in ("Album.iso.wv", "Album.mdf", "01.flac", "01.mp3", "", None)] == [None] * 6


def test_an_album_of_rare_format_files_gets_one_waiting_row_naming_its_formats_and_how_many():
    rows = conversion_rows({"tracks": _tracks("01 - Tide.wv", "02 - Reef.wv", "03 - Shoal.flac")},
                           source="musicbrainz", exceptions={})
    assert rows == [{"field": CONVERT_FIELD, "disc_number": 0, "track_number": 0, "current_value": "WavPack",
                     "proposed_value": "2", "kind": CONVERT_KIND, "source": "musicbrainz", "extra": False,
                     "mode": "review"}]
    mixed = conversion_rows({"tracks": _tracks("01.wv", "02.tta", "03.ape")}, source="discogs", exceptions={})
    assert (mixed[0]["current_value"], mixed[0]["proposed_value"]) == ("Monkey's Audio, TTA and WavPack", "3")
    assert shown_formats(["TTA", "WavPack", "TTA"]) == "TTA and WavPack"


def test_no_row_for_common_formats_an_album_in_one_file_a_sheets_songs_or_a_row_removed_from_the_queue():
    listed = {"tracks": _tracks("01 - Tide.wv", "02 - Reef.wv")}
    assert conversion_rows({"tracks": _tracks("01.flac", "02.mp3")}, source="musicbrainz", exceptions={}) == []
    # Its split converts while it cuts.
    assert conversion_rows({**listed, "one_file": {"file_name": "Album.wv"}}, source="musicbrainz", exceptions={}) == []
    assert conversion_rows({**listed, "several_files": [{"part": 1}]}, source="musicbrainz", exceptions={}) == []
    assert conversion_rows({"tracks": _tracks("Album.wv", "Album.wv", cue=True)}, source="musicbrainz",
                           exceptions={}) == []
    removed = {(CONVERT_FIELD, 0, 0, "WavPack", "2"): "kept"}
    assert conversion_rows(listed, source="musicbrainz", exceptions=removed) == []
    # Once a file is added, the row is a new change.
    grown = {"tracks": _tracks("01.wv", "02.wv", "03.wv")}
    assert len(conversion_rows(grown, source="musicbrainz", exceptions=removed)) == 1


def test_a_converted_file_keeps_its_name_in_the_new_format():
    assert new_file_name("07 - Low Tide.wv", "flac") == "07 - Low Tide.flac"
    assert new_file_name("2-03 - Reef (live).ape", "mp3") == "2-03 - Reef (live).mp3"


class _Repository:
    def __init__(self, files, made=None):
        self.files, self.made, self.calls = files, made, []

    def conversion_plan(self, *, library_id, album_key):
        self.calls.append((library_id, album_key))
        return None if self.files is None else {"library_id": 1, "album_key": album_key, "album_id": 7,
                                                "format": self.made, "files": self.files}


def _service(files, made=None):
    from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService

    return MusicBrainzCorrectionService(_Repository(files, made))


def test_the_convert_dialog_lists_each_rare_format_file_with_its_new_name_and_length():
    files = [{"track_id": 1, "path": "X:\\Album\\01 - Tide.tta", "duration_seconds": 185.4},
             {"track_id": 2, "path": "X:\\Album\\02 - Reef.flac", "duration_seconds": 200},
             {"track_id": 3, "path": "X:/Album/03 - Shoal.ape", "duration_seconds": None}]
    plan = _service(files).conversion_plan(album_key="tide")
    assert plan == {"formats": "Monkey's Audio and TTA", "format": "flac", "dsd": False, "files": [
        {"name": "01 - Tide.tta", "new_name": "01 - Tide.flac", "length_seconds": 185},
        {"name": "03 - Shoal.ape", "new_name": "03 - Shoal.flac", "length_seconds": 0}]}
    mp3 = _service(files, "mp3").conversion_plan(album_key="tide")
    assert (mp3["format"], [file["new_name"] for file in mp3["files"]]) == (
        "mp3", ["01 - Tide.mp3", "03 - Shoal.mp3"])
    # A DSD Stream File is always DSD: its FLAC files are 24-bit.
    dsd = _service([{"track_id": 1, "path": "X:/Album/01 - Tide.dsf", "duration_seconds": 60}])
    assert dsd.conversion_plan(album_key="tide")["dsd"] is True


def test_the_convert_dialog_has_nothing_to_read_for_an_album_with_no_file_to_convert():
    assert _service(None).conversion_plan(album_key="tide") is None
    assert _service([{"track_id": 1, "path": "X:/Album/01.flac", "duration_seconds": 60}]) \
        .conversion_plan(album_key="tide") is None


def test_an_approved_conversion_keeps_the_format_its_dialog_named_and_else_the_librarys():
    row = [{"field": CONVERT_FIELD, "album_key": "tide", "track_number": 0}]
    files = [{"track_id": 1, "path": "X:/Album/01 - Tide.wv", "duration_seconds": 60}]
    kept = {"approved_starts": None, "file_size_bytes": None, "file_mtime_ns": None}
    assert _service(files, "mp3").approved_plan(row, chosen="flac") == {"split_format": "flac", **kept}
    assert _service(files, "mp3").approved_plan(row, chosen=None) == {"split_format": "mp3", **kept}
    assert _service(files).approved_plan(row, chosen="ogg") == {"split_format": "flac", **kept}


def test_the_queue_settings_name_the_librarys_format_only_when_read_with_it():
    service = _service([])
    assert service._settings_payload({"auto_submit_bulks": False, "rare_lossless_format": "mp3"})[
        "rare_lossless_format"] == "mp3"
    assert service._settings_payload({"auto_submit_bulks": False, "rare_lossless_format": None})[
        "rare_lossless_format"] == "flac"
    assert "rare_lossless_format" not in service._settings_payload({"auto_submit_bulks": True})
