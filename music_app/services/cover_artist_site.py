"""An album on its artist's own website, whose address MusicBrainz stores: the pages there that are about it, and the
Bandcamp addresses the site gives. The site itself is read, a few pages at a time and by its own rules for programs
(``LinkedPages``); no search engine is asked."""
from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

from config import Config
from music_app.services.album_linked_pages import LinkedPages, named_like
from music_app.services.album_page_lists_postgres import AlbumPageListStore
from music_app.services.album_research_check import web_address
from music_app.services.album_research_links import site_of
from music_app.services.album_research_pages import html_text
from music_app.services.cover_provider_musicbrainz_caa import bandcamp_addresses

# A person may be waiting: the pause between two pages is shorter than album research takes in the background.
_PAUSE_SECONDS = 1.0
_LIST_PAGES, _ALBUM_PAGES, _LINKS_READ = 2, 3, 2_000
# What the page with an artist's albums is called, in its address or its link.
_ALBUM_LIST = re.compile(r"\b(?:dis[ck]ogra\w*|music|musi[ck]a?|albums?|releases?|recordings)\b|дискограф|музык|альбом|релиз|записи", re.IGNORECASE)


@dataclass(frozen=True)
class SitePages:
    albums: tuple[tuple[str, str], ...] = ()  # Address and HTML of each page about the album.
    bandcamp: tuple[str, ...] = ()  # The album's own address first.
    home: str = ""  # The home page's HTML: a picture it shares with every page is no album's cover.
    home_url: str = ""  # Where it was served from in the end: its own addresses are read from there.
    unread: bool = False  # The look ended before the site was read, which says nothing about the album.


class _Links(HTMLParser):
    """Each link with its text, or what its picture is called."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str]] = []
        self._target: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "a":
            self.handle_endtag("a")
            self._target, self._text = values.get("href"), [values.get("title") or ""]
        elif tag == "img" and self._target:
            self._text.append(f" {values.get('alt') or values.get('title') or ''} ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._target:
            if len(self.found) < _LINKS_READ:
                self.found.append((" ".join("".join(self._text).split())[:300], self._target))
            self._target = None

    def handle_data(self, data: str) -> None:
        if self._target:
            self._text.append(data)


def _links(url: str, html: str) -> list[tuple[str, str]]:
    parser = _Links()
    parser.feed(html)
    parser.close()
    found = []
    for text, target in parser.found:
        try:
            address = web_address(urljoin(url, target))
        except ValueError:
            continue
        if address and address != url:
            found.append((text, address))
    return found


def _last_part(url: str) -> str:
    return re.sub(r"\.(?:html?|php|aspx?)$", "", unquote(urlsplit(url).path).rstrip("/").rsplit("/", 1)[-1])


# One reader a site, kept between albums: what the site allows programs, the pause since the last page and a refusal are
# the reader's own knowledge, and would be asked for again by each album otherwise. Its home page and its lists of albums
# are kept for ten minutes; what the last look found, for the two minutes in which one cover search asks about an album twice.
_SITES, _SITE_PAGES, _SITE_PAGES_SECONDS, _LOOKS_SECONDS = 32, 3, 600.0, 120.0


def _shared_turns() -> Callable[[str, str | None, float], float | None] | None:
    """The line album research waits in at each site, so the two never ask one site together. None without a database."""
    url = str(Config.ALBUM_HAVEN_APP_DATABASE_URL or "").strip()
    return AlbumPageListStore(url).take_turn if url else None


class _Site:
    def __init__(self) -> None:
        self.lock = threading.Lock()  # One look at a site at a time.
        self.should_stop: Callable[[], bool] = lambda: False
        self.waiting: Callable[[], AbstractContextManager[None]] = nullcontext
        self.reader = LinkedPages(wait=self._wait, should_stop=lambda: self.should_stop(), take_turn=_shared_turns(),
                                  pause_seconds=_PAUSE_SECONDS)
        self.pages: OrderedDict[str, tuple[tuple[str, str], float]] = OrderedDict()
        self.last: tuple[tuple[object, ...], SitePages, float] | None = None

    def _wait(self, seconds: float) -> None:
        with self.waiting():
            time.sleep(seconds)

    def forget_what_is_old(self, now: float) -> None:
        if self.last is not None and self.last[2] <= now:
            self.last = None
        for url in [url for url, (_shown, until) in self.pages.items() if until <= now]:
            del self.pages[url]


_sites: OrderedDict[str, _Site] = OrderedDict()
_sites_lock = threading.Lock()


def look(home: str, title: str, artist: str, year: int | None, *, should_stop: Callable[[], bool] = lambda: False,
         waiting: Callable[[], AbstractContextManager[None]] = nullcontext, pages: LinkedPages | None = None) -> SitePages:
    """``waiting``: entered while the look waits for its turn at the site (``SearchTime.waiting``). With ``pages`` nothing
    is kept: the reader given keeps its own."""
    address = web_address(home)
    if address is None:
        return SitePages()
    if pages is not None:
        return _look(address, title, artist, year, pages, None)
    with _sites_lock:
        site = _sites.get(address) or _sites.setdefault(address, _Site())
        _sites.move_to_end(address)
        while len(_sites) > _SITES:
            _sites.popitem(last=False)
        idle = [other for other in _sites.values() if other is not site]
    now = time.monotonic()
    for other in idle:  # Pages are held for their minutes, not until the site is asked again.
        if other.lock.acquire(blocking=False):
            try:
                other.forget_what_is_old(now)
            finally:
                other.lock.release()
    key = (title, artist, year)
    # Another album's look at this site may be reading or pausing: that is a wait for a turn too.
    with waiting():
        while not site.lock.acquire(timeout=0.25):
            if should_stop():
                return SitePages(unread=True)
    try:
        now = time.monotonic()
        site.forget_what_is_old(now)
        if site.last is not None and site.last[0] == key:
            return site.last[1]
        site.should_stop, site.waiting = should_stop, waiting
        found = _look(address, title, artist, year, site.reader, site.pages)
        # A look that was cut short is kept only when it reached the album's pages.
        if not found.albums and should_stop():
            return replace(found, unread=True)
        site.last = key, found, now + _LOOKS_SECONDS
        return found
    finally:
        site.lock.release()


def _look(address: str, title: str, artist: str, year: int | None, reader: LinkedPages,
          kept: OrderedDict[str, tuple[tuple[str, str], float]] | None) -> SitePages:

    def opened(url: str, *, keep: bool = False) -> tuple[str, str] | None:
        """``keep``: a page every album of the site is found through."""
        keep = keep and kept is not None
        if keep and url in kept and kept[url][1] > time.monotonic():
            return kept[url][0]
        page = reader.page(url)
        shown = None if page is None else (page.url, html_text(page) or "")
        if keep and shown is not None:
            kept[url] = shown, time.monotonic() + _SITE_PAGES_SECONDS
            kept.move_to_end(url)
            while len(kept) > _SITE_PAGES:
                kept.popitem(last=False)
        return shown

    def about_the_album(links: Sequence[tuple[str, str]]) -> list[str]:
        named = [url for text, url in links if named_like(text, title, artist)]
        if named or not year:
            return named
        # A discography ordered by year: the one page that is the album's year, by its address or its link.
        of_year = list(dict.fromkeys(url for text, url in links if str(year) in (text, _last_part(url))))
        return of_year if len(of_year) == 1 else []

    first = opened(address, keep=True)
    if first is None:
        return SitePages()
    site = site_of(first[0])
    links = _links(*first)
    bandcamp = bandcamp_addresses(url for _text, url in links)
    here = [(text, url) for text, url in links if site_of(url) == site]
    wanted = about_the_album(here)
    lists = list(dict.fromkeys(url for text, url in here if _ALBUM_LIST.search(text) or _ALBUM_LIST.search(_last_part(url))))
    # The shortest address is the list itself; the others are news and albums under it.
    for url in sorted(lists, key=lambda url: len(urlsplit(url).path))[:0 if wanted else _LIST_PAGES]:
        if (shown := opened(url, keep=True)) is None:
            continue
        listed = _links(*shown)
        bandcamp += bandcamp_addresses(url for _text, url in listed)
        if wanted := about_the_album([(text, url) for text, url in listed if site_of(url) == site]):
            break
    albums = [shown for url in list(dict.fromkeys(wanted))[:_ALBUM_PAGES] if (shown := opened(url)) is not None]
    own = bandcamp_addresses(url for page in albums for _text, url in _links(*page))
    return SitePages(tuple(albums), tuple(dict.fromkeys([*own, *bandcamp])), first[1], first[0])
