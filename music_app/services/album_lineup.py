"""Whether a band's member is on one of its albums: the album's own lineup decides, never the membership alone.

Evidence, best first: the performer credits of the album's MusicBrainz release, the credits of its Discogs release,
the lineup a web page gives, the years of the membership, and only when all are silent: unknown. Where a lineup is
given and the member is not in it, the member is not on the album, even when the membership has no end date. Credits are such a
lineup only when they name at least two of the band's members (LINEUP_MEMBERS), or when they give the member's
own role (singer, drummer, bassist, the one keyboardist) to somebody else; otherwise they say who is on, not who
is not.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence, Set

from music_app.services.musicbrainz_artist_family import GUEST_ATTRIBUTES
from music_app.services.musicbrainz_client import _valid_mbid, name_match_key

# Who plays or sings. Writers, producers and engineers are no lineup.
PERFORMER_TYPES = ("vocal", "instrument", "performer")
MAX_PERFORMERS = 500
ON, NOT_ON, UNKNOWN = "on", "not_on", "unknown"
# Credits are the band's lineup, and so say who is not on the album, only when they name this many of its members.
# One credit of a singer on one track, or of outside players only, leaves the others to the next evidence.
LINEUP_MEMBERS = 2
# Roles a band normally has one of. Credits that give a member's own such role to somebody else, for the whole
# album or most of its tracks, say the member is not on it, even when that somebody is the only one named.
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
_BESIDE_THE_LINEUP = ("guest", "additional", "session", "featuring", "backing", "background", "harmony", "choir")


def member_roles(attributes: Sequence[object]) -> set[str]:
    """The one-of-a-band roles a membership names ("lead vocals", "drums (drum set)"); none when it names none."""
    # A membership says "lead vocals" when it means the singer: plain "vocals" names no one-of-a-band role there.
    named = {str(attribute).casefold() for attribute in attributes} - {"vocals"}
    return {_ROLE_OF[attribute] for attribute in named if attribute in _ROLE_OF}


def _taken(held: Mapping[str, set | None], tracks: int) -> list[str]:
    """The roles held for the whole release (None) or for most of its tracks."""
    return sorted(role for role, on in held.items() if on is None or (tracks and len(on) * 2 > tracks))


def _hold(held: dict[str, set | None], role: str | None, on: Sequence[object] | None) -> None:
    if role and held.get(role, ()) is not None:
        held[role] = None if on is None else {*held.get(role, ()), *on}
# Discogs roles that put nobody in a lineup: who wrote, recorded, drew or released it. A role is free text there
# ("Bass, Written-By"), so a credit counts as a performer's when any part of it is not one of these.
_DISCOGS_OFF_STAGE = (
    "written", "lyrics", "music by", "words by", "composed", "songwriter", "author", "arranged", "producer",
    "produced", "engineer", "mixed", "mastered", "recorded", "transfer", "restor", "artwork", "art direction",
    "design", "graphics", "photo", "layout", "cover", "sleeve", "notes", "text", "compiled", "curat", "research",
    "supervis", "management", "executive", "a&r", "technician", "remix", "edited", "lacquer", "illustration",
    "painting", "coordinator", "thanks", "legal", "booking", "publish", "copyright", "licensed", "manufactured",
    "distributed", "pressed", "crew", "directed", "film", "video", "translated", "programmed by", "concept",
    "typography", "logo", "other")


_DISCOGS_NUMBER = re.compile(r"\s*\(\d+\)$")


def release_performers(payload: Mapping[str, object]) -> dict[str, object]:
    """Who performs on a MusicBrainz release, credited on the release or on its recordings, from the release as
    the track identity reader already fetches it (artist and recording-level relations).

    ``performers``: their MusicBrainz ids. ``lineup_credits`` counts the credits that are not a guest's: a release
    that credits guests only gives no lineup. ``taken_roles``: the one-of-a-band roles those credits give
    somebody for the whole release or most of its tracks."""
    found: dict[str, None] = {}
    lineup_credits = 0
    held: dict[str, set | None] = {}
    recordings = [track.get("recording") for medium in _list(payload.get("media")) if isinstance(medium, Mapping)
                  for track in _list(medium.get("tracks")) if isinstance(track, Mapping)]
    for track, relations in [(None, payload.get("relations")), *(
            (place, recording.get("relations")) for place, recording in enumerate(recordings)
            if isinstance(recording, Mapping))]:
        for relation in _list(relations):
            artist = relation.get("artist") if isinstance(relation, Mapping) else None
            person = _valid_mbid(artist.get("id")) if isinstance(artist, Mapping) else None
            if not person or relation.get("type") not in PERFORMER_TYPES:
                continue
            found.setdefault(person)
            attributes = [str(attribute).casefold() for attribute in _list(relation.get("attributes"))]
            if not GUEST_ATTRIBUTES.isdisjoint(attributes):
                continue
            lineup_credits += 1
            if relation.get("type") == "vocal":
                # A vocal credit that names no kind of vocals is the release's singer.
                kinds = [attribute for attribute in attributes if attribute.endswith("vocals")]
                attributes = ["lead vocals"] if "lead vocals" in kinds or not kinds else []
            for attribute in attributes:
                _hold(held, _ROLE_OF.get(attribute), None if track is None else [track])
    return {"performers": list(found)[:MAX_PERFORMERS], "lineup_credits": lineup_credits,
            "taken_roles": _taken(held, len(recordings))}


def discogs_lineup(credits: Sequence[Mapping[str, object]], *, tracks: int) -> dict[str, set] | None:
    """Who a Discogs release names as playing or singing, on the release or on a track: ``{"ids", "names",
    "roles"}``; None when it credits no performer. ``credits``: the rows of
    ``discogs_release_credits.release_credits``; ``tracks``: how many tracks the release has. ``roles``: the
    one-of-a-band roles the credits give somebody for the whole release or most of its tracks."""
    ids, names = set(), set()
    held: dict[str, set | None] = {}
    for credit in credits:
        # "Vocals [Cover]" is a singer: the brackets hold the role's own detail.
        roles = [str(role).split("[")[0].strip().casefold() for role in credit["roles"]]
        if all(any(word in role for word in _DISCOGS_OFF_STAGE) for role in roles):
            continue
        for role, written in zip(roles, credit["roles"]):
            if not any(word in str(written).casefold() for word in _BESIDE_THE_LINEUP):
                _hold(held, _ROLE_OF.get(role), credit.get("positions"))
        ids.add(int(credit["artist_id"]))
        # Discogs numbers artists of one name: "Ada Birk (2)".
        names.update(name_match_key(_DISCOGS_NUMBER.sub("", str(name)))
                     for name in (credit["name"], credit["credited_as"]) if name)
    return {"ids": ids, "names": names, "roles": set(_taken(held, tracks))} if ids else None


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
              discogs: Callable[[], Mapping[str, Set] | None], web_names: Callable[[], Set[str] | None],
              year: int | None) -> dict[str, tuple[str, str]]:
    """``(state, source)`` per member of one album's band, from the best evidence that speaks of each.

    ``members``: by id, ``{"mbids", "discogs_ids", "names", "roles", "spans"}``: the ids and name keys of the
    person under every name of theirs, and their one-of-a-band roles. ``musicbrainz``: ``{"ids", "roles"}``, who
    the release credits and the roles it gives; None when it gives no lineup. ``discogs`` (``discogs_lineup``) and
    ``web_names`` (name keys) are asked only while a member is open."""
    answers: dict[str, tuple[str, str]] = {}
    # Members whose every role the credits give to somebody else: not on the album, unless a later source names
    # them. One unmarked guest's credit must not outrank a lineup that has the member in it.
    replaced: dict[str, str] = {}

    def credited(source: str, roles: Set[str], named: Callable[[Mapping[str, object]], bool]) -> None:
        on = {mbid for mbid, member in members.items() if named(member)}
        for mbid, member in members.items():
            if mbid in on or len(on) >= LINEUP_MEMBERS:
                answers.setdefault(mbid, (ON if mbid in on else NOT_ON, source))
            elif member["roles"] and member["roles"] <= roles:
                replaced.setdefault(mbid, source)

    if musicbrainz is not None:
        credited("musicbrainz_credits", musicbrainz["roles"],
                 lambda member: not musicbrainz["ids"].isdisjoint(member["mbids"]))
    if len(answers) < len(members) and (found := discogs()) is not None:
        credited("discogs_credits", found["roles"],
                 lambda member: not found["ids"].isdisjoint(member["discogs_ids"])
                 or not found["names"].isdisjoint(member["names"]))
    if len(answers) < len(members) and (names := web_names()) is not None:
        # A page's lineup is given as the album's lineup: who is not in it is not on the album.
        for mbid, member in members.items():
            if not names.isdisjoint(member["names"]):
                answers.setdefault(mbid, (ON, "web_lineup"))
            elif mbid not in replaced:
                answers.setdefault(mbid, (NOT_ON, "web_lineup"))
    for mbid, member in members.items():
        if mbid in answers:
            continue
        if mbid in replaced:
            answers[mbid] = (NOT_ON, replaced[mbid])
        else:
            found_by_years = by_years(year, member["spans"])
            answers[mbid] = (found_by_years, "membership_years") if found_by_years else (UNKNOWN, "none")
    return answers
