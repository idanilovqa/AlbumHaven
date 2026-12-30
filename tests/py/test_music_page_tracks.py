"""The app's own reading of a page's track list. Every text is made up."""
from __future__ import annotations

import pytest

from music_app.services.music_page_tracks import page_tracks

THREE = [("Dawn Over Slate", 200), ("Harbor Lights", 245), ("Paper Lanterns", 187)]
AFTER = "\nCredits\nMara Voss: vocals"


def read(text):
    tracks = page_tracks(text)
    return tracks and [(track["disc"], track["title"], track["length"] // 1000) for track in tracks]


def disc(tracks, number=1):
    return [(number, *track) for track in tracks]


@pytest.mark.parametrize("text", [
    "Amber Cedar\n1. Dawn Over Slate 3:20\n2. Harbor Lights 4:05\n3. Paper Lanterns 3:07",
    "1.\nDawn Over Slate\n03:20\nbuy track\n2.\nHarbor Lights\n04:05\nbuy track\n3.\nPaper Lanterns\n03:07\nbuy track",
    "Length\n10:32\nNo.\nTitle\nWriter\nLength\n1.\n\"Dawn Over Slate\"\nVoss\nBrand\n3:20\n2.\n\"Harbor Lights\"\n4:05\n3.\n\"Paper Lanterns\"\nVoss\n3:07",
    "| 1 | [Dawn Over Slate](https://pages.example/1) | 3:20 |\n|---|---|---|\n| 2 | **Harbor Lights** | 4:05 |\n| 3 | Paper Lanterns | 3:07 |",
    "01\nDawn Over Slate\nAmberline\n03:20\n02\nHarbor Lights\nAmberline\n04:05\n03\nPaper Lanterns\nAmberline\n03:07",
    "Tracks\nDawn Over Slate – 3:20\nHarbor Lights – 4:05\nPaper Lanterns – 3:07",
])
def test_the_ways_sites_write_a_list_are_read_alike(text):
    assert read(text + AFTER) == disc(THREE)


@pytest.mark.parametrize("total", ["Total length: 10:32", "Total length:\n10:32", "Общее время: 10:32"])
def test_a_total_time_at_the_end_is_no_track(total):
    assert read("1. Dawn Over Slate 3:20\n2. Harbor Lights 4:05\n3. Paper Lanterns 3:07\n" + total + AFTER) == disc(THREE)
    assert read("Dawn Over Slate 3:20\nHarbor Lights 4:05\nPaper Lanterns 3:07\n" + total + AFTER) == disc(THREE)


def test_several_discs_are_counted_and_vinyl_sides_are_one_disc():
    one, two = "1. Dawn Over Slate 3:20\n2. Harbor Lights 4:05\n", "1. Paper Lanterns 3:07\n2. Quiet Engine 2:34"
    expected = disc(THREE[:2]) + disc([THREE[2], ("Quiet Engine", 154)], 2)
    assert read("Disc 1\n" + one + "Disc 2\n" + two + AFTER) == expected
    assert read("CD 1\n" + one + "Total 7:25\nCD 2\n" + two + AFTER) == expected
    assert read("1-01 Dawn Over Slate 3:20\n1-02 Harbor Lights 4:05\n2-01 Paper Lanterns 3:07\n2-02 Quiet Engine 2:34" + AFTER) == expected
    sides = [(1, *track[1:]) for track in expected]
    assert read("A1 Dawn Over Slate 3:20\nA2 Harbor Lights 4:05\nB1 Paper Lanterns 3:07\nB2 Quiet Engine 2:34" + AFTER) == sides
    assert read("Side one\n" + one + "Side two\n" + two + AFTER) == sides
    assert read("Первая сторона\n" + one + "Вторая сторона\n" + two + AFTER) == sides
    assert read("A Dawn Over Slate 3:20\nB Harbor Lights 4:05" + AFTER) == disc(THREE[:2])


LIST = "1. Dawn Over Slate 3:20\n2. Harbor Lights 4:05\n3. Paper Lanterns 3:07\n"


@pytest.mark.parametrize("text", [
    LIST,  # Nothing follows: it may have been cut off here,
    LIST + "4. Quiet Eng",  # or here.
    LIST + "4. Quiet Engine\n5. The Long Field 5:01" + AFTER,  # A track without its length.
    LIST + "4. Untitled hidden track" + AFTER,
    LIST + "Bonus tracks\n4. Late Ferry 3:01" + AFTER,  # Another edition's tracks.
    LIST + "2003 remaster\n1. Dawn Over Slate 3:22\n2. Harbor Lights 4:06" + AFTER,
    LIST + "More by Amberline\n1. Winter Atlas 4:00\n2. Low Tide 3:00" + AFTER,  # Another album's.
    LIST + "More by Amberline\nWinter Atlas 4:00\nLow Tide 3:00\nNorth Pier 2:00" + AFTER,
    "1. Dawn Over Slate 3:20\n(silence) 1:10\n2. Harbor Lights 4:05" + AFTER,  # A length that is no track's.
    "1. Dawn Over Slate 3:20 / 3:18\n2. Harbor Lights 4:05" + AFTER,
    "Disc 2\n" + LIST + AFTER, "Disc 1\n" + LIST + "Disc 2\nsee the other page" + AFTER,
    "Disc 1\n" + LIST + "Disc 3\n1. Low Tide 3:00" + AFTER,
    "2. Harbor Lights 4:05\n3. Paper Lanterns 3:07" + AFTER,
    "Contents\n1\nBackground\n2\nTrack listing\nLength\n42:49\nReleased" + AFTER, "Amber Cedar", "",
])
def test_a_list_it_is_not_sure_of_is_none(text):
    assert page_tracks(text) is None


def test_a_title_that_is_a_number_or_holds_one_stays_a_title():
    assert read("1.\n1999\n3:20\n2.\n347 Midnight Lamps\n4:05\n3.\nL.A. Harbor\n3:07" + AFTER) == disc(
        [("1999", 200), ("347 Midnight Lamps", 245), ("L.A. Harbor", 187)])


def test_a_long_page_of_numbers_is_read_in_bounded_time():
    assert page_tracks("1\n2\n" * 60_000) is None


def test_a_count_of_plays_that_is_the_next_number_is_no_track():
    assert read("1\nDawn Over Slate\nAmberline\n2\n03:20\n2\nHarbor Lights\nAmberline\n3\n04:05\n3\nPaper Lanterns\nAmberline\n1\n03:07" + AFTER) == disc(THREE)


def test_a_lone_track_is_a_list_only_right_after_words_that_say_so():
    one = "1\nDawn Over Slate\nAmberline\n2,6K\n03:20"

    assert read("Песни в альбоме\n" + one + AFTER) == read("Track listing:\n" + one + AFTER) == disc(THREE[:1])
    assert read(one + AFTER) is None and read("Popular songs\n" + one + AFTER) is None
    assert read("Track listing\n" + one) is None  # It may go on after the text was cut off.
    assert read("Track listing\n" + one + "\n2\nHarbor Lights\nAmberline" + AFTER) is None
