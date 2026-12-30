"""The album page of a music site, read from its source by the site's own layout: for the sites whose pages no program may
download, so that their source, pasted by the library owner, gives what a download would.

``ALBUM_PAGES`` is the pool: a site's host to the reader of its album page. Each reader answers
``{title, artist, tracks: [{disc, title, length in milliseconds}], lineup: [{name, role, written}], label, catalogue_number,
date}`` or None when the source is not such a page. Nothing here is trusted by itself: every value is held against the
page's text afterwards (``album_research_check``).
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from html.parser import HTMLParser

from music_app.services.music_sites import known_site

_CLOCK = re.compile(r"^(?:(\d{1,2}):)?(\d{1,3}):([0-5]\d)$")
_DISC = re.compile(r"\b(?:disc|disk|cd|диск)\W*(\d{1,2})\b", re.IGNORECASE)
# How the names of the months begin, in English and in any case of Russian.
_MONTHS = ("jan|янв", "feb|фев", "mar|мар", "apr|апр", "may|ма[йяе]", "jun|июн", "jul|июл", "aug|авг", "sep|сен", "oct|окт", "nov|ноя", "dec|дек")
_SKIPPED = frozenset({"script", "style", "noscript", "template"})
_TRACK_LIMIT = 200


def months_named(words: str) -> list[int]:
    """The months ``words``, in small letters, names: 1 to 12, in their order in a year."""
    return [month for month, name in enumerate(_MONTHS, 1) if re.search(rf"\b(?:{name})[^\W\d_]*\b", words)]


def written_day(text: object) -> str | None:
    """A date as pages write it ("March 3rd, 1998", "3 March 1998", "1998-03-03", "1998") as YYYY, YYYY-MM or YYYY-MM-DD."""
    words = " ".join(str(text or "").replace(",", " ").split()).casefold()
    if found := re.search(r"\b([12]\d{3})(?:-(\d{2})(?:-(\d{2}))?)?\b", words):
        year = found[1]
        month = next(iter(months_named(words)), None)
        if found[2] or month is None:
            return "-".join(filter(None, found.groups()))
        day = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\b(?!:)", words.replace(year, " "))
        return f"{year}-{month:02}" + (f"-{int(day[1]):02}" if day and 1 <= int(day[1]) <= 31 else "")
    return None


class _Cells(HTMLParser):
    """The source as its tables' rows and its definition lists: nothing is run or shown, scripts and styles are dropped."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[tuple[str, list[str]]] = []  # The classes of a row with those of its table, and its cells.
        self.terms: list[tuple[str, str]] = []
        self.headings: dict[str, str] = {}  # By class.
        self._skipping = 0
        self._tables: list[str] = []
        self._row: tuple[str, list[str]] | None = None
        self._text: list[str] | None = None
        self._kind = self._heading = ""
        self._term = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        classes = dict(attrs).get("class") or ""
        if tag in _SKIPPED:
            self._skipping += 1
        elif tag == "table":
            self._tables.append(classes)
        elif tag == "tr":
            self._row = (f"{classes} {' '.join(self._tables[-1:])}", [])
        elif tag in ("td", "th", "dt", "dd") or tag in ("h1", "h2") and classes:
            self._text, self._kind, self._heading = [], tag, classes

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED:
            self._skipping = max(0, self._skipping - 1)
        elif tag == "table" and self._tables:
            self._tables.pop()
        elif tag == "tr" and self._row:
            self.rows.append(self._row)
            self._row = None
        elif self._text is not None and tag == self._kind:
            text, self._text = " ".join("".join(self._text).split()), None
            if tag in ("td", "th") and self._row:
                self._row[1].append(text)
            elif tag == "dt":
                self._term = text
            elif tag == "dd":
                self.terms.append((self._term.rstrip(":").casefold(), text))
            elif text:
                for name in self._heading.split():
                    self.headings.setdefault(name, text)

    def handle_data(self, data: str) -> None:
        if self._text is not None and not self._skipping:
            self._text.append(data)


def _milliseconds(text: str) -> int | None:
    clock = _CLOCK.match(text.strip())
    return ((int(clock[1] or 0) * 60 + int(clock[2])) * 60 + int(clock[3])) * 1000 if clock else None


def _metal_archives(source: str) -> dict[str, object] | None:
    """The album page of Metal Archives: the name over the band's, a list of terms (date, catalogue number, label), the
    track table with a row for each disc, and the line-up tables, which repeat the band's members on every tab."""
    page = _Cells()
    page.feed(source)
    page.close()
    tracks: list[dict[str, object]] = []
    disc = 1
    for classes, cells in page.rows:
        if "table_lyrics" not in classes:
            continue
        if "discRow" in classes:
            if (found := _DISC.search(" ".join(cells))) and tracks:
                disc = int(found[1])
        elif len(cells) >= 3 and re.fullmatch(r"\d{1,3}\.?", cells[0].strip()) and cells[1]:
            tracks.append({"disc": disc, "title": cells[1][:512], "length": _milliseconds(cells[2])})
    people = list(dict.fromkeys((cells[0], cells[1]) for classes, cells in page.rows
                                if "lineupRow" in classes and len(cells) >= 2 and cells[0]))
    terms = dict(reversed(page.terms))
    title = page.headings.get("album_name")
    if not title or not tracks and not people:
        return None
    return {"title": title, "artist": page.headings.get("band_name"), "tracks": tracks[:_TRACK_LIMIT],
            "lineup": [{"name": name, "role": role, "written": role} for name, role in people],
            "label": terms.get("label"), "catalogue_number": terms.get("catalog id"), "date": written_day(terms.get("release date"))}


ALBUM_PAGES: Mapping[str, Callable[[str], dict[str, object] | None]] = {"metal-archives.com": _metal_archives}


def album_page(host: str, source: str) -> dict[str, object] | None:
    """What the site's own layout gives of ``source``; None for a site without a reader here, or another kind of page."""
    reader = ALBUM_PAGES.get(known_site(host) or "")
    return reader(source) if reader else None


__all__ = ["ALBUM_PAGES", "album_page", "months_named", "written_day"]
