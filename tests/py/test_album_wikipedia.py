"""The Wikipedia look, with invented replies: which article is opened, what counts as the album, and what no answer leaves behind."""
from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

from music_app.services.album_wikipedia import WikipediaLook
from tests.py.test_album_research_check import ALBUM, SECONDS, TITLES, _clock

LINK = "https://en.wikipedia.org/wiki/Amber_Cedar_%28album%29"


def _article(tracks=None, *, by="Amberline", title="Amber Cedar", writer="Mara Voss", said=None):
    rows = "".join(f'<tr><th>{n}.</th><td>"{name}"</td><td>{writer}</td><td>{_clock(length) if length else ""}</td></tr>'
                   for n, (name, length) in enumerate(tracks or zip(TITLES, SECONDS), 1))
    said = said or f"is an album by {by}, released in 1993."
    return (f"<div><p><i><b>{title}</b></i> {said}</p><h2>Track listing</h2><table>{rows}"
            "<tr><th>Total length:</th><td>18:07</td></tr></table><h2>References</h2><p>None.</p></div>")


class Wikipedia:
    """Finds the article "Amber Cedar (album)" and shows it; ``None`` as a reply is no answer."""

    def __init__(self, *, found=({"title": "Amber Cedar (album)"},), html=None, languages=("en",), silent=()):
        self.found, self.html, self.languages, self.silent = found, _article() if html is None else html, languages, silent
        self.asked = []

    def __call__(self, url):
        parts = urlsplit(url)
        params = {name: values[0] for name, values in parse_qs(parts.query).items()}
        language = parts.hostname.removesuffix(".wikipedia.org")
        self.asked.append((language, params["action"], params.get("srsearch") or params.get("page")))
        if params["action"] in self.silent:
            return None
        if params["action"] == "query":
            return {"query": {"search": list(self.found) if language in self.languages else []}}
        return {"parse": {"title": params["page"], "text": self.html}}


def _look(wikipedia, album=ALBUM):
    return WikipediaLook(wikipedia).look(album)


def test_an_article_titled_like_the_album_that_lists_the_files_tracks_proves_it():
    wikipedia = Wikipedia()
    page = _look(wikipedia).proven

    assert (page["url"], page["proves_album"], page["match_kind"], [track["title"] for track in page["tracks"]]) == (LINK, True, "exact", TITLES)
    assert wikipedia.asked == [("en", "query", '"Amber Cedar" "Amberline"'), ("en", "parse", "Amber Cedar (album)")]


@pytest.mark.parametrize("html", [
    _article(zip(TITLES, [length + 60 for length in SECONDS])), _article(list(zip(TITLES, SECONDS))[:3]),
    _article([("Another", 200), ("Other", 245), ("Songs", 187), ("Of", 301), ("Theirs", 154)]), _article(by="Somebody Else")])
def test_an_article_with_another_track_list_or_artist_proves_nothing(html):
    assert _look(Wikipedia(html=html)).proven is None


@pytest.mark.parametrize("said", [
    "is an album by Somebody Else, released in 1993.", "is an album, released in 1993.",
    "is an album by Somebody Else, featuring Amberline.", "is a tribute album to Amberline by Somebody Else.",
    "is an album by Somebody Else. It was compared to Amberline.", "is an album by the Amberline Orchestra.",
    "is an album by Somebody Else, released in 1993 by Amberline."])
def test_an_article_that_does_not_say_the_album_is_the_artists_is_neither_proof_nor_named_wherever_else_the_artist_stands(said):
    look = _look(Wikipedia(html=_article(writer="Amberline", said=said)))

    assert (look.proven, look.found, look.again) == (None, (), None)


@pytest.mark.parametrize("said", [
    "is the third studio album by American rock band Amberline.", "is an album by the singer, songwriter and guitarist Amberline (born 1950).",
    "is Amberline's third album, released in 1993 by Slate Records.", "is the first album released by Amberline.",
    "is a live album recorded by Amberline and Ada North in St. Vale.[1] It was produced by Somebody Else."])
def test_the_first_sentence_says_whose_album_it_is_in_the_usual_ways(said):
    assert _look(Wikipedia(html=_article(said=said))).proven["url"] == LINK


def test_in_another_language_the_first_sentence_must_name_the_artist():
    album, found = {**ALBUM, "title": "Янтарный кедр"}, [{"title": "Янтарный кедр"}]

    def proven(said):
        html = _article(title="Янтарный кедр", writer="Amberline", said=said)
        return _look(Wikipedia(found=found, html=html, languages=("ru",)), album).proven

    assert proven("— третий альбом группы «Amberline», вышедший в 1993 году.")
    assert proven("— третий альбом группы «Другие», вышедший в 1993 году.") is None


def test_only_an_article_titled_like_the_album_is_opened_so_no_title_word_alone_suggests_one():
    wikipedia = Wikipedia(found=[{"title": "Amberline"}, {"title": "Amber Cedar Mill"}, {"title": "Cedar"}])

    look = _look(wikipedia)

    assert (look.proven, look.found, look.again) == (None, (), None) and [action for _language, action, _what in wikipedia.asked] == ["query"]


def test_an_album_under_another_title_is_found_by_the_name_that_leads_to_its_article():
    wikipedia = Wikipedia(found=[{"title": "Bernstein (album)", "redirecttitle": "Amber Cedar"}])

    assert _look(wikipedia).proven["url"] == "https://en.wikipedia.org/wiki/Bernstein_%28album%29"


@pytest.mark.parametrize("title, languages", [("Янтарный кедр", ["ru", "en"]), ("Бурштиновий кедр і ліс", ["uk", "en"]), ("琥珀のスギ", ["ja", "en"]), ("Amber Cedar", ["en"])])
def test_the_wikipedia_of_the_names_script_is_asked_before_the_english_one(title, languages):
    wikipedia = Wikipedia(found=[])

    _look(wikipedia, {**ALBUM, "title": title})

    assert [language for language, _action, _what in wikipedia.asked] == languages


def test_an_article_without_lengths_is_named_in_the_question_and_proves_nothing():
    look = _look(Wikipedia(html=_article([(title, None) for title in TITLES])))

    assert look.proven is None and [(page["url"], page["proves_album"]) for page in look.found] == [(LINK, False)]


@pytest.mark.parametrize("silent", ["query", "parse"])
def test_no_answer_is_none_about_the_album(silent):
    look = _look(Wikipedia(silent=(silent,)))

    assert look.proven is None and look.again


def test_at_most_three_articles_are_opened_and_none_its_owner_refused():
    wikipedia = Wikipedia(found=[{"title": f"Amber Cedar ({n} album)"} for n in range(1990, 1995)], html="<p>Amberline</p>")
    _look(wikipedia)
    assert [action for _language, action, _what in wikipedia.asked] == ["query", "parse", "parse", "parse"]

    refused = Wikipedia()
    assert _look(refused, {**ALBUM, "rejected": [LINK]}).proven is None and [action for _language, action, _what in refused.asked] == ["query"]


def test_an_album_without_a_name_or_a_track_is_not_searched():
    for album in ({**ALBUM, "title": ""}, {**ALBUM, "artist": ""}, {**ALBUM, "tracks": []}):
        wikipedia = Wikipedia()
        assert _look(wikipedia, album).proven is None and not wikipedia.asked
