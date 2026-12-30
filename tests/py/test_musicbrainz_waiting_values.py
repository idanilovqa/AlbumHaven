"""Which waiting values of a match that is not certain show at once: all but a name of something else and a moved song."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_correction_kinds import compare_album
from music_app.services.musicbrainz_waiting_values import shows_waiting
from tests.py.test_musicbrainz_correction_kinds import ORDER_EXACT, _album


@pytest.mark.parametrize("field,current,proposed,shows", [
    ("year", "1994", "1977", True),
    ("edition", "", "Deluxe Edition", True),
    ("track_number", "", "3", True),
    ("disc_number", "0", "2", True),
    ("track_number", "3", "4", False),
    ("disc_number", "1", "2", False),
    ("album", "Harbor Field", "Harbor Field: Songs of the Coast", True),
    ("album", "Harbor Field", "Harbour Meadow", False),
    ("title", "Quiet Harbour (Live)", "Quiet Harbour", True),
    ("title", "The Quiet Harbour Song", "Quiet Harbour", True),
    ("title", "Quay Walk, Part 1", "Quay Walk, Part 2", False),
    ("title", "The Window", "Only at First Light", False),
    ("title", "Тихий берег", "静かな港", False),
    ("artist", "The Paper Lamps", "Paper Lamps", True),
    ("artist", "Paper Lamps", "Paper Lamps feat. Sam Fixture", True),
    ("artist", "T. Hollis", "Tam Hollis", True),
    ("album_artist", "Paper Lamps", "Sam Fixture", False),
    ("folder", "one", "two", False),
])
def test_a_value_shows_unless_it_names_something_else_or_moves_a_song(field, current, proposed, shows):
    row = {"field": field, "current_value": current, "proposed_value": proposed}
    assert shows_waiting(row, "Paper Lamps") is shows


def _shown(tags, songs, **extra):
    rows = compare_album(_album(tags, songs, pairing=ORDER_EXACT, certain_match=False, **extra))["rows"]
    return {(row["field"], row["track_number"]): bool(row.get("pair_proven")) for row in rows if row["mode"] == "review"}


@pytest.mark.parametrize("tag,shows", [("Unknown Artist", True), ("[unknown]", True), ("", True), ("Sam Fixture", False)])
def test_a_name_in_place_of_a_placeholder_shows_at_once_and_one_in_place_of_a_name_waits(tag, shows):
    marks = _shown(["Sail Out"], ["Sail Out"], artist_name=tag, release_credit="Paper Lamps")
    assert marks == {("album_artist", 0): shows}


def test_no_song_title_shows_where_most_of_the_album_would_be_other_songs():
    songs = ["Low Water Song", "Ferry Bell", "Harbour Wall"]
    assert _shown(["Low Water Rising", "Window", "Harbour Wall"], songs) == {("title", 1): True, ("title", 2): False}
    assert _shown(["Low Water Rising", "Window", "Only at Dawn"], songs) == {
        ("title", 1): False, ("title", 2): False, ("title", 3): False}


def test_a_certain_match_needs_no_mark_and_an_edition_shows_with_its_title():
    changed = {"title": "Harbor Field (Deluxe Edition)", "release_title": "Harbor Field"}
    marks = _shown(["Sail Out"], ["Sail Out"], **changed)
    assert marks and all(marks.values())
    marks = _shown(["Sail Out"], ["Sail Out"], title="Harbor Field (Deluxe Edition)", release_title="Night Ferry")
    assert not any(marks.values())
