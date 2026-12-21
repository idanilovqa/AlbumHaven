"""A track whose title tag is empty or only question marks (an unreadable title, matcher 12): it has no title, so
it pairs by place and length like any other track, two copies of it are copies of one song, and the release
title fills it as a placeholder would be filled. Hand-built tracklists; nothing calls MusicBrainz.
"""
from __future__ import annotations

import pytest

from music_app.services.filename_evidence import is_placeholder
from music_app.services.musicbrainz_correction_kinds import classify
from music_app.services.musicbrainz_release_identity import fold_copies
from music_app.services.musicbrainz_track_order import pair_tracks

TITLES = ["Lowland Signal", "Harrow Bay", "Copper Spiral", "Tidewater", "Winterlight", "Short Escape",
          "Lamp And Dial", "Chase The Kite", "Amberveil"]
SECONDS = [230, 456, 346, 482, 381, 288, 273, 390, 281]


def _copy(number_title_seconds):
    return [{"title": title, "duration_seconds": seconds, "track_number": number, "disc_number": None}
            for number, title, seconds in number_title_seconds]


def _album():
    """Two complete copies of one live album in two folders; track 9's tag in both reads "?"."""
    one = list(zip(range(1, 10), TITLES[:8] + ["?"], SECONDS))
    tracks = _copy(one) + _copy(one)
    return {"title": "Lowland Signal Live", "tracks": sorted(tracks, key=lambda track: track["track_number"])}


def _release():
    return {"media": [{"position": 1, "format": "CD", "tracks": [
        {"title": title, "length": seconds * 1000, "position": number}
        for number, (title, seconds) in enumerate(zip(TITLES, SECONDS), start=1)]}]}


@pytest.mark.parametrize("title", ["?", "??", " ? ", "???"])
def test_a_title_of_question_marks_alone_is_no_title(title):
    assert is_placeholder("title", title)


@pytest.mark.parametrize("title", ["Why?", "? Mark", "?!"])
def test_a_title_with_its_own_text_is_a_title(title):
    assert not is_placeholder("title", title)


def test_two_copies_of_a_live_album_fold_into_one_and_no_track_is_left_over():
    folded = fold_copies(_album())
    assert len(folded["tracks"]) == 9
    assert len(folded["copies"]) == 9
    paired = pair_tracks(folded["tracks"], _release())
    assert (paired["quality"], paired["unpaired"], paired["missing"]) == ("order_exact", [], [])


def test_an_unreadable_title_is_filled_from_the_release_like_an_empty_one():
    assert classify("title", "?", "Amberveil") == classify("title", "", "Amberveil") == "placeholder"
