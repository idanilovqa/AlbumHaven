"""The free look behind an artist's outside links: what it opens, how slowly, and what it takes as proof."""
from __future__ import annotations

from collections import Counter

import pytest

from music_app.services.album_linked_pages import NO_PAGE, NOT_TEXT, REFUSES, SILENT, LinkedPages
from music_app.services.album_research_pages import NO_SUCH_HOST, Page

ALBUM = {"artist": "Mara Voss", "title": "Amber Cedar", "rejected": [], "tracks": [
    {"title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
    for number, (title, seconds) in enumerate((("Dawn Over Slate", 200), ("Copper Rain", 215), ("Low Tide", 187), ("North Gate", 240)), 1)]}
LISTED = "<h1>Mara Voss</h1><h2>Amber Cedar</h2><p>1. Dawn Over Slate (3:20)</p><p>2. Copper Rain (3:35)</p><p>3. Low Tide (3:07)</p><p>4. North Gate (4:00)</p><p>Reviews</p>"
ARTIST = "https://www.progarchives.com/artist.asp?id=1"
ALBUM_PAGE = "https://www.progarchives.com/album.asp?id=2"
LINKS = '<a href="/album.asp?id=1">Low Water</a> <a href="album.asp?id=2"><b>Amber Cedar</b> (1998)</a>'


class Site:
    """Addresses and what they answer; every address not named is missing."""

    def __init__(self, pages):
        self.pages, self.opened, self.waited, self.time = pages, [], [], 0.0

    def fetch(self, url, _kinds, *, may_open=lambda _url: True):
        if not may_open(url):
            return None
        self.opened.append(url)
        answer = self.pages.get(url, 404)
        return Page(url, answer) if isinstance(answer, int) else Page(url, 200, "text/html", "utf-8", answer.encode())

    def wait(self, seconds):
        self.waited.append(seconds)
        self.time += seconds

    def linked(self, **options):
        return LinkedPages(fetch_page=self.fetch, wait=self.wait, clock=lambda: self.time, **options)


def test_the_artists_own_link_named_like_the_album_proves_it_and_is_read_slowly():
    site = Site({ARTIST: LINKS, ALBUM_PAGE: LISTED})

    look = site.linked().look(ALBUM, [ARTIST])

    assert (look.proven["url"], look.proven["match_kind"], look.proven["site"]) == (ALBUM_PAGE, "exact", "progarchives.com")
    assert site.opened == ["https://www.progarchives.com/robots.txt", ARTIST, ALBUM_PAGE]
    assert site.waited == [5.0, 5.0], "a pause before each further request to one site"


def test_every_request_takes_a_turn_the_rules_of_the_site_included():
    site, turns, left = Site({ARTIST: LINKS, ALBUM_PAGE: LISTED}), [], [0.0, 20.0, 5.0]

    def take_turn(name, listed, seconds):
        turns.append((name, listed, seconds))
        return left[len(turns) - 1]
    assert site.linked(take_turn=take_turn).look(ALBUM, [ARTIST]).proven
    assert len(turns) == len(site.opened) == 3 and len({name for name, *_rest in turns}) == 1 and {turn[1:] for turn in turns} == {(None, 5.0)}
    assert site.waited == [20.0, 5.0], "another program had asked the site"


@pytest.mark.parametrize("left, why", [(None, SILENT), (float("inf"), REFUSES)])
def test_a_site_that_rests_for_another_program_is_not_asked(left, why):
    site, turns = Site({}), []
    linked = site.linked(take_turn=lambda _site, listed, seconds: turns.append((listed, seconds)) or left)
    assert linked.given("https://musify.club/release/amber-cedar-1") == (None, why) and not site.opened and turns == [("musify.club", 10.0)]


def test_an_artists_page_is_read_once_for_all_of_its_albums():
    site = Site({ARTIST: LINKS, ALBUM_PAGE: LISTED})
    linked = site.linked()

    for title in ("Amber Cedar", "Low Water", "Unknown Album"):
        linked.look({**ALBUM, "title": title}, [ARTIST])

    assert Counter(site.opened)[ARTIST] == 1 and Counter(site.opened)["https://www.progarchives.com/robots.txt"] == 1


def test_a_page_without_lengths_is_named_in_the_question_and_proves_nothing():
    site = Site({ARTIST: LINKS, ALBUM_PAGE: "<h1>Mara Voss</h1><h2>Amber Cedar</h2><p>1. Dawn Over Slate</p>"})

    look = site.linked().look(ALBUM, [ARTIST])

    assert look.proven is None and [page["url"] for page in look.found] == [ALBUM_PAGE] and look.again is None


@pytest.mark.parametrize("robots, opened", [
    ("User-agent: *\nDisallow: /", 0), ("User-agent: *\nDisallow: /album.asp", 1), ("User-agent: *\nCrawl-delay: 600", 0),
    ("User-agent: AlbumHaven\nDisallow: /", 0), (403, 0), (500, 0), ("User-agent: *\nDisallow: /private", 2)])
def test_robots_txt_is_obeyed(robots, opened):
    site = Site({"https://www.progarchives.com/robots.txt": robots, ARTIST: LINKS, ALBUM_PAGE: LISTED})

    site.linked().look(ALBUM, [ARTIST])

    assert len(site.opened) - 1 == opened


@pytest.mark.parametrize("pages, again", [
    ({}, None), ({ARTIST: 403}, None), ({"https://www.progarchives.com/robots.txt": 403}, None),
    ({"https://www.progarchives.com/robots.txt": "User-agent: *\nDisallow: /"}, None), ({ARTIST: 429}, 24 * 3600), ({ARTIST: 500}, 3600),
    ({"https://www.progarchives.com/robots.txt": 500}, 3600), ({ARTIST: LINKS, ALBUM_PAGE: 503}, 24 * 3600), ({ARTIST: LINKS, ALBUM_PAGE: 404}, None)])
def test_a_page_that_does_not_answer_is_no_missing_one_for_any_of_the_artists_albums(pages, again):
    linked = Site(pages).linked()

    first, second = linked.look(ALBUM, [ARTIST]), linked.look(ALBUM, [ARTIST])

    assert (first.proven, first.found) == (None, ()) and (first.again is None) == (again is None) == (second.again is None)
    assert again is None or again - 60 < first.again <= again


@pytest.mark.parametrize("answer", [400, 406, 413, 415, 508])
def test_rules_shown_to_nobody_are_an_answer_and_an_outage_is_none(answer):
    for status, again in ((answer, False), (503, True)):
        site = Site({"https://www.progarchives.com/robots.txt": status, ARTIST: LINKS})
        look = site.linked().look(ALBUM, [ARTIST])
        assert ARTIST not in site.opened and (look.again is not None) is again


def test_a_site_that_refuses_is_left_alone_for_a_day():
    site = Site({ARTIST: 403})
    linked = site.linked()
    other = "https://www.progarchives.com/artist.asp?id=9"

    linked.look(ALBUM, [ARTIST])
    linked.look(ALBUM, [other])
    assert other not in site.opened

    site.time += 24 * 3600 + 1
    linked.look(ALBUM, [other])
    assert other in site.opened


@pytest.mark.parametrize("refused", ["https://one.bandcamp.com/music", "https://one.bandcamp.com/robots.txt"])
def test_a_refusal_closes_every_host_of_the_site(refused):
    site = Site({refused: 429})
    linked = site.linked()

    linked.look(ALBUM, ["https://one.bandcamp.com/music"])
    linked.look(ALBUM, ["https://two.bandcamp.com/music"])

    assert not [url for url in site.opened if "two." in url]


def test_only_known_sites_are_opened_never_discogs_or_a_player_and_only_a_few_pages():
    many = [f"https://www.progarchives.com/artist.asp?id={number}" for number in range(20)]
    links = "".join(f'<a href="/album.asp?id={number}">Amber Cedar</a>' for number in range(20)) \
        + '<a href="https://elsewhere.example/a">Amber Cedar</a><a href="https://www.metal-archives.com/a">Amber Cedar</a>'
    site = Site({address: links for address in many})

    site.linked().look(ALBUM, ["https://www.discogs.com/artist/1", "https://open.spotify.com/artist/1", "https://mara.example/", *many])

    assert not [url for url in site.opened if "progarchives.com" not in url]
    assert sum("artist.asp" in url for url in site.opened) == 4 and sum("album.asp" in url for url in site.opened) == 3


def test_a_page_the_owner_refused_and_a_stopping_app_open_nothing_more():
    site = Site({ARTIST: LINKS, ALBUM_PAGE: LISTED})
    assert site.linked().look({**ALBUM, "rejected": [ALBUM_PAGE]}, [ARTIST]).proven is None
    assert ALBUM_PAGE not in site.opened

    stopping = Site({ARTIST: LINKS})
    stopping.linked(should_stop=lambda: True).look(ALBUM, [ARTIST])
    assert stopping.opened == []


def test_a_page_or_rules_that_could_not_be_read_are_asked_for_again_after_an_hour():
    class Unreachable(Site):
        down = True

        def fetch(self, url, kinds, **options):
            return None if self.down else super().fetch(url, kinds, **options)

    site = Unreachable({ARTIST: LINKS, ALBUM_PAGE: LISTED})
    linked = site.linked()
    assert linked.look(ALBUM, [ARTIST]).again == 3600
    site.down = False
    assert linked.look(ALBUM, [ARTIST]).again and not site.opened, "not at once for each of the artist's albums"
    site.time += 3_700
    assert linked.look(ALBUM, [ARTIST]).proven


BAND = "https://maravoss.bandcamp.com/"
BAND_ALBUM = "https://maravoss.bandcamp.com/album/amber-cedar"


def test_a_bandcamp_artists_list_of_all_albums_is_read_not_the_album_its_address_opens():
    site = Site({BAND: '<a href="/album/low-water">Low Water</a>',
                 BAND + "music": '<a href="/album/low-water">Low Water</a> <a href="/album/amber-cedar"><p>Amber Cedar <span>Mara Voss</span></p></a>',
                 BAND_ALBUM: LISTED})

    look = site.linked().look(ALBUM, [BAND])

    assert look.proven["url"] == BAND_ALBUM and BAND not in site.opened


def test_an_artist_address_that_leads_to_the_only_album_is_that_albums_page():
    class Led(Site):
        def fetch(self, url, kinds, **options):
            page = super().fetch(url, kinds, **options)
            return Page(BAND_ALBUM, 200, page.kind, page.charset, page.body) if page and url == BAND + "music" else page
    site = Led({BAND + "music": LISTED})
    linked = site.linked()

    assert linked.look(ALBUM, [BAND]).proven["url"] == BAND_ALBUM
    assert linked.look({**ALBUM, "title": "Low Water"}, [BAND]).proven is None
    assert linked.look({**ALBUM, "rejected": [BAND_ALBUM]}, [BAND]).proven is None
    assert site.opened.count(BAND + "music") == 1


def test_sites_that_refuse_take_no_place_of_one_that_opens():
    refusing = ["https://www.allmusic.com/artist/1", "https://www.last.fm/music/x", "https://vk.gy/artists/x", "https://rateyourmusic.com/artist/x"]
    site = Site({**dict.fromkeys(refusing, 403), ARTIST: LINKS, ALBUM_PAGE: LISTED})

    assert site.linked().look(ALBUM, [*refusing, ARTIST]).proven["url"] == ALBUM_PAGE


def test_at_most_four_artist_pages_are_read():
    pages = {f"https://www.progarchives.com/artist.asp?id={number}": LINKS.replace("Amber Cedar", "Other") for number in range(9)}
    site = Site(pages)

    site.linked().look(ALBUM, list(pages))

    assert len(site.opened) == 5  # With the site's robots.txt.


def test_the_artists_official_website_is_opened_with_the_first_and_only_when_it_is_known_as_that():
    home, page = "https://maravoss.example/", "https://maravoss.example/amber-cedar"
    pages = {ARTIST: LINKS, ALBUM_PAGE: LISTED, home: '<a href="/amber-cedar">Amber Cedar</a>', page: LISTED}

    known, unknown = Site(pages), Site(pages)
    assert known.linked().look({**ALBUM, "own_sites": ("maravoss.example",)}, [ARTIST, home]).proven["url"] == page
    assert known.opened[:2] == ["https://maravoss.example/robots.txt", home]
    assert unknown.linked().look(ALBUM, [ARTIST, home]).proven["url"] == ALBUM_PAGE and home not in unknown.opened


def test_a_link_named_as_the_corrected_title_is_opened_too():
    site = Site({ARTIST: LINKS, ALBUM_PAGE: LISTED})

    site.linked().look({**ALBUM, "title": "ambr cdr", "corrected_title": "Amber Cedar"}, [ARTIST])

    assert ALBUM_PAGE in site.opened


def test_a_page_somebody_named_is_opened_on_any_site_by_the_same_rules():
    site = Site({"https://band.example/demo": LISTED, "https://closed.example/robots.txt": "User-agent: *\nDisallow: /", "https://closed.example/a": LISTED,
                 "https://refusing.example/a": 403, "https://nowhere.example/robots.txt": NO_SUCH_HOST})
    linked = site.linked()

    text, gone = linked.named("https://band.example/demo")
    assert "Copper Rain (3:35)" in text and gone is False
    assert [linked.named(url) for url in ("https://closed.example/a", "https://refusing.example/a", "https://open.spotify.com/album/1")] == [(None, False)] * 3
    assert "https://closed.example/a" not in site.opened and not [url for url in site.opened if "spotify" in url]
    assert [linked.named(url) for url in ("https://band.example/old", "https://nowhere.example/a")] == [(None, True)] * 2
    # A site only linked to is still not opened.
    assert linked.read("https://band.example/demo")[0] is None


def test_a_given_page_that_does_not_open_says_why():
    pages = {"https://band.example/demo": LISTED, "https://closed.example/robots.txt": "User-agent: *\nDisallow: /",
             "https://refusing.example/a": 403, "https://law.example/a": 451, "https://nowhere.example/robots.txt": NO_SUCH_HOST,
             "https://busy.example/a": 503, "https://band.example/song.mp3": 415}
    linked = Site(pages).linked()

    assert linked.given("https://band.example/demo")[1] is None
    assert {url: linked.given(f"https://{url}") for url in (
        "closed.example/a", "refusing.example/a", "refusing.example/b", "law.example/a", "open.spotify.com/album/1", "band.example/old",
        "nowhere.example/a", "busy.example/a", "busy.example/b", "band.example/song.mp3")} == {
        "closed.example/a": (None, REFUSES), "refusing.example/a": (None, REFUSES), "refusing.example/b": (None, REFUSES),
        "law.example/a": (None, REFUSES), "open.spotify.com/album/1": (None, REFUSES), "band.example/old": (None, NO_PAGE),
        "nowhere.example/a": (None, NO_PAGE), "busy.example/a": (None, SILENT), "busy.example/b": (None, SILENT),
        "band.example/song.mp3": (None, NOT_TEXT)}


def test_many_opened_tags_that_hide_text_cost_no_more_than_their_number():
    from music_app.services.album_research_pages import _Text

    parser = _Text()
    parser.feed("<svg>" * 5_000 + "</p>" * 5_000)
    assert len(parser._skipping) <= 32


def test_a_handshake_that_outlasts_the_pages_whole_time_is_cut(monkeypatch):
    """The connection is known to whoever cuts it before the handshake, so a server that drips it out is not waited for."""
    import ssl

    from music_app.services import album_research_pages as pages

    class Plain:
        cut = False

        def shutdown(self, _how):
            self.cut = True

    plain = Plain()
    connection = pages._PinnedConnection("music.example", "203.0.113.7")

    def handshake(_context, sock, server_hostname):
        pages._cut(connection)  # The page's whole time ends here.
        assert sock is plain and plain.cut
        raise OSError("cut")

    monkeypatch.setattr(pages.socket, "create_connection", lambda *_args: plain)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", handshake)
    with pytest.raises(OSError):
        connection.connect()
