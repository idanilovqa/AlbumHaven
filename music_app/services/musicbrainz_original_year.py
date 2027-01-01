"""An album's original release year and, for a remix, its second year.

The original year is the release group's first-release year, whatever edition is chosen: a remaster, a deluxe or
anniversary edition and a plain later pressing show it alone. A second year is shown only for an edition that is
a remix and says so: its release group is a remix, or its title or disambiguation names one ("2011 remix"). A
year written beside that word wins over the release date.

A new recording of the album is a release of its own: an edition whose title, note or songs' notes say so
(``new_recording_years``) has the new recording's year as its original year, and so has the album beside a demo of
that title. Other song lengths alone prove nothing: such an edition keeps the group's year.

A 2-in-1 group joining this album with another ("Cookin' / Relaxin'") first came out later than either: it gives
no original year. The tag's year plays no part.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping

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


# An edition recorded anew, as MusicBrainz words it.
_NEW_RECORDING = re.compile(
    r"\bre-?\s?record(?:ed|ings?)\b|\bnew(?:ly)? record(?:ed|ings?)\b|\bremake\b|\brevisited\b"
    r"|\bперезапис\w*|\bнов(?:ая|ые) (?:верси[яи]|запис[ьи])", re.IGNORECASE)
_DEMO = re.compile(r"\bdemos?\b", re.IGNORECASE)
# Beside the word: only some of it was recorded anew ("re-recorded bass and drums"), or none of it.
_PARTLY = re.compile(r"\b(?:not|non|no|without|before|original|partial(?:ly)?|partly|some|part|with|plus|and|includ\w+"
                     r"|bonus|extras?|tracks?|vocals?|drums?|bass|guitars?|keyboards?|strings)\b|[+&]", re.IGNORECASE)


def _says(pattern: re.Pattern[str], text: object) -> tuple[bool, int | None]:
    """Whether a text says it of the whole edition, and the year written beside the word."""
    text = str(text or "")
    found = pattern.search(text)
    if not found or _PARTLY.search(text):
        return False, None
    before = re.search(r"((?:19|20)\d\d)[\s,:/-]*$", text[:found.start()])
    after = re.match(r"[\s,:/(-]*(?:(?:in|from)\s+)?((?:19|20)\d\d)(?!\d)", text[found.end():], re.IGNORECASE)
    year = before or after
    return True, int(year.group(1)) if year else None


def _edition_says(pattern: re.Pattern[str], edition: Mapping[str, object], group_title: object) -> tuple[bool, int | None]:
    """By its note, or its title where the word is not the album's own ("Harbour Revisited")."""
    said = _says(pattern, edition.get("disambiguation"))
    return said if said[0] or pattern.search(str(group_title or "")) else _says(pattern, edition.get("title"))


def _songs(edition: Mapping[str, object]) -> list[Mapping[str, object]]:
    return [track for medium in edition.get("media") or [] for track in medium.get("tracks") or []]


def _songs_say(edition: Mapping[str, object]) -> tuple[bool, int | None]:
    """Whether the notes of more than half of its songs' recordings say it, and the year most of them name."""
    songs = _songs(edition)
    said = [year for held, year in (_says(_NEW_RECORDING, song.get("recording_note")) for song in songs) if held]
    named = Counter(year for year in said if year)
    return 2 * len(said) > len(songs), named.most_common(1)[0][0] if named else None


def _same_takes(edition: Mapping[str, object], other: Mapping[str, object]) -> bool:
    """Whether each of its songs lasts, place by place, as long as the other edition's (2 s)."""
    songs, others = _songs(edition), _songs(other)
    return 0 < len(songs) <= len(others) and all(
        song.get("length") and its.get("length") and abs(song["length"] - its["length"]) <= 2000
        for song, its in zip(songs, others))


def new_recording_years(editions: Iterable[Mapping[str, object]], group_title: object) -> dict[object, int]:
    """Of a release group's editions (its browse), the year of each that is a new recording: the year beside the word,
    else of the first edition so named with those recordings; its silent reissues have it too. Where the group opens
    with a demo of the album, each edition holding none of the demo's recordings has the year of the first edition
    that is no demo. An edition lasting song for song as one from before that year is the first recording, whatever
    its note says."""
    editions = list(editions)
    held = {edition["id"]: {song.get("recording_id") for song in _songs(edition)} - {None} for edition in editions}
    dated = {edition["id"]: year for edition in editions if (year := _year(edition.get("date")))}
    named_years = {}
    for edition in editions:
        said, named = _edition_says(_NEW_RECORDING, edition, group_title)
        if not said or not named:
            by_songs, songs_year = _songs_say(edition)
            said, named = said or by_songs, named or songs_year
        if said:
            named_years[edition["id"]] = named
    years = {}
    for mbid, named in named_years.items():
        own = held[mbid]
        same = [year for other, year in dated.items()
                if other == mbid or other in named_years and 2 * len(own & held[other]) > len(own) > 0]
        if year := named or min(same, default=None):
            years[mbid] = year
    demos = {edition["id"] for edition in editions if _edition_says(_DEMO, edition, group_title)[0]}
    first = min((year for mbid, year in dated.items() if mbid not in demos), default=None)
    if first and any(dated.get(mbid, first) < first for mbid in demos):
        demo_songs = set().union(*(held[mbid] for mbid in demos))
        for mbid, songs in held.items():
            if mbid not in demos and songs and demo_songs and not songs & demo_songs:
                years.setdefault(mbid, first)
    proven = {edition["id"]: year for edition in editions if (year := years.get(edition["id"]))
              and not any(_same_takes(edition, other) for other in editions
                          if other["id"] not in years and dated.get(other["id"], year) < year)}
    # A reissue of the new recording that says nothing of it.
    alike = {mbid: year for mbid, songs in held.items() if mbid not in years
             for other, year in proven.items() if 2 * len(songs & held[other]) > len(songs)}
    return {**alike, **proven}


def _joins_albums(group: Mapping[str, object], album_title: object) -> bool:
    """A 2-in-1 group, its title joining this album's with another's."""
    parts = [fold(part) for part in _JOINED_TITLES.split(str(group.get("title") or ""))]
    return len(parts) > 1 and fold(album_title) in parts


def album_years(group: Mapping[str, object] | None, release: Mapping[str, object] | None, *,
                album_title: object) -> tuple[int | None, int | None, str | None]:
    """(original year, second year, 'remix') for one album; Nones where unknown. The kind column also holds the
    'remaster' and 'edition' of decisions stored before this rule. ``release`` may carry its stored
    ``new_recording_year``."""
    original = _year((group or {}).get("first_release_date"))
    if original is None or _joins_albums(group, album_title):
        return None, None, None
    original = max(original, int((release or {}).get("new_recording_year") or 0))
    remix, named = _remix(group, release) if release else (False, None)
    edition = (named or _year(release.get("date"))) if remix else None
    if edition is None or edition <= original:
        return original, None, None
    return original, edition, "remix"
