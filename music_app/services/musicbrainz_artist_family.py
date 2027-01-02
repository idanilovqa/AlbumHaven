"""First-level Artist Family from MusicBrainz relationships (Delivery 7): what an artist's page says, who counts
as family, and the background reader.

A person's family is the bands and projects they founded, belong or belonged to and the names they perform under.
A band's family is its original, current and (once dissolved) final members, each with their own other bands and
names. Nothing deeper and no weights. Guest, session and credit-only relationships are left out, and a date or role
MusicBrainz does not give is reported as missing, never guessed.
"""
from __future__ import annotations

import re
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone

from music_app.services.artist_biography import COUNTRY_LANGUAGES
from music_app.services.musicbrainz_client import (
    MusicBrainzClient,
    _canonical_id,
    _text,
    _transport_classification,
    _valid_mbid,
    project_artist,
)
from music_app.services.musicbrainz_matching import native_name
from music_app.services.musicbrainz_series_wikipedia import _article_from_url, _current_links, wikidata_item

JOB_KIND = "musicbrainz_artist_family"
REFRESH_AFTER = timedelta(days=90)
# "is person": a legal name and the name it performs under. Everything else (support, guests, tributes, renames) is
# not family.
RELATIONSHIP_TYPES = ("member of band", "collaboration", "founder", "is person")
MAX_RELATIONSHIPS = 500
# A member who qualifies is one of these cards; an orchestra's hundreds are cut, and the family says so.
MAX_MEMBERS = 100
GUEST_ATTRIBUTES = frozenset({"additional", "guest", "session"})
# Playing in one of these makes no family.
ENSEMBLE_KINDS = frozenset({"Orchestra", "Choir"})
_GROUP_KINDS = ENSEMBLE_KINDS | {"Group"}
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")


def _date(value: object) -> str | None:
    """A MusicBrainz date, whole or partial; "????-05-01" and the like are unknown."""
    text = _text(value)
    return text if _DATE.match(text) else None


def read_family_page(client: MusicBrainzClient, mbid: object) -> dict[str, object]:
    """One MusicBrainz request: the artist, its family relationships and its Wikipedia, Wikidata and Discogs links."""
    requested = _valid_mbid(mbid)
    if not requested:
        return {"classification": "invalid_request"}
    query = urllib.parse.urlencode({"fmt": "json", "inc": "aliases+artist-rels+url-rels"})
    payload, transport = client.get_json(f"{client.base_url}/artist/{requested}?{query}", client.user_agent)
    if payload is None:
        return {"classification": _transport_classification(transport)}
    artist = project_artist(payload)
    if artist is None:
        return {"classification": "invalid_response"}
    # A name in another script is the artist's own only in a language of its country, not wherever it is known.
    primary = {**artist, "aliases": [alias for alias in artist["aliases"] if alias["primary"]]}
    artist["preferred_native_name"] = next((name for language in COUNTRY_LANGUAGES.get(artist["country_code"] or "", ())
                                            if (name := native_name({"locale": language}, primary))), None)
    relationships = _relationships(payload.get("relations"), artist["mbid"])
    life = payload.get("life-span") if isinstance(payload.get("life-span"), Mapping) else {}
    links = [link["url"] for link in map(_article_from_url, _current_links(payload.get("relations"), "wikipedia"))
             if link]
    return {"classification": "complete", "requested": requested, "page": {
        **_named(artist), "mbid": _canonical_id(payload, requested), "country_code": artist["country_code"],
        "begin_date": _date(life.get("begin")), "end_date": _date(life.get("end")), "ended": bool(life.get("ended")),
        "discogs_artist_id": artist["discogs_artist_id"], "wikipedia_urls": list(dict.fromkeys(links))[:20],
        "wikidata_item": wikidata_item(payload.get("relations")),
        "relationships": relationships[:MAX_RELATIONSHIPS], "complete": len(relationships) <= MAX_RELATIONSHIPS}}


def _named(artist: Mapping[str, object]) -> dict[str, object]:
    return {"name": str(artist["canonical_name"])[:512], "native_name": (artist["preferred_native_name"] or "")[:512]
            or None, "disambiguation": artist["disambiguation"], "artist_kind": (artist["artist_type"] or "")[:64] or None}


def _relationships(relations: object, own_mbid: str) -> list[dict[str, object]]:
    found = []
    for relation in relations if isinstance(relations, list) else []:
        if not isinstance(relation, Mapping) or relation.get("type") not in RELATIONSHIP_TYPES \
                or relation.get("direction") not in ("forward", "backward"):
            continue
        related = project_artist(relation.get("artist"))
        if related is None or related["mbid"] == own_mbid:
            continue
        found.append({
            "related": {"mbid": related["mbid"], **_named(related)}, "type": relation["type"],
            "forward": relation["direction"] == "forward", "begin_date": _date(relation.get("begin")),
            "end_date": _date(relation.get("end")), "ended": bool(relation.get("ended")),
            "attributes": [text[:128] for text in map(_text, relation.get("attributes") or []) if text][:40]})
    return found


# --- Who counts as family -------------------------------------------------------------------------------------------

def is_group(artist: Mapping[str, object]) -> bool:
    """A band: MusicBrainz says so, or, when it gives no kind (or "Other"), someone is a member of it."""
    kind = artist.get("artist_kind")
    return kind in _GROUP_KINDS or kind not in ("Person", "Character") and any(
        item["type"] == "member of band" and not item["forward"] for item in artist["relationships"])


def _is_guest(item: Mapping[str, object]) -> bool:
    return not GUEST_ATTRIBUTES.isdisjoint(attribute.casefold() for attribute in item["attributes"])


def _at_or_before(first: str, second: str) -> bool:
    """Whether a partial date is not after another, at the precision both have ("1980" and "1980-05" agree)."""
    length = min(len(first), len(second))
    return first[:length] <= second[:length]


def _member_roles(item: Mapping[str, object], band: Mapping[str, object]) -> tuple[list[str], bool]:
    """What one stint proves the member to be, and whether a missing date leaves that open."""
    attributes = {attribute.casefold() for attribute in item["attributes"]}
    begin, end = item["begin_date"], item["end_date"]
    over = item["ended"] or end is not None
    roles = [role for attribute, role in (("founder", "founder"), ("original", "original")) if attribute in attributes]
    unknown = False
    if not roles:
        if begin and band["begin_date"]:
            if _at_or_before(begin, band["begin_date"]):
                roles.append("first_lineup")
        else:
            unknown = True
    if not band["ended"]:
        if not over:
            roles.append("current")
    elif end and band["end_date"]:
        # Only the dates say who was there at the end: "ended" alone is every former member too.
        if _at_or_before(band["end_date"], end):
            roles.append("final_lineup")
    else:
        unknown = True
    return roles, unknown


def family_members(band: Mapping[str, object]) -> list[dict[str, object]]:
    """The members of a band that belong to its family, in MusicBrainz's order: ``{"mbid", "roles", "spans",
    "instruments", "uncertain"}``. ``uncertain``: only missing dates keep the member, who may be neither original nor final. A
    member whose dates prove they were neither is left out."""
    stints: dict[str, list[tuple[Mapping[str, object], list[str], bool]]] = {}
    for item in band["relationships"]:
        if item["forward"] or _is_guest(item):
            continue
        if item["type"] == "member of band":
            roles, unknown = _member_roles(item, band)
        elif item["type"] == "founder":
            roles, unknown = ["founder"], False
        elif item["type"] == "collaboration":
            # "A & B" as an act of its own: whoever it is a collaboration of.
            roles, unknown = ["collaborator"], False
        else:
            continue
        stints.setdefault(item["related_mbid"], []).append((item, roles, unknown))
    members = []
    for mbid, found in stints.items():
        roles = list(dict.fromkeys(role for _item, proven, _unknown in found for role in proven))
        if roles or any(unknown for _item, _roles, unknown in found):
            stints = [item for item, _roles, _unknown in found if item["type"] == "member of band"]
            members.append({"mbid": mbid, "roles": roles, "uncertain": not roles, "spans": _spans(stints),
                            "instruments": _instruments(stints)})
    return members


# What a membership's attributes say besides what the member plays or sings.
_NOT_INSTRUMENTS = GUEST_ATTRIBUTES | {"founder", "original", "minor", "eponymous"}
INSTRUMENTS_NAMED = 2


def _instruments(items: Sequence[Mapping[str, object]]) -> list[str]:
    """What a member plays or sings in the band, as the memberships name it without a bracketed kind
    ("drums (drum set)" is "drums"), the first two."""
    named = dict.fromkeys(attribute.split(" (")[0].strip() for item in items for attribute in item["attributes"]
                          if attribute.casefold() not in _NOT_INSTRUMENTS)
    return [name for name in named if name][:INSTRUMENTS_NAMED]


def _spans(items: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    return [{"begin": item["begin_date"], "end": item["end_date"], "ended": item["ended"] or item["end_date"] is not None}
            for item in items]


def own_bands(artist: Mapping[str, object], *, ensembles: bool = False) -> list[dict[str, object]]:
    """The bands, projects and other names of a person: ``{"mbid", "role", "founder", "former", "spans",
    "instruments"}``. What MusicBrainz calls an orchestra or a choir only with ``ensembles``."""
    found: dict[str, list[Mapping[str, object]]] = {}
    for item in artist["relationships"]:
        if not _is_guest(item) and (item["forward"] or item["type"] == "is person") \
                and (ensembles or item.get("artist_kind") not in ENSEMBLE_KINDS):
            found.setdefault(item["related_mbid"], []).append(item)
    bands = []
    for mbid, items in found.items():
        kinds = {item["type"] for item in items}
        stints = [item for item in items if item["type"] == "member of band"]
        spans = _spans(stints)
        role = "band" if stints else "founded" if "founder" in kinds else "project" if "collaboration" in kinds \
            else "own_name"
        bands.append({"mbid": mbid, "role": role, "spans": spans, "instruments": _instruments(stints),
                      "founder": "founder" in kinds or any("founder" in map(str.casefold, item["attributes"])
                                                           for item in stints),
                      "former": bool(spans) and all(span["ended"] for span in spans)})
    return bands


# --- The background reader ------------------------------------------------------------------------------------------

class ArtistFamilyProcessor:
    """Reads one due artist's MusicBrainz page per call, in the enrichment worker's idle time."""

    def __init__(self, *, repository, musicbrainz, now: Callable[[], datetime] | None = None) -> None:
        self._repository = repository
        self._musicbrainz = musicbrainz
        self._now = now or (lambda: datetime.now(timezone.utc))

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        observed_at = self._now()
        mbid = self._repository.claim_due(now=observed_at)
        if mbid is None:
            return {"processed": False, "state": "idle"}
        if not mbid:
            # Only artists the library has no use for any more were due so far: the next call goes on.
            return {"processed": True, "state": "succeeded", "job_kind": JOB_KIND}
        found = read_family_page(self._musicbrainz, mbid)
        classification = found["classification"]
        if classification == "complete":
            try:
                self._repository.store_page(requested=mbid, page=found["page"], observed_at=observed_at,
                                            due_at=observed_at + REFRESH_AFTER)
            except Exception:
                # A page that cannot be stored rests like one that could not be read, instead of being fetched
                # again every time its claim ends.
                self._repository.store_failure(mbid=mbid, observed_at=observed_at)
                raise
            return {"processed": True, "state": "succeeded", "job_kind": JOB_KIND}
        if classification in ("not_found", "invalid_request"):
            # What was stored before stays: a deleted entity is a fact about MusicBrainz, not about the band.
            self._repository.store_missing(mbid=mbid, observed_at=observed_at, due_at=observed_at + REFRESH_AFTER)
            return {"processed": True, "state": "succeeded", "job_kind": JOB_KIND}
        self._repository.store_failure(mbid=mbid, observed_at=observed_at)
        # Not "processed" during an outage: the worker rests instead of failing the next artist too.
        return {"processed": classification == "rate_limited", "state": "retry_wait", "job_kind": JOB_KIND,
                "classification": classification}
