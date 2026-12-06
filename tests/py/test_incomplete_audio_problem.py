"""LIB-010 (owner, 2026-12-05): a truncated MP3 is listed in Problematic Files as "Incomplete audio".

The scan stores audio_incomplete on the file entry (mp3_duration.real_mp3_length). Problematic Files reads it
from the compact column file_audio_incomplete or from the stored file entry, and gives the file its reason.
"""
from __future__ import annotations

from music_app.services import library_browse_postgres as browse


def _reasons(entry):
    return list(browse._physical_file_problem_reasons(entry))


def test_an_incomplete_file_has_the_incomplete_audio_reason_and_a_complete_one_does_not():
    assert "Incomplete audio" in _reasons({"_audio_incomplete": True})
    assert "Incomplete audio" not in _reasons({"_audio_incomplete": False})
    assert "Incomplete audio" not in _reasons({})


def test_the_reason_has_its_own_identity_code():
    assert browse._PROBLEM_REASON_IDENTITY_CODES["Incomplete audio"] == "incomplete-audio"
    assert browse._PROBLEM_REASON_BY_IDENTITY_CODE["incomplete-audio"] == "Incomplete audio"


def test_the_row_reader_takes_the_mark_from_the_compact_column_or_the_stored_entry():
    compact = browse._problematic_file_entry_from_row({
        "file_private_path": "A/cut.mp3", "file_entry_is_object": True, "file_audio_incomplete": True,
    })
    assert compact["_audio_incomplete"] is True
    stored = browse._problematic_file_entry_from_row({
        "file_private_path": "A/cut.mp3", "file_entry": {"path": "A/cut.mp3", "audio_incomplete": True},
    })
    assert stored["_audio_incomplete"] is True
    complete = browse._problematic_file_entry_from_row({
        "file_private_path": "A/ok.mp3", "file_entry": {"path": "A/ok.mp3"},
    })
    assert complete["_audio_incomplete"] is False
