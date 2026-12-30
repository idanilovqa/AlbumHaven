from __future__ import annotations

import pytest

from music_app.services.album_linked_pages import LinkedPages
from music_app.services.album_research_pages import Page
from music_app.services.cover_artist_site import look
from music_app.services.cover_provider_deadline import SearchTime

_SITE = "https://testartist.example"


def _look(pages, title="Quiet Harbour", year=2001, robots="", **kwargs):
    """What the site shows of the album and the pages that were opened."""
    opened, waits = [], []
    now = [0.0]

    def fetch(url, _kinds, *, may_open=lambda _url: True):
        if not may_open(url):
            return None
        if url.endswith("/robots.txt"):
            return Page(url, 200, "text/plain", body=robots.encode())
        opened.append(url.removeprefix(_SITE))
        return Page(url, 200, "text/html", body=pages[url].encode()) if url in pages else Page(url, 404)

    def wait(seconds):
        waits.append(seconds)
        now[0] += seconds

    reader = LinkedPages(fetch_page=fetch, wait=wait, clock=lambda: now[0], pause_seconds=1.0, **kwargs)
    return look(f"{_SITE}/", title, "Test Artist", year, pages=reader), opened, waits


def test_album_page_named_on_the_home_page_is_opened():
    found, opened, waits = _look({
        f"{_SITE}/": '<a href="/news">News</a><a href="/music">Music</a><a href="/qh"><img alt="Quiet Harbour"></a>',
        f"{_SITE}/qh": '<p>Buy it at <a href="https://testartist.bandcamp.com/album/qh?from=site">Bandcamp</a></p>'})

    assert [address for address, _html in found.albums] == [f"{_SITE}/qh"]
    assert found.bandcamp == ("https://testartist.bandcamp.com/album/qh",)
    assert opened == ["/", "/qh"]
    assert waits and max(waits) == 1.0  # Never two pages at once, whoever waits for the answer.


@pytest.mark.parametrize("words", ["Discography", "Дискография", "Музыка", "Albums"])
def test_album_page_is_found_through_the_sites_own_list(words):
    pages = {f"{_SITE}/": f'<a href="/a/news/one">New album</a><a href="/a">{words}</a>',
             f"{_SITE}/a": '<a href="other/">Other</a><a href="qh/">Quiet Harbour (2001)</a>'.replace('="', '="/a/'),
             f"{_SITE}/a/qh/": "<p>text</p>"}

    assert [address for address, _html in _look(pages)[0].albums] == [f"{_SITE}/a/qh/"]


def test_list_ordered_by_year_gives_the_album_of_that_year_only_when_there_is_one():
    # Pictures without words, each leading to the page of a year.
    pages = {f"{_SITE}/": "<a href='/music/'>Music</a>",
             f"{_SITE}/music/": "<a href=2008/><img src=a.jpg></a><a href=2001/><img src=b.jpg></a>",
             f"{_SITE}/music/2001/": "<a href='https://testartist.bandcamp.com/album/--3'>listen</a>"}

    found, opened, _waits = _look(pages, title="Test Artist (White Album)")

    assert (found.bandcamp, opened) == (("https://testartist.bandcamp.com/album/--3",), ["/", "/music/", "/music/2001/"])

    pages[f"{_SITE}/music/"] += "<a href='/live/2001'><img src=c.jpg></a>"
    assert _look(pages, title="Test Artist (White Album)")[0].albums == ()


def test_few_pages_are_opened_whatever_the_site_links():
    lists = "".join(f'<a href="/albums/{place}">Album {place}</a>' for place in range(300))

    found, opened, _waits = _look({f"{_SITE}/": lists})

    assert (found.albums, len(opened)) == ((), 3)


def test_pages_the_site_shows_to_no_program_are_not_opened():
    pages = {f"{_SITE}/": '<a href="/music">Music</a>', f"{_SITE}/music": '<a href="/qh">Quiet Harbour</a>'}

    assert _look(pages, robots="User-agent: *\nDisallow: /music")[1] == ["/"]
    assert _look(pages, robots="User-agent: *\nDisallow: /")[1] == []
    assert _look(pages, should_stop=lambda: True)[1] == []


def test_a_site_is_read_by_one_reader_that_keeps_what_it_learnt_between_albums(monkeypatch):
    from music_app.services import cover_artist_site

    opened, readers = [], []
    pages = {f"{_SITE}/": '<a href="/a/qh/">Quiet Harbour</a><a href="/a/lt/">Low Tide</a>',
             f"{_SITE}/a/qh/": "<title>Quiet Harbour</title>", f"{_SITE}/a/lt/": "<title>Low Tide</title>"}

    def fetch(url, _kinds, *, may_open=lambda _url: True):
        if not may_open(url):
            return None
        opened.append(url)
        if url.endswith("/robots.txt"):
            return Page(url, 200, "text/plain", body=b"")
        return Page(url, 200, "text/html", body=pages[url].encode()) if url in pages else Page(url, 503)

    def reader(**how):
        readers.append(how)
        return LinkedPages(fetch_page=fetch, clock=lambda: 0.0, **{**how, "wait": lambda _seconds: None})

    monkeypatch.setattr(cover_artist_site, "LinkedPages", reader)
    monkeypatch.setattr(cover_artist_site.Config, "ALBUM_HAVEN_APP_DATABASE_URL", "")
    monkeypatch.setattr(cover_artist_site, "_sites", type(cover_artist_site._sites)())

    first = look(f"{_SITE}/", "Quiet Harbour", "Test Artist", 2001)
    assert [address for address, _html in first.albums] == [f"{_SITE}/a/qh/"] and first.home_url == f"{_SITE}/"
    assert opened == [f"{_SITE}/robots.txt", f"{_SITE}/", f"{_SITE}/a/qh/"]
    # The same album again, as one cover search asks: nothing is read.
    assert look(f"{_SITE}/", "Quiet Harbour", "Test Artist", 2001) is first and len(opened) == 3
    # Another album of the site: only its own page is read, by the same reader.
    second = look(f"{_SITE}/", "Low Tide", "Test Artist", 2003)
    assert [address for address, _html in second.albums] == [f"{_SITE}/a/lt/"] and opened[3:] == [f"{_SITE}/a/lt/"]
    assert len(readers) == 1

    # A site that sends programs away is not asked again by the next album.
    down = "https://down.example/"
    assert look(down, "Quiet Harbour", "Test Artist", 2001).albums == ()
    asked = len(opened)
    assert look(down, "Low Tide", "Test Artist", 2003).albums == () and len(opened) == asked
    # A look that was cut short before the album's pages is not kept.
    look("https://slow.example/", "Quiet Harbour", "Test Artist", 2001, should_stop=lambda: True)
    assert cover_artist_site._sites["https://slow.example/"].last is None
    # A look that waits behind another album's look at the site gives up when its own time is over.
    site = cover_artist_site._sites[f"{_SITE}/"]
    with site.lock:
        assert look(f"{_SITE}/", "Low Tide", "Test Artist", 2003, should_stop=lambda: True) == cover_artist_site.SitePages(unread=True)
    # One look a site is held, and the site's shared pages up to their limit.
    assert site.last[0][0] == "Low Tide" and len(site.pages) <= cover_artist_site._SITE_PAGES
    # No more sites are remembered than the limit.
    for number in range(cover_artist_site._SITES + 3):
        look(f"https://site{number}.example/", "Quiet Harbour", "Test Artist", 2001, should_stop=lambda: True)
    assert len(cover_artist_site._sites) == cover_artist_site._SITES


@pytest.mark.parametrize("database_url", ["postgresql://nobody@127.0.0.1:1/none", ""])
def test_a_cover_search_waits_in_the_line_album_research_waits_in(monkeypatch, database_url):
    from music_app.services import cover_artist_site

    turns, waits, opened = [], [], []

    def take_turn(store, site, listed, seconds):
        turns.append((store._database_url, site, listed, seconds))
        return 4.0  # Album research has just asked this site.

    def fetch(url, _kinds, *, may_open=lambda _url: True):
        if may_open(url):
            opened.append(url)
            return Page(url, 200, "text/plain" if url.endswith("/robots.txt") else "text/html", body=b"")
        return None

    monkeypatch.setattr(cover_artist_site.Config, "ALBUM_HAVEN_APP_DATABASE_URL", database_url)
    monkeypatch.setattr(cover_artist_site.AlbumPageListStore, "take_turn", take_turn)
    monkeypatch.setattr(cover_artist_site, "LinkedPages",
                        lambda **how: LinkedPages(fetch_page=fetch, clock=lambda: 0.0, **{**how, "wait": waits.append}))
    monkeypatch.setattr(cover_artist_site, "_sites", type(cover_artist_site._sites)())

    look(f"{_SITE}/", "Quiet Harbour", "Test Artist", 2001)

    assert opened == [f"{_SITE}/robots.txt", f"{_SITE}/"]
    if database_url:
        # The site's rules and its page each take a turn, and the wait is the one the line gives.
        assert turns == [(database_url, "testartist.example", None, 1.0)] * 2 and waits == [4.0, 4.0]
    else:
        assert turns == [] and waits == [1.0]


def test_the_turns_a_search_waits_for_are_not_its_search_time(monkeypatch):
    from music_app.services import cover_artist_site

    clock, opened = [0.0], []

    def fetch(url, _kinds, *, may_open=lambda _url: True):
        if not may_open(url):
            return None
        opened.append(url)
        clock[0] += 1.0  # Reading takes a second.
        return Page(url, 200, "text/plain" if url.endswith("/robots.txt") else "text/html",
                    body=b"" if url.endswith("/robots.txt") else b'<a href="https://testartist.bandcamp.com/album/qh">listen</a>')

    monkeypatch.setattr(cover_artist_site.Config, "ALBUM_HAVEN_APP_DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none")
    monkeypatch.setattr(cover_artist_site.AlbumPageListStore, "take_turn", lambda *_turn: 30.0)
    monkeypatch.setattr(cover_artist_site.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(cover_artist_site, "LinkedPages",
                        lambda **how: LinkedPages(fetch_page=fetch, clock=lambda: clock[0], **how))
    monkeypatch.setattr(cover_artist_site, "_sites", type(cover_artist_site._sites)())

    limit = SearchTime(8.0, now=lambda: clock[0])
    found = look(f"{_SITE}/", "Quiet Harbour", "Test Artist", 2001, should_stop=limit.over, waiting=limit.waiting)
    assert opened == [f"{_SITE}/robots.txt", f"{_SITE}/"] and found.bandcamp == ("https://testartist.bandcamp.com/album/qh",)
    assert (found.unread, limit.waited, limit.ends_at) == (False, 60.0, 68.0)

    # Its own time is over before the site is read: the look says so, and is not kept as one that found nothing.
    late = SearchTime(0.0, now=lambda: clock[0])
    other = look("https://other.example/", "Quiet Harbour", "Test Artist", 2001, should_stop=late.over, waiting=late.waiting)
    assert other.unread and other.bandcamp == () and cover_artist_site._sites["https://other.example/"].last is None
