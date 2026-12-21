"""An album's original release year and, for a remaster, a remix or a named edition, its second year.

The original year is the release group's first-release year, remix albums included: a remix
filed as its own release group has its own first year. A second year is shown only for a
specific remaster, remix or named edition ("deluxe edition", "50th anniversary"), named in the
matched release's title or disambiguation or in the album's own title; a plain later pressing shows none. A year written beside that word wins
over the release date. Without a matched release, the album's tag year stands in for it.

A compilation's group, or a 2-in-1 group joining this album with another ("Cookin' /
Relaxin'"), first came out later than the album: it gives no original year.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

from music_app.services.musicbrainz_evidence import fold

_MARKER = re.compile(r"\b(?:(?P<remix>remix(?:ed|es)?)|(?P<remaster>re-?master(?:ed)?)|(?P<edition>super\s+deluxe"
                     r"|(?:deluxe|expanded|special|collector'?s|legacy|anniversary)\s+edition"
                     r"|\d+(?:st|nd|rd|th)\s+anniversary))\b", re.IGNORECASE)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
# Two albums' titles joined into one 2-in-1 group title.
_JOINED_TITLES = re.compile(r"\s+[/+]\s+")
# Only separators between a year and its word: "2011 Remaster", "Remastered 2011", "remaster, 2011".
_BETWEEN = re.compile(r"[\s,:/-]*(?:in\s+)?")


def _year(value: object) -> int | None:
    match = _YEAR.match(str(value or "").strip())
    return int(match.group()) if match else None


def _marker(texts: list[str]) -> tuple[str, int | None] | None:
    """The first remaster, remix or named-edition words in ``texts``, with the year written beside them."""
    for text in texts:
        for found in _MARKER.finditer(text):
            kind = "remix" if found["remix"] else "remaster" if found["remaster"] else "edition"
            before = re.search(rf"((?:19|20)\d\d){_BETWEEN.pattern}$", text[:found.start()])
            after = re.match(rf"{_BETWEEN.pattern}((?:19|20)\d\d)(?!\d)", text[found.end():])
            year = before or after
            return kind, int(year.group(1)) if year else None
    return None


def _collects_albums(group: Mapping[str, object], album_title: object) -> bool:
    """A compilation group, or a 2-in-1 group whose title joins this album's with another's."""
    if any(str(kind).casefold() == "compilation" for kind in group.get("secondary_types") or []):
        return True
    parts = [fold(part) for part in _JOINED_TITLES.split(str(group.get("title") or ""))]
    return len(parts) > 1 and fold(album_title) in parts


def album_years(group: Mapping[str, object] | None, release: Mapping[str, object] | None, *,
                album_title: object, tag_year: object) -> tuple[int | None, int | None, str | None]:
    """(original year, second year, 'remaster' | 'remix' | 'edition') for one album; Nones where unknown."""
    original = _year((group or {}).get("first_release_date"))
    if original is None or _collects_albums(group, album_title):
        return None, None, None
    texts = [str(value) for value in ((release or {}).get("disambiguation"), (release or {}).get("title"),
                                      album_title) if value]
    marker = _marker(texts)
    if marker is None:
        return original, None, None
    kind, named = marker
    edition = named or (_year(release.get("date")) if release else _year(tag_year))
    if edition is None or edition <= original:
        return original, None, None
    return original, edition, kind
