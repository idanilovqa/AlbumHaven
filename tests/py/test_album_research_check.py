"""What proves an answer: a page's own text and the files' titles and lengths, never the provider's word."""
from __future__ import annotations

import pytest

from music_app.services import album_research_check
from music_app.services.album_page_match import match_page, match_titles, preference
from music_app.services.album_page_text import PageWords
from music_app.services.album_given_page import check_web_page
from music_app.services.album_research_check import (
    REFUSED, check_album, check_artist, check_discogs_release, check_given_page, check_tags, fits_schema, web_address, with_bonus_tracks)
from music_app.services.album_research_facts import about_the_work, written_date
from tests.py.album_research_fakes import reply

PAGE = "https://pages.example/amber-cedar"
RELEASE = "00000000-0000-4000-8000-0000000000c1"
OTHER_RELEASE = "00000000-0000-4000-8000-0000000000c2"
TITLES = ["Dawn Over Slate", "Harbor Lights", "Paper Lanterns", "The Long Field", "Quiet Engine"]
SECONDS = [200, 245, 187, 301, 154]
ALBUM = {"title": "Amber Cedar", "artist": "Amberline",
         "tracks": [{"id": 100 + n, "title": title, "duration_seconds": length, "disc_number": 1, "track_number": n}
                    for n, (title, length) in enumerate(zip(TITLES, SECONDS), 1)]}


def _clock(seconds):
    return f"{seconds // 60}:{seconds % 60:02}"


TEXT = "Amberline - Amber Cedar (1993)\nLabel: Slate Records\nMara Voss: vocals\n" + "\n".join(
    f"{n}. {title}   {_clock(length)}" for n, (title, length) in enumerate(zip(TITLES, SECONDS), 1))


def _page(**changes):
    return {"url": PAGE, "read_from": "page", "title": "Amber Cedar", "artist": "Amberline", "date": "1993", "label": "Slate Records", "catalogue_number": None,
            "lineup": [{"name": "Mara Voss", "role": "vocals", "written": "vocals"}], "credits": [],
            "tracks": [{"disc": None, "title": title, "length": _clock(length)} for title, length in zip(TITLES, SECONDS)], **changes}


def _answer(verdict="same", pages=None, **changes):
    listed = (pages[0] if pages else {} if pages is not None else _page())
    decision = {"album": {"title": listed.get("title") or "", "artist": listed.get("artist") or "", "year": 0, "url": listed.get("url") or ""},
                **_table(listed.get("tracks") or [])}
    return {**decision, "verdict": verdict, "reason": "Titles and lengths agree.", "pages": [_page()] if pages is None else pages,
            "musicbrainz_release": None, "discogs_release": None, "replacements": [], "sources": [], "release_name": "Amber Cedar, CD, 1993",
            "confidence": "high", "differences": [], "sources_disagree": False,
            "album_genres": [], "artist_genres": [], "facts": [], "song_lengths": [], "unread_pages": [], **changes}


def _table(tracks, files=None):
    """A provider's own table: file by file the tracks of the page, and those left without one."""
    files = len(tracks) if files is None else files
    empty = {"disc": 0, "number": 0, "title": "", "artist": "", "url": "", "first": 0, "last": 0}
    return {"files": [{**empty, "file": n, "kind": "track", "number": n, "title": track["title"]} for n, track in enumerate(tracks[:files], 1)],
            "missing": [{"disc": 0, "number": n} for n in range(files + 1, len(tracks) + 1)]}


def _compared(task, answer):
    """The answer as our own comparison alone judges it: the provider left an album without a match undecided. A question
    about a match has no table of files."""
    if not isinstance(answer, dict) or "verdict" not in answer:
        return answer
    if task != "album_search":
        return {name: part for name, part in answer.items() if name not in ("album", "files", "missing")}
    return {**answer, "verdict": "not_sure" if answer["verdict"] == "same" else answer["verdict"]}


def test_what_the_provider_makes_of_it_is_kept_apart_from_the_proof():
    checked = _check(_answer("not_sure", [], confidence="medium", differences=["Files 5 and 6 carry each other's titles.", " "]))

    assert (checked.verdict, checked.pages) == ("not_sure", ())
    assert checked.judgement == {"release": "Amber Cedar, CD, 1993", "confidence": "medium",
                                 "differences": ["Files 5 and 6 carry each other's titles."]}


def _release(mbid, *, lengths=SECONDS, title="Amber Cedar", fits=True):
    return lambda _url: {"mbid": mbid, "title": title, "artist": "Amberline", "year": 1993, "fits": fits, "tracks": [
        {"title": name, "length": length * 1000 if length else None} for name, length in zip(TITLES, lengths)]}


def _check(answer, *, text=TEXT, task="album_search", album=ALBUM, read_page=lambda _url: None, read_release=lambda _url: None, seen=(),
           genres=lambda _names: {}):
    return check_album(task, reply(_compared(task, answer), pages={PAGE: text} if text else {}, seen=seen), album,
                       read_page=read_page, read_release=read_release, genres=genres)


def test_a_page_with_the_albums_tracks_and_lengths_proves_it_and_is_shown_as_its_source():
    checked = _check(_answer())

    assert (checked.verdict, checked.note) == ("same", None)
    assert checked.sources == ({"url": PAGE, "site": "pages.example", "title": "Amber Cedar"},)
    (page,) = checked.pages
    assert page["proves_album"] and page["label"] == "Slate Records" and page["lineup"] == [{"name": "Mara Voss", "role": "vocals", "written": "vocals"}]


KNOWN = "https://amberline.bandcamp.com/album/amber-cedar"


@pytest.mark.parametrize("url", [KNOWN, PAGE])
def test_the_list_the_answer_copied_counts_on_every_site_and_only_when_the_page_writes_all_of_it(url):
    def check(tracks, text=TEXT + "\nbuy album"):
        checked = check_album("album_search", reply(_answer("not_sure", pages=[_page(url=url, tracks=tracks)]), pages={url: text}), ALBUM,
                              read_page=lambda _url: None, read_release=lambda _url: None)
        return checked.verdict, checked.tried[0]["problem"]

    full = _page()["tracks"]
    assert check(full) == ("same", None)
    assert check(full, text=TEXT + "\nBonus tracks\n6. Late Ferry 3:01\nbuy album") == ("same", None)
    assert check(full[1:]) == ("not_sure", "It lists 4 tracks; there are 5 files.")
    assert check([{**full[0], "title": "Down Over Slate"}, *full[1:]]) == ("not_sure", "The page does not write \u201cDown Over Slate\u201d.")
    assert check(full, text=TEXT.replace("4:05", "4:50")) == ("not_sure", "The page does not write the length 4:05 in this place.")


# Titles as a page writes them, and as an answer may copy them.
@pytest.mark.parametrize("written, copied, same", [
    ("Må Ødet", "Må Ødet", True), ("Må Ødet", "Ma Ødet", False), ("Må Ødet", "Må Odet", False), ("Тёмный лес", "Тёмный лес", True),
    ("Тёмный лес", "Темный лес", False), ("Тёмный лес", "Тёмный лев", False), ("夜明けの歌", "夜明けの歌", True), ("夜明けの歌", "夜明けの唄", False),
    ("ガラスの海", "カラスの海", False), ("ＡＢＣの歌", "ABCの歌", True), ("“Low” Tide", '"Low" Tide', True), ("Don’t Wait", "Don't Wait", True),
    ("\"Low Tide\" (Night Version)", "Low Tide (Night Version)", True), ("North — South", "North - South", True),
    ('[North Wind](https://wiki.example/North_(song) "North Wind (song)") (feat. Mara Voss)', "North Wind (feat. Mara Voss)", True), ("[**North** Wind](/song/1)", "North Wind", True), ("Song \\(Part 1\\)", "Song (Part 1)", True),
    ("Sunday", "Sun", False), ("Low Tide", "Low  tide", True), ("Low Tide", "Low Tides", False), ("Low Tide", "", False),
    ("Low Tide (Live)", "Low Tide", False), ("Low Tide [Demo Version]", "Low Tide", False), ("Low Tide (feat. Mara Voss)", "Low Tide", True),
    ("Low Tide (live)", "Low Tide (Live)", True), ("Don't", "Don", False), ("O'Hara", "Hara", False), ("'Low Tide'", "Low Tide", True)])
def test_a_title_counts_only_letter_for_letter(written, copied, same):
    problem = PageWords(f"The album\n1. {written} 3:20").refuses([{"title": copied, "length": "3:20"}])

    assert (problem is None) is same and (same or f"\u201c{' '.join(copied.split())}\u201d" in problem)


@pytest.mark.parametrize("written, copied, same", [
    ("3:20", "3:20", True), ("03:20", "3:20", True), ("1:02:15", "1:02:15", True), ("62:15", "1:02:15", True), ("3:20", "3:21", False),
    ("1:02:15", "2:15", False), ("3：20", "3:20", True), ("3:20", "about 3:20", False), ("3:20", "", True), ("none", "3:20", False)])
def test_a_length_counts_only_as_the_page_writes_it(written, copied, same):
    assert (PageWords(f"1. Low Tide {written}").refuses([{"title": "Low Tide", "length": copied}]) is None) is same


def test_titles_and_lengths_count_in_the_pages_order_however_it_is_laid_out():
    tracks = [{"title": "One", "length": "1:01"}, {"title": "Two", "length": "2:02"}]

    assert PageWords("One\nTwo\n1:01\n2:02").refuses(tracks) is None
    assert PageWords("1:01 One\n2:02 Two").refuses(tracks) is None
    assert PageWords("Two 2:02\nOne 1:01").refuses(tracks) == "The page writes \u201cTwo\u201d in another order."
    assert PageWords("One 2:02\nTwo 1:01").refuses(tracks) == "The page does not write the length 1:01 in this place."
    assert PageWords("One\nTwo\nPopular\n1:01\n9:09\n2:02").refuses(tracks) == "The page does not write the length 1:01 in this place."
    assert PageWords("Total 9:09\nOne 1:01 (1:00)\nTwo 2:02\nSee also 5:05").refuses(tracks) is None
    assert PageWords("One\nTwo\n2:02").refuses([{**tracks[0], "length": ""}, tracks[1]]) is None


def test_a_song_named_before_its_place_in_the_list_is_found_where_its_length_stands():
    """A page that names its songs in the heading, a comment and the words of another song, and a list with whole lyrics in it."""
    words = "\n".join(["Where the amber harbor lies", "Low Tide is calling", "Slate Wind over the water", "the solo at 1:23"] * 40)
    page = f"Low Tide (Deluxe Edition)\nLow Tide\nI love Slate Wind and Night Ferry!\n1.\nLow Tide\n04:51\nlyrics\n{words}\n2.\nSlate Wind\n10:04\n3.\nNight Ferry\n02:24\nbuy"
    tracks = [{"title": "Low Tide", "length": "04:51"}, {"title": "Slate Wind", "length": "10:04"}, {"title": "Night Ferry", "length": "02:24"}]

    assert PageWords(page).refuses(tracks) is None
    assert PageWords(page).refuses([{**tracks[0], "length": "04:15"}, *tracks[1:]]) == "The page does not write the length 04:15 in this place."
    assert PageWords(page).refuses([tracks[0], {**tracks[1], "length": "02:24"}, tracks[2]]) is not None, "another song's length"
    assert PageWords(page).refuses([tracks[1], tracks[0], tracks[2]]) is not None, "another order"


def test_a_list_the_providers_copy_of_a_page_does_not_write_is_looked_for_in_our_own_reading_of_it():
    asked = []

    def verdict(theirs, ours, url=PAGE):
        asked.clear()
        checked = check_album("album_search", reply(_answer("not_sure", pages=[_page(url=url)]), pages={url: theirs}), ALBUM,
                              read_page=lambda address: asked.append(address) or ours, read_release=lambda _url: None)
        return checked.verdict, checked.tried[0]["problem"], len(asked)

    moved = TEXT.replace("3:20", "")
    refused = "The page does not write the length 3:20 in this place."
    assert verdict(TEXT, None) == ("same", None, 0), "a copy that agrees is not read again"
    assert verdict(moved, TEXT) == ("same", None, 1)
    assert verdict(moved, None) == verdict(moved, moved) == ("not_sure", refused, 1)
    assert verdict(moved, TEXT, url="https://www.metal-archives.com/albums/Amberline/Amber_Cedar/7") == ("not_sure", refused, 0), "a site we do not read"


def test_the_parts_of_a_track_without_a_length_of_their_own_are_no_tracks():
    lines = TEXT.splitlines()
    text = "\n".join([*lines[:5], "2a. First Light", "2b. Second Light", *lines[5:]])
    tracks = _page()["tracks"]
    parts = [{"disc": None, "title": title, "length": ""} for title in ("First Light", "Second Light")]

    (page,) = _check(_answer(pages=[_page(tracks=[*tracks[:2], *parts, *tracks[2:]])]), text=text).pages
    assert page["proves_album"] and page["match_note"] is None and [track["title"] for track in page["tracks"]] == TITLES
    # A part the page does not write is refused like any title.
    assert not _check(_answer(pages=[_page(tracks=[*tracks[:2], *parts, *tracks[2:]])])).pages[0]["proves_album"]


ARCHIVE = "https://www.metal-archives.com/albums/amberline/amber_cedar/1"


def _found_in_search(seen=(ARCHIVE,), read_from="search_result", album=ALBUM, task="album_search", **changes):
    return check_album(task, reply(_compared(task, _answer(pages=[_page(url=ARCHIVE, read_from=read_from, **changes)])), seen=seen), album,
                       read_page=lambda _url: 1 / 0, read_release=lambda _url: None)


def test_a_list_from_a_search_result_may_call_its_release_an_ep():
    assert _found_in_search(title="Amber Cedar (EP)").pages[0]["proves_album"]
    assert not any(page["proves_album"] for page in _found_in_search(title="Amber Cedar (Live)").pages)


def test_a_list_from_a_search_result_confirms_the_album_when_all_of_it_fits_and_says_where_it_came_from():
    checked = _found_in_search()

    assert (checked.verdict, checked.note) == ("same", "The track list is from a search result of metal-archives.com, not from the page itself.")
    (page,) = checked.pages
    assert page["from_search"] and page["proves_album"] and (page["title"], page["artist"], page["year"]) == ("Amber Cedar", "Amberline", 1993)
    # What nobody can hold against the page's text is not kept as a fact.
    assert (page["label"], page["lineup"], page["credits"], checked.facts) == (None, [], [], ())


@pytest.mark.parametrize("changes", [
    {"tracks": _page()["tracks"][:4]}, {"tracks": _page()["tracks"][::-1]}, {"title": "Another"}, {"artist": "Someone"}, {"tracks": []},
    {"tracks": [{**track, "length": ""} for track in _page()["tracks"]]}, {"seen": ()},
    {"tracks": [*_page()["tracks"], {"disc": None, "title": "One more", "length": ""}]}, {"read_from": "page"},
    {"tracks": [{**_page()["tracks"][0], "title": "Loud Engine"}, *_page()["tracks"][1:]]},
    {"tracks": [{**_page()["tracks"][0], "title": "Dawn Over Slate (Live)"}, *_page()["tracks"][1:]]},
    {"tracks": [{**_page()["tracks"][0], "length": "9:59"}, *_page()["tracks"][1:]]}])
def test_a_list_from_a_search_result_that_differs_in_anything_confirms_nothing(changes):
    checked = _found_in_search(**changes)

    assert checked.verdict == "not_sure" and not any(page["proves_album"] or page["tracks"] for page in checked.pages)


def test_an_answer_keeps_no_character_the_database_refuses():
    checked = _check(_answer(reason="Titles\x00 agree\ud800."))

    assert checked.reason == "Titles agree."


@pytest.mark.parametrize("text", [
    "Amber Cedar by Amberline. " + " ".join(TITLES),  # no lengths
    TEXT.replace("4:05", "4:50"),  # another length than claimed
    "Amber Cedar\n" + "\n".join(_clock(length) for length in SECONDS) + "\n" + "\n".join(TITLES[:2]),
    "Amber Cedar",
])
def test_tracks_the_page_does_not_write_beside_their_lengths_prove_nothing(text):
    checked = _check(_answer(), text=text)

    assert checked.verdict == "not_sure"
    assert not any(page["proves_album"] for page in checked.pages)


def test_a_proven_pages_facts_are_kept_with_the_file_each_track_is():
    text = TEXT + "\nReleased 14 March 1993, SR-014.\nProduced by Ada Reed, track 2 mixed by Lee Moss."
    page = _page(date="1993-03-14", catalogue_number="SR-014", credits=[
        {"name": "Ada Reed", "role": "Produced", "written": "Produced", "track": None}, {"name": "Lee Moss", "role": "mixed", "written": "mixed", "track": 2}])

    facts = _check(_answer(pages=[page]), text=text).facts

    assert {(fact["field"], fact["value"], fact["role"], fact["track"], fact["confidence"]) for fact in facts if fact["field"] != "length"} == {
        ("date", "1993-03-14", None, None, "high"), ("label", "Slate Records", None, None, "high"),
        ("catalogue_number", "SR-014", None, None, "high"), ("person", "Mara Voss", "vocals", None, "high"),
        ("person", "Ada Reed", "producer", None, "high"), ("person", "Lee Moss", "mixing", 2, "high")}
    assert [(fact["disc"], fact["track"], fact["value"]) for fact in facts if fact["field"] == "length"] == [
        (1, n, str(length * 1000)) for n, length in enumerate(SECONDS, 1)]


REVIEW = "https://reviews.example/amber-cedar"
REVIEW_TEXT = ("Amber Cedar by Amberline. They taped the whole record in a disused lighthouse over one winter."
               " Прогрессивный рок with long organ parts.")


def _genre(name, url=REVIEW, written="", basis="judged"):
    return {"name": name, "written": written, "basis": basis, "url": url}


def _told(text=REVIEW_TEXT, album=ALBUM, **answer):
    checked = _check(_answer(**answer), text=None, seen=[PAGE, REVIEW], album=album, read_page={PAGE: TEXT, REVIEW: text}.get,
                     genres=lambda names: {name: name.lower() for name in names if name != "slatecore"})
    return [(fact["subject"], fact["field"], fact["value"], fact["confidence"], fact.get("basis")) for fact in checked.facts
            if fact["field"] in ("genre", "note")]


def test_a_genre_needs_a_page_about_it_and_a_stated_one_the_pages_own_word():
    assert _told(album_genres=[_genre("Progressive Rock", written="прогрессивный рок", basis="stated"),
                               _genre("jazz", written="jazz", basis="stated"), _genre("slatecore")],
                 artist_genres=[_genre("art rock"), _genre("folk", url="https://unseen.example/x")]) == [
        ("release", "genre", "progressive rock", "medium", "stated"), ("artist", "genre", "art rock", "low", "judged")]
    other_page = "A review of Winter Atlas by The Others, a progressive rock record."
    assert _told(other_page, album_genres=[_genre("progressive rock")], artist_genres=[_genre("progressive rock")]) == []


def test_a_genre_only_the_provider_saw_the_page_of_counts_as_judged():
    unread = "https://closed.example/amberline"
    checked = _check(_answer(artist_genres=[_genre("folk", url=unread, written="Folk", basis="stated"), _genre("jazz", url="https://never.example/a")]),
                     seen=[PAGE, unread], genres=lambda names: {name: name for name in names})
    assert [(fact["value"], fact["basis"], fact["confidence"], fact["written"], fact["url"]) for fact in checked.facts if fact["field"] == "genre"] == [
        ("folk", "judged", "low", "Folk", unread)]


@pytest.mark.parametrize("artist, text", [("Amberline & Vela North", "Vela North, Amberline - Amber Cedar. folk"),
                                          ("Эмберлайн", "Amberline, a duo. folk")])  # As the page that proves the album names it.
def test_a_page_about_the_artist_may_write_the_name_its_own_way(artist, text):
    assert _told(text, album={**ALBUM, "artist": artist}, artist_genres=[_genre("folk", written="folk", basis="stated")])[-1][-1] == "stated"


@pytest.mark.parametrize("artist, text", [("Y&T", "They don't play folk"), ("Mara and I", "I met Mara. folk"), ("И", "folk")])
def test_a_piece_of_a_name_names_nobody(artist, text):
    assert _told(text, album={**ALBUM, "artist": artist}, artist_genres=[_genre("folk", written="folk", basis="stated")]) == []


def test_a_name_that_is_one_letter_is_still_found():
    assert _told("И: folk", album={**ALBUM, "artist": "И"}, artist_genres=[_genre("folk", written="folk", basis="stated")])


def test_two_roles_without_a_name_of_their_own_keep_both_words():
    people = [{"name": "Lee Moss", "role": "kazoo", "written": word} for word in ("Kazoo", "Theremin")]
    facts = _check(_answer(pages=[_page(lineup=people)]), text=f"{TEXT}\nLee Moss: Kazoo, Theremin").facts
    assert [(fact["role"], fact["written"]) for fact in facts if fact["value"] == "Lee Moss"] == [("other", "Kazoo, Theremin")]


def test_a_role_has_one_name_with_the_pages_word_beside_it():
    people = [{"name": "Mara Voss", "role": "vocals, piano", "written": "вокал, фортепиано"}, {"name": "Ada Reed", "role": "Composers", "written": "Besteciler"},
              {"name": "Lee Moss", "role": "kazoo", "written": "Kazoo"}, {"name": "Ivo Hart", "role": "drums", "written": "never written"}]
    page = _check(_answer(pages=[_page(lineup=people)]), text=f"{TEXT}\nвокал, фортепиано. Ada Reed: Besteciler. Lee Moss: Kazoo. Ivo Hart").pages[0]
    assert [(person["name"], person["role"], person["written"]) for person in page["lineup"]] == [
        ("Mara Voss", "vocals", "вокал, фортепиано"), ("Mara Voss", "piano", "вокал, фортепиано"), ("Ada Reed", "composer", "Besteciler"),
        ("Lee Moss", "other", "Kazoo"), ("Ivo Hart", None, None)]


def test_a_turkish_page_names_its_writers_by_the_standard_roles():
    people = [{"name": "Ada Reed", "role": "Besteciler, Yazar", "written": "Besteciler, Yazar"}]
    page = _check(_answer(pages=[_page(lineup=people)]), text=f"{TEXT}\nAda Reed: Besteciler, Yazar").pages[0]
    assert [person["role"] for person in page["lineup"]] == ["composer", "songwriter"]


@pytest.mark.parametrize("address", ["https://www.deezer.com/tr/album/12", "https://deezer.com/album/12/?x=1", "http://www.deezer.com/pt-br/album/12"])
def test_a_deezer_page_has_one_address_in_english(address):
    assert web_address(address) == "https://www.deezer.com/en/album/12"


def test_a_refused_page_tells_nothing_and_a_failed_lookup_costs_only_the_genres():
    assert _told(album={**ALBUM, "rejected": [REVIEW]}, album_genres=[_genre("art rock")]) == []

    def failing(_names):
        raise RuntimeError("no database")

    checked = _check(_answer(album_genres=[_genre("art rock", url=PAGE)]), genres=failing)
    assert checked.verdict == "same" and checked.pages[0]["proves_album"] and checked.facts


def test_a_compilations_answer_tells_nothing_about_its_artist():
    assert _told("Amber Cedar, a sampler of art rock.", album={**ALBUM, "artist": "Various Artists"}, album_genres=[_genre("art rock")],
                 artist_genres=[_genre("art rock")]) == [("release", "genre", "art rock", "low", "judged")]


def test_what_is_told_is_a_summary_in_other_words_with_only_the_pages_numbers():
    def note(text, about="album"):
        return {"text": text, "url": REVIEW, "about": about}

    assert _told(facts=[note("It was recorded in an old lighthouse."), note("The band likes organs.", "artist"),
                        note("They taped the whole record in a disused lighthouse over one winter."), note("It sold 4000 copies.")]) == [
        ("release", "note", "It was recorded in an old lighthouse.", "low", None),
        ("artist", "note", "The band likes organs.", "low", None)]


@pytest.mark.parametrize("text", [
    "Besides the download, the album is sold on CD and on black, dark green and gold vinyl.",
    "The green and gold vinyl versions are each limited to 100 copies.",
    "The album can be pre-ordered as a bundle with a shirt.", "It is available on Bandcamp at a name-your-price rate.",
    "A cassette edition of 50 hand-numbered copies came out a year later.", "Only 300 copies were pressed.",
    "It was reissued on Small Hours with the catalogue number SH 014.", "The CD comes in a six-panel digipak.",
    "The CD's booklet carries the lyrics and an essay.", "The label spread the music over two LPs to keep the sound.",
    "The 2000 edition included four demo songs as bonuses.", "The vinyl edition was cut at half speed.",
    "Альбом продаётся на компакт-диске и на зелёном виниле.", "Золотой винил вышел ограниченным тиражом в 100 экземпляров.",
    "Кассета доступна по предзаказу в магазине группы.", "Das Album ist auf Vinyl und als Download erhältlich, limitiert auf 100 copies."])
def test_a_line_about_selling_or_pressing_the_album_is_no_trivia(text):
    assert not about_the_work(text)


@pytest.mark.parametrize("text", [
    "The idea for the album came to the singer while he was snowed in at a mountain hut.",
    "It was recorded live to tape in an old lighthouse over one winter.", "The drummer played the whole record on a kit built from oil drums.",
    "The title song is about the closing of the town's shipyard.", "It was the band's first album after their singer left in 1993.",
    "The album sold 4000 copies in its first week and reached number 3 in Norway.", "Critics called it the group's darkest record.",
    "The songs were written on a four-track cassette recorder in a kitchen.", "The bonus track is a reworking of a piece written years before the band existed.", "An interview says the bell was sampled from a CD of field recordings.",
    "Идея альбома пришла к автору во время гастролей по Сибири.", "Песни записаны за одну ночь в заброшенном доме культуры.",
    "Заглавная песня посвящена закрытию городской верфи.", "Das Album entstand nach dem Tod des Schlagzeugers in nur zwei Wochen."])
def test_a_line_about_the_album_as_music_is_trivia_in_any_language(text):
    assert about_the_work(text)


@pytest.mark.parametrize("text", [
    "This was Mara Voss's third solo album.", "It is the band's debut album.", "The album was released on 14 March 1993.",
    "It came out in 2019 on Small Hours.", "The record has nine tracks and runs for 42 minutes.", "It is a live album.",
    "The line-up is Mara Voss on guitar and Tomas Vale on drums.", "It follows the 2017 album Winter Atlas.", "This is their second EP. It has four songs.",
    "Это третий сольный альбом Мары Восс.", "Альбом вышел в 1993 году.", "На диске девять песен.", "В состав группы входят гитарист и барабанщик."])
def test_a_line_that_only_says_what_the_albums_page_shows_is_no_trivia(text):
    assert not about_the_work(text)


@pytest.mark.parametrize("text", [
    "Voss says she drew on many influences for this record, above all progressive rock and fellow instrumental guitarists.",
    "Although the music was composed with the guitar at its centre, Voss wanted listeners of any kind to be able to enjoy it.",
    "It was the first album recorded after the singer left.", "Their third album was written during a winter spent in a lighthouse.",
    "This is their second EP. Its songs are about the closing of the shipyard.", "The band calls it the angriest thing they ever made.",
    "Это первый альбом, записанный после ухода вокалиста.", "По словам автора, на музыку повлиял прогрессивный рок."])
def test_a_number_or_a_date_inside_a_story_stays_trivia(text):
    assert about_the_work(text)


def test_an_answers_shop_facts_are_dropped_and_an_album_with_only_those_has_none():
    def note(text):
        return {"text": text, "url": REVIEW, "about": "album"}

    shop = [note("Besides the download, it comes on CD and on gold vinyl."), note("The gold vinyl is limited to a few copies.")]
    assert _told(facts=shop) == []
    assert _told(facts=[*shop, note("It was recorded in an old lighthouse.")]) == [("release", "note", "It was recorded in an old lighthouse.", "low", None)]


@pytest.mark.parametrize("text, kept", [
    ("14 March 1993", "1993-03-14"), ("03/14/1993", "1993-03-14"), ("March 1993", "1993-03"), ("in 1993", "1993"),
    ("1993. 3:14 14:03", "1993"), ("19930314", None), ("Dawn 1993:45", "1993"), ("14 March 1993:45", "1993-03-14")])
def test_a_date_is_kept_as_far_as_the_page_writes_it(text, kept):
    assert written_date("1993-03-14", text) == kept


def test_a_page_that_only_names_the_album_gives_no_track_facts_and_another_albums_page_none():
    article = _page(tracks=[], credits=[{"name": "Mara Voss", "role": "", "written": "", "track": 2}])
    named = _check(_answer("not_sure", pages=[article])).facts
    other = _check(_answer("not_sure", pages=[article]), album={**ALBUM, "title": "Winter Atlas"}).facts

    assert {(fact["field"], fact["confidence"]) for fact in named} == {("date", "medium"), ("label", "medium"), ("person", "medium")}
    assert other == ()


@pytest.mark.parametrize("answer, unsettled", [
    (_answer(), False), (_answer(sources_disagree=True), True), (_answer("not_sure", pages=[]), True), (_answer(pages=[]), True)])
def test_not_sure_disagreeing_pages_and_a_failed_check_want_a_second_opinion(answer, unsettled):
    assert _check(answer).unsettled is unsettled


def test_a_page_of_another_album_is_not_this_one_however_sure_the_answer():
    other = {**ALBUM, "tracks": [{"title": f"Other {n}", "duration_seconds": 100 + n * 20} for n in range(5)]}

    assert _check(_answer(), album=other).verdict == "not_sure"


def test_an_address_the_provider_never_came_across_is_neither_read_nor_shown():
    asked = []
    checked = _check(_answer(sources=[{"url": "https://invented.example/x", "title": "Invented"}]), text=None,
                     read_page=lambda url: asked.append(url) or TEXT)

    assert (checked.verdict, checked.sources, asked) == ("not_sure", (), [])


def test_a_page_only_named_is_read_by_our_own_reader():
    checked = _check(_answer(), text=None, seen=[PAGE], read_page=lambda url: TEXT if url == PAGE else None)

    assert checked.verdict == "same"


def test_page_facts_the_page_does_not_write_are_dropped():
    (page,) = _check(_answer(pages=[_page(label="Invented Records", date="1971", lineup=[{"name": "Nobody Here", "role": "drums", "written": "drums"}])])).pages

    assert (page["label"], page["year"], page["lineup"]) == (None, None, [])


def test_a_musicbrainz_release_is_proposed_only_when_its_own_tracks_are_the_files():
    url = f"https://musicbrainz.org/release/{RELEASE}"
    proven = _check(_answer(pages=[], musicbrainz_release=url), read_release=_release(RELEASE))
    other = _check(_answer(pages=[], musicbrainz_release=url), read_release=_release(RELEASE, lengths=[90] * 5))
    no_lengths = _check(_answer(pages=[], musicbrainz_release=url), read_release=_release(RELEASE, lengths=[None] * 5))
    lengths_elsewhere = _check(_answer(musicbrainz_release=url), read_release=_release(RELEASE, lengths=[None] * 5))

    assert proven.release == {"mbid": RELEASE, "group": None, "title": "Amber Cedar (1993)"}
    assert (other.verdict, other.release) == ("not_sure", None)
    assert (no_lengths.verdict, no_lengths.note, no_lengths.lacks_lengths) == ("same", "The page gives no lengths.", True)
    assert not proven.lacks_lengths and not lengths_elsewhere.lacks_lengths
    assert lengths_elsewhere.release["mbid"] == RELEASE


def _asked(title="Amber Cedar", tracks=()):
    return {**ALBUM, "asked": {"mbid": RELEASE, "title": title, "tracks": tracks}}


def test_a_doubtful_match_is_confirmed_by_a_page_under_its_own_title_only():
    assert _check(_answer(), task="album_match", album=_asked()).verdict == "same"
    unlike = _check(_answer(), task="album_match", album=_asked("Winter Atlas"))
    assert unlike.verdict == "not_sure" and "does not name the matched release" in unlike.note


def test_a_wrong_match_needs_another_proven_release():
    url = f"https://musicbrainz.org/release/{OTHER_RELEASE}"
    corrected = _check(_answer("not_same", musicbrainz_release=url), task="album_match", album=_asked(),
                       read_release=_release(OTHER_RELEASE))
    unproven = _check(_answer("not_same", pages=[]), task="album_match", album=_asked())
    own_title = _check(_answer("not_same"), task="album_match", album=_asked())

    assert (corrected.verdict, corrected.release["mbid"]) == ("not_same", OTHER_RELEASE)
    assert (unproven.verdict, unproven.release) == ("not_sure", None)
    assert own_title.verdict == "not_sure"


@pytest.mark.parametrize("discs, wrong", [((4,), True), ((4, 3), True), ((5,), False), ((5, 9), False), ((3, 2), False)])
def test_a_match_is_wrong_when_an_exact_page_shows_an_edition_of_another_count(discs, wrong):
    tracks = [{"title": "Dawn Over Slate", "disc_number": disc} for disc, count in enumerate(discs, 1) for _ in range(count)]
    said_wrong, said_right = (_check(_answer(verdict), task="album_match", album=_asked(tracks=tracks)) for verdict in ("not_same", "same"))

    assert (said_wrong.verdict, said_right.verdict) == (("not_same", "not_sure") if wrong else ("not_sure", "same"))
    if wrong:
        assert said_wrong.note == said_right.note == f"The matched release has {sum(discs)} tracks; there are 5 files."
        assert not said_wrong.unsettled and said_wrong.release is None


def test_another_count_proves_nothing_without_an_exact_page():
    checked = _check(_answer("not_same", pages=[_page(tracks=[])]), task="album_match", album=_asked(tracks=[{"title": "Dawn Over Slate"}]))

    assert checked.verdict == "not_sure"


NAMES = ["Dawn Over Slate", "Harbor Lights", "Paper Lanterns", "Long Field I: Seed", "Long Field II: Rain", "Long Field III: Ash"]
LENGTHS = [200, 245, 187, 301, 154, 412]
SUITE = {**ALBUM, "tracks": [{"title": title, "duration_seconds": length, "disc_number": 1, "track_number": n}
                             for n, (title, length) in enumerate(zip(NAMES, LENGTHS), 1)]}


@pytest.mark.parametrize("titles, lengths, page, note", [
    ([*NAMES[:3], "Long Field I", "II. Harvest", "III. Snow"], LENGTHS, {}, "3 track titles differ; every length agrees."),
    ([*NAMES[:3], "Long Field I", "II. Harvest", "III. Snow"], [*LENGTHS[:5], 414], {}, None),  # One is two seconds longer.
    ([*NAMES[:3], "Long Field I", "II. Harvest", "III. Snow"], [*LENGTHS[:4], 412, 154], {}, None),  # Two are swapped.
    ([*NAMES[:3], "Long Field I", "II. Harvest", "III. Snow"], LENGTHS, {"title": "Amber Cedar Live"}, None),
    ([*NAMES[:3], "Long Field I", "II. Harvest", "III. Snow"], LENGTHS, {"artist": "Another Band"}, None),
    ([NAMES[0], "Aa", "Bb", "Cc", "Dd", "Ee"], LENGTHS, {}, None)])  # Hardly a title agrees.
def test_titles_that_differ_in_part_need_every_length_in_its_place_under_the_albums_own_name(titles, lengths, page, note):
    tracks = [{"title": title, "length": length * 1000, "disc": 1} for title, length in zip(titles, lengths)]
    match = match_page(SUITE, tracks, page.get("title", "Amber Cedar"), page.get("artist", "Amberline"))

    assert (match and (match.kind, match.note)) == (note and ("exact", note))


def test_equal_lengths_say_nothing_of_the_order():
    album = {**SUITE, "tracks": [{**track, "duration_seconds": 180} for track in SUITE["tracks"]]}
    tracks = [{"title": title, "length": 180_000, "disc": 1} for title in [*NAMES[:3], "Aa", "Bb", "Cc"]]

    assert match_page(album, tracks, "Amber Cedar", "Amberline") is None


def test_a_doubtful_match_is_confirmed_by_lengths_and_says_which_titles_differ():
    titles = [*NAMES[:3], "Long Field I", "II. Harvest", "III. Snow"]
    text = "Amberline - Amber Cedar\n" + "\n".join(f"{title} {_clock(length)}" for title, length in zip(titles, LENGTHS))
    page = _page(date=None, label=None, lineup=[], tracks=[{"disc": None, "title": title, "length": _clock(length)}
                                                           for title, length in zip(titles, LENGTHS)])
    checked = _check(_answer(pages=[page]), text=text, task="album_match", album={**SUITE, "asked": {"mbid": RELEASE, "title": "Amber Cedar"}})

    assert (checked.verdict, checked.note) == ("same", "3 track titles differ; every length agrees.")


def test_nothing_found_suggests_only_replacements_whose_page_has_the_songs():
    listed, review = "https://pages.example/best-of", "https://pages.example/review"
    replacements = [{"title": "Best Of", "artist": "Amberline", "year": 1999, "reason": "Same recordings.", "url": listed},
                    {"title": "Amber Cedar", "artist": "Amberline", "year": 1993, "reason": "The same title.", "url": review},
                    {"title": "Invented", "artist": "Amberline", "year": 1, "reason": "", "url": "https://invented.example/"}]
    songs = [{"title": title, "length": _clock(length), "url": listed} for title, length in zip(TITLES[:3], SECONDS)]
    checked = _check(_answer("not_found", pages=[], replacements=replacements, song_lengths=songs), text=None, seen=[listed, review])

    assert checked.verdict == "not_found"
    assert [item["title"] for item in checked.replacements] == ["Best Of"]
    assert _check(_answer("not_found")).verdict == "same"  # its own page shows the album


@pytest.mark.parametrize("answer", [
    None, {}, {**_answer(), "extra": 1}, {**_answer(), "verdict": "certain"}, {**_answer(), "pages": "none"},
    {**_answer(), "pages": [{**_page(), "date": 1993}]}, {**_answer(), "reason": None}])
def test_an_answer_of_another_shape_is_no_answer(answer):
    assert _check(answer) is None


def test_a_boolean_is_no_integer():
    assert not fits_schema(True, {"type": ["integer", "null"]})


def _album(*numbers, **changes):
    return {**ALBUM, "tracks": [ALBUM["tracks"][number - 1] for number in numbers], **changes}


@pytest.mark.parametrize("verdict", ["same", "not_sure", "not_found"])
@pytest.mark.parametrize("numbers, kind, note", [
    ((1, 2, 3, 4), "longer", "The page lists 1 more track."), ((1, 3, 5), "missing", "2 tracks of 5 missing.")])
def test_an_album_that_lacks_tracks_is_matched_whatever_the_provider_makes_of_it(verdict, numbers, kind, note):
    checked = _check(_answer(verdict), album=_album(*numbers))
    page = checked.pages[0]
    assert (checked.verdict, checked.note, page["match_kind"], page["match_note"]) == ("same", note, kind, note)
    assert page["file_count"] == len(numbers) and list(page["places"].values()) == [(1, number) for number in numbers]


def test_every_address_an_unproven_answer_names_is_kept():
    named = _answer("same", [_page(), {**_page(), "url": "https://shut.example/a"}], discogs_release="https://www.discogs.com/release/12",
                    musicbrainz_release=f"https://musicbrainz.org/release/{RELEASE}", sources=[{"url": "https://other.example/b", "title": "Other"}])
    checked = _check(named, text="Amberline - Amber Cedar", seen=("https://other.example/b",))

    assert checked.verdict == "not_sure"
    assert {page["url"] for page in checked.tried} | {source["url"] for source in checked.sources} == {
        PAGE, "https://shut.example/a", "https://www.discogs.com/release/12", f"https://musicbrainz.org/release/{RELEASE}", "https://other.example/b"}


def test_a_discogs_release_has_one_address():
    assert {web_address(f"https://{address}") for address in (
        "www.discogs.com/release/12", "discogs.com/release/12-Amberline-Amber-Cedar", "www.discogs.com/de/release/12-X?a=1#b")} == {
        "https://www.discogs.com/release/12"}
    assert web_address("https://www.discogs.com/Amberline-Amber-Cedar/release/12") == "https://www.discogs.com/release/12"
    assert web_address("https://www.discogs.com/master/12-X") == "https://www.discogs.com/master/12-X"


def _files(*tracks):
    return {"title": "Amber Cedar", "artist": "Amberline", "tracks": [
        {"title": title, "duration_seconds": length, "disc_number": disc, "track_number": number} for disc, number, title, length in tracks]}


def _listed(*tracks):
    return [{"disc": 1, "title": title, "length": length * 1000} for title, length in tracks]


@pytest.mark.parametrize("files, listed, kind", [
    # Two discs a page numbers straight through.
    (_files((1, 1, "Dawn", 200), (1, 2, "Harbor", 245), (2, 1, "Field", 301)),
     _listed(("Dawn", 200), ("Harbor", 245), ("Paper", 187), ("Field", 301)), "missing"),
    (_files((1, 1, "Dawn", 200), (2, 1, "Harbor", 245), (2, 2, "Paper", 187)),
     _listed(("Harbor", 245), ("Dawn", 200), ("Paper", 187), ("Field", 301)), None),
    # The title track alone is on the single too.
    (_files((1, 1, "Amber Cedar", 200)), _listed(("Amber Cedar", 200), ("Harbor", 245)), None),
    (_files((1, 1, "Harbor", 245)), _listed(("Harbor", 245), ("Amber Cedar", 200)), "longer"),
    # A file for a side; but files that are mostly single tracks of other names are another album.
    (_files((1, 1, "Side 1", 445), (1, 2, "Side 2", 1200)), _listed(("Dawn", 200), ("Harbor", 245), ("Field", 1200)), "joined"),
    (_files((1, 1, "Red", 200), (1, 2, "Blue", 210), (1, 3, "Green", 440)),
     _listed(("Alpha", 200), ("Beta", 210), ("Gamma", 220), ("Delta", 220)), None)])
def test_the_differences_a_page_may_have(files, listed, kind):
    found = match_page(files, listed, "Amber Cedar", "Amberline")
    assert (found and found.kind) == kind


def test_a_page_that_names_the_suite_before_each_part_still_shows_which_track_is_missing():
    album = _album(1, 2, 3, 4)
    listed = [{"disc": 1, "title": f"{'Rise' if n < 3 else 'Fall'}: {title}", "length": seconds * 1000}
              for n, (title, seconds) in enumerate(zip(TITLES, SECONDS), 1)]

    match = match_page(album, listed, "Amber Cedar", "Amberline")

    assert (match.kind, match.difference, len(match.places)) == ("longer", 1, 4) and "suite's name" in match.note
    listed[1]["length"] += 60_000
    assert match_page(album, listed, "Amber Cedar", "Amberline") is None


def test_that_a_release_is_a_single_is_no_part_of_its_title():
    listed = [{"disc": 1, "title": TITLES[0], "length": SECONDS[0] * 1000}]

    assert match_page({**_album(1), "title": "Dawn (Single)"}, listed, "Dawn", "Amberline").kind == "exact"
    page = check_given_page(PAGE, "Amberline\nDawn\nTrack listing\n1. Dawn Over Slate (3:20)\nReviews", {**_album(1), "title": "Dawn (Single)"})
    assert (page["title"], page["proves_album"]) == ("Dawn", True)
    assert match_page({**_album(1), "title": "Dawn (Acoustic Sessions)"}, listed, "Dawn", "Amberline") is None


@pytest.mark.parametrize("apart, title, artist, fits", [
    (6, TITLES[0], "Amberline", True), (-15, TITLES[0], "Amberline", True), (16, TITLES[0], "Amberline", False), (-30, TITLES[0], "Amberline", False),
    (6, "Winter Coda", "Amberline", False), (6, f"{TITLES[0]} (Live)", "Amberline", False), (6, TITLES[0], "Other", False)])
def test_a_single_song_may_be_some_seconds_apart_under_its_own_title_and_never_half_a_minute(apart, title, artist, fits):
    match = match_page({**_album(1), "title": "Dawn"}, [{"disc": 1, "title": title, "length": (SECONDS[0] + apart) * 1000}], "Dawn", artist)

    assert (match is not None) is fits
    if match:
        assert match.kind == "exact" and f"{abs(apart)} seconds {'shorter' if apart > 0 else 'longer'}" in match.note


def test_the_page_with_exactly_these_tracks_goes_before_a_longer_one():
    short = "https://pages.example/amber-short"
    pages = [_page(date="1990"), _page(url=short, tracks=_page()["tracks"][:4])]
    checked = check_album("album_search", reply(_answer("not_sure", pages=pages), pages={PAGE: TEXT + " 1990", short: TEXT}), _album(1, 2, 3, 4),
                          read_page=lambda _url: None, read_release=lambda _url: None)
    assert (checked.sources[0]["url"], checked.note) == (short, "An edition on pages.example has 1 more: Quiet Engine.")
    assert not any(page.get("file_pairs") for page in checked.pages)  # The numbers are the same there.


@pytest.mark.parametrize("verdict", ["not_sure", "same"])
def test_a_longer_edition_offers_its_numbers_beside_the_page_that_has_exactly_the_files(verdict):
    short, listed = "https://pages.example/amber-short", _page()["tracks"]
    album = _album(2, 3, 4, 5)
    album = {**album, "tracks": [{**track, "id": 100 + n, "track_number": n} for n, track in enumerate(album["tracks"], 1)]}
    checked = check_album("album_search", reply(_answer(verdict, pages=[_page(url=short, tracks=listed[1:]), _page()]), pages={PAGE: TEXT, short: TEXT}),
                          album, read_page=lambda _url: None, read_release=lambda _url: None)
    longer = next(page for page in checked.pages if page["url"] == PAGE)

    assert (checked.sources[0]["url"], checked.note) == (short, "An edition on pages.example has 1 more: Dawn Over Slate.")
    assert [(pair["local_track_id"], pair["number"]) for pair in longer["file_pairs"]] == [(101, 2), (102, 3), (103, 4), (104, 5)]
    assert (longer["decided_by"], longer["pairs_wait"]) == ("app", True)


def test_of_pages_that_fit_equally_well_the_artists_own_counts():
    page = {"match_kind": "exact", "difference": 0, "match_note": None, "year": 1990}
    own = {**page, "year": 2001, "artists_own": True}

    assert sorted([page, own, {**own, "difference": 1}], key=preference)[:2] == [own, page]


def test_a_doubtful_match_and_extra_tracks_are_settled_only_by_a_page_that_answers_their_question():
    match = {"mbid": OTHER_RELEASE, "title": "Amber Cedar", "artist": "Amberline"}
    assert _check(_answer(), task="album_match", album=_album(1, 2, 3, 4, asked=match)).verdict == "not_sure"
    more = {**ALBUM, "tracks": [*ALBUM["tracks"], {"title": "Hidden Reel", "duration_seconds": 99, "disc_number": 1, "track_number": 6}]}
    assert _check(_answer(), album=more).pages[0]["match_kind"] == "extra"
    assert _check(_answer(), task="extra_tracks", album=more).verdict == "not_sure"


def test_a_page_the_owner_refused_is_not_read_again():
    checked = _check(_answer(), album={**ALBUM, "rejected": [PAGE]}, read_page=lambda _url: 1 / 0)
    assert (checked.verdict, checked.pages, checked.tried[0]["problem"]) == ("not_sure", (), REFUSED)


def _discogs(**changes):
    return {"release_id": 77, "title": "Amber Cedar", "artists": [{"name": "Amberline"}], "released": "1993-05-00", "tracks": [
        {"position": str(n), "title": title, "length": length * 1000} for n, (title, length) in enumerate(zip(TITLES, SECONDS), 1)], **changes}


@pytest.mark.parametrize("changes, kind, note", [
    ({}, "exact", None), ({"tracks": [{**track, "length": None} for track in _discogs()["tracks"]]}, "exact", "The page gives no lengths."),
    ({"tracks": [{**track, "length": None} for track in reversed(_discogs()["tracks"])]}, None, "It gives no track lengths."),
    ({"tracks": _discogs()["tracks"][:4]}, "extra", "1 file is not on the page."),
    ({"tracks": _discogs()["tracks"][:4], "artists": [{"name": "Someone"}]}, None, "It lists 4 tracks; there are 5 files."),
    ({"tracks": []}, None, "It lists no tracks.")])
def test_the_release_discogs_has_is_compared_by_the_same_rules_and_asks_nobody(changes, kind, note):
    page = check_discogs_release(ALBUM, _discogs(**changes))
    assert (page["url"], page["match_kind"], page["match_note"], page["year"]) == ("https://www.discogs.com/release/77", kind, note, 1993)


NAMED = {"artist": "Søren Ø", "title": "Amber Ærø", "tracks": _files((1, 1, "Flekkerøy", 100), (1, 2, "Low Tide", 200))["tracks"]}


@pytest.mark.parametrize("titles, title, artist, same", [
    (("Flekkeroy", "Low Tide"), "Amber Aero", "Soren O", True), (("Low Tide", "Flekkeroy"), "Amber Aero", "Soren O", False),
    (("Flekkeroy", "Low Tide (live)"), "Amber Aero", "Soren O", False), (("Flekkeroy", "Low Tide"), "Amber Aero (Live)", "Soren O", False),
    (("Flekkeroy", "Low Tide"), "Amber Aero", "Soren Berg", False), (("Flekkeroy", "Low Tide"), "Another", "Soren O", False),
    (("Flekkeroy", "High Tide"), "Amber Aero", "Soren O", False), (("Flekkeroy", "Low Tide", "Coda"), "Amber Aero", "Soren O", False)])
def test_a_release_without_lengths_is_the_album_only_by_every_name_in_its_place(titles, title, artist, same):
    tracks = [{"disc": 1, "title": name, "length": None} for name in titles]

    assert (match_titles(NAMED, tracks, title, artist) is not None) == same
    assert match_titles(NAMED, [{**tracks[0], "length": 100_000}, *tracks[1:]], title, artist) is None
    assert match_titles({**NAMED, "tracks": NAMED["tracks"][:1]}, tracks[:1], title, artist) is None, "a lone title says nothing"


def test_every_page_an_answer_names_is_kept_with_why_it_shows_nothing_but_no_refused_one():
    blog, shop, refused = "https://blog.example/amber", "https://shop.example/amber", "https://no.example/amber"
    checked = check_album("album_search", reply(_answer("not_sure", pages=[_page(url=url) for url in (PAGE, blog, refused)], sources=[
        {"url": shop, "title": "Shop"}]), pages={PAGE: TEXT}, seen=[PAGE, blog, shop, refused]), {**ALBUM, "rejected": [refused]},
        read_page=lambda _url: None, read_release=lambda _url: None)

    assert [page["url"] for page in checked.pages] == [PAGE]
    assert {page["url"]: page["match_note"] for page in checked.named_only} == {blog: "The page could not be read.", shop: "Named as a source."}


SIDES = _files((1, 1, "Slate Suite", 634), (1, 2, "Field Suite", 455))


def _headed(*sections, **changes):
    return _discogs(**{"title": "Amber Cedar", "tracks": [
        {"disc": 1, "title": title, "length": length * 1000 if length else None, "section": section}
        for section, title, length in zip(sections, TITLES, SECONDS)], **changes})


@pytest.mark.parametrize("release, kind", [
    # The artist may be written another way: the headings are the files' own titles.
    (_headed(*["Slate Suite"] * 3, *["Field Suite"] * 2, artists=[{"name": "Amber Line Trio"}]), "joined"),
    (_headed(*["Slate Suite"] * 3, *["Other Suite"] * 2, artists=[{"name": "Amber Line Trio"}]), None),
    (_headed(*["Slate Suite"] * 2, *["Field Suite"] * 3, artists=[{"name": "Amber Line Trio"}]), None),
    (_headed(*["Slate Suite"] * 3, *["Field Suite"] * 2, title="Low Water"), None)])
def test_files_that_are_a_releases_headings_are_joined_from_the_tracks_under_them(release, kind):
    # The first three tracks are 632 seconds and the other two 455, against files of 634 and 455.
    page = check_discogs_release(SIDES, release)
    assert page["match_kind"] == kind
    if kind:
        assert page["match_note"] == "5 tracks in 2 files." and [cut["start"] for cut in page["cuts"]] == [0, 200_000, 445_000, 0, 301_000]


# The page's last two tracks as files of their own, before two that hold a run each; the tags name another album.
MIXED = {**_files((1, 1, "Quiet Engine", 154), (1, 2, "The Long Field", 300), (1, 3, "Amber Track 1-2", 440), (1, 4, "Amber Track 3-5", 600)),
         "title": "Low Water"}
MIXED_PAGE = _listed(("Dawn", 200), ("Harbor", 245), ("Lanterns", 187), ("Reel", 210), ("Low Air", 208), ("The Long Field", 301), ("Quiet Engine", 154))


def _retitled(place, title):
    return {**MIXED, "tracks": [{**file, "title": title} if index == place else file for index, file in enumerate(MIXED["tracks"])]}


@pytest.mark.parametrize("artist", ["Amberline", "Slate Trio"])
def test_files_that_tell_their_tracks_prove_a_page_of_another_album_title(artist):
    match = match_page(MIXED, MIXED_PAGE, "Music of the Field", artist)

    assert (match.kind, match.places) == ("joined", {0: 2, 1: 2, 2: 3, 3: 3, 4: 3, 5: 1, 6: 0})
    assert match.note == "7 tracks in 4 files. The page's album title or artist is not the files'."
    assert [(cut["number"], cut["start"]) for cut in match.cuts] == [
        (3, 0), (3, 200_000), (4, 0), (4, 187_000), (4, 397_000), (2, 0), (1, 0)]


@pytest.mark.parametrize("album, listed", [
    (_retitled(0, "Another Song"), MIXED_PAGE),  # One file no longer tells its track.
    (_retitled(2, "Amber Side One"), MIXED_PAGE),
    (_retitled(2, "Amber Track 1-3"), MIXED_PAGE),  # A range that is not as long as the file.
    (MIXED, [*MIXED_PAGE, *_listed(("Hidden Reel", 90))]),  # A track in no file.
    ({**MIXED, "tracks": MIXED["tracks"][:3]}, MIXED_PAGE)])
def test_another_album_title_needs_every_file_and_every_track_accounted_for(album, listed):
    assert match_page(album, listed, "Music of the Field", "Amberline") is None


def test_files_in_another_order_fill_a_page_of_their_own_album_in_one_way_only():
    sides = _files((1, 1, "Side B", 605), (1, 2, "Side A", 445))
    listed = MIXED_PAGE[:5]
    assert match_page(sides, listed, "Amber Cedar", "Amberline").places == {0: 1, 1: 1, 2: 0, 3: 0, 4: 0}
    assert match_page(sides, listed, "Low Water", "Amberline") is None  # Lengths alone do not outweigh the title.
    # Three sides as long as each other could stand anywhere, the last being of another length first in the files.
    alike = _listed(*[("Reel", 100), ("Air", 200)] * 3, ("Field", 90), ("Dawn", 90))
    assert match_page(_files((1, 1, "D", 180), (1, 2, "A", 300), (1, 3, "B", 300), (1, 4, "C", 300)), alike, "Amber Cedar", "Amberline") is None


def test_a_japanese_name_is_the_files_own_as_it_is_read():
    pytest.importorskip("cutlet")
    album = {**_files((1, 1, "Akai Kaze", 191), (1, 2, "Yoake", 230), (1, 3, "Akai Kaze (Karaoke)", 190), (1, 4, "Yoake (Karaoke)", 227)),
             "title": "Aoi Toudai ~Live~", "artist": "Toukyou Tetsudou"}
    release = _discogs(title="青い灯台 〜Live〜", artists=[{"name": "東京鉄道"}], tracks=[
        {"disc": 1, "title": title, "length": None} for title in ("赤い風", "夜明け")])

    page = check_discogs_release(album, release)

    assert (page["match_kind"], page["names_album"], page["artist"]) == ("exact", True, "東京鉄道")
    assert not check_discogs_release(album, {**release, "artists": [{"name": "大阪鉄道"}]})["proves_album"]
    assert not check_discogs_release({**album, "artist": "Toukyou Tetsudo Band"}, release)["proves_album"]


CROSSED = [("Dawn", 200), ("Harbor", 245), ("Lanterns", 187), ("Reel", 210)]


@pytest.mark.parametrize("lengths, proven", [
    ((200, 245, 212, 185), True), ((200, 245, 210, 214), False), ((200, 245, 197, 200), False),
    ((200, 260, 210, 187), False), ((245, 200, 210, 187), False)])
def test_two_files_with_each_others_length_are_the_albums_tracks_under_exchanged_titles(lengths, proven):
    files = _files(*((1, number, title, length) for number, ((title, _own), length) in enumerate(zip(CROSSED, lengths), 1)))
    match = match_page(files, _listed(*CROSSED), "Amber Cedar", "Amberline")
    assert (match and (match.kind, match.places, match.note)) == ((
        "exact", {0: 0, 1: 1, 2: 3, 3: 2}, "\u201cLanterns\u201d and \u201cReel\u201d have each other's length; their titles are probably exchanged.")
        if proven else None)


def test_lengths_too_near_to_tell_a_mix_up_and_a_short_list_prove_nothing():
    near = [("Dawn", 200), ("Harbor", 245), ("Lanterns", 187), ("Reel", 197)]
    files = _files((1, 1, "Dawn", 200), (1, 2, "Harbor", 245), (1, 3, "Lanterns", 197), (1, 4, "Reel", 187))
    assert match_page(files, _listed(*near), "Amber Cedar", "Amberline") is None
    three = {**files, "tracks": [{**file, "duration_seconds": length} for file, length in zip(files["tracks"][1:], (245, 210, 187))]}
    assert match_page(three, _listed(*CROSSED[1:]), "Amber Cedar", "Amberline") is None


BONUS = _files((1, 5, "Low Air", 208), (1, 6, "The Long Field", 300), (1, 7, "Quiet Engine", 154))


@pytest.mark.parametrize("title, changes, discs, proven", [
    ("Amber Cedar (Shop 3 Track Exclusive)", {}, 1, True), ("Amber Cedar", {}, 1, True), ("Amber Cedar - Disc 3", {}, 2, True),
    ("Low Water", {}, 1, False), ("Amber Cedars", {}, 1, False), ("Amber Cedar (Shop)", {"artist": "Another"}, 1, False),
    ("Amber Cedar (Shop)", {"tracks": BONUS["tracks"][:2]}, 1, False),
    ("Amber Cedar (Shop)", {"tracks": [{**file, "track_number": file["track_number"] - 1} for file in BONUS["tracks"]]}, 1, False)])
def test_a_run_of_a_longer_releases_tracks_is_that_album_with_tracks_missing(title, changes, discs, proven):
    listed = [*_listed(*[("Other", 100)] * 4), *({**track, "disc": 2} for track in MIXED_PAGE)] if discs == 2 else MIXED_PAGE
    match = match_page({**BONUS, "title": title, **changes}, listed, "Amber Cedar", "Amberline")
    more = len(listed) - 3
    assert (match and (match.kind, match.difference, match.note)) == (("missing", more, f"{more} tracks of {len(listed)} missing.") if proven else None)


def _in_doubt(**changes):
    return {"mbid": RELEASE, "title": "Amber Cedar", "artist": "Amberline", "tracks": [], **changes}


def _release_of(tracks, mbid):
    return {"mbid": mbid, "title": "Amber Cedar", "artist": "Amberline", "year": 1993, "fits": False, "tracks": tracks}


@pytest.mark.parametrize("tracks", [BONUS["tracks"], [
    {"title": track["title"], "duration_seconds": track["length"] / 1000, "disc_number": 1, "track_number": number}
    for number, track in enumerate(MIXED_PAGE[:5], 1)]])
def test_files_with_tracks_missing_confirm_the_matched_release_and_name_no_other(tracks):
    def check(mbid, verdict):
        address = f"https://musicbrainz.org/release/{mbid}"
        return _check(_answer(verdict, [], musicbrainz_release=address), task="album_match", read_release=lambda _url: _release_of(MIXED_PAGE, mbid),
                      album={**BONUS, "tracks": tracks, "asked": _in_doubt()})
    confirmed = check(RELEASE, "same")
    assert (confirmed.verdict, confirmed.release) == ("same", None) and confirmed.note
    for verdict in ("same", "not_same"):
        assert (check(OTHER_RELEASE, verdict).verdict, check(OTHER_RELEASE, verdict).release) == ("not_sure", None)


def test_a_file_that_is_not_on_the_matched_release_is_named_as_the_reason():
    tracks = [{"title": track["title"], "length": track["length"], "disc_number": 1} for track in MIXED_PAGE if track["title"] != "Low Air"]
    files = _files(*((1, number, track["title"], track["length"] / 1000) for number, track in enumerate(MIXED_PAGE, 1)))
    checked = _check(_answer("not_same", []), task="album_match", album={**files, "asked": _in_doubt(tracks=tracks)})
    assert (checked.verdict, checked.note) == (
        "not_sure", "Not fully matched: 6 of 7 files are the matched release's tracks. Not on it: Low Air.")


def test_one_page_that_cannot_be_compared_does_not_cost_the_others(monkeypatch):
    real = album_research_check._checked_page

    def odd(raw, *args, **options):
        if raw["title"] == "Odd":
            raise ValueError("odd")
        return real(raw, *args, **options)
    monkeypatch.setattr(album_research_check, "_checked_page", odd)
    checked = check_album("album_search", reply(_answer(pages=[_page(url=KNOWN, title="Odd"), _page()]), pages={KNOWN: TEXT, PAGE: TEXT}), ALBUM,
                          read_page=lambda _url: None, read_release=lambda _url: None)
    assert checked.verdict == "same" and {page["url"] for page in checked.tried} == {KNOWN, PAGE}


@pytest.mark.parametrize("value", ["\ud800", "9" * 5000, "https://[odd", "1993:45", "99999999999:59", "(", "\\"])
def test_odd_values_in_an_answer_and_on_its_page_raise_nothing(value):
    odd = _page(date=value, label=value, title=value, lineup=[{"name": value, "role": value, "written": value}],
                tracks=[{"disc": 10 ** 18, "title": value, "length": value}])
    checked = _check(_answer(pages=[_page(), odd, _page(url=value)], discogs_release=f"https://www.discogs.com/release/{value}",
                             musicbrainz_release=value, sources=[{"url": value, "title": value}], release_name=value), text=f"{TEXT}\n{value} 1993 {value}",
                     seen=(value,))
    assert checked.verdict == "same"


SONGS = [("Dawn", 200), ("Harbor", 245), ("Lanterns", 187), ("Reel", 210), ("Low Air", 208)]


def _longer(*more, songs=SONGS, **changes):
    return {**_files(*((1, number, title, length + extra) for number, ((title, length), extra) in enumerate(zip(songs, more), 1))), **changes}


@pytest.mark.parametrize("album, title, artist, proven", [
    (_longer(4, 13, 6, 9, 15), "Songs of the Bay", "Amberline", True),
    (_longer(4, 13, 6, 9, -2), "Amber Cedar", "Amberline", True),
    (_longer(4, 13, 6, 9, -5), "Amber Cedar", "Amberline", False),
    (_longer(4, 20, 6, 9, 8), "Amber Cedar", "Amberline", False),
    (_longer(4, 13, 6, 9), "Amber Cedar", "Amberline", False),
    (_longer(4, 13, 6, 9, 8), "Amber Cedar (Live)", "Amberline", False),
    (_longer(4, 13, 6, 9, 8, title="Amber Cedar (Remastered)"), "Amber Cedar", "Amberline", True),
    (_longer(4, 13, 6, 9, 8, songs=[*SONGS[:4], ("Low Air (Demo)", 208)]), "Amber Cedar", "Amberline", False),
    (_longer(4, 13, 6, 9, 8), "Amber Cedar", "A. Line", False),
    (_longer(4, 13, 6, 9, 8, artist_names=lambda: ("Amberline", "A. Line")), "Amber Cedar", "A. Line", True)])
def test_the_same_songs_each_some_seconds_longer_are_the_pages_album(album, title, artist, proven):
    match = match_page(album, _listed(*SONGS[:len(album["tracks"])]), title, artist)
    longest = max(int(file["duration_seconds"] - length) for file, (_title, length) in zip(album["tracks"], SONGS))
    assert (match and (match.kind, match.note)) == (("exact", f"The files are up to {longest} seconds longer than the page's tracks.") if proven else None)


def test_other_names_of_an_artist_are_asked_for_only_when_the_songs_fit_and_a_release_may_write_one():
    def never():
        raise AssertionError("asked")
    assert match_page(_longer(4, 20, 6, 9, 8, artist_names=never), _listed(*SONGS), "Amber Cedar", "A. Line") is None
    release = {**_discogs(), "artists": [{"name": "Another Spelling", "anv": "Amberline"}], "title": "Songs of the Bay",
               "tracks": [{"title": title, "length": length * 1000} for title, length in SONGS]}
    page = check_discogs_release(_longer(4, 13, 6, 9, 8), release)
    assert (page["match_kind"], page["artist"]) == ("exact", "Amberline")


def test_an_edition_whose_lengths_agree_goes_before_one_the_files_are_longer_than():
    loose = {"match_kind": "exact", "difference": 0, "match_note": "The files are up to 9 seconds longer than the page's tracks.", "year": 1990}
    close = {"match_kind": "exact", "difference": 0, "match_note": None, "year": 2001}
    assert sorted([loose, close], key=preference)[0] is close


EDITION = [{"title": title, "length": length * 1000, "disc_number": 1} for title, length in SONGS]


def _with_bonus(*bonus):
    return _files(*((1, number, title, length) for number, (title, length) in enumerate([*SONGS, *bonus], 1)))


def _edition(mbid, date, *more):
    return {"id": mbid, "title": "Amber Cedar", "date": date, "media": [{"position": 1, "tracks": [
        {"title": title, "length": length and length * 1000} for title, length in [*SONGS, *more]]}]}


def test_a_track_of_another_edition_leaves_the_match_confirmed_and_keeps_that_editions_address():
    asked, album = _in_doubt(tracks=EDITION), _with_bonus(("Bonus Reel", 305), ("Night Ferry", 180))
    late, early, both = (f"00000000-0000-4000-8000-0000000000e{n}" for n in (1, 2, 3))
    single = [_edition(RELEASE, "1993"), _edition(late, "2007", ("Bonus Reel", 305)), _edition(early, "1994", ("Bonus Reel", 306)),
              _edition(OTHER_RELEASE, "1999", ("Night Ferry", 180))]
    checked = with_bonus_tracks(album, asked, lambda: single)
    assert (checked.verdict, checked.release, checked.note) == ("same", None, "2 files are tracks of another edition of this album.")
    assert [(source["url"][-2:], source["title"]) for source in checked.sources] == [
        ("c1", "Amber Cedar"), ("e2", "Bonus Reel: Amber Cedar (1994)"), ("c2", "Night Ferry: Amber Cedar (1999)")]
    whole = with_bonus_tracks(album, asked, lambda: [*single, _edition(both, "2010", ("Bonus Reel", 305), ("Night Ferry", 180))])
    assert [source["title"] for source in whole.sources[1:]] == ["Bonus Reel, Night Ferry: Amber Cedar (2010)"]


@pytest.mark.parametrize("bonus, listed", [
    ((("Bonus Reel", 305),), ("Bonus Reel", 250)), ((("Bonus Reel", 305),), ("Bonus Reel", None)), ((("Bonus Reel", 305),), ("Another", 305)),
    ((("Bonus Reel", 305), ("Unknown", 90)), ("Bonus Reel", 305)), ((("Harbor", 245),), ("Harbor", 245))])
def test_a_file_that_no_edition_has_leaves_the_match_open(bonus, listed):
    assert with_bonus_tracks(_with_bonus(*bonus), _in_doubt(tracks=EDITION), lambda: [_edition(OTHER_RELEASE, "2007", listed)]) is None


def test_no_edition_is_looked_up_for_files_the_release_does_not_leave_over():
    assert with_bonus_tracks(_with_bonus(), _in_doubt(tracks=EDITION), lambda: 1 / 0) is None
    assert with_bonus_tracks(_with_bonus(("Bonus Reel", 305)), _in_doubt(tracks=[*EDITION[:4], {**EDITION[4], "title": "Else"}]), lambda: 1 / 0) is None


SINGLE = _files((1, 1, "Slate Wind", 191), (1, 2, "Low Ballad", 230), (1, 3, "Slate Wind (Karaoke)", 190), (1, 4, "Low Ballad (Karaoke)", 227))


def _single(*lengths, **changes):
    return _discogs(**{"tracks": [{"disc": 1, "title": title, "length": length} for title, length in zip(("Slate Wind", "Low Ballad"), lengths)], **changes})


def test_karaoke_versions_of_every_listed_song_are_no_extra_tracks():
    page = check_discogs_release(SINGLE, _single(191_000, 230_000))
    assert (page["match_kind"], page["match_note"]) == ("exact", "2 files are karaoke or instrumental versions of its songs.")
    assert page["places"] == {0: (1, 1), 1: (1, 2)}
    assert check_discogs_release(SINGLE, _single(None, None))["match_note"].endswith("The page gives no lengths.")


@pytest.mark.parametrize("album, release", [
    (SINGLE, _single(191_000, 290_000)),
    (SINGLE, _single(None, None, artists=[{"name": "Another Band"}])),
    ({**SINGLE, "tracks": SINGLE["tracks"][:3]}, _single(None, None)),  # Not every song has its copy.
    ({**SINGLE, "tracks": [*SINGLE["tracks"], {"title": "Hidden Reel", "duration_seconds": 99}]}, _single(None, None)),
    (_files((1, 1, "Slate Wind", 191), (1, 2, "Slate Wind (Karaoke)", 190)), _single(None))])
def test_other_files_beside_the_listed_songs_are_still_extra(album, release):
    assert not check_discogs_release(album, release)["proves_album"]


def _untimed_page(*titles, drop=None):
    text = "\n".join(["Amberline - Amber Cedar", *(title for title in titles if title != drop)])
    page = {**_page(), "tracks": [{"disc": None, "title": title, "length": "", } for title in titles]}
    return _check(_answer("same", [page]), text=text, album=SINGLE)


@pytest.mark.parametrize("titles, drop, proven", [
    (("Slate Wind", "Low Ballad", "Slate Wind (Karaoke)", "Low Ballad (Karaoke)"), None, True),
    (("Slate Wind", "Low Ballad", "Slate Wind(カラオケ)", "Low Ballad(カラオケ)"), None, True),
    (("Slate Wind", "Low Ballad", "Slate Wind (Instrumental)", "Low Ballad (Instrumental)"), None, False),
    (("Slate Wind", "Low Ballad", "Slate Wind (Karaoke)", "Another (Karaoke)"), None, False),
    (("Slate Wind", "Low Ballad", "Slate Wind (Karaoke)", "Low Ballad (Karaoke)"), "Low Ballad (Karaoke)", False),  # The page does not write it.
    (("Slate Wind", "Slate Wind (Karaoke)", "Low Ballad", "Low Ballad (Karaoke)"), None, False),  # Not in the files' order.
    (("Low Ballad", "Slate Wind", "Low Ballad (Karaoke)", "Slate Wind (Karaoke)"), None, False),
    (("Slate Wind", "Low Ballad", "Slate Wind (Karaoke)"), None, False),
    (("Slate Wind", "Low Ballad", "Third", "Fourth"), None, False)])
def test_a_page_of_songs_and_their_karaoke_versions_needs_no_lengths(titles, drop, proven):
    checked = _untimed_page(*titles, drop=drop)
    assert (checked.verdict == "same") is proven
    page, = checked.pages
    assert page["proves_album"] is proven and [track["length"] for track in page["tracks"]] == ([None] * 4 if proven else [])
    assert not proven or page["places"] == {0: (1, 1), 1: (1, 2), 2: (1, 3), 3: (1, 4)}
    assert not [fact for fact in checked.facts if fact["field"] == "length"]


@pytest.mark.parametrize("artist, listed, note", [
    ("雨音", ("赤い風", "夜明け", "赤い風(カラオケ)", "夜明け(カラオケ)"), True), ("雨音", ("赤い風", "夜明け"), True),
    ("花火", ("赤い風", "夜明け"), False), ("雨音", ("夜明け", "赤い風"), False), ("雨音", ("赤い風", "夜明け", "赤い風(カラオケ)"), False)])
def test_a_japanese_page_of_songs_with_or_without_their_karaoke_versions_is_the_album_in_latin_letters(artist, listed, note):
    files = _files((1, 1, "Akai Kaze", 191), (1, 2, "Yoake", 230), (1, 3, "Akai Kaze (Karaoke)", 190), (1, 4, "Yoake (Karaoke)", 227))
    match = match_page({**files, "artist": "Amaoto"}, [{"disc": 1, "title": title, "length": None} for title in listed], "Amber Cedar", artist)
    assert (match and (match.kind, match.note)) == (
        ("exact", "2 files are karaoke or instrumental versions of its songs. The page gives no lengths.") if note else None)


def test_karaoke_versions_never_refute_the_matched_edition():
    match = {"mbid": OTHER_RELEASE, "title": "Amber Cedar", "tracks": [{"title": "Slate Wind"}, {"title": "Low Ballad"}]}
    checked, _asked = _discogs_check(_answer("not_sure", [], discogs_release=ON_DISCOGS), release=_single(191_000, 230_000),
                                     task="album_match", album={**SINGLE, "asked": match})
    assert checked.verdict == "not_sure"


ON_DISCOGS = "https://www.discogs.com/release/77"


def _discogs_check(answer, *, release=_discogs(), task="album_search", album=ALBUM, **given):
    asked = []
    checked = check_album(task, reply(_compared(task, answer), **given), album, read_page=lambda url: asked.append(url),
                          read_release=lambda _url: None, read_discogs=lambda url: asked.append(url) or release)
    return checked, asked


@pytest.mark.parametrize("answer", [
    _answer("not_sure", pages=[], discogs_release="https://www.discogs.com/release/77-Amberline-Amber-Cedar"),
    _answer("not_sure", pages=[_page(url=ON_DISCOGS, tracks=[])], discogs_release=ON_DISCOGS)])
def test_a_discogs_release_it_names_is_read_once_through_the_api_and_can_prove_the_album(answer):
    # Whatever text of the page came along is not looked at.
    checked, asked = _discogs_check(answer, pages={ON_DISCOGS: "Page not available"})

    assert (checked.verdict, asked, [page["url"] for page in checked.pages]) == ("same", [ON_DISCOGS], [ON_DISCOGS])
    assert checked.sources[0]["site"] == "discogs.com"
    assert checked.pages[0]["places"][0] == (1, 1) and checked.pages[0]["date"] == "1993-05-00"


@pytest.mark.parametrize("release, problem", [
    (None, "The page could not be read."), (_discogs(tracks=_discogs()["tracks"][:3], title="Low Water"), "It lists 3 tracks; there are 5 files.")])
def test_a_discogs_release_that_cannot_be_read_or_is_another_proves_nothing(release, problem):
    checked, _asked_for = _discogs_check(_answer(pages=[], discogs_release=ON_DISCOGS), release=release)

    assert checked.verdict == "not_sure" and [(page["url"], page["problem"]) for page in checked.tried] == [(ON_DISCOGS, problem)]


def test_a_discogs_release_the_owner_refused_is_not_read():
    checked, asked = _discogs_check(_answer(pages=[], discogs_release=ON_DISCOGS), album={**ALBUM, "rejected": [ON_DISCOGS]})

    assert (checked.verdict, asked) == ("not_sure", []) and checked.tried[0]["problem"] == REFUSED


def test_an_exact_discogs_release_shows_a_match_wrong_though_the_provider_could_not_tell():
    asked_about = {**ALBUM, "asked": {"mbid": RELEASE, "title": "Amber Cedar", "tracks": [{"title": "Dawn Over Slate"}] * 4}}
    checked, _asked_for = _discogs_check(_answer("not_sure", pages=[], discogs_release=ON_DISCOGS), task="album_match", album=asked_about)

    assert checked.verdict == "not_same" and not checked.unsettled


def test_a_musicbrainz_release_given_as_the_page_is_looked_up_and_no_page_of_it_is_read():
    url = f"https://musicbrainz.org/release/{RELEASE}"
    read = []
    checked = _check(_answer(pages=[_page(url=url)]), text=None, seen=[url], read_page=read.append, read_release=_release(RELEASE))

    assert (checked.verdict, checked.release["mbid"], read, checked.tried) == ("same", RELEASE, [], ())


def test_a_page_that_did_not_open_says_why_named_or_not():
    closed, gone = "https://closed.example/a", "https://gone.example/b"
    checked = check_album("album_search", reply(_answer("not_sure", pages=[_page(url=closed)]), unread={
        closed: "The AI provider may not open this page.", gone: "The page did not open.",
        "https://musicbrainz.org/release/x": "The page did not open."}), ALBUM, read_page=lambda _url: None, read_release=lambda _url: None)

    assert [(page["url"], page["problem"]) for page in checked.tried] == [
        (closed, "The AI provider may not open this page."), (gone, "The page did not open.")]


def _unread(text, problem="The AI provider may not open this page.", *, album=ALBUM, gone=(), url=PAGE):
    asked = []
    checked = check_album("album_search", reply(_answer("not_sure", []), unread={url: problem}), album, gone=gone,
                          read_page=lambda address: asked.append(address) or text, read_release=lambda _url: None)
    return checked, asked


def test_a_page_the_provider_could_not_open_is_compared_like_any_other_once_our_own_reader_opened_it():
    checked, asked = _unread(TEXT + "\nReviews")
    assert (checked.verdict, checked.pages[0]["url"], asked) == ("same", PAGE, [PAGE])

    part, _asked = _unread("Amberline\n1. Dawn Over Slate   3:20\n2. Harbor Lights   4:05\n3. Another Song   9:59\nReviews")
    (page,) = part.tried
    assert (part.verdict, page["fit"]["same"], page["fit"]["listed"]) == ("not_sure", 2, 3)


@pytest.mark.parametrize("text, problem", [
    (None, "The AI provider may not open this page."), ("Amberline play on Friday.", "The app found no track list with lengths on this page."),
    ("1. Other   3:01\n2. Another   4:02\n3. Third   5:03\nReviews", "It lists 3 tracks; there are 5 files.")])
def test_a_page_our_own_reader_finds_nothing_on_says_what_is_known_of_it(text, problem):
    checked, _asked = _unread(text)

    assert (checked.verdict, checked.pages, [page["problem"] for page in checked.tried]) == ("not_sure", (), [problem])


def test_a_page_that_no_longer_exists_says_so_and_a_refused_or_closed_one_is_not_opened():
    checked, _asked = _unread(None, gone={PAGE})
    assert [page["problem"] for page in checked.tried] == ["The page no longer exists."]

    assert _unread(TEXT, album={**ALBUM, "rejected": [PAGE]})[1] == []
    assert _unread(TEXT, url="https://www.metal-archives.com/albums/1")[1] == []


@pytest.mark.parametrize("value, address", [
    ("http://pages.example/a#top", "https://pages.example/a"), ("javascript:alert(1)", None), ("https://u:p@pages.example/", None),
    ("https://pages.example:8443/", None), ("https://localhost/", None), ('https://pages.example/"onload', None), ("", None)])
def test_only_plain_web_addresses_are_kept(value, address):
    assert web_address(value) == address


def test_an_artist_is_proven_by_a_page_naming_it_with_one_of_its_albums():
    answer = {"verdict": "same", "reason": "Named there.", "artist_page": PAGE, "musicbrainz_artist": None, "sources": [],
              "country": "", "begin": "", "end": "", "members": [{"name": "Mara Voss", "role": "vocals", "written": "vocals"}],
              "sources_disagree": False}

    def check(albums, text=TEXT):
        return check_artist(reply(dict(answer), pages={PAGE: text}), "Amberline", albums, read_page=lambda _url: None)

    named = check(["Winter Atlas", "Amber Cedar"])
    assert named.verdict == "same" and not named.unsettled
    assert [(fact["subject"], fact["field"], fact["value"], fact["role"]) for fact in named.facts] == [("artist", "member", "Mara Voss", "vocals")]
    assert check(["Winter Atlas"]).verdict == "not_sure"
    assert check(["Live"], TEXT + " Live in the hall.").verdict == "not_sure", "a title any page writes names nobody"
    assert check(["Live", "II"], TEXT + " Live in the hall. II").verdict == "same"


def test_a_tag_needs_a_page_that_writes_it_and_a_genre_musicbrainz_has():
    def tag(name, kind, genre=None, page=PAGE):
        return {"tag": name, "class": kind, "genre": genre, "page": page, "reason": "Used there."}

    answer = {"tags": [tag("Harbor Wave", "genre", "New Wave"), tag("rainy", "mood"), tag("unwritten", "mood"),
                       tag("slatecore", "genre", "slatecore")]}
    checked = check_tags(reply(answer, pages={PAGE: "Harbor wave is a style. Rainy music. Slatecore."}),
                         {"harbor wave": "harbor wave", "rainy": "rainy", "unwritten": "unwritten", "slatecore": "slatecore", "left out": "left out"},
                         genres=lambda names: {"new wave"} & set(names), read_page=lambda _url: None)

    assert [(item["tag"], item["class"], item["genre"]) for item in checked] == [
        ("harbor wave", "genre", "new wave"), ("rainy", "mood", None), ("unwritten", "not_sure", None),
        ("slatecore", "not_sure", None), ("left out", "not_sure", None)]


@pytest.mark.parametrize("tracks, text, problem", [
    ([], TEXT, "It lists no tracks."),
    (_page()["tracks"][:3], TEXT, "It lists 3 tracks; there are 5 files."),
    ([{**track, "length": "9:59"} for track in _page()["tracks"]], TEXT, "The page does not write the length 9:59 in this place."),
    (_page()["tracks"], None, "The page could not be read.")])
def test_every_page_that_failed_is_kept_with_why(tracks, text, problem):
    (tried,) = _check(_answer(pages=[_page(tracks=tracks)]), text=text, seen=[PAGE]).tried
    assert (tried["url"], tried["problem"], tried["names_tracks"]) == (PAGE, problem, False)


@pytest.mark.parametrize("titles, named", [(TITLES, True), (TITLES[::-1], False), (TITLES[:4], False), ([*TITLES[:4], "Unwritten"], False)])
def test_a_page_with_the_albums_tracks_but_no_lengths_is_told_apart_and_proves_nothing(titles, named):
    text = "Amberline - Amber Cedar\n" + "\n".join(TITLES)
    checked = _check(_answer(pages=[_page(tracks=[{"disc": None, "title": title, "length": ""} for title in titles])]), text=text)
    assert checked.verdict == "not_sure"
    assert checked.pages[0]["names_tracks"] is named and checked.tried[0]["names_tracks"] is named
    assert checked.tried[0]["problem"].startswith(("It gives no track lengths.", "The page"))


@pytest.mark.parametrize("text, proves, problem", [
    (TEXT + "\nReviews", True, None), (TEXT.replace("Quiet Engine", "Loud Engine") + "\nReviews", False, "Its titles or lengths differ from the files'."),
    ("Amber Cedar by Amberline", False, "The app found no track list with lengths on this page."), (None, False, "The site did not answer.")])
def test_a_page_the_owner_names_is_checked_by_the_same_rule_with_our_own_reader_alone(text, proves, problem):
    page = check_web_page("http://shop.example/amber#top", ALBUM, read_page=lambda url: (text if url == "https://shop.example/amber" else 1 / 0, None if text else "silent"))
    assert (page["status"], page["site"], page["proves_album"], page["problem"]) == ("ok", "shop.example", proves, problem)
    assert check_web_page("file:///x", ALBUM, read_page=lambda _url: 1 / 0) == {"status": "invalid"}
    # One nobody could open is still about the files as they are.
    assert check_web_page("https://shop.example/a", {**ALBUM, "file_count": 7}, read_page=lambda _url: (None, "silent"))["file_count"] == 7


# --- The album's own page on a site that lets no program read it --------------------------------------------------

ARCHIVE_ALBUM = "https://www.metal-archives.com/albums/Amberline/Amber_Cedar/90001"
ARCHIVE_BAND = "https://www.metal-archives.com/bands/Amberline/55"
OTHER_ARTISTS_ALBUM = "https://rateyourmusic.com/release/album/someone-else/amber-cedar/"


def _links(found, *, seen=(ARCHIVE_ALBUM, ARCHIVE_BAND, OTHER_ARTISTS_ALBUM), album=ALBUM, **changes):
    return _check(_answer("not_sure", pages=[], unread_pages=found, **changes), text=None, seen=seen, album=album).unread_links


def test_an_album_page_claude_found_and_could_not_read_is_kept_as_a_link_that_proves_nothing():
    links = _links([{"url": ARCHIVE_ALBUM, "title": "Amberline - Amber Cedar - Encyclopaedia Metallum"}])

    assert [(link["url"], link["site"], link["title"]) for link in links] == [(ARCHIVE_ALBUM, "metal-archives.com", "Amberline – Amber Cedar")]
    assert (links[0]["tracks"], links[0]["proves_album"], links[0]["match_kind"]) == ([], False, None)


def test_the_app_decides_by_the_address_and_the_names_and_never_by_claudes_word():
    # A band's page is no album's; another artist's album is not this one; an address no search listed was made up.
    assert _links([{"url": ARCHIVE_BAND, "title": "Amberline - Amber Cedar"}]) == ()
    assert _links([{"url": OTHER_ARTISTS_ALBUM, "title": "Amber Cedar by Someone Else"}]) == ()
    assert _links([{"url": ARCHIVE_ALBUM, "title": "Amberline - Amber Cedar"}], seen=()) == ()
    assert _links([{"url": "https://pages.example/albums/Amberline/Amber_Cedar/1", "title": "Amberline - Amber Cedar"}],
                   seen=("https://pages.example/albums/Amberline/Amber_Cedar/1",)) == ()
    # The result's title may name them where the address spells them another way; the corrected names count first.
    numbered = "https://www.metal-archives.com/albums/Amberlajn/Jantar/90002"
    renamed = {**ALBUM, "title": "Jantar", "artist": "Amberlajn", "corrected_title": "Amber Cedar", "corrected_artist": "Amberline"}
    assert [link["title"] for link in _links([{"url": numbered, "title": "Amberlajn - Jantar"}], seen=(numbered,), album=renamed)] == ["Amberlajn – Jantar"]
    assert [link["title"] for link in _links([{"url": ARCHIVE_ALBUM, "title": ""}], album=renamed)] == ["Amberline – Amber Cedar"]


def test_a_link_the_owner_took_off_is_not_kept_again():
    assert _links([{"url": ARCHIVE_ALBUM, "title": "Amberline - Amber Cedar"}], album={**ALBUM, "rejected": [ARCHIVE_ALBUM]}) == ()


# --- An album whose release group is known and no edition of it -----------------------------------------------------

def _of_a_group(answer, release):
    """The album as the question about its match has it where only the release group was found."""
    album = {**ALBUM, "asked": {"mbid": None, "title": "Amber Cedar", "artist": ALBUM.get("artist"), "tracks": []}}
    return _check(answer, task="album_match", album=album, read_release=release)


def test_an_edition_whose_track_list_is_the_files_is_proposed_for_an_album_of_a_known_group():
    url = f"https://musicbrainz.org/release/{RELEASE}"
    checked = _of_a_group(_answer(pages=[], musicbrainz_release=url), _release(RELEASE))
    assert (checked.verdict, checked.release) == ("same", {"mbid": RELEASE, "group": None, "title": "Amber Cedar (1993)"})


def test_an_edition_that_lacks_songs_of_the_files_is_no_match_of_an_album_of_a_known_group():
    url = f"https://musicbrainz.org/release/{RELEASE}"
    checked = _of_a_group(_answer(pages=[], musicbrainz_release=url), _release(RELEASE, lengths=SECONDS[:3]))
    assert (checked.verdict, checked.release) == ("not_sure", None) and not any(page.get("proves_album") for page in checked.pages)


def test_no_edition_that_agrees_leaves_an_album_of_a_known_group_searched_and_unmatched():
    checked = _of_a_group(_answer("not_sure", pages=[]), lambda _url: None)
    assert (checked.verdict, checked.release, list(checked.pages)) == ("not_sure", None, [])


# --- An album matched to a release that lists tracks its files do not hold: the same search for the edition that fits ---

def _lacking_tracks(found, verdict="not_same"):
    """Five files of a release of seven tracks; the answer names the release ``found``, read as it is on MusicBrainz."""
    files = _files(*((1, number, track["title"], track["length"] / 1000) for number, track in enumerate(MIXED_PAGE[:5], 1)))
    releases = {RELEASE: MIXED_PAGE, OTHER_RELEASE: MIXED_PAGE[:5]}
    return _check(_answer(verdict, [], musicbrainz_release=f"https://musicbrainz.org/release/{found}"), task="album_match",
                  album={**files, "asked": _in_doubt(tracks=[{**track, "disc_number": 1} for track in MIXED_PAGE])},
                  read_release=lambda url: _release_of(releases[url.rsplit("/", 1)[1]], url.rsplit("/", 1)[1]))


def test_an_edition_whose_track_list_is_the_files_is_proposed_for_an_album_that_lacks_tracks_of_its_release():
    checked = _lacking_tracks(OTHER_RELEASE)
    assert (checked.verdict, checked.release["mbid"]) == ("not_same", OTHER_RELEASE)


def test_no_shorter_edition_leaves_an_album_that_lacks_tracks_with_its_release_and_its_missing_tracks():
    checked = _lacking_tracks(RELEASE, "same")
    assert (checked.verdict, checked.release, checked.note) == ("same", None, "The page lists 2 more tracks.")


# --- An album with files its release does not list: the third state of the same search ---------------------------------

def _with_an_extra_song(found):
    """Six files of a release of five tracks; the answer names the release ``found``, read as it is on MusicBrainz."""
    more = {**ALBUM, "tracks": [*ALBUM["tracks"], {"id": 199, "title": "Hidden Reel", "duration_seconds": 99, "disc_number": 1, "track_number": 6}]}
    tracks = [{"title": title, "length": length * 1000} for title, length in zip([*TITLES, "Hidden Reel"], [*SECONDS, 99])]
    releases = {RELEASE: tracks[:5], OTHER_RELEASE: tracks}
    return _check(_answer(pages=[], musicbrainz_release=f"https://musicbrainz.org/release/{found}"), task="extra_tracks",
                  album={**more, "asked": None},
                  read_release=lambda url: {**_release_of(releases[url.rsplit("/", 1)[1]], url.rsplit("/", 1)[1]), "fits": True})


def test_a_release_with_the_extra_songs_and_every_other_one_is_proposed_for_an_album_with_extra_tracks():
    checked = _with_an_extra_song(OTHER_RELEASE)
    assert (checked.verdict, checked.release["mbid"]) == ("same", OTHER_RELEASE)


def test_a_release_without_the_extra_songs_leaves_an_album_with_extra_tracks_as_it_is():
    checked = _with_an_extra_song(RELEASE)
    assert (checked.verdict, checked.release) == ("not_sure", None)
