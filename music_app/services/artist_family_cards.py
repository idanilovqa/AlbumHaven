"""An artist's family as the gallery shows it (Delivery 7): one card per artist, each saying why it is there.

MusicBrainz decides who is family (``musicbrainz_artist_family``); Discogs only adds artists MusicBrainz does not
name at all: members of the opened band, and the bands a person or a band's member belongs to; links the owner made
by hand always stay. Read when an artist is opened, by key, from what the enrichment worker stored: a fixed number
of statements whatever the library's size, and never a provider.
No family is ever guessed: until MusicBrainz has answered for an artist, only the hand-made links show.
A person the library has no artist of, who is of a band it has, is opened by name like an artist: the page shows
the albums of their bands they are on.
The enrichment worker works out the same family's links between local artists for the duplicate check (0623).
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from music_app.services.artist_family_discogs import is_ensemble, load_bands_of_people
from music_app.services.discogs_artist_relationships import load_discogs_artist_relationships
from music_app.services.discogs_metadata import artist_name as discogs_artist_name
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.musicbrainz_artist_family import (
    ENSEMBLE_KINDS,
    MAX_MEMBERS,
    MAX_RELATIONSHIPS,
    family_members,
    is_group,
    own_bands,
)
from music_app.services.musicbrainz_client import artist_url, name_match_key
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _row_mapping

# A session musician's hundreds of bands are cut, and the family says so.
MAX_CARDS = 300
# The matcher has not answered for the artist yet.
_UNSETTLED = frozenset({None, "pending"})
_MEMBER_ROLES = {"founder": "founder", "original": "original member", "first_lineup": "member from the start",
                 "current": "current member", "final_lineup": "in the final line-up",
                 "collaborator": "part of the collaboration"}


def _all(connection, sql: str, params: Mapping[str, object]) -> list[Mapping[str, object]]:
    return [_row_mapping(row) for row in connection.execute(sql, params).fetchall()]


def find_gallery_artist(connection, artist: str, aliases: Sequence[str] = ()) -> dict[str, object] | None:
    """The local artist a gallery name is, and its MusicBrainz artist: ``{"library_id", "local_artist_id", "state",
    "mbid"}``. ``artist`` may be a split label ("Twin Name (Poland)"), one of the artists that share a name;
    ``aliases`` are its other names in the library: a spelling may be the matched one, a collaboration
    ("Velnar & Friend") is another act."""
    from music_app.services.library_browse_postgres import _split_album_groups_cte_sql, _split_label_base_keys
    from music_app.services.selected_artist_membership import collaboration_alias_of

    found = _all(connection, _FIND, {"artist_keys": list(dict.fromkeys(
        local_inventory_identity_key(name) for name in (artist, *aliases)
        if not collaboration_alias_of(name, artist)))})
    if found:
        return dict(found[0])
    base_keys = _split_label_base_keys(artist)
    if not base_keys:
        return None
    labelled = _all(connection, _active_library_cte() + ", " + _split_album_groups_cte_sql(
        "select library_id from active_library", artist_filter_sql="""
              and split_match.local_artist_id in (
                select named.id from library.local_artists named
                where named.library_id = split_match.library_id and named.artist_key = any(%(base_keys)s::text[]))""") + """
        select distinct active_library.library_id, groups.artist_id as local_artist_id, 'matched' as state,
               groups.group_label, coalesce(remote.merged_into, groups.artist_mbid)::text as mbid
        from split_album_groups groups cross join active_library
        left join integration.musicbrainz_family_artists remote on remote.mbid = groups.artist_mbid
    """, {"base_keys": base_keys})
    wanted = local_inventory_identity_key(artist)
    return next(({key: row[key] for key in ("library_id", "local_artist_id", "state", "mbid")} | {"split": True}
                 for row in labelled if local_inventory_identity_key(row["group_label"]) == wanted), None)


def find_person(connection, name: str) -> dict[str, object] | None:
    """A person the library has no artist of, who is a member of a band it has, by the name's index (0627): found
    like a local artist, with ``"person": True`` and no local artist id. Of several persons of one name, the one on
    the most albums; a card links only to a person whose name is nobody else's (``_people_on_albums``)."""
    key = local_inventory_identity_key(name)
    found = _all(connection, _FIND_PERSON, {"keys": list(dict.fromkeys([key, name.strip().lower()]))}) if key else []
    return dict(found[0]) if found else None


def load_artist_family(connection, artist: str, *, aliases: Sequence[str] = (),
                       manual_names: Sequence[str] = ()) -> dict[str, object]:
    """``{"cards", "pending", "cut", "person", "album_lineups"}``. ``person``: the library has no artist of that name,
    ``find_person`` found them. ``pending``: MusicBrainz has not been read yet for the
    artist or for one of its members. ``cut``: more is known than is shown. ``album_lineups``: for the albums of the
    bands a membership brings in, whether a member who connects the band is on them (album key -> "on", "not_on",
    "unknown")."""
    found = find_gallery_artist(connection, artist, aliases) or find_person(connection, artist)
    family = _known_family(connection, found)
    if found is not None:
        family.add_local_names(connection, found["library_id"])
        family.add_album_pages(connection, found["library_id"])
    family.add_manual(manual_names)
    lineups = family.album_lineups(connection, found["library_id"]) if found is not None else {}
    return {**family.result(own_names=(artist, *aliases)), "person": bool(found and found.get("person")),
            "album_lineups": lineups}


def derived_family_links(connection, *, library_id: int, local_artist_id: int) -> tuple[dict[int, str], list[int]]:
    """The artists of the library that MusicBrainz or Discogs makes family of one, as its page shows them: local
    artist id -> "musicbrainz" or "discogs"; and the Discogs ids of the people whose own Discogs pages can name more
    of them. A name several artists share has none from MusicBrainz (a link is the whole name's), only what Discogs
    adds to the name's own certain identity, as the name's page shows."""
    found = _all(connection, _FIND_BY_ID, {"library_id": library_id, "local_artist_id": local_artist_id})
    family = _known_family(connection, found[0] if found else None)
    return ({local_id: source for local_id, source in family.linked_artists().items() if local_id != local_artist_id},
            family.discogs_people)


def _known_family(connection, found: Mapping[str, object] | None) -> _Family:
    """What MusicBrainz and Discogs say of one local artist."""
    family = _Family()
    seed = None
    if found is not None and found["mbid"]:
        seed = _pages(connection, [found["mbid"]]).get(str(found["mbid"]))
        if seed is not None and not seed["read"] and found.get("person"):
            # Only an original or current member's own page is read: of anybody else the bands' pages say it all.
            named = _named_by_bands(connection, found["mbid"])
            seed = {**seed, "read": True, "complete": len(named) < MAX_RELATIONSHIPS, "relationships": named}
    if found is None or (found["mbid"] is None and found["state"] in _UNSETTLED) \
            or (found["mbid"] and (seed is None or not seed["read"])):
        # Discogs only adds to an answer of MusicBrainz's.
        family.pending = found is not None
        return family
    if seed is not None:
        # The page of a person without an artist of their own shows what they are on, an orchestra's albums too.
        family.add_musicbrainz(connection, seed, ensembles=bool(found.get("person")))
    facts = _facts(connection, found["library_id"], family.named(seed))
    family.describe(facts)
    discogs = None
    if not found.get("split") and not found.get("person"):
        # A shared name's Discogs identity and hand-made links are the name's, not one of its artists'.
        discogs = load_discogs_artist_relationships(
            connection, library_id=found["library_id"], local_artist_ids=[found["local_artist_id"]]).get(
            int(found["local_artist_id"]))
        if discogs is not None and not discogs["certain"]:
            discogs = None
    known = _Known.of(facts.values(), seed, discogs)
    family.add_discogs(discogs, known, seed)
    family.add_discogs_bands(connection, found["library_id"], discogs, known, seed)
    return family


def family_with_all_albums(family: Mapping[str, object] | None) -> dict[str, object] | None:
    """The family as the viewer's "All albums" choice shows it: no lineup hides an album, so no card counts any."""
    if family is None:
        return None
    return {**family, "album_lineups": {},
            "cards": [{**card, "albums_on": None, "albums_total": None} for card in family["cards"]]}


def artist_family_payload(family: Mapping[str, object] | None, artist: str, shown_artists: Sequence[str],
                          canonical: Callable[[str], str]) -> dict[str, object] | None:
    """The family for the page. A card's ``artists`` are the gallery's own filters for it; none when it is not in
    the library or has no album in this view. None: the family could not be read."""
    if family is None:
        return None
    shown = {local_inventory_identity_key(artist): artist for artist in shown_artists}
    cards = []
    for card in family["cards"]:
        keys = dict.fromkeys(local_inventory_identity_key(canonical(name)) for name in card["local_names"])
        cards.append({**{key: value for key, value in card.items() if key != "local_names"},
                      "artists": [shown[key] for key in keys if key in shown]})
    # The lineups have done their work in the album groups; the page gets none of them.
    return {**{key: value for key, value in family.items() if key != "album_lineups"}, "artist": artist,
            "cards": cards}


_BY_HAND = "Linked in your library"
_NO_YEARS = "Discogs gives no years"


@dataclass(frozen=True)
class _Known:
    """Whom MusicBrainz's pages name, by whatever Discogs may have them under: one of them is MusicBrainz's decision,
    shown or left out, and Discogs adds nothing to it."""
    discogs_ids: frozenset[int] = frozenset()
    # Also under the names the library has it by: Discogs keeps a band's older name as an artist of its own.
    names: frozenset[str] = frozenset()
    local_ids: frozenset[int] = frozenset()

    @classmethod
    def of(cls, facts: Iterable[Mapping[str, object]], seed: Mapping[str, object] | None,
           discogs: Mapping[str, object] | None) -> _Known:
        """The opened artist's own page, and the artist itself: a band named after its leader is this page."""
        facts = list(facts)
        own = [artist for artist in (seed, discogs) if artist is not None]
        # Another name of the opened band is the band.
        aliases = discogs["aliases"] if discogs is not None and _is_band(seed, discogs) else ()
        return cls(
            discogs_ids=frozenset(int(artist["discogs_artist_id"]) for artist in (*facts, *own, *aliases)
                                  if artist.get("discogs_artist_id")),
            names=frozenset(_band_name_key(name) for name in (
                *(name for fact in facts for name in (fact["name"], fact["native_name"], *fact["local_names"])),
                *(name for artist in own for name in (artist.get("name"), artist.get("native_name")))) if name),
            local_ids=frozenset(int(local_id) for fact in facts
                                for local_id in (*fact["local_artist_ids"], *fact["filed_ids"])))

    @classmethod
    def on_page(cls, page: Mapping[str, object]) -> _Known:
        return cls(
            discogs_ids=frozenset(int(item["discogs_artist_id"]) for item in page["relationships"]
                                  if item.get("discogs_artist_id")),
            names=frozenset(_band_name_key(name) for item in page["relationships"]
                            for name in (item.get("name"), item.get("native_name")) if name))

    def has(self, item: Mapping[str, object]) -> bool:
        return item["discogs_artist_id"] in self.discogs_ids or _band_name_key(item["name"]) in self.names \
            or not self.local_ids.isdisjoint(item["local_artist_ids"])


def _is_band(seed: Mapping[str, object] | None, discogs: Mapping[str, object] | None) -> bool:
    return is_group(seed) if seed is not None else bool(discogs and discogs["members"])


class _Family:
    def __init__(self) -> None:
        # The opened band's members by their Discogs id: what each is called, and whom the member's own MusicBrainz
        # page names.
        self._people: dict[int, tuple[str, _Known]] = {}
        # Whose Discogs pages can name more of this family.
        self.discogs_people: list[int] = []
        self._cards: dict[str, dict[str, object]] = {}
        self.pending = False
        self.cut = False
        # Band card -> the persons whose membership makes it family.
        self._members_of: dict[str, set[str]] = {}
        # Cards that keep every album: linked by hand too, or family for more than a member playing in them.
        self._whole: set[str] = set()

    def _card(self, key: str, section: str, **facts: object) -> dict[str, object]:
        card = self._cards.setdefault(key, {
            "key": key, "section": section, "name": "", "latin_name": None, "disambiguation": None, "reasons": [],
            "missing": [], "former": True, "source": "musicbrainz", "musicbrainz_url": None, "discogs_url": None,
            "local_names": [], "local_artist_ids": [], "filed_ids": [], "has_albums": False, "albums_page": False,
            "albums_on": None, "albums_total": None, **facts})
        if section == "member":
            card["section"] = section
        return card

    # MusicBrainz ---------------------------------------------------------------------------------------------------

    def add_musicbrainz(self, connection, seed: Mapping[str, object], *, ensembles: bool = False) -> None:
        """Playing in an orchestra or a choir makes no family: a player's page and a band's leave it out, and an
        opened one names its members but not their other bands. ``ensembles``: a person's own are shown."""
        self.cut = not seed["complete"]
        if not is_group(seed):
            for band in own_bands(seed, ensembles=ensembles):
                self._add_band(band, member=seed["mbid"])
            return
        # What the band itself has a part in: an act it formed on equal terms with others is a project of its own too.
        projects = [project for project in own_bands(seed) if project["role"] != "own_name"]
        members = family_members(seed)
        self.cut = self.cut or len(members) > MAX_MEMBERS
        members = members[:MAX_MEMBERS]
        ensemble = seed["artist_kind"] in ENSEMBLE_KINDS
        pages = {} if ensemble else _pages(connection, [member["mbid"] for member in members])
        for member in members:
            card = self._card(member["mbid"], "member")
            card["reasons"].append(_member_reason(member))
            card["missing"] += _missing(member["spans"])
            if member["uncertain"]:
                card["missing"].append("not known to be an original or final member")
            card["former"] = "current" not in member["roles"]
        for project in projects:
            self._add_band(project, member=seed["mbid"])
            if project["mbid"] in self._cards:
                self._whole.add(project["mbid"])
        for member in () if ensemble else members:
            page = pages.get(member["mbid"])
            if page is None or not page["read"]:
                self.pending = True
                continue
            self.cut = self.cut or not page["complete"]
            if page.get("discogs_artist_id"):
                self._people[int(page["discogs_artist_id"])] = (page["native_name"] or page["name"],
                                                                _Known.on_page(page))
            for band in own_bands(page):
                if band["mbid"] != seed["mbid"]:
                    self._add_band(band, member=member["mbid"], of=page["native_name"] or page["name"])

    def _add_band(self, band: Mapping[str, object], *, member: str, of: str | None = None) -> None:
        if band["mbid"] not in self._cards and len(self._cards) >= MAX_CARDS:
            self.cut = True
            return
        card = self._card(band["mbid"], "band")
        reason = _band_reason(band)
        card["reasons"].append(f"{of}: {reason}" if of else _sentence(reason))
        card["missing"] += [f"{of}: {missing}" if of else missing for missing in _missing(band["spans"])]
        card["former"] = card["former"] and band["former"]
        if band["role"] == "band":
            self._members_of.setdefault(band["mbid"], set()).add(member)
        else:
            # Family for more than one member's playing in it: no lineup leaves an album of it out.
            self._whole.add(band["mbid"])

    def named(self, seed: Mapping[str, object] | None) -> list[str]:
        """Every MusicBrainz artist to describe: the cards, and whoever the seed's page names without a card."""
        return list(dict.fromkeys([*self._cards, *(item["related_mbid"] for item in (seed or {}).get(
            "relationships", []))]))

    def describe(self, facts: Mapping[str, Mapping[str, object]]) -> None:
        for mbid, card in self._cards.items():
            fact = facts[mbid]
            card.update(
                name=fact["native_name"] or fact["name"], musicbrainz_url=artist_url(mbid),
                latin_name=fact["name"] if fact["native_name"] and fact["native_name"] != fact["name"] else None,
                disambiguation=fact["disambiguation"], local_names=[*fact["local_names"], *fact["filed_names"]],
                local_artist_ids=[*fact["local_artist_ids"], *fact["filed_ids"]],
                filed_ids=list(fact["filed_ids"]), has_albums=fact["has_albums"],
                discogs_url=_discogs_url(fact["discogs_artist_id"]))
            if fact["unidentified_namesake"] and not card["local_names"]:
                card["missing"].append("your library's artist of this name is not identified yet")

    # Discogs -------------------------------------------------------------------------------------------------------

    def add_discogs(self, discogs: Mapping[str, object] | None, known: _Known,
                    seed: Mapping[str, object] | None) -> None:
        """What the opened artist's own Discogs page adds: a band's members, a person's other names."""
        if discogs is None:
            return
        listed = [("member", item) for item in discogs["members"] if item["active"] is not False] \
            if _is_band(seed, discogs) else [("name", item) for item in discogs["aliases"]]
        for kind, item in listed:
            if known.has(item):
                continue
            card = self._discogs_card(item, "member" if kind == "member" else "band")
            if card is None:
                return
            card["former"] = False
            card["reasons"].append("Also performs as" if kind == "name" else "Current member" if item["active"]
                                   else "Member")
            if kind == "member":
                card["missing"].append(_NO_YEARS)
                self._people.setdefault(int(item["discogs_artist_id"]), (item["name"], _Known()))

    def add_discogs_bands(self, connection, library_id: int, discogs: Mapping[str, object] | None, known: _Known,
                          seed: Mapping[str, object] | None) -> None:
        """The bands Discogs says the opened person, or a member of the opened band, belongs or belonged to. Playing in
        an orchestra or a choir makes no family, whichever side is opened."""
        own_id = next((artist["discogs_artist_id"] for artist in (discogs, seed)
                       if artist is not None and artist.get("discogs_artist_id")), None)
        if not _is_band(seed, discogs):
            people = {int(own_id): (None, _Known())} if own_id else {}
        elif is_ensemble((seed or discogs)["name"], [(seed or {}).get("artist_kind")]):
            people = {}
        else:
            people = self._people
        self.cut = self.cut or len(people) > MAX_MEMBERS
        asked = list(people)[:MAX_MEMBERS]
        # The library's own artists' pages are read with their identity.
        self.discogs_people = [person for person in asked if discogs is None or person != discogs["discogs_artist_id"]]
        for band in load_bands_of_people(connection, library_id=library_id, people=asked) if asked else ():
            of, named = people[int(band["person"])]
            if known.has(band) or named.has(band):
                continue
            card = self._discogs_card(band, "band")
            if card is None:
                return
            former = band["active"] is False
            card["former"] = card["former"] and former
            reason = "former member" if former else "current member" if band["active"] and not of else "member"
            card["reasons"].append(f"{of}: {reason}" if of else _sentence(reason))
            card["missing"].append(_NO_YEARS)

    def _discogs_card(self, item: Mapping[str, object], section: str) -> dict[str, object] | None:
        """The card of an artist only Discogs names; None when the family is full."""
        key = f"discogs:{item['discogs_artist_id']}"
        if key not in self._cards and len(self._cards) >= MAX_CARDS:
            self.cut = True
            return None
        return self._card(key, section, name=item["name"], source="discogs",
                          discogs_url=_discogs_url(item["discogs_artist_id"]),
                          local_artist_ids=list(item["local_artist_ids"]))

    # The library ---------------------------------------------------------------------------------------------------

    def add_local_names(self, connection, library_id: int) -> None:
        """The gallery's names of the cards: a shared name's own label, and the Discogs cards' local artists."""
        if not self._cards:
            return
        ids = sorted({int(local_id) for card in self._cards.values() if card["source"] == "discogs"
                      for local_id in card["local_artist_ids"]})
        names = {int(row["id"]): row["name"] for row in (_all(connection, _LOCAL_NAMES, {"ids": ids}) if ids else ())}
        for card in self._cards.values():
            if card["source"] == "discogs":
                card["local_names"] = [names[local_id] for local_id in card["local_artist_ids"] if local_id in names]
        mbids = [mbid for mbid, card in self._cards.items() if card["source"] == "musicbrainz"]
        for mbid, label in _split_labels(connection, library_id, mbids):
            self._cards[mbid]["local_names"].append(label)

    def add_album_pages(self, connection, library_id: int) -> None:
        """Members the library has no artist of whose page can be opened all the same: they are on an album of a band
        it has, or may be."""
        people = [key for key, card in self._cards.items() if card["section"] == "member"
                  and card["source"] == "musicbrainz" and not card["local_artist_ids"]]
        for mbid in _people_on_albums(connection, library_id, people) if people else ():
            self._cards[mbid]["albums_page"] = True

    def album_lineups(self, connection, library_id: int) -> dict[str, str]:
        """Whether a member who connects a band is on each of its albums: album key -> "on", "not_on" or "unknown";
        several members of one band count together. A band with an album none of them is on has the two counts on
        its card (``albums_on`` of ``albums_total``; an album nobody can tell of counts as theirs). A band linked
        by hand as well keeps all its albums: no row is read for it."""
        cards = {int(local_id): self._cards[key] for key in self._members_of
                 if key not in self._whole for local_id in self._cards[key]["local_artist_ids"]}
        rows = _album_presence(connection, library_id=library_id, pairs=[
            (int(local_id), member) for key, members in self._members_of.items()
            for local_id in self._cards[key]["local_artist_ids"] if int(local_id) in cards
            for member in sorted(members)])
        counted: dict[str, dict[str, int]] = {}
        for row in rows:
            states = counted.setdefault(cards[int(row["artist_id"])]["key"], {"on": 0, "not_on": 0, "unknown": 0})
            states[str(row["state"])] += 1
        for key, states in counted.items():
            if states["not_on"]:
                self._cards[key].update(albums_on=states["on"] + states["unknown"], albums_total=sum(states.values()))
        return {str(row["album_key"]): str(row["state"]) for row in rows}

    def linked_artists(self) -> dict[int, str]:
        """Each card's local artists: local artist id -> the card's source. Not the artists it is only filed under: a
        link is stored for the whole name, and nothing asks for it again when an album's own artist changes."""
        return {int(local_id): card["source"] for card in reversed(self._cards.values())
                for local_id in card["local_artist_ids"] if local_id not in card["filed_ids"]}

    def add_manual(self, names: Sequence[str]) -> None:
        for name in names:
            key = local_inventory_identity_key(name)
            card = next((card for card in self._cards.values()
                         if key in map(local_inventory_identity_key, card["local_names"])), None)
            if card is None:
                card = self._card(f"local:{key}", "band", name=name, source="manual", former=False, local_names=[name])
            # Not "by you": a link's source does not say who made it.
            card["reasons"].append(_BY_HAND)
            self._whole.add(card["key"])

    def result(self, *, own_names: Sequence[str]) -> dict[str, object]:
        own_keys = set(map(local_inventory_identity_key, own_names))
        cards = []
        for card in self._cards.values():
            # Two spellings of the artist itself can be two local artists.
            card["local_names"] = [name for name in dict.fromkeys(card["local_names"])
                                   if local_inventory_identity_key(name) not in own_keys]
            card["albums_page"] = card["albums_page"] and not card["local_names"]
            card["in_library"] = bool(card["local_names"]) or card["has_albums"]
            card["missing"] = list(dict.fromkeys(card["missing"]))
            card["reasons"] = list(dict.fromkeys(card["reasons"]))
            for key in ("local_artist_ids", "filed_ids", "has_albums"):
                del card[key]
            cards.append(card)
        cards.sort(key=lambda card: (card["section"] != "member", card["former"], name_match_key(card["name"]),
                                     card["key"]))
        return {"cards": cards, "pending": self.pending, "cut": self.cut}


# --- What a card says -----------------------------------------------------------------------------------------------

def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _years(spans: Sequence[Mapping[str, object]]) -> str:
    parts = []
    for span in spans:
        begin, end = (str(span[key] or "")[:4] for key in ("begin", "end"))
        if begin and end:
            parts.append(begin if begin == end else f"{begin}–{end}")
        elif begin:
            parts.append(f"from {begin}" if span["ended"] else f"since {begin}")
        elif end:
            parts.append(f"until {end}")
    return ", ".join(dict.fromkeys(parts))


def _missing(spans: Sequence[Mapping[str, object]]) -> list[str]:
    return [text for text, absent in (
        ("start date unknown", any(not span["begin"] for span in spans)),
        ("end date unknown", any(span["ended"] and not span["end"] for span in spans))) if absent]


def _member_reason(member: Mapping[str, object]) -> str:
    """A member of the opened band: what they are to it, what they play in it, and when."""
    roles = [_MEMBER_ROLES[role] for role in member["roles"]]
    instruments = list(member.get("instruments") or ())
    return _sentence(", ".join(filter(None, [*(roles or ([] if instruments else ["member"])), *instruments,
                                             _years(member["spans"])])))


def _band_reason(band: Mapping[str, object]) -> str:
    if band["role"] == "project":
        return "project"
    if band["role"] == "own_name":
        return "another name of the same person"
    parts = ["founder"] if band["founder"] else []
    if band["role"] == "band":
        instruments = list(band.get("instruments") or ())
        # What they play says they are a member, and closed years say they left.
        left = band["former"] and not (instruments and any(span["end"] for span in band["spans"]))
        parts += [*instruments, *(["former member"] if left else [] if instruments else ["member"])]
    return ", ".join(filter(None, [*parts, _years(band["spans"])]))


_ARTICLE = re.compile(r"^the\s+(?=\S)", re.IGNORECASE)


def _band_name_key(name: object) -> str:
    """One artist's name as MusicBrainz and Discogs may each write it: without Discogs' number ("Name (2)"),
    without a leading "The" and without accents."""
    plain = "".join(letter for letter in unicodedata.normalize("NFKD", _ARTICLE.sub("", discogs_artist_name(name)))
                    if not unicodedata.combining(letter))
    return name_match_key(plain)


def _discogs_url(artist_id: object) -> str | None:
    return f"https://www.discogs.com/artist/{int(artist_id)}" if artist_id else None


# --- Keyed reads ----------------------------------------------------------------------------------------------------

def _album_presence(connection, *, library_id: int, pairs: Sequence[tuple[int, str]]) -> list[Mapping[str, object]]:
    """For the albums of the given local artists (bands), whether the person paired with each is on them:
    ``{"artist_id", "album_key", "state"}`` per album a stored row speaks of (0625). Several persons of one band:
    on if any is, unknown if any is unknown."""
    if not pairs:
        return []
    return _all(connection, """
        select albums.artist_id, albums.album_key,
               case when bool_or(stored.state = 'on') then 'on' when bool_or(stored.state = 'unknown') then 'unknown'
                    else 'not_on' end as state
        from unnest(%(artists)s::bigint[], %(persons)s::uuid[]) as pair(artist_id, person)
        join library.local_albums albums on albums.artist_id = pair.artist_id and albums.library_id = %(library_id)s
        join library.album_member_presence stored
          on stored.library_id = albums.library_id and stored.album_key = albums.album_key
         and stored.artist_mbid = pair.person
        group by albums.artist_id, albums.album_key
    """, {"library_id": library_id, "artists": [artist for artist, _person in pairs],
          "persons": [person for _artist, person in pairs]})


_IDENTITY = """
    select artists.library_id, artists.id as local_artist_id, matches.state,
           case when matches.state = 'matched' then coalesce(remote.merged_into, matches.artist_mbid)::text end as mbid
    from library.local_artists artists
    left join library.local_artist_musicbrainz_matches matches
      on matches.library_id = artists.library_id and matches.local_artist_id = artists.id
    left join integration.musicbrainz_family_artists remote on remote.mbid = matches.artist_mbid
"""
_FIND_BY_ID = _IDENTITY + "where artists.library_id = %(library_id)s and artists.id = %(local_artist_id)s"
_FIND = _active_library_cte() + _IDENTITY + """
    where artists.library_id in (select library_id from active_library)
      and artists.artist_key = any(%(artist_keys)s::text[])
    order by (matches.state = 'matched') desc nulls last, array_position(%(artist_keys)s::text[], artists.artist_key)
    limit 1
"""


# A person by name, through the two name indexes of 0627, and only one who is of a band of this library: their
# albums are counted through the member's index of 0627. A person with an artist of their own is that artist.
_FIND_PERSON = _active_library_cte() + """
    select active_library.library_id, null::bigint as local_artist_id, 'matched' as state, person.mbid::text as mbid,
           true as person
    from active_library
    join integration.musicbrainz_family_artists person
      on lower(person.name collate "und-x-icu") = any(%(keys)s::text[])
      or lower(person.native_name collate "und-x-icu") = any(%(keys)s::text[])
    cross join lateral (
      select count(*) filter (where stored.state <> 'not_on') as albums_shown,
             count(*) filter (where stored.state = 'on') as albums_on
      from library.album_member_presence stored
      where stored.library_id = active_library.library_id and stored.artist_mbid = person.mbid
    ) present
    where person.merged_into is null and present.albums_shown > 0
      and not exists (
        select 1 from library.local_artist_musicbrainz_matches own
        where own.library_id = active_library.library_id and own.artist_mbid = person.mbid
          and own.state = 'matched')
    order by present.albums_on desc, person.mbid
    limit 1
"""


def _named_by_bands(connection, mbid: object) -> list[dict[str, object]]:
    """What the read pages of bands say of one person, as the person's own page would: their memberships."""
    return [dict(row) for row in _all(connection, """
        select coalesce(band.merged_into, band.mbid)::text as related_mbid, stored.relationship_type as type,
               true as forward, stored.begin_date, stored.end_date, stored.ended, stored.attributes
        from integration.musicbrainz_artist_relationships stored
        join integration.musicbrainz_family_artists band on band.mbid = stored.artist_mbid
        where stored.related_mbid = any(array(
                select %(mbid)s::uuid union all
                select merged.mbid from integration.musicbrainz_family_artists merged
                where merged.merged_into = %(mbid)s::uuid))
          and not stored.forward and stored.relationship_type in ('member of band', 'founder', 'collaboration')
          and band.read_at is not null
        order by stored.artist_mbid, stored.position
        limit %(limit)s
    """, {"mbid": str(mbid), "limit": MAX_RELATIONSHIPS})]


def _people_on_albums(connection, library_id: int, people: Sequence[str]) -> list[str]:
    """Who of the given persons is on an album of this library, or may be (0627's index by member), and can be
    opened by name: no artist of the library has the name, by the key an artist is opened with, and no other
    person ``find_person`` would open (0627's indexes by name)."""
    found = _all(connection, """
        select person.mbid::text as mbid, person.name, person.native_name
        from unnest(%(people)s::uuid[]) as given(mbid)
        join integration.musicbrainz_family_artists person on person.mbid = given.mbid
        cross join lateral (
          select array_remove(array[lower(person.name collate "und-x-icu"),
                                    lower(person.native_name collate "und-x-icu")], null) as keys
        ) named
        where exists (
            select 1 from library.album_member_presence stored
            where stored.library_id = %(library_id)s and stored.artist_mbid = person.mbid
              and stored.state <> 'not_on')
          and not exists (
            select 1 from integration.musicbrainz_family_artists other
            where (lower(other.name collate "und-x-icu") = any(named.keys)
                   or lower(other.native_name collate "und-x-icu") = any(named.keys))
              and other.mbid <> person.mbid and other.merged_into is null
              and exists (select 1 from library.album_member_presence stored
                          where stored.library_id = %(library_id)s and stored.artist_mbid = other.mbid
                            and stored.state <> 'not_on')
              and not exists (select 1 from library.local_artist_musicbrainz_matches own
                              where own.library_id = %(library_id)s and own.artist_mbid = other.mbid
                                and own.state = 'matched'))
    """, {"library_id": library_id, "people": list(people)})
    keys = {str(row["mbid"]): {local_inventory_identity_key(name) for name in (row["name"], row["native_name"])
                               if name} for row in found}
    taken = {str(row["artist_key"]) for row in _all(connection, """
        select artist_key from library.local_artists
        where library_id = %(library_id)s and artist_key = any(%(keys)s::text[])
    """, {"library_id": library_id, "keys": sorted(set().union(*keys.values()))})} if keys else set()
    return [mbid for mbid, named in keys.items() if named.isdisjoint(taken)]


def _pages(connection, mbids: Sequence[object]) -> dict[str, dict[str, object]]:
    if not mbids:
        return {}
    return {str(row["mbid"]): dict(row) for row in _all(connection, """
        select artist.mbid::text as mbid, artist.name, artist.native_name, artist.artist_kind, artist.begin_date,
               artist.end_date, artist.ended, artist.complete, artist.read_at is not null as read,
               artist.discogs_artist_id,
               coalesce(listed.relationships, '[]'::jsonb) as relationships
        from integration.musicbrainz_family_artists artist
        left join lateral (
          select jsonb_agg(jsonb_build_object(
                   'related_mbid', coalesce(related.merged_into, related.mbid), 'type', stored.relationship_type,
                   'name', related.name, 'native_name', related.native_name, 'artist_kind', related.artist_kind,
                   'discogs_artist_id', related.discogs_artist_id,
                   'forward', stored.forward, 'begin_date', stored.begin_date, 'end_date', stored.end_date,
                   'ended', stored.ended, 'attributes', stored.attributes) order by stored.position) as relationships
          from integration.musicbrainz_artist_relationships stored
          join integration.musicbrainz_family_artists related on related.mbid = stored.related_mbid
          where stored.artist_mbid = artist.mbid
            -- An artist merged into this one is no relative of it.
            and coalesce(related.merged_into, related.mbid) <> artist.mbid
        ) listed on true
        where artist.mbid = any(%(mbids)s::uuid[])
    """, {"mbids": [str(mbid) for mbid in mbids]})}


# An album of an artist can be filed under a name MusicBrainz does not match: the album's own certain artist (0177) says
# whose it is. Such a name is this artist's when every album under it is. Otherwise the artist only counts as in the
# library (``has_albums``): the name is another act's too, and the gallery shows a name's albums together.
_FACTS = """
    select artist.mbid::text as mbid, artist.name, artist.native_name, artist.disambiguation,
           artist.discogs_artist_id, coalesce(present.names, '{}'::text[]) as local_names,
           coalesce(present.ids, '{}'::bigint[]) as local_artist_ids,
           coalesce(filed.names, '{}'::text[]) as filed_names, coalesce(filed.ids, '{}'::bigint[]) as filed_ids,
           exists (select 1 from library.local_album_artist_identities identified
                   where identified.library_id = %(library_id)s and identified.artist_mbid = any(own.mbids)) as has_albums,
           exists (
             select 1 from library.local_artists namesake
             left join library.local_artist_musicbrainz_matches undecided
               on undecided.library_id = namesake.library_id and undecided.local_artist_id = namesake.id
             where namesake.library_id = %(library_id)s
               -- Compared in the key's own collation, or the unique index on it cannot answer.
               and namesake.artist_key = any(array[lower(artist.name collate "und-x-icu") collate "default",
                                                   lower(artist.native_name collate "und-x-icu") collate "default"])
               and coalesce(undecided.state, 'pending') not in ('matched', 'per_album')) as unidentified_namesake
    from integration.musicbrainz_family_artists artist
    cross join lateral (
      select array(select artist.mbid union all
                   select merged.mbid from integration.musicbrainz_family_artists merged
                   where merged.merged_into = artist.mbid) as mbids
    ) own
    left join lateral (
      select array_agg(local.name order by local.name) as names, array_agg(local.id order by local.name) as ids
      from library.local_artist_musicbrainz_matches matches
      join library.local_artists local on local.id = matches.local_artist_id
      where matches.library_id = %(library_id)s and matches.state = 'matched'
        and matches.artist_mbid = any(own.mbids)
    ) present on true
    left join lateral (
      select array_agg(local.name order by local.name) as names, array_agg(local.id order by local.name) as ids
      from library.local_artists local
      where local.id = any(array(
          select albums.artist_id from library.local_album_artist_identities identified
          join library.local_albums albums
            on albums.library_id = identified.library_id and albums.album_key = identified.album_key
          where identified.library_id = %(library_id)s and identified.artist_mbid = any(own.mbids)))
        and not exists (
          select 1 from library.local_artist_musicbrainz_matches decided
          where decided.library_id = %(library_id)s and decided.local_artist_id = local.id
            and decided.state in ('matched', 'per_album'))
        and not exists (
          select 1 from library.local_albums other
          left join library.local_album_artist_identities identified
            on identified.library_id = other.library_id and identified.album_key = other.album_key
          where other.artist_id = local.id
            and (identified.artist_mbid is null or identified.artist_mbid <> all(own.mbids)))
    ) filed on true
    where artist.mbid = any(%(mbids)s::uuid[])
"""


def _facts(connection, library_id: int, mbids: Sequence[str]) -> dict[str, Mapping[str, object]]:
    """What each MusicBrainz artist is called, its Discogs id, and which local artists are matched to it."""
    if not mbids:
        return {}
    return {str(row["mbid"]): row for row in _all(
        connection, _FACTS, {"mbids": list(mbids), "library_id": library_id})}


_LOCAL_NAMES = "select id, name from library.local_artists where id = any(%(ids)s::bigint[]) order by id"


def _split_labels(connection, library_id: int, mbids: Sequence[str]) -> list[tuple[str, str]]:
    from music_app.services.library_browse_postgres import _split_album_groups_cte_sql

    if not mbids:
        return []
    rows = _all(connection, "with " + _split_album_groups_cte_sql(
        "select %(library_id)s::bigint", artist_filter_sql="""
              and split_match.local_artist_id in (
                select owned.artist_id from library.local_album_artist_identities known
                join library.local_albums owned
                  on owned.library_id = known.library_id and owned.album_key = known.album_key
                where known.library_id = split_match.library_id and known.artist_mbid = any(%(mbids)s::uuid[]))""") + """
        select distinct artist_mbid::text as mbid, group_label from split_album_groups
        where artist_mbid = any(%(mbids)s::uuid[]) order by group_label
    """, {"library_id": library_id, "mbids": list(mbids)})
    return [(str(row["mbid"]), str(row["group_label"])) for row in rows]
