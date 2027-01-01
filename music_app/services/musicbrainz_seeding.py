"""The MusicBrainz pages a contribution opens, and the only form fields Album Haven fills in on them.

Two forms take prepared values. Their documentation, read on 2026-12-22 and 2026-12-26:

* "Add release", a POST: https://musicbrainz.org/doc/Development/Seeding/Release_Editor
* "Add artist", a GET: https://musicbrainz.org/doc/Development/Seeding/Artist_Editor (``edit-artist.name`` is the
  example of https://musicbrainz.org/doc/Development/Seeding). Its link fields need a link type's number that
  neither page lists, so no link is filled in.

Three more take values that no documentation page names, each a GET: "Edit series" (albums it lacks), "Edit artist"
(a member a band lacks) and "Edit release group" (its type). Their names are read from MusicBrainz's source
(``FORM_SOURCE`` below, the one place that holds them). When such a page no longer takes its values, run
``python scripts/check_musicbrainz_forms.py``: it reads MusicBrainz's present public source, opens and sends nothing,
and says which name or file changed. Then correct the names here, and the commit they were read from.

Every other page (an existing release or recording, and an artist's other facts) has no known way in, so it is opened
as it is and its values are shown for copying. The release editor's documented ``redirect_uri`` is added by the
browser (it alone knows this app's address): MusicBrainz sends the browser back there with ``release_mbid``, and the
review says that MusicBrainz is given the address. The artist editor documents no such return. Nothing here sends a
request; the user's browser opens the page.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

MUSICBRAINZ = "https://musicbrainz.org"
# ``note`` is the form's field for the edit note, where it takes one.
RELEASE_FORM = {"method": "post", "url": f"{MUSICBRAINZ}/release/add", "note": "edit_note"}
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
    # By the edit note's field: the three pages whose names are read from the source.
    "edit-series.edit_note": re.compile(r"rels\.\{\}\.(?:type|target|attributes\.0\.(?:type|text_value))"),
    "edit-artist.edit_note": re.compile(r"rels\.0\.(?:type|target|backward|ended)"),
    "edit-release-group.edit_note": re.compile(r"edit-release-group\.(?:primary_type_id|secondary_type_ids)"),
}

# These pages' own names and IDs, and the public files of github.com/metabrainz/musicbrainz-server each is from.
# ``blob`` is the file's Git ID when it was last read; ``has`` is text the form depends on in it.
SERIES_LINK_TYPE = "01018437-91d8-36b9-bf89-3f885d53b5bd"  # "part of", a release group in a series
SERIES_NUMBER_ATTRIBUTE = "a59c5830-5ec7-38fe-9a21-c7ea54f6650a"  # "number"
SERIES_NOTE = "edit-series.edit_note"
MEMBER_LINK_TYPE = "5be4c609-9afa-4ea0-910b-12ffb71e3821"  # "member of band", from the member to the band
# A release group's types by name, as MusicBrainz numbers them.
PRIMARY_TYPES = {"Album": 1, "Single": 2, "EP": 3, "Other": 11, "Broadcast": 12}
SECONDARY_TYPES = {
    "Compilation": 1, "Soundtrack": 2, "Spokenword": 3, "Interview": 4, "Audiobook": 5, "Live": 6, "Remix": 7,
    "DJ-mix": 8, "Mixtape/Street": 9, "Demo": 10}
# An address MusicBrainz's server takes whole: an album is about 200 characters of it.
MOST_SERIES_ALBUMS = 20
FORM_SOURCE = {
    "repository": "metabrainz/musicbrainz-server",
    "branch": "production",
    "commit": "229058daed5a8a5f9e435da590419f20c7901731",
    "read_on": "2027-01-01",
    "files": {
        # rels.N.type, .target, .backward, .ended, .attributes.N.type and .attributes.N.text_value of the address.
        "lib/MusicBrainz/Server/Controller/Role/EditRelationships.pm": {
            "blob": "1f8bac7e7f46c39f4f0ade94a66bcf1916f73dbc",
            "has": (r"/^rels\.([0-9]+)\.([0-9a-z_\.]+)$/", "$field_name eq 'type'", "$field_name eq 'target'",
                    "/^(ended|backward)$/",
                    r"/^attributes\.([0-9]+)\.([0-9a-z_\.]+)$/", "$attr_field_name eq 'type'",
                    "/^(credited_as|text_value)$/", "$c->req->query_params")},
        # An opened page keeps the entry's own values but for those its address names: a type, the edit note.
        "lib/MusicBrainz/Server/Controller.pm": {
            "blob": "d6825559a03f9f2031d403d083ed9ef76de176e0",
            "has": ("my $merged = { ( %{$form->fif}, %{$c->req->query_params} ) };",)},
        "lib/MusicBrainz/Server/Controller/Series.pm": {
            "blob": "f7966fb58aec6e609888ebc41dda5e2acd160748",
            "has": ("MusicBrainz::Server::Controller::Role::EditRelationships", "PathPart('series')")},
        "lib/MusicBrainz/Server/Form/Series.pm": {
            "blob": "485ca9b0803eb164591db06f04cc260b5a3d7de6", "has": ("'edit-series'",)},
        "root/static/scripts/common/constants.js": {
            "blob": "d9dca0f030aa82e2ccdd2debcac3b7777348c2b9",
            "has": (f"release_group: '{SERIES_LINK_TYPE}'", f"'{SERIES_NUMBER_ATTRIBUTE}'")},
        "lib/MusicBrainz/Server/Controller/Artist.pm": {
            "blob": "b8beb62c29dc83c08b7df24deb587e2ab88c32a0",
            "has": ("MusicBrainz::Server::Controller::Role::EditRelationships", "PathPart('artist')")},
        "lib/MusicBrainz/Server/Form/Artist.pm": {
            "blob": "e552ee9e6f15f6c64d4e56410ca97de7465f840f", "has": ("'edit-artist'",)},
        "lib/MusicBrainz/Server/Controller/ReleaseGroup.pm": {
            "blob": "f4f90ac6efda4a131bc3f362bf3ad4656ae5d315",
            "has": ("with 'MusicBrainz::Server::Controller::Role::Edit'", "PathPart('release-group')")},
        "lib/MusicBrainz/Server/Form/ReleaseGroup.pm": {
            "blob": "5ba58dec33a1bfe9c39352a06ece7e84013c01f6",
            "has": ("'edit-release-group'", "has_field 'primary_type_id'", "has_field 'secondary_type_ids'")},
        # MusicBrainz's own numbers of its types, and which end of "member of band" is the member.
        "t/sql/initial.sql": {
            "blob": "8f1322565902613b5c0867291f63c273b6b5f8af",
            "has": (f"'{MEMBER_LINK_TYPE}', 'artist', 'artist', 'member of band'",
                    *(f"INTO release_group_primary_type VALUES ({number}, '{name}'" for name, number in PRIMARY_TYPES.items()),
                    *(f"INTO release_group_secondary_type VALUES ({number}, '{name}'"
                      for name, number in SECONDARY_TYPES.items()))},
    },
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
# local_album_types' own values (0600) as MusicBrainz's primary and secondary type; one missing here says neither:
# MusicBrainz has no type for a box set or a split, and "unknown" is no type.
RELEASE_TYPES = {
    "studio": ("Album",), "ep": ("EP",), "single": ("Single",), "broadcast": ("Broadcast",), "other": ("Other",),
    "live": ("Album", "Live"), "compilation": ("Album", "Compilation"), "soundtrack": ("Album", "Soundtrack"),
    "remix": ("Album", "Remix"), "dj_mix": ("Album", "DJ-mix"), "mixtape_street": ("Album", "Mixtape/Street"),
    "demo": ("Album", "Demo"), "spokenword": ("Album", "Spokenword"), "interview": ("Album", "Interview"),
    "audiobook": ("Album", "Audiobook"),
}

Inputs = list[list[str]]
_SECONDARY_TYPES_FIELD = "edit-release-group.secondary_type_ids"


def has_release_types(now: Iterable[object], wanted: Iterable[str]) -> bool:
    """Whether a release group whose primary and secondary types are ``now`` already is ``wanted``.

    A secondary type asks only to be among MusicBrainz's; a plain primary type asks for no secondary one beside it.
    library.album_type_differs_on_musicbrainz says the same in SQL."""
    (primary, *secondary), held = [name.casefold() for name in wanted], [str(name).strip().casefold() for name in now]
    return held[:1] == [primary] and (set(secondary) <= set(held[1:]) if secondary else len(held) == 1)


class UnsendableValue(ValueError):
    """A value that is a path or holds control characters: it stays on this computer."""


def checked_inputs(form: Mapping[str, str], inputs: Iterable[tuple[str, object]]) -> Inputs:
    """``inputs`` as text, without empty ones but for one that clears a list. An unknown field name is a programming
    error."""
    checked: Inputs = []
    for name, value in inputs:
        text = str(value if value is not None else "")
        if not text and name != _SECONDARY_TYPES_FIELD:
            continue
        if not (_FIELDS.get(form.get("note")) or _FIELDS[form["method"]]).fullmatch(name):
            raise ValueError(f"MusicBrainz is not known to take a field {name!r}.")
        if _PRIVATE.search(text):
            raise UnsendableValue(name)
        checked.append([name, text])
    return checked


def page_url(kind: str, mbid: object, action: str = "") -> str:
    return f"{MUSICBRAINZ}/{kind}/{mbid}" + (f"/{action}" if action else "")


def series_form(mbid: object) -> dict[str, object]:
    """A series' own edit page, to which ``series_inputs`` add albums; ``most`` is how many it takes at a time."""
    return {"method": "get", "url": page_url("series", mbid, "edit"), "note": SERIES_NOTE, "most": MOST_SERIES_ALBUMS}


def series_inputs(release_group_mbid: object, number: object) -> list[tuple[str, object]]:
    """One release group as part of the series, with its number in it when it has one."""
    place = f"rels.{PLACE}"
    return [(f"{place}.type", SERIES_LINK_TYPE), (f"{place}.target", release_group_mbid),
            *([(f"{place}.attributes.0.type", SERIES_NUMBER_ATTRIBUTE), (f"{place}.attributes.0.text_value", number)]
              if number else [])]


def membership_form(band_mbid: object) -> dict[str, object]:
    """A band's own edit page, to which ``membership_inputs`` add one member."""
    return {"method": "get", "url": page_url("artist", band_mbid, "edit"), "note": "edit-artist.edit_note"}


def membership_inputs(member_mbid: object, *, former: bool) -> list[tuple[str, object]]:
    """One artist as a member of the band whose page it is: read backward, as the relationship starts at the member.
    "Ended" is set for a former member; no source gives the years, so none is filled in."""
    return [("rels.0.type", MEMBER_LINK_TYPE), ("rels.0.target", member_mbid), ("rels.0.backward", 1),
            ("rels.0.ended", 1 if former else None)]


def release_group_form(mbid: object) -> dict[str, object]:
    """A release group's own edit page, on which ``type_inputs`` choose its type."""
    return {"method": "get", "url": page_url("release-group", mbid, "edit"), "note": "edit-release-group.edit_note"}


def type_inputs(types: Iterable[str]) -> list[tuple[str, object]]:
    """A ``RELEASE_TYPES`` value as the page's choices. Without a secondary type the list is sent empty, which
    leaves none chosen: left out, MusicBrainz would keep the ones it has."""
    primary, *secondary = types
    return [("edit-release-group.primary_type_id", PRIMARY_TYPES[primary]),
            *((_SECONDARY_TYPES_FIELD, number) for number in [SECONDARY_TYPES[name] for name in secondary] or [""])]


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
