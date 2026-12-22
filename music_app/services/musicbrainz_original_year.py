"""An album's original release year and, for a remix, its second year.

The original year is the release group's first-release year, whatever edition is chosen: a remaster, a deluxe or
anniversary edition and a plain later pressing show it alone. A second year is shown only for an edition that is
a remix and says so: its release group is a remix, or its title or disambiguation names one ("2011 remix"). A
year written beside that word wins over the release date.

A 2-in-1 group joining this album with another ("Cookin' / Relaxin'") first came out later than either: it gives
no original year. Nor does a compilation's group the files are tagged earlier than: the album is older than it.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

from music_app.services.musicbrainz_evidence import fold

_REMIX = re.compile(r"\bremix(?:ed|es)?\b", re.IGNORECASE)
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
# Two albums' titles joined into one 2-in-1 group title.
_JOINED_TITLES = re.compile(r"\s+[/+]\s+")
# Between a year and the word: separators and the mix's kind ("2011 Remix", "2011 stereo remix", "remixed in 2011").
_BETWEEN = r"[\s,:/-]*(?:(?:in|stereo|mono)\s+)?"


def _year(value: object) -> int | None:
    match = _YEAR.match(str(value or "").strip())
    return int(match.group()) if match else None


def _remix(group: Mapping[str, object], release: Mapping[str, object]) -> tuple[bool, int | None]:
    """Whether the chosen release is a remix, and the year written beside the word."""
    for text in (str(release.get("disambiguation") or ""), str(release.get("title") or "")):
        for found in _REMIX.finditer(text):
            before = re.search(rf"((?:19|20)\d\d){_BETWEEN}$", text[:found.start()], re.IGNORECASE)
            after = re.match(rf"{_BETWEEN}((?:19|20)\d\d)(?!\d)", text[found.end():], re.IGNORECASE)
            year = before or after
            return True, int(year.group(1)) if year else None
    return any(str(kind).casefold() == "remix" for kind in group.get("secondary_types") or []), None


def _joins_albums(group: Mapping[str, object], album_title: object) -> bool:
    """A 2-in-1 group, its title joining this album's with another's."""
    parts = [fold(part) for part in _JOINED_TITLES.split(str(group.get("title") or ""))]
    return len(parts) > 1 and fold(album_title) in parts


def _later_compilation(group: Mapping[str, object], original: int, tag_year: object) -> bool:
    tagged = _year(tag_year)
    return tagged is not None and tagged < original and any(
        str(kind).casefold() == "compilation" for kind in group.get("secondary_types") or [])


def album_years(group: Mapping[str, object] | None, release: Mapping[str, object] | None, *,
                album_title: object, tag_year: object = None) -> tuple[int | None, int | None, str | None]:
    """(original year, second year, 'remix') for one album; Nones where unknown. The kind column also holds the
    'remaster' and 'edition' of decisions stored before this rule."""
    original = _year((group or {}).get("first_release_date"))
    if original is None or _joins_albums(group, album_title) or _later_compilation(group, original, tag_year):
        return None, None, None
    remix, named = _remix(group, release) if release else (False, None)
    edition = (named or _year(release.get("date"))) if remix else None
    if edition is None or edition <= original:
        return original, None, None
    return original, edition, "remix"
