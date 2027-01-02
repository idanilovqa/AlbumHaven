"""Lists of notable new albums kept by people: Wikipedia's "List of <year> albums" and Apple Music's most played.

They say which albums are worth listing (owner, 2027-01-01); MusicBrainz and Discogs then give the facts.
"""
from __future__ import annotations

import html
import json
import re
import urllib.parse
from collections.abc import Callable, Iterator
from datetime import date, timedelta

from music_app.services.release_announcements import Announcement
from music_app.services.release_genres import genre_for_tags, is_excluded

PAST_DAYS, AHEAD_DAYS = 90, 365
APPLE_MOST_PLAYED = "https://rss.marketingtools.apple.com/api/v2/us/music/most-played/100/albums.json"
_WIKIPEDIA = "https://en.wikipedia.org/wiki/{page}?action=raw"
_MONTHS = {name: number for number, name in enumerate(
    "January February March April May June July August September October November December".split(), 1)}
_HALF_YEAR = re.compile(r"\[\[(List of \d{4} albums \([^\]|]+\))")
_NOTES = re.compile(r"<!--.*?-->|<ref[^>/]*/>|<ref\b.*?</ref>", re.S | re.I)
_DAY = re.compile(r"^(" + "|".join(_MONTHS) + r")\s*(?:<br\s*/?>|\s)\s*(\d{1,2})$", re.I)
_CELL_STYLE = re.compile(r"^(?:\s*[\w-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s|\"']+))+\s*\|(?!\|)")
# Not new music, or no album.
_LEFT_OUT = re.compile(r"\b(?:unplugged|live (?:at|in|from)|remix(?:es|ed)?|deluxe|anniversary|greatest hits|soundtrack|karaoke|dj mix|tour live)\b", re.I)


def _cell_text(cell: str) -> str:
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", _CELL_STYLE.sub("", cell))
    text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    return " ".join(html.unescape(re.sub(r"<[^>]+>|'{2,}", "", text)).split())


def wikipedia_albums(wikitext: str, year: int) -> Iterator[tuple[date, str, str]]:
    """Each dated row's day, artist and title. A day is a header cell that stands for the rows below it."""
    day: date | None = None
    for table in re.findall(r"^\{\|.*?^\|\}", _NOTES.sub("", wikitext), re.S | re.M):
        day = None
        for row in re.split(r"^\|-.*$", table, flags=re.M)[1:]:
            cells = []
            for line in row.splitlines():
                if line.startswith("!"):
                    dated = _DAY.match(re.sub(r"^.*\|(?!\|)", "", line[1:]).strip())
                    if dated:
                        try:
                            day = date(year, _MONTHS[dated[1].capitalize()], int(dated[2]))
                        except ValueError:
                            day = None
                elif line.startswith("|") and not line.startswith(("|+", "|}")):
                    cells += re.split(r"\|\|", line[1:])
            # The title is the cell in italics, the artist the one before it: some tables start a row with an empty cell.
            at = next((index for index, cell in enumerate(cells) if index and "''" in cell), None)
            artist, title = (_cell_text(cells[at - 1]), _cell_text(cells[at])) if at else ("", "")
            if day and artist and title:
                yield day, artist, title


def _listed(source: str, day: date, artist: str, title: str, genre: str, today: date) -> Announcement | None:
    if not today - timedelta(days=PAST_DAYS) <= day <= today + timedelta(days=AHEAD_DAYS) or _LEFT_OUT.search(title) or artist == "Various Artists":
        return None
    return Announcement(source, artist, title, day, "EP" if re.search(r"\bEP$", title) else "Album", genre, today)


def read_wikipedia(fetch_text: Callable[[str], str], today: date) -> list[Announcement]:
    """The pages that cover the days listed: a year is one page until it is split into halves."""
    found = []
    for year in sorted({(today - timedelta(days=PAST_DAYS)).year, today.year}):
        def page(name: str) -> str:
            return fetch_text(_WIKIPEDIA.format(page=urllib.parse.quote(name.replace(" ", "_"), safe="()")))

        text = page(f"List of {year} albums")
        halves = list(dict.fromkeys(_HALF_YEAR.findall(text))) if "wikitable" not in text else []
        halves = [name for name in halves if name.startswith(f"List of {year} ")
                  and ("July" in name or today - timedelta(days=PAST_DAYS) <= date(year, 6, 30))]
        for document in [page(name) for name in halves[:2]] or [text]:
            found += [_listed("Wikipedia", day, artist, title, "", today) for day, artist, title in wikipedia_albums(document, year)]
    return [album for album in found if album is not None]


def read_most_played(fetch_text: Callable[[str], str], today: date) -> list[Announcement]:
    found = []
    for album in json.loads(fetch_text(APPLE_MOST_PLAYED))["feed"]["results"]:
        genres = [str(genre.get("name") or "") for genre in album.get("genres") or [] if genre.get("name") != "Music"]
        try:
            day = date.fromisoformat(str(album.get("releaseDate") or ""))
        except ValueError:
            continue
        if not is_excluded(genres):
            title = re.sub(r"\s+-\s+(?:EP|Single)$", "", str(album["name"]))
            found.append(_listed("Apple Music", day, str(album["artistName"]), title, genre_for_tags(genres), today))
    return [album for album in found if album is not None]


CALENDARS = (("Wikipedia", read_wikipedia), ("Apple Music", read_most_played))
