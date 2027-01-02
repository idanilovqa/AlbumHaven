"""Whether a band's member is on one of its albums: the album's own lineup decides, never the membership alone.

Evidence, best first: the performer credits of the album's MusicBrainz release, the credits of its Discogs release,
the lineup a web page gives, the years of the membership, and only when all are silent: unknown. Where a lineup is
given and the member is not in it, the member is not on the album, even when the membership has no end date. Credits are such a
lineup only when they name at least two of the band's members (LINEUP_MEMBERS) for the whole album or most of its
tracks and not as guests, or when they give the member's only role (singer, drummer, bassist, the one keyboardist) to
one other person; otherwise they say who is on, not who is not.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence, Set

from music_app.services.album_research_roles import OTHER, role_words
from music_app.services.musicbrainz_artist_family import GUEST_ATTRIBUTES
from music_app.services.musicbrainz_client import _valid_mbid, name_match_key

# Who plays or sings. Writers, producers and engineers are no lineup.
PERFORMER_TYPES = ("vocal", "instrument", "performer", "performing orchestra", "conductor", "programming")
# A credit of these types says what somebody does by its type alone.
_SAYS_WHAT = ("vocal", "performing orchestra", "conductor", "programming")
# Attributes that say how somebody plays, not what.
_NO_ROLE = GUEST_ATTRIBUTES | {"solo", "minor"}
MAX_PERFORMERS = 500
ON, NOT_ON, UNKNOWN = "on", "not_on", "unknown"
# What one source says of an album's lineup (0626). Only a source that answered can have none.
GIVEN, NONE, NOT_ASKED = "given", "none", "not_asked"
# The roles of a web page's credits (album_research_roles) that put nobody in a lineup.
_WEB_OFF_STAGE = frozenset({
    "songwriter", "composer", "lyricist", "arranger", "producer", "executive producer", "recording engineer", "mixing",
    "mastering", "remixer", "artwork", "photography", "design", "other"})
# Credits are the band's lineup, and so say who is not on the album, only when they name this many of its members
# for the whole album or most of its tracks. One credit of a singer on one track, guests, or outside players only
# leave the others to the next evidence. A web page's lineup needs as many names to say who is not on the album.
LINEUP_MEMBERS = 2
# Roles a band normally has one of. Credits that give a member's only such role to one other person, for the whole
# album or most of its tracks, say the member is not on it, even when that person is the only one named.
# Guitar and background vocals are not such roles: a band has several.
_ONE_OF_A_BAND = {
    "lead vocals": {"lead vocals", "vocals"},
    "drums": {"drums", "drum set", "drums (drum set)"},
    "bass": {"bass", "bass guitar", "electric bass guitar", "electric bass", "acoustic bass guitar", "fretless bass",
             "double bass", "contrabass"},
    "keyboards": {"keyboard", "keyboards", "piano", "grand piano", "electric piano", "synthesizer", "organ",
                  "hammond organ", "mellotron"},
}
_ROLE_OF = {name: role for role, names in _ONE_OF_A_BAND.items() for name in names}
# A credit so qualified takes nobody's place.
_DISCOGS_GUEST = ("guest", "additional", "session", "featuring")
_BESIDE_THE_LINEUP = (*_DISCOGS_GUEST, "backing", "background", "harmony", "choir")
# What a membership says beside the member's roles.
_NOT_A_ROLE = GUEST_ATTRIBUTES | {"original", "eponymous", "founder", "minor", "background vocals", "backing vocals"}


def held_roles(attributes: Sequence[object]) -> set[str]:
    """The one-of-a-band roles a membership names ("lead vocals", "drums (drum set)"), beside whatever else."""
    # A membership says "lead vocals" when it means the singer: plain "vocals" names no one-of-a-band role there.
    named = {str(attribute).casefold() for attribute in attributes} - {"vocals"}
    return {_ROLE_OF[attribute] for attribute in named if attribute in _ROLE_OF}


def member_roles(attributes: Sequence[object]) -> set[str]:
    """The one-of-a-band roles that are all a membership names: a singer who also plays the guitar is not replaced
    by another singer."""
    named = {str(attribute).casefold() for attribute in attributes} - _NOT_A_ROLE
    return set() if any(attribute == "vocals" or attribute not in _ROLE_OF for attribute in named) \
        else held_roles(attributes)


def keep_own_roles(members: Mapping[str, Mapping[str, object]]) -> None:
    """Takes a one-of-a-band role (``roles``) from the members who held it (``held``) at the same time as another:
    a band with two singers at once has no singer one credit replaces, whatever else one of them plays. Without
    years nobody knows whether two members overlapped: singers, drummers and bassists are then taken to follow
    each other, keyboard players to play side by side."""
    for role in _ONE_OF_A_BAND:
        holders = [member for member in members.values() if role in member["held"]]
        shared = [member for member in holders if any(
            other is not member and _together(member["spans"], other["spans"], unknown=role == "keyboards")
            for other in holders)]
        for member in shared:
            member["roles"].discard(role)


def _together(spans: Sequence[Mapping[str, object]], others: Sequence[Mapping[str, object]], *, unknown: bool) -> bool:
    """Whether two memberships overlap by more than the year one member handed over to the other."""
    if not spans or not others:
        return unknown
    answers = {_overlap(_years(span), _years(other)) for span in spans for other in others}
    return True if True in answers else unknown if None in answers else False


def _years(span: Mapping[str, object]) -> tuple[int | None, float | None]:
    end = _year(span.get("end_date"))
    return _year(span.get("begin_date")), end if end is not None else None if span.get("ended") else float("inf")


def _overlap(one: tuple, other: tuple) -> bool | None:
    (begin, end), (other_begin, other_end) = one, other
    if (end is not None and other_begin is not None and end <= other_begin) \
            or (other_end is not None and begin is not None and other_end <= begin):
        return False
    return None if None in (begin, end, other_begin, other_end) else True


def _taken(held: Mapping[str, Mapping[object, set | None]], tracks: int) -> list[str]:
    """The roles one person holds for the whole release (None) or for most of its tracks."""
    return sorted(role for role, people in held.items()
                  if any(_most(on, tracks) for on in people.values()))


def _most(on: set | None, tracks: int) -> bool:
    return on is None or bool(tracks) and len(on) * 2 > tracks


def _hold(held: dict[str, dict[object, set | None]], role: str | None, person: object,
          on: Sequence[object] | None) -> None:
    if role:
        _cover(held.setdefault(role, {}), person, on)


def _cover(people: dict[object, set | None], person: object, on: Sequence[object] | None) -> None:
    """Adds the tracks of one credit to its person's; None is the whole release."""
    if people.get(person, ()) is not None:
        people[person] = None if on is None else {*people.get(person, ()), *on}


# Discogs roles that put nobody in a lineup: who wrote, recorded, drew or released it. A role is free text there
# ("Bass, Written-By"), so a credit counts as a performer's when any part of it is not one of these.
_DISCOGS_OFF_STAGE = (
    "written", "lyrics", "music by", "words by", "composed", "songwriter", "author", "arranged", "producer",
    "produced", "engineer", "mixed", "mastered", "recorded", "transfer", "restor", "artwork", "art direction",
    "design", "graphics", "photo", "layout", "cover", "sleeve", "notes", "text", "compiled", "curat", "research",
    "supervis", "management", "executive", "a&r", "technician", "remix", "edited", "lacquer", "illustration",
    "painting", "coordinator", "thanks", "legal", "booking", "publish", "copyright", "licensed", "manufactured",
    "distributed", "pressed", "crew", "directed", "film", "video", "translated", "programmed by", "concept",
    "typography", "logo", "other", "tracking", "overdub", "sequenced", "tape op", "product manager", "direction",
    "director", "promotion", "public relations", "adapted", "orchestrated", "libretto", "lettering", "model",
    "copyist", "dj mix")


_DISCOGS_NUMBER = re.compile(r"\s*\(\d+\)$")


def plays(role: str) -> bool:
    """Whether a Discogs role, without its bracketed detail, puts somebody in a lineup."""
    return not any(word in role.casefold() for word in _DISCOGS_OFF_STAGE)


def without_number(name: object) -> str:
    """Discogs numbers artists and labels of one name: "Ada Birk (2)"."""
    return _DISCOGS_NUMBER.sub("", str(name))


def release_performers(payload: Mapping[str, object]) -> dict[str, object]:
    """Who performs on a MusicBrainz release, credited on the release or on its recordings, from the release as
    the track identity reader already fetches it (artist and recording-level relations).

    ``performers``: ``{"mbid", "guest", "tracks"}`` each, in the release's order; a ``guest`` has guest credits
    only, and ``tracks`` is how many tracks the credits are on, None for the whole release or every track.
    ``lineup_credits`` counts the credits that are not a guest's: a release that credits guests only gives no
    lineup, and neither does a band or artist credited just for performing its own release. ``taken_roles``: the
    one-of-a-band roles those credits give one person for the whole release or most of its tracks."""
    found: dict[str, dict[str, object]] = {}
    lineup_credits = 0
    held: dict[str, dict[object, set | None]] = {}
    recordings = [track.get("recording") for medium in _list(payload.get("media")) if isinstance(medium, Mapping)
                  for track in _list(medium.get("tracks")) if isinstance(track, Mapping)]
    own_artists = {(credit.get("artist") or {}).get("id") for entity in (payload, *recordings) if isinstance(entity, Mapping)
                   for credit in _list(entity.get("artist-credit")) if isinstance(credit, Mapping)}
    for track, relations in [(None, payload.get("relations")), *(
            (place, recording.get("relations")) for place, recording in enumerate(recordings)
            if isinstance(recording, Mapping))]:
        for relation in _list(relations):
            artist = relation.get("artist") if isinstance(relation, Mapping) else None
            person = _valid_mbid(artist.get("id")) if isinstance(artist, Mapping) else None
            if not person or relation.get("type") not in PERFORMER_TYPES:
                continue
            attributes = [str(attribute).casefold() for attribute in _list(relation.get("attributes"))]
            guest = not GUEST_ATTRIBUTES.isdisjoint(attributes)
            says_what = relation["type"] in _SAYS_WHAT or any(attribute not in _NO_ROLE for attribute in attributes)
            if not says_what and artist.get("id") in own_artists:
                continue
            on = None if track is None else [track]
            credit = found.setdefault(person, {"guest": {}, "lineup": {}})
            # A guest's tracks are no part of what the same person plays as the lineup's.
            _cover(credit["guest" if guest else "lineup"], person, on)
            if guest:
                continue
            lineup_credits += 1
            if relation.get("type") == "vocal":
                # A vocal credit that names no kind of vocals is the release's singer.
                kinds = [attribute for attribute in attributes if attribute.endswith("vocals")]
                attributes = ["lead vocals"] if "lead vocals" in kinds or not kinds else []
            for attribute in attributes:
                _hold(held, _ROLE_OF.get(attribute), person, on)
    performers = []
    for person, credit in list(found.items())[:MAX_PERFORMERS]:
        on = (credit["lineup"] or credit["guest"])[person]
        performers.append({"mbid": person, "guest": not credit["lineup"],
                           "tracks": None if on is None or len(on) >= len(recordings) else len(on)})
    return {"performers": performers, "lineup_credits": lineup_credits, "taken_roles": _taken(held, len(recordings))}


def in_lineup(performer: Mapping[str, object], tracks: int) -> bool:
    """Whether a stored performer of a release (``guest``, ``track_count``) is in its lineup: no guest, and on the
    whole release or most of its ``tracks``."""
    count = performer["track_count"]
    return not performer["guest"] and (count is None or tracks > 0 and count * 2 > tracks)


def web_performer(role: object) -> bool:
    """Whether a web page's credit, by its stored role, puts somebody in a lineup; without a role it does."""
    # A page stored before roles had one name kept its own words: "Mixed and mastered by" plays nothing, "Tabla" does.
    return any(name not in _WEB_OFF_STAGE or name == OTHER and plays(words)
               for name, words in role_words(role)) if role else True


def _off_stage(role: object) -> bool:
    # "Vocals [Cover]" is a singer: the brackets hold the role's own detail.
    return not plays(str(role).split("[")[0])


def _guest_credit(roles: Sequence[str]) -> bool:
    """ "Featuring, Vocals" and "Vocals [Guest]" are a guest's; "Bass, Additional Keyboards" is the bassist's."""
    marked = [any(word in role.casefold() for word in _DISCOGS_GUEST) for role in roles]
    return all(marked) or any(role.split("[")[0].strip().casefold() in _DISCOGS_GUEST for role in roles)


def discogs_lineup(credits: Sequence[Mapping[str, object]], *, tracks: int) -> dict[str, object] | None:
    """Who a Discogs release names as playing or singing, on the release or on a track; None when it credits no
    performer. ``credits``: the rows of ``discogs_release_credits.release_credits``; ``tracks``: how many tracks
    the release has.

    ``ids`` and ``names`` (name keys): everybody credited. ``lineup_ids`` and ``lineup_names``: who is credited,
    not as a guest, for the whole release or most of its tracks. ``roles``: the one-of-a-band roles the credits
    give one person for the whole release or most of its tracks. ``given``: somebody is no guest."""
    names: dict[int, set[str]] = {}
    covered: dict[object, set | None] = {}
    held: dict[str, dict[object, set | None]] = {}
    for credit in credits:
        roles = [str(role) for role in credit["roles"] if not _off_stage(role)]
        if not roles:
            continue
        person = int(credit["artist_id"])
        names.setdefault(person, set()).update(
            name_match_key(without_number(name)) for name in (credit["name"], credit["credited_as"]) if name)
        if _guest_credit(roles):
            continue
        _cover(covered, person, credit.get("positions"))
        plain = [role.split("[")[0].strip().casefold() for role in roles]
        for role, written in zip(plain, roles):
            # "Guitar, Vocals" is a guitarist who sings along: plain "Vocals" is the singer's only on its own.
            if not any(word in written.casefold() for word in _BESIDE_THE_LINEUP) \
                    and not (role == "vocals" and len(plain) > 1):
                _hold(held, _ROLE_OF.get(role), person, credit.get("positions"))
    if not names:
        return None
    lineup = {person for person, on in covered.items() if _most(on, tracks)}
    return {"ids": set(names), "names": set().union(*names.values()), "lineup_ids": lineup,
            "lineup_names": set().union(*(names[person] for person in lineup)),
            "roles": set(_taken(held, tracks)), "given": bool(covered)}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def by_years(year: int | None, spans: Sequence[Mapping[str, object]]) -> str | None:
    """What the years of a membership say of an album of one year; None when a missing date leaves it open."""
    if year is None or not spans:
        return None
    open_question = False
    for span in spans:
        begin, end = _year(span.get("begin_date")), _year(span.get("end_date"))
        over = bool(span.get("ended")) or end is not None
        after_begin = None if begin is None else year >= begin
        before_end = (year <= end) if end is not None else (None if over else True)
        if after_begin and before_end:
            return ON
        if after_begin is not False and before_end is not False:
            open_question = True
    return None if open_question else NOT_ON


def _year(date: object) -> int | None:
    return int(str(date)[:4]) if date else None


def presences(members: Mapping[str, Mapping[str, object]], *, musicbrainz: Mapping[str, Set] | None,
              discogs: Mapping[str, object] | None, web_names: Set[str], year: int | None) -> dict[str, tuple[str, str]]:
    """``(state, source)`` per member of one album's band, from the best evidence that speaks of each.

    ``members``: by id, ``{"mbids", "discogs_ids", "names", "roles", "spans"}``: the ids and name keys of the
    person under every name of theirs, and their one-of-a-band roles. ``musicbrainz``: ``{"ids", "lineup",
    "roles"}``: who the release credits, who of them is in its lineup (``in_lineup``) and the roles it gives; None
    when it gives no lineup. ``discogs``: what ``discogs_lineup`` gives. ``web_names``: the name keys of the
    lineups proven pages give.

    A source that names the member puts them on the album, whatever a better source leaves out: credits are
    seldom complete. A name alone on Discogs may be a namesake's: it does not count against membership years that say the
    member was gone. Only a member nobody names is not on it, by the best source that gives a lineup without
    them, else by one that gives their role to somebody else."""
    on: dict[str, str] = {}
    by_name: dict[str, str] = {}
    absent: dict[str, str] = {}
    replaced: dict[str, str] = {}

    def credited(source: str, roles: Set[str], named: Callable[[Mapping[str, object], bool], bool],
                 maybe: Callable[[Mapping[str, object]], bool] = lambda _member: False) -> None:
        lineup = sum(named(member, True) for member in members.values()) >= LINEUP_MEMBERS
        for mbid, member in members.items():
            if named(member, False):
                (on if source == "musicbrainz_credits" or member["discogs_ids"] else by_name).setdefault(mbid, source)
            elif maybe(member):
                continue
            elif lineup:
                absent.setdefault(mbid, source)
            elif member["roles"] and member["roles"] <= roles:
                replaced.setdefault(mbid, source)

    if musicbrainz is not None:
        credited("musicbrainz_credits", musicbrainz["roles"], lambda member, lineup: not musicbrainz[
            "lineup" if lineup else "ids"].isdisjoint(member["mbids"]))
    if discogs is not None:
        # A member whose Discogs artist is known is that artist. Somebody else of the name may be another person,
        # or the member under a second Discogs page: that says neither that the member is on the album nor that
        # they are not.
        credited("discogs_credits", discogs["roles"], lambda member, lineup: not (
            discogs["lineup_ids" if lineup else "ids"].isdisjoint(member["discogs_ids"]) if member["discogs_ids"]
            else discogs["lineup_names" if lineup else "names"].isdisjoint(member["names"])),
            lambda member: not discogs["names"].isdisjoint(member["names"]))
    # A page's lineup is the album's lineup, once it names two people and one of them is a member under a name
    # MusicBrainz knows: who is not in it is not on the album.
    named_on_page = {mbid for mbid, member in members.items() if not web_names.isdisjoint(member["names"])}
    for mbid in members:
        if mbid in named_on_page:
            # The page is this album's own: who it names by a name of the member's is the member.
            on.setdefault(mbid, "web_lineup")
        elif named_on_page and len(web_names) >= LINEUP_MEMBERS:
            absent.setdefault(mbid, "web_lineup")
    answers: dict[str, tuple[str, str]] = {}
    for mbid, member in members.items():
        found_by_years = by_years(year, member["spans"])
        if mbid in on or mbid in by_name and found_by_years != NOT_ON:
            answers[mbid] = (ON, on.get(mbid) or by_name[mbid])
        elif mbid in absent or mbid in replaced:
            answers[mbid] = (NOT_ON, absent.get(mbid) or replaced[mbid])
        else:
            answers[mbid] = (found_by_years, "membership_years") if found_by_years else (UNKNOWN, "none")
    return answers
