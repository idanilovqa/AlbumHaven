"""The kept list of a site's album pages: how it is read in, how an album is found in it, and what happens at a refusal."""
from __future__ import annotations

import gzip

import pytest

from music_app.services import album_page_lists as lists
from music_app.services.album_linked_pages import LinkedPages
from music_app.services.album_page_lists import PAGE_LISTS, ListRefused, ListUnavailable, PageListLook, album_keys, folded, listed_pages, load_list
from music_app.services.album_research_pages import Page
from scripts.load_album_page_list import reader
from tests.py.test_album_research_check import ALBUM, TEXT

SITE = "musify.club"
INDEX = PAGE_LISTS[SITE].index
FILES = [f"https://musify.club/sitemap/release{n}.xml.gz" for n in (1, 2)]


def _index(*entries):
    return Page(INDEX, 200, "application/xml", body=("<?xml version='1.0'?><sitemapindex xmlns='http://www.sitemaps.org/schemas/sitemap/0.9'>" + "".join(
        f"<sitemap><loc>{loc}</loc>{f'<lastmod>{when}</lastmod>' if when else ''}</sitemap>" for loc, when in entries) + "</sitemapindex>").encode())


def _file(url, *slugs, packed=True):
    body = "".join(f"<url><loc>https://musify.club/release/{slug}</loc></url>" for slug in slugs).encode()
    return Page(url, 200, "application/gzip", body=gzip.compress(body) if packed else body)


class Store:
    def __init__(self, known=(), loaded=(SITE,)):
        self.known, self.loaded, self.saved, self.states, self.progress, self.asked = dict(known), list(loaded), {}, [], [], []
        self.refusals, self.rests = 0, None

    def start_list(self, _site):
        self.states.append("loading")

    def finish_list(self, _site, *, gained):
        self.states.append("loaded")
        self.gained = gained

    def list_files(self, _site): return self.known
    def list_progress(self, _site, *, total, read): self.progress.append((read, total))
    def loaded_lists(self): return self.loaded

    def whole_lists(self):
        return [{"site": site, "state": "refused" if self.refusals == 4 else "loaded", "refusals": self.refusals, "rests": self.rests} for site in self.loaded]

    def turned_away(self, _site):
        self.states.append("turned away")
        self.refusals += 1
        self.rests = [21_600.0, 86_400.0, 259_200.0, None][self.refusals - 1]
        return self.rests

    def let_in(self, _site):
        self.states.append("let in")
        self.refusals = 0

    def leave_out(self, site):
        self.states.append("refused")
        self.loaded = []

    def save_list_file(self, _site, address, changed, pages):
        self.saved[address] = (changed, pages)

    def listed_addresses(self, site, keys, year, limit):
        self.asked.append((keys, year, limit))
        return [f"https://musify.club/release/amberline-amber-cedar-1993-{n}" for n in range(1, limit + 1)]


@pytest.mark.parametrize("own, slug", [
    ("Тихий Берег", "tihij-bereg"), ("Чёрный Щит", "chernyj-shchit"), ("Ночь", "noch"), ("Åse Mørk", "ase-mork"), ("Straße 9", "strasse-9"),
    ("Mara & Voss", "mara-voss"), ("Юлия", "juliya"), ("Voss' Cat's Song", "voss-cats-song"), ("Sgt.Smith", "sgtsmith"), ("At Sea", "at-sea")])
def test_a_name_and_the_address_of_its_page_have_one_form(own, slug):
    assert folded(own) == folded(slug)


def test_an_album_is_looked_up_by_artist_and_title_and_by_title_alone_only_for_various_artists():
    def finds(artist, title, slug):
        (page,) = listed_pages(PAGE_LISTS[SITE], f"https://musify.club/release/{slug}</loc>")
        return page["key"] in album_keys(artist, title)

    assert finds("Amberline", "Amber Cedar", "amberline-amber-cedar-1993-7")
    assert finds("Amberline", "Amber Cedar (Remastered)", "amberline-amber-cedar-1993-7") and finds("Amberline", "Amber Cedar", "amberline-amber-cedar-7")
    assert finds("Amberline", "1999", "amberline-1999-2001-7")
    assert not finds("Amberline", "Amber Cedar", "amber-cedar-1993-7") and not finds("Someone", "Amber Cedar", "amberline-amber-cedar-1993-7")
    assert finds("Various Artists", "Amber Cedar", "amber-cedar-1993-7") and not finds("Various Artists", "Hits", "hits-1993-7")
    assert album_keys("", "") == album_keys(None, None) == []


def test_a_file_of_the_list_gives_each_address_once_with_its_year():
    pages = listed_pages(PAGE_LISTS[SITE], "https://musify.club/release/a-b-1993-7</loc> https://musify.club/release/a-b-1993-7</loc>"
                         " https://musify.club/release/plain-8</loc> https://other.example/release/x-9</loc> https://musify.club/artist/x-9</loc>")
    assert [(page["number"], page["slug"], page["year"]) for page in pages] == [(7, "a-b-1993", 1993), (8, "plain", None)]


def test_the_list_is_read_file_by_file_with_a_pause_and_only_what_changed():
    pages = {INDEX: _index((FILES[0], "2026-01-01"), (FILES[1], "2026-02-01"), ("https://musify.club/sitemap/artist1.xml.gz", None)),
             FILES[1]: _file(FILES[1], "a-b-1993-7", "c-d-2001-8")}
    store, opened, order = Store(known={FILES[0]: "2026-01-01", FILES[1]: "2025-12-01"}), [], []

    def fetch(url):
        opened.append(url)
        order.append("read")
        return pages[url]

    assert load_list(SITE, store, fetch, wait=lambda: order.append("pause"), said=lambda _text: None) == 2
    assert opened == [INDEX, FILES[1]] and order == ["read", "pause", "read"]
    assert store.states == ["loading", "loaded"] and store.progress == [(1, 2), (2, 2)] and store.saved[FILES[1]][0] == "2026-02-01" and store.gained
    again = Store(known={FILES[0]: "2026-01-01", FILES[1]: "2026-02-01"})
    load_list(SITE, again, fetch, wait=lambda: None, said=lambda _text: None)
    assert again.states == ["loading", "loaded"] and not again.gained, "nothing new: no album is looked up again"


@pytest.mark.parametrize("answer, error, states", [
    (Page(INDEX, 403), ListRefused, ["refused"]), (Page(INDEX, 429), ListUnavailable, []), (None, ListUnavailable, []),
    (_index(), ListUnavailable, []), (Page(INDEX, 200, "application/xml", body=b"no list"), ListUnavailable, [])])
def test_a_refusal_stops_the_list_and_an_outage_leaves_it_to_be_read(answer, error, states):
    store = Store(loaded=())
    with pytest.raises(error):
        load_list(SITE, store, lambda _url: answer, wait=lambda: None, said=lambda _text: None)
    assert store.states == states and not store.saved


def test_a_file_that_fails_keeps_what_was_read_before_it():
    store = Store()
    answers = {INDEX: _index((FILES[0], None), (FILES[1], None)), FILES[0]: _file(FILES[0], "a-b-1993-7", packed=False), FILES[1]: Page(FILES[1], 200, body=b"\x1f\x8bbroken")}
    with pytest.raises(ListUnavailable):
        load_list(SITE, store, answers.get, wait=lambda: None, said=lambda _text: None)
    assert list(store.saved) == [FILES[0]] and store.states == ["loading"] and store.progress[-1] == (1, 2)


@pytest.mark.parametrize("body", [gzip.compress(b"a" * 1_000_000), gzip.compress(b"a b c")[:-9], gzip.compress(b"a") * 2, b"a" * 1_001],
                         ids=["too long", "broken off", "two in one", "too long as it is"])
def test_a_part_of_a_file_is_never_taken_for_the_whole(body, monkeypatch):
    monkeypatch.setattr(lists, "_FILE_BYTES", 1_000)
    with pytest.raises(ListUnavailable):
        lists.file_text(body)
    assert lists.file_text(gzip.compress(b"a b") + bytes(8)) == "a b"


@pytest.mark.parametrize("rules, answer", [("User-agent: *\nDisallow: /sitemap", 403), ("", 200), (503, None)])
def test_the_list_is_read_by_the_sites_own_rules(rules, answer):
    def fetch(url, _kinds, may_open=lambda _url: True):
        if not may_open(url):
            return None
        if url.endswith("/robots.txt"):
            return Page(url, rules) if isinstance(rules, int) else Page(url, 200, "text/plain", body=rules.encode())
        return Page(url, 200, "application/xml", body=b"x")
    page = reader(LinkedPages(fetch_page=fetch, wait=lambda _seconds: None))(INDEX)
    assert (page and page.status) == answer


# --- Looking an album up ---

def _look(answers, store=None):
    store, opened, clock = store or Store(), [], [0.0]

    def fetch(url, _kinds, may_open=lambda _url: True):
        if not may_open(url):
            return None
        opened.append(url)
        return answers(url)
    linked = LinkedPages(fetch_page=fetch, wait=lambda seconds: clock.__setitem__(0, clock[0] + seconds), clock=lambda: clock[0])
    return PageListLook(store, linked), store, opened


def _answers(text, status=200, robots="User-agent: *\nDisallow: /search\n"):
    return lambda url: Page(url, 200, "text/plain", body=robots.encode()) if url.endswith("/robots.txt") else Page(
        url, status, "text/html", body=f"<html><body><p>{'</p><p>'.join(text.splitlines())}</p></body></html>".encode() if status == 200 else b"")


def test_a_listed_page_with_the_albums_tracks_and_lengths_is_the_album():
    step, store, opened = _look(_answers(TEXT + "\nReviews"))
    look = step.look({**ALBUM, "year": 1993})

    assert look.proven["url"] == "https://musify.club/release/amberline-amber-cedar-1993-1" and look.proven["proves_album"]
    assert [url for url in opened if not url.endswith("robots.txt")] == [look.proven["url"]] and store.asked[0][1:] == (1993, 3)


def test_at_most_three_pages_are_opened_and_what_they_show_is_kept_for_the_question():
    step, _store, opened = _look(_answers("Amberline - Amber Cedar (1993)\n1. Else 1:00\n2. Other 2:00\nReviews"))
    look = step.look(ALBUM)
    assert look.proven is None and look.again is None and len(look.found) == 3 and sum("/release/" in url for url in opened) == 3
    refused, _store, opened = _look(_answers(TEXT + "\nReviews"))
    assert refused.look({**ALBUM, "rejected": ["https://musify.club/release/amberline-amber-cedar-1993-1"]}).proven["url"].endswith("-2")


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_a_site_that_does_not_let_the_program_in_rests_longer_each_time_and_is_tried_with_one_page(status):
    step, store, opened = _look(_answers("", status=status))
    for rests in (21_600.0, 86_400.0, 259_200.0, None):
        before, store.rests = len(opened), None
        look = step.look(ALBUM)
        assert (look.proven, look.found, look.again, look.unasked) == (None, (), rests, True)
        assert len(opened) - before == 2, "the site's rules and one page"
        # Nothing is asked while it rests, nor once it stays left out; an album it does not list has nothing to wait for.
        again = step.look(ALBUM)
        assert (again.again, again.unasked) == (rests, True) and len(opened) - before == 2
    assert store.states == ["turned away"] * 4
    store.listed_addresses = lambda *_args: []
    assert (step.look(ALBUM).again, step.look(ALBUM).unasked) == (None, False)


def test_rules_that_are_refused_count_as_the_site_refusing():
    step, store, opened = _look(lambda url: Page(url, 403))
    assert step.look(ALBUM).unasked and store.states == ["turned away"] and opened == ["https://musify.club/robots.txt"]


def test_a_site_that_lets_the_program_in_after_its_rest_is_used_as_before():
    status = [403]
    step, store, _opened = _look(lambda url: _answers(TEXT + "\nReviews", status=status[0])(url))
    assert step.look(ALBUM).unasked
    status[0], store.rests = 200, None
    assert step.look(ALBUM).proven and store.states == ["turned away", "let in"] and store.refusals == 0


@pytest.mark.parametrize("refusals", [0, 1])
def test_silence_alone_rests_no_site_but_ends_no_rest_either(refusals):
    step, store, _opened = _look(_answers("", status=500))
    store.refusals = refusals
    look = step.look(ALBUM)
    assert look.again > 0 and look.unasked is bool(refusals) and store.states == ["turned away"] * refusals


def test_a_list_that_is_not_loaded_opens_nothing():
    step, _store, opened = _look(_answers(TEXT), Store(loaded=()))
    assert step.look(ALBUM).proven is None and not opened


def test_a_list_is_searched_for_the_corrected_names_and_year_and_for_the_files_own():
    step, store, _opened = _look(_answers(TEXT + "\nReviews"))

    assert step.look({**ALBUM, "year": 2003, "corrected_year": 1993, "corrected_title": "Amber Cedars"}).proven
    keys, year, _limit = store.asked[0]
    assert set(keys) == {*album_keys(ALBUM["artist"], ALBUM["title"]), *album_keys(ALBUM["artist"], "Amber Cedars")} and year == 1993
