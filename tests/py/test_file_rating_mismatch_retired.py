"""Ratings live in the app, and the app rating wins: Problematic Files has no "File rating mismatch" (builder 17).

The file's own rating tag stays readable in the data (tag_album_rating) for a later informational display.
"""
from __future__ import annotations

from music_app.services import library_browse_postgres as browse
from music_app.services import problematic_index

RETIRED = "File rating mismatch"


def test_the_problematic_files_query_no_longer_compares_file_and_app_ratings():
    sql = browse._problematic_files_sql()

    assert "file_rating_mismatch" not in sql


def test_no_album_is_given_the_retired_reason():
    album = {"key": "a::b", "name": "Album", "album_artist": "Artist", "year": 2001, "cover_path": "c.jpg",
             "file_rating_mismatch": True, "tracks": []}

    assert RETIRED not in browse._problematic_album_reasons(album)
    assert RETIRED not in browse._problematic_album_scope_reasons(album)


def test_a_filter_saved_for_the_retired_reason_is_dropped_not_matched():
    assert browse._problematic_filter_reasons([RETIRED]) == []
    assert browse._problematic_filter_reasons([RETIRED, "Missing year"]) == ["Missing year"]


def test_the_index_is_filled_again_without_the_retired_reason():
    # Version 17 is the first without it.
    assert int(problematic_index.BUILDER_VERSION) >= 17
