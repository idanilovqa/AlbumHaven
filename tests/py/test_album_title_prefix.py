"""A name or number before every title of a page is no part of the titles; one before a single title is."""
from __future__ import annotations

import pytest

from music_app.services.album_page_match import preference
from music_app.services.album_research_check import check_given_page
from music_app.services.album_title_prefix import without_prefix
from tests.py.test_album_research_check import ALBUM, SECONDS, TITLES, _clock

NAMES = "Amberline", "Amber Cedar"


def _cleaned(*titles, disc=lambda _n: 1):
    tracks = without_prefix([{"disc": disc(n), "title": title, "length": 1} for n, title in enumerate(titles)], *NAMES)
    return tracks and [track["title"] for track in tracks]


@pytest.mark.parametrize("written, cleaned", [
    (("Amber Cedar - 01 Dawn", "Amber Cedar - 02 Harbor - Live"), ["Dawn", "Harbor - Live"]),
    (("Amberline - Amber Cedar - 01. Dawn", "AMBERLINE – Amber  Cedar – 02. Harbor"), ["Dawn", "Harbor"]),
    (("01 - Amberline - Dawn", "02 - Amberline - Harbor"), ["Dawn", "Harbor"]),
    (("Amberline: Dawn", "Amberline: Harbor"), ["Dawn", "Harbor"]),
    (("1. Dawn", "2. Harbor"), ["Dawn", "Harbor"]),
    # On all but one: nothing is removed.
    (("Amber Cedar - 01 Dawn", "Harbor", "Amber Cedar - 03 Slate"), None), (("Amberline - Dawn", "Harbor"), None),
    # The title track, and the album's name as a word of the title.
    (("Amber Cedar", "Harbor"), None), (("Amber Cedar - 01 Amber Cedar", "Amber Cedar - 02 Harbor"), ["Amber Cedar", "Harbor"]),
    (("Amber Cedar Blues", "Amber Cedar Waltz"), None),
    # Numbers that belong to the songs.
    (("1999", "Harbor"), None), (("Amberline - 1999", "Amberline - Harbor"), ["1999", "Harbor"]), (("1999", "2000"), None),
    (("7 Days", "9 Lives"), None), (("Amberline - 7 Days", "Amberline - 9 Lives"), ["7 Days", "9 Lives"]), (("1", "2"), None),
    (("Amberline - 1. 1999", "Amberline - 2. 7 Days"), ["1999", "7 Days"]),
    (("Amber Cedar - 01 Dawn",), None), ((), None)])
def test_only_what_stands_before_every_title_is_removed(written, cleaned):
    assert _cleaned(*written) == cleaned


def test_the_number_may_begin_anew_on_each_disc():
    assert _cleaned("1 Dawn", "2 Harbor", "1 Slate", "2 Quiet", disc=lambda n: n // 2 + 1) == ["Dawn", "Harbor", "Slate", "Quiet"]
    assert _cleaned("1 Dawn", "2 Harbor", "1 Slate") is None


def _page(titles):
    lines = "\n".join(f"{n}. {title}   {_clock(length)}" for n, (title, length) in enumerate(zip(titles, SECONDS), 1))
    return check_given_page("https://lists.example/release/1", f"Amberline - Amber Cedar (1993)\n{lines}\nReviews", ALBUM)


def test_such_a_page_confirms_the_album_as_a_weaker_source():
    page = _page([f"Amber Cedar - {n:02} {title}" for n, title in enumerate(TITLES, 1)])

    assert page["proves_album"] and page["titles_cleaned"] and [track["title"] for track in page["tracks"]] == TITLES
    assert page["match_note"] == "The page writes a name or number before every title."
    plain = _page(TITLES)
    assert plain["proves_album"] and not plain["titles_cleaned"] and plain["match_note"] is None
    assert sorted([page, plain], key=preference)[0] is plain


def test_a_page_with_the_prefix_on_all_but_one_title_confirms_nothing():
    page = _page([f"Amber Cedar - {n:02} {title}" for n, title in enumerate(TITLES[:4], 1)] + TITLES[4:])
    assert not page["proves_album"] and not page["titles_cleaned"]
