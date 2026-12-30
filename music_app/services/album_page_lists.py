"""Sites that publish the addresses of all their album pages: the list is kept in this database, an album is looked up in
it by artist and title, and only the few pages that carry both names are opened. The site's own search is never used.

A list is read in by hand (``scripts/load_album_page_list.py``), slowly, and again only where a file of it changed. A site
that turns this program away is left out at once, and nothing tries to get around it.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
import zlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from xml.etree import ElementTree

from music_app.services.album_asked_names import asked_names
from music_app.services.album_linked_pages import LinkedPages, Look
from music_app.services.album_page_match import is_various
from music_app.services.album_research_check import _same_address, check_given_page
from music_app.services.album_research_pages import Page, html_text, page_text

PAGES_OPENED = 3
_FILE_BYTES = 40_000_000
_SHORTEST_NAME, _SHORTEST_TITLE = 4, 7
_BRACKETS = re.compile(r"[(\[].*?[)\]]")
_YEAR = re.compile(r"(?:19|20)\d\d")
_CYRILLIC = {**dict(zip("абвгдеёзийклмнопрстуфхцчшщъыьэюя", (
    "a", "b", "v", "g", "d", "e", "e", "z", "i", "i", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f", "kh", "c", "ch", "sh",
    "shch", "", "y", "", "e", "yu", "ya"))), "ж": "zh"}
_LETTERS = str.maketrans({**_CYRILLIC, "ø": "o", "æ": "ae", "œ": "oe", "ß": "ss", "đ": "d", "ð": "d", "þ": "th", "ł": "l", "ı": "i"})
# A list's addresses and the files' tags write some sounds in different ways: both get one form.
_ONE_FORM = (("shch", "sh"), ("sch", "sh"), ("kh", "h"), ("ts", "c"), ("yo", "e"), ("ju", "yu"), ("ja", "ya"), ("j", "i"), ("y", "i"))


@dataclass(frozen=True)
class PageList:
    index: str  # The address that names the files of the list.
    file: re.Pattern[str]  # What such a file's address looks like: nothing else the index names is opened.
    page: re.Pattern[str]  # An album page's address: slug and number.
    address: str  # The same, to be filled in.


PAGE_LISTS = {"musify.club": PageList(
    index="https://musify.club/sitemap/index.xml",
    file=re.compile(r"https://musify\.club/sitemap/release\d{1,3}\.xml(?:\.gz)?"),
    page=re.compile(r"https://musify\.club/release/([a-z0-9-]{1,1000})-(\d{1,15})"),
    address="https://musify.club/release/{slug}-{number}")}


def folded(text: object) -> str:
    """The letters and digits of a name in the one form that a list's address and the files' tags share."""
    text = unicodedata.normalize("NFKC", str(text or "")).lower().translate(_LETTERS)
    text = "".join(letter for letter in unicodedata.normalize("NFKD", text) if not unicodedata.combining(letter)).translate(_LETTERS)
    text = re.sub(r"['\u2019\u2018`\u00b4.]", "", text)  # An address leaves these out and joins what stood beside them.
    for written, form in _ONE_FORM:
        text = text.replace(written, form)
    return re.sub(r"[^a-z0-9]+", "", text)


def name_key(name: str) -> int:
    return int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), "big", signed=True)


def album_keys(artist: object, title: object) -> list[int]:
    """What an album's page can be listed under: artist and title, the title also without its brackets. A title alone only
    for various artists, whom an address leaves out."""
    by, bare = folded(artist), _BRACKETS.sub(" ", str(title or ""))
    names = {by + folded(name) for name in (title, bare) if by and len(folded(name)) >= 2 or len(folded(name)) >= _SHORTEST_NAME}
    if is_various(artist):
        names |= {name for part in (title, bare) if len(name := folded(part)) >= _SHORTEST_TITLE}
    return sorted(name_key(name) for name in names if len(name) >= _SHORTEST_NAME)


def listed_pages(site: PageList, text: str) -> list[dict[str, object]]:
    """The album pages one file of the list names: {number, slug, year, key}."""
    pages = {}
    for slug, number in site.page.findall(text):
        name, _dash, last = slug.rpartition("-")
        year = int(last) if name and _YEAR.fullmatch(last) else None
        pages[int(number)] = {"number": int(number), "slug": slug, "year": year, "key": name_key(folded(name if year else slug))}
    return list(pages.values())


def files_of(site: PageList, text: str) -> list[tuple[str, str | None]]:
    """The files the index names, each with when it changed."""
    try:
        root = ElementTree.fromstring(text.encode())
    except ElementTree.ParseError:
        return []
    found = []
    for entry in root:
        parts = {part.tag.rpartition("}")[2]: (part.text or "").strip() for part in entry}
        if site.file.fullmatch(parts.get("loc", "")):
            found.append((parts["loc"], parts.get("lastmod") or None))
    return found


def file_text(body: bytes) -> str:
    """One file of a list, packed or not. Never a part of one: ``ListUnavailable`` when it broke off or is too long."""
    if body[:2] == b"\x1f\x8b":
        unpacking = zlib.decompressobj(zlib.MAX_WBITS | 16)
        try:
            body = unpacking.decompress(body, _FILE_BYTES)
        except zlib.error:
            raise ListUnavailable("A file could not be unpacked.") from None
        if not unpacking.eof or unpacking.unused_data.strip(b"\0"):
            raise ListUnavailable("A file is not whole, or too long.")
    if len(body) > _FILE_BYTES:
        raise ListUnavailable("A file is too long.")
    return body.decode("utf-8", "replace")


class PageListLook:
    """The step of the free look that finds an album in the kept lists.

    A site that lets this program in no more rests, longer after each refusal, and is then tried with one page (``turned_away``
    of the store). An album it lists waits for it, or is told as ``unasked`` where the site stays left out."""

    def __init__(self, store, linked: LinkedPages) -> None:
        self._store, self._linked = store, linked

    def look(self, album: Mapping[str, object]) -> Look:
        found: list[dict[str, object]] = []
        waits: list[float] = []
        refused = {_same_address(url) for url in album.get("rejected") or []}
        keys = sorted({key for artist, title in asked_names(album) for key in album_keys(artist, title)})
        unasked = False
        for listed in self._store.whole_lists():
            site, refusals = str(listed["site"]), int(listed["refusals"])
            if site not in PAGE_LISTS:
                continue
            addresses = self._store.listed_addresses(site, keys, album.get("corrected_year") or album.get("year"), PAGES_OPENED)
            urls = [url for url in addresses if _same_address(url) not in refused]
            if urls and (listed["state"] == "refused" or listed["rests"]):
                unasked = True
                waits += [float(listed["rests"])] if listed["rests"] else []
                continue
            if urls and refusals:
                self._linked.reopen(urls[0])
            for url in urls:
                page, again = self._linked.read(url)
                # Silence is no refusal, but after one the site is let off only by a page.
                if self._linked.closed(url) or refusals and again is not None:
                    unasked, rests = True, self._store.turned_away(site)
                    waits += [rests] if rests else []
                    break
                if again is not None:
                    waits.append(again)
                    break  # The rest of its pages would not answer either.
                if page is None:
                    continue
                if refusals:
                    self._store.let_in(site)
                    refusals = 0
                checked = check_given_page(url, page_text(html_text(page)), album)
                if checked["proves_album"]:
                    return Look(proven=checked)
                if checked["names_album"]:
                    found.append(checked)
        return Look(found=tuple(found), again=min(waits, default=None), unasked=unasked)


class ListRefused(Exception):
    """The site turned the program away."""


class ListUnavailable(Exception):
    """A file did not answer, or was no list: what was read before stays."""


def load_list(site: str, store, fetch: Callable[[str], Page | None], *, wait: Callable[[], object], said: Callable[[str], object] = print,
              every_file: bool = False) -> int:
    """Reads the site's list in, one file after another with ``wait`` between them; how many addresses it read. Progress is
    kept, so a stopped run goes on with the files it had not read."""
    wanted = PAGE_LISTS[site]
    was_whole = site in store.loaded_lists()
    try:
        files = files_of(wanted, _body(fetch(wanted.index)))
        if not files:
            raise ListUnavailable("The index names no file of album pages.")
        store.start_list(site)  # Only now: a site that still refuses makes no album wait.
        known = {} if every_file else store.list_files(site)
        changed = [(address, when) for address, when in files if address not in known or when is None or when != known[address]]
        store.list_progress(site, total=len(files), read=len(files) - len(changed))
        said(f"{len(files)} files, {len(changed)} new or changed.")
        read = 0
        for place, (address, when) in enumerate(changed, len(files) - len(changed) + 1):
            wait()
            pages = listed_pages(wanted, _body(fetch(address)))
            if not pages:
                raise ListUnavailable(f"File {place} names no album page.")
            store.save_list_file(site, address, when, pages)
            store.list_progress(site, total=len(files), read=place)
            read += len(pages)
            said(f"File {place} of {len(files)}: {len(pages)} addresses.")
    except ListRefused:
        (store.turned_away if was_whole else store.leave_out)(site)  # The addresses it has stay good.
        raise
    store.finish_list(site, gained=bool(read) or not was_whole)
    return read


def _body(page: Page | None) -> str:
    if page is not None and page.status in (401, 403):
        raise ListRefused(f"The site answered {page.status}.")
    if page is None or page.status != 200:
        raise ListUnavailable("It did not answer." if page is None else f"It answered {page.status}.")
    return file_text(page.body)


def address_of(site: str, slug: str, number: int) -> str:
    return PAGE_LISTS[site].address.format(slug=slug, number=number)


__all__ = ["PAGE_LISTS", "ListRefused", "ListUnavailable", "PageListLook", "address_of", "album_keys", "files_of", "folded",
           "file_text", "listed_pages", "load_list"]
