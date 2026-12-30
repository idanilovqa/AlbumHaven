"""The MusicBrainz pages a contribution opens, and the only form fields Album Haven fills in on them.

Two forms take prepared values. Their documentation, read on 2026-12-22 and 2026-12-26:

* "Add release", a POST: https://musicbrainz.org/doc/Development/Seeding/Release_Editor
* "Add artist", a GET: https://musicbrainz.org/doc/Development/Seeding/Artist_Editor (``edit-artist.name`` is the
  example of https://musicbrainz.org/doc/Development/Seeding). Its link fields need a link type's number that
  neither page lists, so no link is filled in.

Every other page (an existing release, artist, recording or release group) has no documented way in, so it is opened
as it is and its values are shown for copying. The release editor's documented ``redirect_uri`` is added by the
browser (it alone knows this app's address): MusicBrainz sends the browser back there with ``release_mbid``, and the
review says that MusicBrainz is given the address. The artist editor documents no such return. Nothing here sends a
request; the user's browser opens the page.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

MUSICBRAINZ = "https://musicbrainz.org"
RELEASE_FORM = {"method": "post", "url": f"{MUSICBRAINZ}/release/add"}
ARTIST_FORM = {"method": "get", "url": f"{MUSICBRAINZ}/artist/create"}
VARIOUS_ARTISTS_NAME = "Various Artists"

# Stands for a place in a list the browser numbers from 0 among the values left on: MusicBrainz takes no gaps.
PLACE = "{}"
_CREDIT = r"artist_credit\.names\.\d+\.(?:mbid|name|artist\.name|join_phrase)"
_FIELDS = {
    "post": re.compile(rf"""(?:name|release_group|type|barcode|status
        |{_CREDIT}
        |events\.0\.(?:date\.(?:year|month|day)|country)
        |labels\.\{{\}}\.(?:mbid|name|catalog_number)
        |mediums\.\{{\}}\.(?:format|name)
        |mediums\.\{{\}}\.track\.\d+\.(?:name|number|length|{_CREDIT})
        |urls\.\{{\}}\.url)""", re.VERBOSE),
    "get": re.compile(r"""edit-artist\.(?:name|type_id|area\.name
        |period\.(?:begin|end)_date\.(?:year|month|day))""", re.VERBOSE),
}
_PRIVATE = re.compile(r"[\x00-\x1f\x7f]|^\s*(?:[A-Za-z]:[\\/]|\\\\|file:|~?/[^/\s]+/)", re.IGNORECASE)

# Discogs format names in MusicBrainz's words; one that is not here is left for the user.
_FORMATS = {
    "cd": "CD", "cdr": "CD-R", "vinyl": "Vinyl", "cassette": "Cassette", "file": "Digital Media", "dvd": "DVD",
    "blu-ray": "Blu-ray", "sacd": "SACD", "shellac": "Shellac", "flexi-disc": "Flexi-disc", "minidisc": "MiniDisc",
    "dat": "DAT", "dcc": "DCC", "8-track cartridge": "Cartridge", "reel-to-reel": "Reel-to-reel", "vhs": "VHS",
    "laserdisc": "LaserDisc",
}
_SIZES = ('7"', '10"', '12"')
# Not a medium of its own: the box or set the media come in.
CONTAINERS = frozenset({"box set", "all media"})

_ARTIST_TYPES = {"person": "1", "group": "2"}
# local_album_types' own values (0600) as MusicBrainz's primary and secondary type; one missing here says neither.
RELEASE_TYPES = {
    "studio": ("Album",), "ep": ("EP",), "single": ("Single",), "broadcast": ("Broadcast",), "other": ("Other",),
    "live": ("Album", "Live"), "compilation": ("Album", "Compilation"), "soundtrack": ("Album", "Soundtrack"),
    "remix": ("Album", "Remix"), "dj_mix": ("Album", "DJ-mix"), "mixtape_street": ("Album", "Mixtape/Street"),
    "demo": ("Album", "Demo"), "spokenword": ("Album", "Spokenword"), "interview": ("Album", "Interview"),
    "audiobook": ("Album", "Audiobook"),
}

Inputs = list[list[str]]


class UnsendableValue(ValueError):
    """A value that is a path or holds control characters: it stays on this computer."""


def checked_inputs(form: Mapping[str, str], inputs: Iterable[tuple[str, object]]) -> Inputs:
    """``inputs`` as text, without empty ones. An undocumented field name is a programming error."""
    checked: Inputs = []
    for name, value in inputs:
        text = str(value if value is not None else "")
        if not text:
            continue
        if not _FIELDS[form["method"]].fullmatch(name):
            raise ValueError(f"MusicBrainz documents no field {name!r}.")
        if _PRIVATE.search(text):
            raise UnsendableValue(name)
        checked.append([name, text])
    return checked


def page_url(kind: str, mbid: object, action: str = "") -> str:
    return f"{MUSICBRAINZ}/{kind}/{mbid}" + (f"/{action}" if action else "")


def date_inputs(prefix: str, value: object) -> list[tuple[str, object]]:
    """"1994", "1994-03" or "1994-03-07" as its parts."""
    parts = re.fullmatch(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", str(value or ""))
    return [(f"{prefix}.{name}", int(part)) for name, part in zip(("year", "month", "day"), parts.groups())
            if part and int(part)] if parts else []


def credit_inputs(prefix: str, credit: Iterable[Mapping[str, object]]) -> list[tuple[str, object]]:
    """``credit``: [{"name", "mbid", "join"}] in order. Without an MBID MusicBrainz's page searches for the artist by
    name, and offers to add one it lacks."""
    inputs: list[tuple[str, object]] = []
    for place, artist in enumerate(credit):
        name = f"{prefix}artist_credit.names.{place}"
        inputs += [(f"{name}.mbid", artist.get("mbid")), (f"{name}.name", artist["name"]),
                   (f"{name}.artist.name", artist["name"]), (f"{name}.join_phrase", artist.get("join"))]
    return inputs


def artist_type_id(kind: str) -> str:
    return _ARTIST_TYPES[kind]


def medium_formats(formats: Iterable[Mapping[str, object]], discs: int) -> list[str | None]:
    """The format of each of ``discs`` media, from a Discogs release's formats; None where Discogs does not settle it."""
    named: list[str | None] = []
    for item in formats or []:
        name = str(item.get("name") or "").strip().casefold()
        if name not in CONTAINERS:
            named += [_medium_format(name, item.get("descriptions") or [])] * min(int(item.get("qty") or 1), discs + 1)
    if len(set(named)) == 1:
        return named[:1] * discs
    return named if len(named) == discs else [None] * discs


def _medium_format(name: str, descriptions: Iterable[object]) -> str | None:
    said = {str(text).strip() for text in descriptions}
    found = _FORMATS.get(name)
    if found in {"Vinyl", "Shellac"}:
        size = next((size for size in _SIZES if size in said), None)
        return f"{size} {found}" if size else found
    if found == "CD":
        return "8cm CD" if "Mini" in said else "Enhanced CD" if "Enhanced" in said else found
    return "Hybrid SACD" if found == "SACD" and "Hybrid" in said else found


def is_barcode(value: object) -> bool:
    """A UPC or EAN whose check digit is right (0650's ``is_valid_barcode``)."""
    digits = str(value or "")
    return bool(re.fullmatch(r"\d{8}|\d{12,14}", digits)) and sum(
        int(digit) * (3 if place % 2 else 1) for place, digit in enumerate(reversed(digits))) % 10 == 0
