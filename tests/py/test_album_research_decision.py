"""An album the provider decided on itself: its table of the files must be complete and true to the page, and is then used as it is."""
from __future__ import annotations

import pytest

from music_app.services.album_research_check import check_album, undecided
from music_app.services.album_research_decision import cuts, file_pairs, places_of, slip
from tests.py.album_research_fakes import reply
from tests.py.test_album_research_check import ALBUM, PAGE, RELEASE, TEXT, TITLES, _answer, _page, _release, _table

LISTED = [{"disc": 1, "title": title, "length": 60_000 * n} for n, title in enumerate(TITLES, 1)]
EDITION = "https://pages.example/amber-cedar-deluxe"


def _file(file, kind="track", **changes):
    return {"file": file, "kind": kind, "disc": 0, "number": 0, "title": "", "artist": "", "url": "", "first": 0, "last": 0, **changes}


def _slip(files, missing=(), count=None):
    return slip(files, [{"disc": 0, "number": number} for number in missing], count or len(files), places_of(LISTED), EDITION.__eq__)


ALL = [_file(n, number=n) for n in range(1, 6)]


@pytest.mark.parametrize("files, missing", [
    (ALL, ()), (ALL[:3], (4, 5)), (ALL[::-1], ()),
    ([_file(1, number=2), _file(2, number=1), *ALL[2:]], ()),  # exchanged
    ([_file(1, "joined", first=1, last=5)], ()),
    ([_file(1, "part", number=1), _file(2, "part", number=1), *(_file(n + 1, number=n) for n in range(2, 6))], ()),
    ([*ALL[:4], _file(5, "unsure")], ()),  # It may be the fifth track, so that one is not missing for certain.
    ([*ALL, _file(6, "bonus", url=EDITION), _file(7, "extra"), _file(8, "unsure")], ())])
def test_a_table_that_accounts_for_every_file_and_track_once_is_used(files, missing):
    assert _slip(files, missing) is None


@pytest.mark.parametrize("files, missing, told", [
    (ALL[:4], (5,), "F5 is missing"), ([*ALL, _file(3, number=3)], (), "F3 is in \"files\" more than once"),
    ([*ALL[:4], _file(9, number=5)], (), "F9 is not one of the files"), ([*ALL[:4], _file(5, number=6)], (5,), "has no track 6"),
    ([*ALL[:4], _file(5, number=0)], (5,), "without a number"), ([*ALL[:4], _file(5, number=5, disc=2)], (5,), "no track 5 of disc 2"),
    ([*ALL[:4], _file(5, number=4)], (5,), "track 4 is given to another file too"),
    ([*ALL[:4], _file(5, number=5, title="Harbor Lights")], (), "another title"),
    ([*ALL[:4], _file(5, "joined", first=5, last=5)], (), "\"first\" and \"last\""),
    ([*ALL[:4], _file(5, "joined", first=4, last=5)], (), "given to another"),
    ([*ALL[:4], _file(5, "joined", first=5, last=900_000_000)], (), "\"first\" and \"last\""),
    ([*ALL, _file(6, "bonus", url="https://pages.example/unseen")], (), "F6: \"url\""),
    (ALL[:4], (), "Track 5 has no file"), (ALL, (5,), "which has a file"), (ALL[:4], (5, 7), "not on the list"),
    ([_file(n, "extra") for n in range(1, 6)], (1, 2, 3, 4, 5), "No file is paired")])
def test_one_slip_is_named_in_words_for_whoever_wrote_it(files, missing, told):
    # Four files stand for an album of four, but where the table is short of one.
    count = 5 if told[:2] in ("F5", "F9") else len({item["file"] for item in files})
    assert told in _slip(files, missing, count)


def test_every_copy_of_a_song_gets_its_pair_and_only_whole_single_tracks_have_one():
    album = {"tracks": [{"id": n} for n in (11, 12, 13)], "copies": [(21, 11), (31, 11), (22, 12)]}
    files = [_file(1, number=2, artist=" Mara  Voss "), _file(2, "joined", first=3, last=4), _file(3, number=1, disc=2)]

    assert [tuple(pair.values()) for pair in file_pairs(files, album)] == [
        (11, 1, 2, "Mara Voss"), (13, 2, 1, None), (21, 1, 2, "Mara Voss"), (31, 1, 2, "Mara Voss")]


def test_a_file_of_several_tracks_says_where_each_begins_and_not_without_every_length():
    album = {"tracks": [{"track_number": 1}, {"track_number": None}]}
    files = [_file(1, "joined", first=1, last=3), _file(2, "joined", first=4, last=5)]

    assert [tuple(cut.values()) for cut in cuts(files, album, places_of(LISTED))] == [
        (1, 1, 0), (1, 1, 60_000), (1, 1, 180_000), (1, 2, 0), (1, 2, 240_000)]
    assert not cuts(files, album, places_of([*LISTED[:4], {**LISTED[4], "length": None}])) and not cuts(ALL, ALBUM, places_of(LISTED))


# --- Within the whole check ---

LONGER = {**ALBUM, "tracks": [{**track, "duration_seconds": track["duration_seconds"] + 40} for track in ALBUM["tracks"]]}


def _decided(answer=None, *, album=LONGER, text=TEXT, seen=(), model="claude-sonnet-5-6"):
    return check_album("album_search", reply(answer or _answer(), pages={PAGE: text} if text else {}, seen=seen, model=model), album,
                       read_page=lambda _url: None, read_release=lambda _url: None)


def test_the_providers_decision_stands_where_our_own_comparison_disagrees_and_that_is_told_beside_it():
    checked = _decided()
    page = checked.pages[0]

    assert (checked.verdict, checked.slip) == ("same", None)
    assert checked.note == "Claude decided this. The app's own comparison: Its titles or lengths differ from the files'."
    assert (page["proves_album"], page["decided_by"], page["pairs_wait"], page["match_kind"]) == (True, "claude-sonnet-5-6", False, None)
    assert [pair["local_track_id"] for pair in page["file_pairs"]] == [101, 102, 103, 104, 105]
    assert checked.sources[0]["url"] == PAGE

    agreed = _decided(album=ALBUM)
    assert (agreed.note, agreed.pages[0]["match_kind"], agreed.pages[0]["decided_by"]) == (None, "exact", "claude-sonnet-5-6")


@pytest.mark.parametrize("changes, text, waits", [
    ({}, TEXT, False), ({"confidence": "low"}, TEXT, True), ({"confidence": "medium"}, TEXT, False), ({"sources_disagree": True}, TEXT, True),
    ({"files": [*_table(_page()["tracks"])["files"][:4], _file(5, "unsure")], "missing": [{"disc": 0, "number": 5}]}, TEXT, True),
    ({}, None, True)])  # Nobody but the provider saw that list.
def test_a_doubt_anywhere_in_the_answer_makes_the_whole_album_wait(changes, text, waits):
    checked = _decided(_answer(**changes), text=text, seen=[PAGE])

    assert (checked.verdict, checked.pages[0]["pairs_wait"]) == ("same", waits)
    assert bool(checked.facts) is bool(text), "what only the provider saw is no fact of the album"


def test_a_list_without_lengths_is_the_album_and_its_corrections_wait():
    page = _page(tracks=[{**track, "length": ""} for track in _page()["tracks"]])
    checked = _decided({**_answer(), "pages": [page]})

    assert (checked.verdict, checked.pages[0]["lacks_lengths"], checked.pages[0]["pairs_wait"]) == ("same", True, True)


@pytest.mark.parametrize("other, kept", [
    ({}, True), ({"tracks": [{**track, "title": track["title"].replace(" ", "  ").replace("Harbor", "Har bor")} for track in _page()["tracks"]]}, True),
    ({"tracks": [{**track, "length": ""} for track in _page()["tracks"]]}, False),
    ({"tracks": [{**track, "length": "9:59"} for track in _page()["tracks"]]}, False), ({"tracks": _page()["tracks"][:4]}, False), ({"url": "https://store.example/a"}, False)])
def test_of_two_pages_with_one_list_the_one_that_is_no_shop_is_kept(other, kept):
    shop, page = "https://amber.shop-pro.example/?pid=1", _page(**{"url": "https://discs.example/amber-cedar", **other})
    answer = {**_answer(), "album": {**OTHER, "url": shop}, "pages": [_page(url=shop), page]}
    checked = check_album("album_search", reply(answer, pages={shop: TEXT, page["url"]: TEXT if "Har bor" not in str(page) else TEXT.replace("Harbor", "Har bor")}, seen=[shop, page["url"]]), LONGER,
                          read_page=lambda _url: None, read_release=lambda _url: None)

    assert checked.pages[0]["decided_by"] and checked.pages[0]["url"] == (page["url"] if kept else shop)


def test_a_name_the_page_does_not_write_is_not_taken_as_its_name():
    files = [{**file, "artist": "Wrong Person"} for file in _table(_page()["tracks"])["files"]]
    page = _decided(_answer(album={"title": "Amber Cedar", "artist": "Wrong Person", "year": 0, "url": PAGE}, files=files)).pages[0]

    assert (page["title"], page["artist"], {pair["artist"] for pair in page["file_pairs"]}) == ("Amber Cedar", None, {None})


def test_a_list_only_the_provider_saw_waits_even_where_it_fits():
    page = _page(read_from="search_result")
    checked = _decided({**_answer(), "pages": [page]}, album=ALBUM, text=None, seen=[PAGE])

    assert (checked.verdict, checked.pages[0]["from_search"], checked.pages[0]["match_kind"], checked.pages[0]["pairs_wait"]) == ("same", True, "exact", True)


def test_a_slip_in_the_table_takes_no_proof_from_a_page_our_own_comparison_confirms():
    checked = _decided(_answer(files=[]), album=ALBUM)

    assert checked.verdict == "same" and "could not be used" in checked.note and checked.slip
    assert checked.pages[0]["proves_album"] and not checked.pages[0].get("file_pairs")


def test_a_slip_in_the_table_takes_no_release_away_either():
    answer = _answer(files=[], musicbrainz_release=f"https://musicbrainz.org/release/{RELEASE}")
    checked = check_album("album_search", reply(answer, seen=[PAGE]), ALBUM, read_page=lambda _url: None, read_release=_release(RELEASE))

    assert (checked.verdict, checked.release["mbid"]) == ("same", RELEASE) and checked.slip


OTHER = {"title": "Amber Cedar", "artist": "Amberline", "year": 0}


@pytest.mark.parametrize("changes, album, told", [
    ({"album": {**OTHER, "url": "https://pages.example/never-seen"}}, {}, "one you opened or a search returned"),
    ({"album": {**OTHER, "url": ""}}, {}, "must give the page"), ({"pages": [_page(tracks=[])]}, {}, "whole track list"),
    ({"files": []}, {}, "F1, F2, F3, F4, F5 is missing"), ({}, {"rejected": [PAGE]}, "refused this page"),
    ({"pages": [_page(tracks=[{"disc": None, "title": "Never Written", "length": "3:20"}, *_page()["tracks"][1:]])]}, {}, "“Never Written”")])
def test_an_answer_with_a_slip_is_used_for_nothing_and_says_which(changes, album, told):
    checked = _decided(_answer(**changes) if "pages" not in changes else {**_answer(), **changes}, album={**LONGER, **album})

    assert checked.verdict == "not_sure" and told in checked.slip and told in checked.note
    assert not any(page.get("file_pairs") or page["proves_album"] for page in checked.pages)


@pytest.mark.parametrize("apart, title, stands", [
    (15, TITLES[0], True), (16, TITLES[0], False), (30, TITLES[0], False), (3, "Winter Coda", True), (6, "Winter Coda", False)])
def test_the_only_file_of_an_album_is_never_a_track_of_quite_another_length(apart, title, stands):
    track = ALBUM["tracks"][0]
    album = {**ALBUM, "tracks": [{**track, "title": title, "duration_seconds": track["duration_seconds"] + apart}]}

    checked = _decided(_answer(pages=[_page(tracks=_page()["tracks"][:1])]), album=album)

    assert (checked.verdict == "same", checked.slip is None) == (stands, stands)


def test_a_bonus_tracks_edition_is_a_source_too():
    six = {**LONGER, "tracks": [*LONGER["tracks"], {"id": 106, "title": "Winter Coda", "duration_seconds": 90, "disc_number": 1, "track_number": 6}]}
    files = [*_table(_page()["tracks"])["files"], _file(6, "bonus", title="Winter Coda", url=EDITION)]

    checked = _decided(_answer(files=files), album=six, seen=[EDITION])

    assert [source["url"] for source in checked.sources] == [PAGE, EDITION] and "Winter Coda" in checked.sources[1]["title"]
    assert EDITION in [page["url"] for page in checked.named_only]


def test_an_undecided_answer_keeps_its_reason_and_no_page_of_the_decision():
    left = undecided(_decided(), "The files changed.")

    assert (left.verdict, left.note, left.reason, left.pages) == ("not_sure", "The files changed.", "Titles and lengths agree.", ())
