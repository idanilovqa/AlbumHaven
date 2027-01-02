"""The look before any AI call, at no cost: the outside links MusicBrainz has for an album's artist are opened, a link
named like the album is followed, and that page is checked by the same rules as every other.

A Bandcamp artist's address opens one album of theirs, so its list of all of them is read instead.

Only known music sites and the artist's official website, which with Bandcamp comes first. Each page only where the site's robots.txt allows it, one request at a time with a pause for
each site. A site that refuses is left alone for a day, one that needs a browser or has an API of its own is never
opened. An artist's page is read once for all of the artist's albums.
"""
from __future__ import annotations

import math
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from music_app.services.album_asked_names import asked_names
from music_app.services.album_page_text import fold_page
from music_app.services.album_research_check import _same_address, check_given_page, web_address
from music_app.services.album_research_links import artists_own, is_of, site_of
from music_app.services.album_research_pages import NO_SUCH_HOST, USER_AGENT, Page, fetch, html_text, page_text
from music_app.services.music_sites import site_badge
from music_app.services.musicbrainz_evidence import fold

_ARTIST_PAGES, _ALBUM_PAGES = 4, 3
_PAUSE_SECONDS, _LONGEST_PAUSE = 5.0, 30.0
_LISTED_PAUSE = 10.0  # Asked for many more pages than any other.
_CLOSED_SECONDS = 24 * 3600.0
_KEPT_SECONDS, _FAILED_SECONDS = 24 * 3600.0, 3600.0
_KEPT_ARTIST_PAGES, _LINKS_KEPT = 200, 2_000
# It is busy or out of order. Any other answer but 200 says that the page is not to be had.
_BUSY = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, NO_SUCH_HOST})
_GONE = frozenset({404, 410, NO_SUCH_HOST})
_REFUSED = frozenset({401, 402, 403, 451})
_HTML = ("text/html", "application/xhtml")
# Why a page did not open. ``SILENT`` can pass with time.
NO_PAGE, REFUSES, SILENT, NOT_TEXT = "no_page", "refuses", "silent", "not_text"
# Discogs is asked through its API and MusicBrainz through its own; the others show nothing without a browser.
_NOT_OPENED = ("discogs.com", "musicbrainz.org", "open.spotify.com", "tidal.com", "deezer.com", "soundcloud.com",
               "music.apple.com", "itunes.apple.com", "music.yandex.com", "music.yandex.ru", "audiomack.com")
# Known to this server by a list of their own (``album_page_lists``).
LISTED_SITES = ("musify.club",)
_YEAR_BESIDE = re.compile(r"^\W*(?:19|20)\d\d\W+|\s*[(\[](?:19|20)\d\d[)\]]\s*$")


@dataclass(frozen=True)
class Look:
    """``proven``: the checked page that is the album. ``found``: pages named like it that prove nothing, such as one
    without lengths; the question names them first."""

    proven: dict[str, object] | None = None
    found: tuple[dict[str, object], ...] = ()  # Pages that name the album, as ``check_given_page`` left each.
    again: float | None = None  # A page did not answer: how soon, in seconds, to look again. A refusal is an answer.
    unasked: bool = False  # A site known to have pages for it was not asked: it rests until ``again``, or is left out.


@dataclass(frozen=True)
class _ArtistPage:
    url: str = ""
    links: tuple[tuple[str, str], ...] = ()
    text: str = ""
    again_at: float | None = None  # It did not answer: when to ask again.


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str]] = []
        self._target: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self.handle_endtag("a")
            self._target, self._text = dict(attrs).get("href"), []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._target:
            if (text := " ".join("".join(self._text).split())) and len(text) <= 300 and len(self.found) < _LINKS_KEPT:
                self.found.append((text, self._target))
            self._target = None

    def handle_data(self, data: str) -> None:
        if self._target:
            self._text.append(data)


def _site(url: str) -> str:
    return site_badge(site_of(url) or "")["name"]


def named_like(text: str, title: object, artist: object) -> bool:
    """Whether a link's text is the album's title, a year or the artist beside it at most."""
    wanted, by = fold(title), fold(artist)
    return bool(wanted) and bool({wanted, f"{wanted} {by}", f"{wanted} by {by}", f"{by} {wanted}"}
                                 & {fold(text), fold(_YEAR_BESIDE.sub("", text))})


def _list_of_albums(address: str) -> str:
    """Bandcamp shows an artist's newest or chosen album at the artist's own address, and a few of the others beside it."""
    parts = urlsplit(address)
    return parts._replace(path="/music", query="").geturl() if (parts.hostname or "").endswith(".bandcamp.com") \
        and parts.path in ("", "/") else address


class LinkedPages:
    def __init__(self, *, fetch_page: Callable[..., Page | None] = fetch, wait: Callable[[float], object] = time.sleep,
                 clock: Callable[[], float] = time.monotonic, should_stop: Callable[[], bool] = lambda: False,
                 take_turn: Callable[[str, str | None, float], float | None] | None = None,
                 pause_seconds: float = _PAUSE_SECONDS) -> None:
        """``take_turn``: the pace every program on this database shares (``AlbumPageListStore.take_turn``); this one's own without it.
        ``pause_seconds``: at least, between two pages of a site that is not one of ``LISTED_SITES``."""
        self._pause_seconds = pause_seconds
        self._fetch, self._wait, self._clock, self._should_stop = fetch_page, wait, clock, should_stop
        self._take_turn = take_turn or self._own_turn
        # By site, however many hosts it has; the rules are each host's own.
        self._next_at: dict[str, float] = {}
        self._closed_until: dict[str, float] = {}
        self._refusing: set[str] = set()  # Of those the ones that let no program in, rather than being busy.
        self._own_sites: Sequence[str] = ()  # The official website of the artist looked at now.
        self._any_site = False  # Whether the address asked for now is one an answer or a person named.
        self._status = 0  # What was answered last.
        self._forbidden = False  # Whether the last address was not opened because it may not be.
        # Each until its time: what failed is asked again sooner.
        self._robots: dict[str, tuple[RobotFileParser | None, float]] = {}
        self._artist_pages: OrderedDict[str, tuple[_ArtistPage, float]] = OrderedDict()

    def look(self, album: Mapping[str, object], links: Sequence[str]) -> Look:
        """``album``: artist, title, tracks, ``own_sites`` (the hosts of the artist's official website) and ``rejected``, the
        pages its owner refused."""
        self._own_sites = album.get("own_sites") or ()
        refused = {_same_address(url) for url in album.get("rejected") or []}
        names = asked_names(album)
        wanted: dict[str, str] = {}
        opened = 0
        waits: list[float | None] = []
        for link in sorted(links, key=lambda link: not artists_own(site_of(link), self._own_sites)):
            address = web_address(link)
            if not address or not self._opened(address):
                continue
            address = _list_of_albums(address)
            shown = self._artist_page(address)
            waits.append(shown.again_at)
            # A site that refuses or shows nothing takes no other site's place.
            opened += bool(shown.links or shown.text)
            # An artist with one album has that album's page there.
            if shown.url and _same_address(shown.url) != _same_address(address) and self._opened(shown.url) \
                    and _same_address(shown.url) not in refused and (written := fold_page(shown.text)) and any(fold(title) in written for _artist, title in names):
                page = check_given_page(shown.url, shown.text, album)
                if page["proves_album"]:
                    return Look(proven=page)
            for text, target in shown.links:
                url = web_address(urljoin(shown.url, target)) if any(named_like(text, title, artist) for artist, title in names) else None
                # Within the same site: a link elsewhere may lead anywhere.
                if url and self._opened(url) and site_badge(site_of(url)) == site_badge(site_of(address)) \
                        and _same_address(url) not in refused | {_same_address(address)}:
                    wanted.setdefault(_same_address(url), url)
            if opened == _ARTIST_PAGES:
                break
        found = []
        for url in list(wanted.values())[:_ALBUM_PAGES]:
            read, again_at = self._read(url)
            waits.append(again_at)
            if read is None:
                continue
            page = check_given_page(url, page_text(html_text(read)), album)
            if page["proves_album"]:
                return Look(proven=page)
            if page["names_album"]:
                found.append(page)
        again_at = min((at for at in waits if at is not None), default=None)
        return Look(found=tuple(found), again=None if again_at is None else max(0.0, again_at - self._clock()))

    def read(self, url: str, kinds: tuple[str, ...] = _HTML) -> tuple[Page | None, float | None]:
        """One page by the same rules: it, or None with in how many seconds to ask again where it did not answer."""
        page, again_at = self._read(url, kinds)
        return page, None if again_at is None else max(0.0, again_at - self._clock())

    def page(self, url: str) -> Page | None:
        """A page of any site that shows its pages to programs."""
        self._any_site = True
        try:
            return self._read(url)[0]
        finally:
            self._any_site = False

    def named(self, url: str) -> tuple[str | None, bool]:
        """The text of a page an answer or a person named, by the same rules on any site that shows its pages to programs,
        and whether that page no longer exists."""
        text, why = self.given(url)
        return text, why == NO_PAGE

    def given(self, url: str) -> tuple[str | None, str | None]:
        """The same page's text, or why it did not open."""
        self._any_site, self._status = True, 0
        try:
            page, _again_at = self._read(url, (*_HTML, "text/plain"))
        finally:
            self._any_site = False
        if page is not None:
            return html_text(page) if page.kind.startswith("text/plain") else page_text(html_text(page)), None
        if self._status in _GONE:
            return None, NO_PAGE
        if self._forbidden or self._status in _REFUSED:
            return None, REFUSES
        return None, NOT_TEXT if self._status in (413, 415) else SILENT

    def _opened(self, url: str) -> bool:
        site = site_of(url) or ""
        if self._any_site:
            return not is_of(site, _NOT_OPENED)
        return is_of(site, (*LISTED_SITES, *self._own_sites)) or "icon" in site_badge(site) and not is_of(site, _NOT_OPENED)

    def closed(self, url: str) -> bool:
        """Whether the page's site is left alone now: it did not let this program in, or was too busy."""
        return self._closed(url)

    def reopen(self, url: str) -> None:
        """The site rested as long as its caller keeps: it may be asked once more, its own rules first."""
        site = _site(url)
        self._closed_until.pop(site, None)
        self._refusing.discard(site)
        self._robots = {host: rules for host, rules in self._robots.items() if _site(f"https://{host}/") != site}

    def _artist_page(self, address: str) -> _ArtistPage:
        if address in self._artist_pages and self._artist_pages[address][1] > self._clock():
            self._artist_pages.move_to_end(address)
            return self._artist_pages[address][0]
        page, again_at = self._read(address)
        shown = _ArtistPage(again_at=again_at)
        if page is None and self._closed(address):
            return shown  # Asked again once the site may be opened.
        if page:
            parser = _Links()
            parser.feed(html_text(page))
            parser.close()
            # The text counts only where the address led to an album's own page.
            shown = _ArtistPage(page.url, tuple(parser.found), page_text(html_text(page)) if page.url != address else "")
        self._artist_pages[address] = shown, self._clock() + (_KEPT_SECONDS if page else _FAILED_SECONDS)
        while len(self._artist_pages) > _KEPT_ARTIST_PAGES:
            self._artist_pages.popitem(last=False)
        return shown

    def _read(self, url: str, kinds: tuple[str, ...] = _HTML) -> tuple[Page | None, float | None]:
        """The page, or None with when to ask again where it did not answer; a refusal and a missing page are answers. Each
        address it leads to is asked for by the rules of its own site."""
        if self._should_stop():
            return None, None
        self._forbidden = False
        page = self._fetch(url, kinds, may_open=self._may_open)
        self._close_refusing(page)
        self._status = page.status if page else self._status  # Without a page, what its rules answered.
        if page is not None and page.status == 200:
            return page, None
        unanswered = page.status in _BUSY if page else not self._forbidden
        return None, max(self._clock() + _FAILED_SECONDS, self._closed_until.get(_site(page.url if page else url), 0)) if unanswered else None

    def _close_refusing(self, page: Page | None) -> None:
        if page is not None and page.status in (401, 403, 429, 503):
            self._closed_until[_site(page.url)] = self._clock() + _CLOSED_SECONDS
            (self._refusing.add if page.status in (401, 403) else self._refusing.discard)(_site(page.url))

    def _may_open(self, url: str) -> bool:
        host = site_of(url) or ""
        # An address may lead to a site of another kind.
        if self._closed(url) or not self._opened(url):
            self._forbidden = not self._closed(url) or _site(url) in self._refusing
            return False
        shortest = _LISTED_PAUSE if is_of(host, LISTED_SITES) else self._pause_seconds
        if host not in self._robots or self._robots[host][1] <= self._clock():
            if not self._pause(url, shortest):
                return False
            self._robots[host] = self._rules(url)
        rules = self._robots[host][0]
        if rules is None:
            return False
        pause = max(shortest, float(rules.crawl_delay(USER_AGENT) or 0))
        if pause > _LONGEST_PAUSE or not rules.can_fetch(USER_AGENT, url):
            self._forbidden = True
            return False
        return self._pause(url, pause)

    def _closed(self, url: str) -> bool:
        return self._closed_until.get(_site(url), 0) > self._clock()

    def _rules(self, url: str) -> tuple[RobotFileParser | None, float]:
        """The host's rules, None while it does not answer: nothing is opened then."""
        rules, page = RobotFileParser(), self._fetch(urljoin(url, "/robots.txt"), ("text/",))
        self._close_refusing(page)
        # A site without rules may well have the page.
        self._status = NO_SUCH_HOST if page is not None and page.status == NO_SUCH_HOST else 0
        if page is not None and page.status == 200:
            rules.parse((html_text(page) or "").splitlines())
        elif page is not None and page.status in (404, 410):
            rules.parse([])  # It has no rules.
        elif page is not None and page.status not in _BUSY:
            rules.parse(["User-agent: *", "Disallow: /"])  # It shows them to nobody, so nothing is opened. That is an answer.
        else:
            return None, self._clock() + _FAILED_SECONDS
        return rules, self._clock() + _KEPT_SECONDS

    def _pause(self, url: str, seconds: float) -> bool:
        """Waits for this request's turn at the site; ``seconds`` later is the next one's. False where the site rests."""
        host = site_of(url) or ""
        left = self._take_turn(_site(url), next((site for site in LISTED_SITES if is_of(host, (site,))), None), seconds)
        if left is None or left == math.inf:
            self._forbidden = left is not None
            return False
        if left > 0:
            self._wait(left)
        return True

    def _own_turn(self, site: str, _listed: str | None, seconds: float) -> float:
        now = self._clock()
        at = max(now, self._next_at.get(site, 0))
        self._next_at[site] = at + seconds
        return at - now
