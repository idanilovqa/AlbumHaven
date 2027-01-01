"""Covers no database has, from the web pages already stored for the album. Free of charge: nothing is searched for here.

Our own bounded reader opens the page; the page must name the artist and the album, and the picture must stand on that
page. What it shows is then judged like any other cover (``cover_judgment``). Pages are data and never instructions.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin

from music_app.services.album_cover_candidate_publisher import _normalize_public_http_url
from music_app.services.album_research_check import web_address
from music_app.services.album_research_links import site_of
from music_app.services.album_research_pages import page_text, read_bytes
from music_app.services.musicbrainz_evidence import fold

# The pictures of one page, and of all pages.
_PAGE_PICTURES, _COVERS = 2, 6
_HTML = ("text/html", "application/xhtml")
_FILES = (".jpg", ".jpeg", ".png", ".webp")

ReadBytes = Callable[[str, tuple[str, ...]], "tuple[str, str, bytes] | None"]


@dataclass(frozen=True)
class WebPage:
    """A page our own reader opened: its text with its titles, and its pictures as address to the words beside it, the
    one the page names as its own first."""

    url: str
    title: str
    text: str
    pictures: dict[str, str]

    def says(self, *wanted: object) -> bool:
        text = f" {fold(self.text)} "
        return all((words := fold(part)) and f" {words} " in text for part in wanted)


class _Pictures(HTMLParser):
    def __init__(self, url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._url = url
        self._in_title = False
        self.own: dict[str, str] = {}
        self.shown: dict[str, str] = {}
        self.titles: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        get = lambda name: values.get(name, "")  # noqa: E731
        self._in_title = tag == "title"
        named = (get("property") or get("name") or get("itemprop")).casefold()
        if tag == "meta" and named in ("og:image", "og:image:secure_url", "twitter:image", "image"):
            self._add(self.own, get("content"), "")
        elif tag == "meta" and named == "og:title":
            self.titles.append(get("content"))
        elif tag == "link" and get("rel").casefold() == "image_src":
            self._add(self.own, get("href"), "")
        elif tag == "img":
            self._add(self.shown, get("src") or get("data-src"), f"{get('alt')} {get('title')}")
        elif tag == "a" and get("href").split("?")[0].casefold().endswith(_FILES):
            self._add(self.shown, get("href"), get("title"))  # The full-size file behind a small one.

    def handle_endtag(self, tag: str) -> None:
        self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.titles.append(data)

    def _add(self, found: dict[str, str], address: str, words: str) -> None:
        try:
            url = web_address(urljoin(self._url, address)) if address else None
        except ValueError:
            return
        if url and len(found) < 400:
            found.setdefault(url, words)


def read_web_page(url: object, read: ReadBytes = read_bytes) -> WebPage | None:
    address = web_address(url)
    found = read(address, _HTML) if address else None
    if found is None:
        return None
    _kind, charset, body = found
    try:
        html = body.decode(charset, "replace")
    except LookupError:
        html = body.decode("utf-8", "replace")
    pictures = _Pictures(address)
    pictures.feed(html)
    pictures.close()
    title = " \n ".join(dict.fromkeys(" ".join(title.split()) for title in pictures.titles))
    return WebPage(address, title, f"{title}\n{page_text(html)}", {**pictures.own, **{
        url: words for url, words in pictures.shown.items() if words.strip() or url not in pictures.own}})


def _titles(title: object) -> tuple[str, ...]:
    """The title, and the title without what stands in brackets at its end: a page seldom writes "(Demo)" or "[Live]"."""
    full = str(title or "")
    bare = re.sub(r"\s*[(\[][^()\[\]]*[)\]]\s*$", "", full).strip()
    return (full, bare) if bare and bare != full else (full,)


def covers_on(page: WebPage | None, artist: object, title: object) -> list[dict[str, object]]:
    """The pictures of a page about the album that may be its cover: the page's first picture and those whose words name the album. ``named``: the page's own title or the words beside the picture
    name the album. A page that only lists it among others proves nothing about a picture without text."""
    if page is None or not any(page.says(artist, name) for name in _titles(title)):
        return []
    titled = [url for url, words in page.pictures.items() if _names_album(words, artist, title)]
    likely = list(dict.fromkeys([*list(page.pictures)[:1], *titled]))[:_PAGE_PICTURES]
    whole_page = _names_album(page.title, artist, title)
    # In the form the found covers are kept in, so an address that may not be kept there is no cover either.
    return [{"page": page.url, "image": image, "site": site_of(page.url), "named": whole_page or url in titled}
            for url in likely if (image := _normalize_public_http_url(url))]


def _names_album(words: str, artist: object, title: object) -> bool:
    """An album named like its artist must be written twice: once is the artist."""
    name = fold(title)
    times = len(re.findall(rf"(?<!\w){re.escape(name)}(?!\w)", fold(words))) if name else 0
    return times >= (2 if name == fold(artist) else 1)


def stored_page_covers(urls: Sequence[str], artist: object, title: object, read: ReadBytes = read_bytes) -> list[dict[str, object]]:
    """The pictures on the pages album research already keeps for the album."""
    return [cover for url in urls for cover in covers_on(read_web_page(url, read), artist, title)][:_COVERS]


def search_signature(artist: object, title: object, release: object) -> str:
    """What an answer of an earlier, paid web search is about: with another artist, title or matched release it no
    longer counts."""
    return hashlib.md5(json.dumps([str(artist or ""), str(title or ""), str(release or "")], ensure_ascii=False).encode(),
                       usedforsecurity=False).hexdigest()
