"""What fits of a page that proves nothing, and what Problematic Files says about an album research left open."""
from __future__ import annotations

import json
import time
from datetime import datetime

import pytest

from music_app.services.album_page_fit import page_fit
from music_app.services.album_research import _history
from music_app.services.album_research_check import Checked, check_album, with_pages
from music_app.services.album_research_note import research_note
from music_app.services.album_research_questions import PAGE_GONE, PAGE_REFUSED, PAGE_UNREAD
from music_app.services.musicbrainz_problem_labels import edition_details
from tests.py.album_research_fakes import reply
from tests.py.test_album_research_check import ALBUM, PAGE, TITLES, _answer, _clock, _page

OTHER = "https://uploads.example/amberline"


def _files(*songs):
    return {"title": "Amber Cedar", "artist": "Amberline",
            "tracks": [{"title": title, "duration_seconds": seconds, "track_number": n} for n, (title, seconds) in enumerate(songs, 1)]}


def _listed(*songs):
    return [{"title": title, "length": seconds and seconds * 1000} for title, seconds in songs]


DEMO = _files(("Harbor Lights", 258), ("Paper Lanterns", 205), ("The Long Field", 330), ("Borrowed Tune (cover)", 255))


def test_a_page_with_some_of_the_songs_tells_which_fit_and_which_do_not():
    fit = page_fit(DEMO, _listed(("Prologue", 74), ("Harbor Lights", 258), ("The Long Field", 403), ("Paper Lanterns", 206)),
                   "Amber", "Amberline")

    assert fit == {"title": "Amber", "artist": "Amberline", "files": 4, "listed": 4, "same": 2, "by_title": 0,
                   "apart": [{"id": None, "title": "The Long Field", "seconds": 73}], "apart_count": 1, "has_lengths": True, "from_search": False}


def test_a_page_without_lengths_fits_by_its_titles_alone():
    fit = page_fit(DEMO, _listed(("Harbor Lights", None), ("Paper Lanterns", None), ("Epilogue", None)), None, None)

    assert (fit["same"], fit["by_title"], fit["apart_count"], fit["has_lengths"]) == (0, 2, 0, False)


@pytest.mark.parametrize("listed", [
    [], [("Prologue", 74), ("Epilogue", 258)],  # Nothing shared, whatever a length says.
    [("The Long Field", 403)], [("The Long Field", None), ("Prologue", None)]])  # One title alone is on many a page.
def test_a_page_with_nothing_of_the_album_has_no_fit(listed):
    assert page_fit(DEMO, _listed(*listed), "Amber Cedar", "Amberline") is None


def test_a_number_before_a_title_and_a_title_cut_short_on_either_side_are_the_same_song():
    files = _files(("First Trio of the Baker and the M", 171), ("Dance of the Paper Lanterns", 215), ("99 Harbors", 100), ("Dawn", 45))

    fit = page_fit(files, _listed(("05: First Trio of the Baker and the Miller", 171), ("12. Dance of the Paper Lan", 215), ("99 Harbors", 100)), None, None)

    assert fit["same"] == 3


def test_a_list_without_lengths_may_write_only_the_first_words_of_a_title():
    files = _files(("First Trio of the Baker and the M", 171), ("First Trio", 90), ("Lanterns", 100), ("Dawn", 45))
    songs = ("First Trio", "First Trio of the Baker", "Lanterns of Paper")

    assert page_fit(files, _listed(*((song, None) for song in songs)), None, None)["by_title"] == 2
    # With lengths the same words would call another song this one.
    assert page_fit(files, _listed(*((song, 300) for song in songs)), None, None) is None


def test_of_two_uploads_of_one_song_the_one_with_the_files_length_counts():
    fit = page_fit(DEMO, _listed(("Harbor Lights", 290), ("Harbor Lights", 258)), None, None, whole=False)

    assert (fit["same"], fit["apart_count"], fit["listed"]) == (1, 0, None)


def test_the_largest_lists_are_compared_in_a_moment():
    songs = [(f"Movement {n} of the {word} Suite", 100 + n % 40) for n, word in enumerate(("Amber", "Cedar", "Slate", "Harbor") * 50)]
    started = time.perf_counter()

    fit = page_fit(_files(*songs), _listed(*((f"Unrelated piece {n}", 500 + n) for n in range(200))), None, None)

    assert fit is None and time.perf_counter() - started < 5


def test_only_the_largest_differences_are_named_and_all_are_counted():
    songs = [(title, 200) for title in TITLES]
    fit = page_fit(_files(*songs), _listed(*((title, 200 + 20 * n) for n, title in enumerate(TITLES, 1))), None, None)

    assert fit["apart_count"] == 5 and [song["seconds"] for song in fit["apart"]] == [100, 80, 60]


def _tried(answer, *, text=None, seen=(), album=ALBUM, opened=None):
    checked = check_album("album_search", reply(answer, pages={PAGE: text} if text else {}, seen=[PAGE, *seen]), album,
                          read_page=(lambda url: opened.append(url)) if opened is not None else lambda _url: None, read_release=lambda _url: None)
    return {page["url"]: page for page in checked.tried}


def _demo_page(**changes):
    songs = [("Prologue", 74), (TITLES[0], 200), (TITLES[1], 245), (TITLES[2], 260)]
    return _page(tracks=[{"disc": None, "title": title, "length": _clock(seconds)} for title, seconds in songs], **changes)


def _text(page):
    return "Amberline - Amber Cedar\n" + "\n".join(f"{track['title']} {track['length']}" for track in page["tracks"])


def test_a_checked_answer_keeps_what_fits_of_each_page_that_proves_nothing():
    page = _demo_page()
    fit = _tried(_answer("not_sure", [page]), text=_text(page))[PAGE]["fit"]

    assert (fit["same"], fit["apart"], fit["listed"], fit["from_search"]) == (2, [{"id": ALBUM["tracks"][2].get("id"), "title": TITLES[2], "seconds": 73}], 4, False)
    assert fit["title"] == "Amber Cedar"
    # A list the page's own text does not bear out says nothing of the page.
    assert "fit" not in _tried(_answer("not_sure", [page]), text="Amberline - Amber Cedar\nA review.")[PAGE]


def test_a_list_only_a_search_result_showed_is_told_as_one():
    fit = _tried(_answer("not_sure", [_demo_page(read_from="search_result")]))[PAGE]["fit"]

    assert (fit["same"], fit["from_search"]) == (2, True)


def test_single_songs_with_their_lengths_are_a_page_that_is_no_list_of_the_album():
    lengths = [{"title": f"0{n}. {title}", "length": _clock(seconds), "url": OTHER} for n, (title, seconds) in enumerate(zip(TITLES, (200, 245, 187)), 1)]
    opened = []
    tried = _tried(_answer("not_sure", [], song_lengths=[*lengths, {"title": TITLES[3], "length": "5:01", "url": "https://never.example/seen"}]), seen=[OTHER], opened=opened)

    assert set(tried) == {OTHER} and tried[OTHER]["fit"]["same"] == 3 and tried[OTHER]["fit"]["listed"] is None
    assert opened == [], "a page is not opened for this"


@pytest.mark.parametrize("found, same, by_title", [
    ({"names_tracks": True, "tracks": []}, 0, 5), ({"names_tracks": False, "tracks": _listed(*zip(TITLES[:2], (200, 245)))}, 2, 0)])
def test_a_page_the_free_look_found_tells_what_fits_too(found, same, by_title):
    page = {"url": PAGE, "site": "pages.example", "problem": "It gives no track lengths.", "title": None, "artist": None, **found}
    (tried,) = with_pages(Checked("not_sure", "Nothing."), [page], ALBUM).tried

    assert (tried["fit"]["same"], tried["fit"]["by_title"], "tracks" in tried) == (same, by_title, False)


def test_a_later_look_that_could_not_open_a_page_keeps_what_an_earlier_one_saw_of_it():
    fit = {"files": 5, "same": 2}
    earlier = {"tried": [{"url": PAGE, "site": "pages.example", "problem": "It lists 4 tracks; there are 5 files.", "fit": fit, "round": 1}]}
    checked = Checked("not_sure", "Nothing.", tried=({"url": PAGE, "site": "pages.example", "problem": PAGE_UNREAD, "names_tracks": False},))

    (page,) = _history(earlier, 2, checked, (), "claude", "m", datetime(2026, 1, 1))["tried"]

    assert (page["fit"], page["round"]) == (fit, 2)


FIT = page_fit(DEMO, _listed(("Harbor Lights", 258), ("The Long Field", 403)), "Amber", "Amberline")


def _row(**changes):
    return {"asked_state": None, "verdict": "not_sure", "reason": "No page lists this demo.", "check_note": None, "sources": [],
            "replacements": [], "tried": [], "searches": 12, **changes}


def _page_tried(url, site, problem=None, **changes):
    return {"url": url, "site": site, "problem": problem, "names_tracks": False, "round": 2, **changes}


def test_the_note_lists_the_pages_that_fit_in_part_best_first_and_names_the_others_as_related():
    few, more = {**FIT, "same": 1}, {**FIT, "same": 3}
    note = research_note(_row(sources=[{"url": "https://site.example/a", "site": "site.example"}, {"url": PAGE, "site": "pages.example"}], tried=[
        _page_tried(OTHER, "uploads.example", "x", fit={**few, "from_search": True}), _page_tried("https://amberline.bandcamp.com/album/a", "amberline.bandcamp.com", "x", fit=more),
        _page_tried(PAGE, "pages.example", PAGE_UNREAD), _page_tried("https://pages.example/2", "pages.example", "It lists no tracks.")]))

    assert [(page["site"], page.get("icon"), page["fit"]["same"]) for page in note["pages"]] == [
        ("Bandcamp", "/static/images/icons/bandcamp-button-circle-aqua-64.png", 3), ("uploads.example", None, 1)]
    # A page that did not open is not listed where its site has one that did.
    assert note["related"] == [{"url": "https://pages.example/2", "site": "pages.example"}, {"url": "https://site.example/a", "site": "site.example"}]
    assert note["searches"] == 12


def test_every_page_that_was_read_is_listed_once_with_its_sites_badge():
    shown, second, other = (f"https://amberline.bandcamp.com/album/{name}" for name in "abc")
    note = research_note(_row(sources=[{"url": f"{second}/", "site": "amberline.bandcamp.com"}, {"url": PAGE, "site": "pages.example"}], tried=[
        _page_tried(shown, "amberline.bandcamp.com", "x", fit={**FIT, "same": 3}), _page_tried(second, "amberline.bandcamp.com", "It lists no tracks."),
        _page_tried(other, "amberline.bandcamp.com", PAGE_UNREAD), _page_tried(PAGE, "pages.example", "It lists no tracks.")]))

    assert [(page["url"], page["site"], bool(page.get("icon"))) for page in note["related"]] == [(second, "Bandcamp", True), (PAGE, "pages.example", False)]


def test_a_replacement_is_named_only_with_the_songs_on_its_page():
    named = [{"url": PAGE, "title": "Box"}, {"url": OTHER, "title": "Amber Cedar"}]
    tried = [_page_tried(PAGE, "pages.example", "x", fit={**FIT, "same": 3}), _page_tried(OTHER, "uploads.example", "It lists no tracks.")]

    assert research_note(_row(replacements=named, tried=tried))["replacements"] == [{**named[0], "site": "pages.example"}]


def test_a_page_with_nothing_of_the_album_is_no_candidate():
    note = research_note(_row(tried=[_page_tried(PAGE, "pages.example", PAGE_UNREAD)]))

    assert note["pages"] == [] and note["related"] == [{"url": PAGE, "site": "pages.example"}]


def test_a_page_that_is_gone_is_not_listed_whatever_names_it():
    note = research_note(_row(reason="The band's site pages.example may have it.", visited=[{"url": PAGE, "opened": False}], sources=[{"url": PAGE, "site": "pages.example"}],
                              tried=[_page_tried(PAGE, "pages.example", PAGE_GONE), _page_tried(OTHER, "uploads.example", PAGE_UNREAD)]))

    assert note["related"] == [{"url": OTHER, "site": "uploads.example"}]


def test_the_likeliest_pages_are_shown_and_a_refused_one_never():
    many = [_page_tried(f"https://site{n}.example/a", f"site{n}.example", "x", fit={**FIT, "same": n}) for n in range(1, 9)]
    note = research_note(_row(tried=[*many, _page_tried(PAGE, "pages.example", PAGE_REFUSED, fit=FIT)]))

    assert [page["fit"]["same"] for page in note["pages"]] == [8, 7, 6, 5, 4, 3]
    assert [page["site"] for page in note["related"]] == ["site1.example", "site2.example"]


@pytest.mark.parametrize("reason, shown", [
    ("F2 to F16 follow its scenes. It is the same work, but not proven.", "It is the same work, but not proven."),
    ("No page lists it. «Amber» has Dawn at 3:20 against your 4:05. A review names demos.", "No page lists it. A review names demos."),
    ("F1 is too short.", None), (None, None),
    ("No page lists it; a review names demos. The band's site did not open for me. It may be a demo. It may be live.", "No page lists it. It may be a demo."),
    (f"No page lists it. {'Its label sold many discs, '.capitalize() * 12}and so on.", "No page lists it.")])
def test_the_reason_is_two_short_sentences_without_file_numbers_and_without_what_the_table_shows(reason, shown):
    tried = [_page_tried(PAGE, "pages.example", "x", fit=FIT)]

    assert research_note(_row(reason=reason, tried=tried))["reason"] == shown


def test_a_songs_name_is_the_one_it_has_now_not_the_one_stored_with_the_answer():
    files = {"tracks": [{**track, "id": number} for number, track in enumerate(DEMO["tracks"], start=71)]}
    fit = page_fit(files, _listed(*((track["title"], track["duration_seconds"] + 90 * (n < 2)) for n, track in enumerate(files["tracks"]))), "Amber", "Amberline")
    assert {song["id"] for song in fit["apart"]} == {71, 72}
    row = _row(tried=[_page_tried(PAGE, "pages.example", "x", fit=fit)])

    def names(**changes):
        return {song["title"] for page in research_note({**row, **changes})["pages"] for song in page["fit"]["apart"]}
    own = [track["title"] for track in files["tracks"][:2]]
    assert names(song_titles={"71": "Corrected Name"}) == {"Corrected Name", own[1]}, "one whose file is gone keeps the stored name"
    assert names() == names(song_titles=None) == set(own)
    assert row["tried"][0]["fit"] == fit, "the stored row is not changed"


def test_a_page_opened_on_a_site_the_reason_names_is_linked_and_comes_first():
    visited = [{"url": "https://www.amberfund.example/posts/7", "opened": True}, {"url": "https://www.youtube.com/user/Amberline", "opened": False},
               {"url": "https://else.example/", "opened": True}, {"url": "https://rateyourmusic.com/artist/a", "opened": False}]
    note = research_note(_row(reason="It made covers for Amberfund supporters. A YouTube series had more.", visited=visited,
                              tried=[_page_tried(PAGE, "pages.example", PAGE_UNREAD)]))

    assert note["related"] == [
        {"url": "https://www.amberfund.example/posts/7", "site": "amberfund.example"},
        {"url": "https://www.youtube.com/user/Amberline", "site": "youtube.com"}, {"url": PAGE, "site": "pages.example"}]


def test_without_a_table_the_reason_keeps_its_lengths():
    assert research_note(_row(reason="The only upload runs 3:20."))["reason"] == "The only upload runs 3:20."


def test_the_albums_detail_carries_the_note_and_nothing_of_the_raw_answer():
    details = edition_details({"album_key": "k", "research_answer": _row(tried=[_page_tried(PAGE, "pages.example", "x", fit=FIT)])})

    assert details["musicbrainz_research"] == research_note(_row(tried=[_page_tried(PAGE, "pages.example", "x", fit=FIT)]))
    assert json.dumps(details) and "tried" not in details["musicbrainz_research"]
