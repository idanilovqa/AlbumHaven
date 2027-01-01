"""Lineup, guests, credits, trivia and release of one album, as Album Details shows them below the tracks.

``release_facts`` takes from a MusicBrainz release answer what is kept of it (0725); ``album_facts`` turns the
album's stored rows into the sections. Each section is one source's word: MusicBrainz, Discogs or one web page,
the one that says more, in that order where they say as much. What nobody knows is not mentioned.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence

from music_app.services.album_lineup import plays, without_number
from music_app.services.album_research_facts import HIGH, LOW, NOTE, about_the_work
from music_app.services.album_research_roles import OTHER, role_words, standard_roles
from music_app.services.discogs_edition_display import edition_labels, label_key, names_no_label
from music_app.services.discogs_release_credits import release_credits
from music_app.services.music_sites import site_badge
from music_app.services.musicbrainz_artist_family import GUEST_ATTRIBUTES
from music_app.services.musicbrainz_client import _audio_tracks, _integer, _text, _valid_mbid, name_match_key

FACT_ORDER = ("lineup", "guests", "credits", "release", "did_you_know")
# Raised when more is taken from a release: those read before are read again.
FACTS_VERSION = 1
MAX_CREDITS, MAX_LABELS, MAX_RIGHTS, MAX_PLACES = 500, 20, 40, 40
_ROLES_PER_PERSON = 6
# Two of a band's members named: who else plays on a few tracks is a guest (as D7's LINEUP_MEMBERS).
_MEMBERS_KNOWN = 2

PERFORMER = "performer"
# The credit lines, in order: the name each stands under.
_CREDIT_LINES = {"music": "Music by", "lyrics": "Lyrics by", "written": "Written by", "produced": "Produced by",
                 "recorded_at": "Recorded at", "engineered": "Engineered by", "mixed_at": "Mixed at", "mixed": "Mixed by",
                 "mastered_at": "Mastered at", "mastered": "Mastered by", "cover_art": "Cover art by"}
_MUSICBRAINZ_KINDS = {
    "vocal": PERFORMER, "instrument": PERFORMER, "performer": PERFORMER, "performing orchestra": PERFORMER,
    "conductor": PERFORMER, "programming": PERFORMER, "composer": "music", "lyricist": "lyrics", "librettist": "lyrics",
    "writer": "written", "producer": "produced", "engineer": "engineered", "recording": "engineered", "mix": "mixed",
    "mastering": "mastered", "artwork": "cover_art", "illustration": "cover_art", "design/illustration": "cover_art"}
_MUSICBRAINZ_PLACES = {"recorded at": "recorded_at", "mixed at": "mixed_at", "mastered at": "mastered_at"}
_RIGHTS = {"phonographic copyright": "℗", "copyright": "©"}
_ROLE_OF_TYPE = {"performing orchestra": "orchestra", "conductor": "conductor", "programming": "programming"}
_ROLE_NAMES = {"lead vocals": "vocals", "other vocals": "vocals", "background vocals": "backing vocals",
               "choir vocals": "choir", "drums (drum set)": "drums"}
# Not the producer, mixer or writer of the album, only somebody beside them.
_BESIDE = frozenset({"additional", "assistant", "associate", "executive"})
# The names ``standard_roles`` gives Discogs' and web pages' credits.
_STANDARD_KINDS = {"composer": "music", "lyricist": "lyrics", "songwriter": "written", "producer": "produced",
                   "recording engineer": "engineered", "mixing": "mixed", "mastering": "mastered", "artwork": "cover_art"}
_NO_ROLE = frozenset({"featuring", "guest", "performer", "other instrument"})
_OFF_STAGE = frozenset({"other", "arranger", "executive producer", "remixer", "photography", "design"})
_LINEUP_ORDER = (("vocals",), ("guitar",), ("bass",), ("keyboard", "piano", "organ", "synth"), ("drum", "percussion"))
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
           "December")


# --- What is kept of a MusicBrainz release ------------------------------------------------------------------------------

def release_facts(payload: Mapping[str, object]) -> dict[str, object]:
    """``labels`` [{"name", "number"}], ``rights`` [{"sign", "year", "name"}], ``places`` [{"kind", "name"}] and ``credits``
    [{"mbid", "name", "kind", "role", "guest"}]. A place and a credit are of the whole release ("tracks" null) or of tracks:
    [[first, last]], counted through the release; ``media_tracks`` [[position, tracks]] says which those are."""
    media, recordings = [], []
    for medium in payload.get("media") or []:
        if isinstance(medium, Mapping):
            tracks = _audio_tracks(medium)
            media.append([_integer(medium.get("position")) or 1, len(tracks)])
            recordings += [track.get("recording") if isinstance(track.get("recording"), Mapping) else {} for track in tracks]
    own_artists = {_valid_mbid((credit.get("artist") or {}).get("id")) for entity in (payload, *recordings)
                   for credit in entity.get("artist-credit") or [] if isinstance(credit, Mapping)}
    credits: dict[tuple, set | None] = {}
    places: dict[tuple, set | None] = {}
    rights: dict[tuple, set | None] = {}
    for number, entity in [(None, payload), *enumerate(recordings)]:
        for relation in _with_works(entity):
            kind, about = str(relation.get("type")), relation.get("target-type")
            target = relation.get(str(about))
            name = _text(target.get("name")) if isinstance(target, Mapping) else ""
            if not _named(name):
                continue
            if kind in _RIGHTS and about in ("label", "artist"):
                year = (_text(relation.get("begin")) or _text(relation.get("end")))[:4]
                _hold(rights, (_RIGHTS[kind], year or None, name), number)
            elif about == "place" and kind in _MUSICBRAINZ_PLACES:
                area = _text((target.get("area") or {}).get("name"))
                _hold(places, (_MUSICBRAINZ_PLACES[kind], f"{name}, {area}" if area and area not in name else name), number)
            elif about == "artist" and kind in _MUSICBRAINZ_KINDS:
                mbid = _valid_mbid(target.get("id"))
                for role, guest in _musicbrainz_roles(kind, relation):
                    # That a band performs its own album says nothing of who is in it.
                    if role or _MUSICBRAINZ_KINDS[kind] != PERFORMER or mbid not in own_artists:
                        _hold(credits, (mbid, name, _MUSICBRAINZ_KINDS[kind], role, guest), number)
    # A compilation names the owner of every recording: only those of most of its tracks are the release's.
    said = {sign for (sign, _year, _name), on in rights.items() if on is None}
    whole = [key for key, on in rights.items() if on is None or key[0] not in said and len(on) * 2 > len(recordings)]
    labels = [{"name": _text((item.get("label") or {}).get("name")), "number": _text(item.get("catalog-number"))}
              for item in payload.get("label-info") or [] if isinstance(item, Mapping)]
    return {
        "labels": [{"name": item["name"], "number": item["number"] if _named(item["number"]) else None}
                   for item in labels if _named(item["name"])][:MAX_LABELS],
        "rights": [{"sign": sign, "year": year, "name": name} for sign, year, name in whole][:MAX_RIGHTS],
        "places": [{"kind": kind, "name": name, "tracks": _spans(on)} for (kind, name), on in places.items()][:MAX_PLACES],
        "credits": [{"mbid": mbid, "name": name, "kind": kind, "role": role, "guest": guest, "tracks": _spans(on)}
                    for (mbid, name, kind, role, guest), on in credits.items()][:MAX_CREDITS],
        "media_tracks": media}


def _with_works(entity: Mapping[str, object]) -> Iterable[Mapping[str, object]]:
    """An entity's relations, and those of the works it performs."""
    for relation in entity.get("relations") or []:
        if isinstance(relation, Mapping):
            yield relation
            if relation.get("target-type") == "work" and relation.get("type") == "performance":
                yield from (credit for credit in (relation.get("work") or {}).get("relations") or []
                            if isinstance(credit, Mapping) and credit.get("target-type") == "artist")


def _musicbrainz_roles(kind: str, relation: Mapping[str, object]) -> list[tuple[str | None, bool]]:
    attributes = [str(value).casefold() for value in relation.get("attributes") or []]
    if _MUSICBRAINZ_KINDS[kind] != PERFORMER:
        return [] if _BESIDE.intersection(attributes) else [(None, False)]
    guest = not GUEST_ATTRIBUTES.isdisjoint(attributes)
    if kind in _ROLE_OF_TYPE:
        return [(_ROLE_OF_TYPE[kind], guest)]
    named = [value for value in attributes if value not in GUEST_ATTRIBUTES | {"solo", "minor"}]
    if kind == "vocal":
        named = [value for value in named if value.endswith("vocals")] or ["vocals"]
    return [(_ROLE_NAMES.get(value, value), guest) for value in named] or [(None, guest)]


def _named(value: object) -> bool:
    """MusicBrainz writes what is not known, or does not exist, in brackets: "[unknown]", "[no label]", "[none]"."""
    text = str(value or "").strip()
    return bool(text) and not (text.startswith("[") and text.endswith("]"))


def _hold(held: dict[tuple, set | None], key: tuple, number: int | None) -> None:
    if held.setdefault(key, set()) is not None:
        held[key] = None if number is None else held[key] | {number}


def _spans(numbers: set[int] | None) -> list[list[int]] | None:
    if numbers is None:
        return None
    spans: list[list[int]] = []
    for number in sorted(numbers):
        if spans and spans[-1][1] == number - 1:
            spans[-1][1] = number
        else:
            spans.append([number, number])
    return spans


# --- The sections ---------------------------------------------------------------------------------------------------------

def album_facts(stored: Mapping[str, object]) -> dict[str, list[dict[str, str]]]:
    """The sections by ``FACT_ORDER``, each a list of lines: {"name", "roles", "on"} for a person of the lineup or a guest
    ("on": the tracks, where not all), {"label", "names"} for names that stand beside a name of their own ("Produced by",
    "Released"), else {"text"}; trivia with its page's link (as the pages under the cover). Only the sections with
    something to say. ``stored``: "musicbrainz" (a release's stored facts, its date,
    and the album's pairing with it), "discogs" (its release row), "web" (its ``web_facts``), "tracks"
    ([[disc, track]] of its files, in order) and "members" (who of its band is on it)."""
    files = [_place(*file) for file in stored.get("tracks") or []]
    web = [fact for fact in stored.get("web") or [] if fact["field"] != NOTE and fact["confidence"] == HIGH]
    sources = [_from_musicbrainz(stored.get("musicbrainz") or {}, files), _from_discogs(stored.get("discogs") or {}, files),
               *(_from_page([fact for fact in web if fact["url"] == url], files)
                 for url in dict.fromkeys(fact["url"] for fact in web))]
    members = stored.get("members") or []
    found = {**max((_people(source, members) for source in sources), key=_people_said),
             "credits": max((_credit_lines(source) for source in sources), key=lambda said: said[1])[0],
             "did_you_know": [{"text": fact["value"], "provider": "web", "url": fact["url"], **site_badge(fact["site"])}
                              for fact in stored.get("web") or []
                              # Our own remarks about a page are certain; trivia is only told. An answer stored before
                              # its notes were checked may tell of pressings, or of what the page already shows.
                              if fact["field"] == NOTE and fact["confidence"] == LOW and about_the_work(fact["value"])],
             "release": _release_said(sources)}
    return {key: [item if isinstance(item, dict) else {"text": item} for item in found[key]]
            for key in FACT_ORDER if found[key]}


def _place(disc: object, track: object) -> tuple | None:
    """A file as its credits name it; None for one without a track number."""
    return (disc or 1, track) if track else None


def _source(files: Sequence[tuple | None], credits=(), **release) -> dict[str, object]:
    """One source's word. ``credits``: (kind, name, id, role, guest, places); places None: the whole album, else the files
    it is on, None among them for a file that cannot be named."""
    return {"credits": list(credits), "count": len(files), "discs": Counter(file[0] for file in files if file),
            "labels": [], "self_released": False, "rights": [], "date": None, **release}


def _from_musicbrainz(row: Mapping[str, object], files: Sequence[tuple]) -> dict[str, object]:
    order = [(position, track) for position, count in row.get("media_tracks") or [] for track in range(1, count + 1)]
    disc = row.get("disc_position")
    paired: dict[tuple, list[tuple | None]] = {}
    for pair in row.get("track_pairing") or []:
        paired.setdefault((pair["release_disc"], pair["release_position"]), []).append(
            _place(pair["disc_number"], pair["track_number"]))
    own = [place for places in paired.values() for place in places]

    def places(spans: list[list[int]] | None) -> list | None:
        """The files of the album these tracks are; [] when it has none of them."""
        if spans is None:
            return None
        on = [order[number] for first, last in spans for number in range(first, min(last + 1, len(order)))]
        if paired:
            return [place for track in on for place in paired.get(track, ())]
        return [None for track in on if disc in (None, track[0])]

    credits = [(item["kind"], item["name"], item.get("mbid"), item.get("role"), bool(item.get("guest")),
                places(item["tracks"]))
               for item in [*(row.get("credits") or []), *(row.get("places") or [])]]
    # A file that holds two of the release's tracks is one file.
    own = [*dict.fromkeys(place for place in own if place), *(place for place in own if not place)]
    return _source(own or [None for track in order if disc in (None, track[0])] or files, credits,
                   labels=[(item["name"], item["number"]) for item in row.get("labels") or []],
                   rights=[(item["sign"], item["year"], item["name"]) for item in row.get("rights") or []],
                   date=row.get("release_date"))


def _from_discogs(release: Mapping[str, object], files: Sequence[tuple]) -> dict[str, object]:
    positions = [str(track.get("position") or "") for track in release.get("tracks") or []]
    # Another number of tracks is another edition's list: which files its single tracks are is not known.
    numbered = dict(zip(positions, files)) if len(positions) == len(files) == len(set(positions)) else {}
    credits = []
    for credit in release_credits(release):
        places = None if credit["positions"] is None else [numbered[at] for at in credit["positions"] if at in numbered]
        for written in credit["roles"]:
            role = written.split("[")[0].strip().casefold().replace("-", " ")
            kind = next((_STANDARD_KINDS[name] for name in standard_roles(role) if name in _STANDARD_KINDS), None)
            if any(word in written.casefold() for word in _BESIDE) if kind else not plays(role):
                continue
            guest = any(word in written.casefold() for word in ("guest", "featuring", "additional", "session"))
            credits.append((kind or PERFORMER, without_number(credit["name"]), None,
                            None if kind or role in _NO_ROLE else role, guest, places))
    return _source(files, credits, date=release.get("released"),
                   labels=[(without_number(label["name"]), label["catno"]) for label in edition_labels(release)],
                   self_released=any(names_no_label(label.get("name")) and _SELF_RELEASED.search(str(label["name"]))
                                     for label in release.get("labels") or []))


_SELF_RELEASED = re.compile(r"\bself[- ]?released\b", re.IGNORECASE)
_GUEST_WORDS = re.compile(r"\b(?:guests?|featuring|featured|feat|additional|session)\b", re.IGNORECASE)


def _from_page(facts: Sequence[Mapping[str, object]], files: Sequence[tuple]) -> dict[str, object]:
    credits = []
    for fact in facts:
        if fact["field"] != "person":
            continue
        person = _page_name(fact)
        place = (fact["disc_number"], fact["track_number"])
        # By the page's own words, which a role's standard name leaves out; once for the whole credit ("Vocals, guest").
        guest = bool(_GUEST_WORDS.search(f"{fact.get('written') or ''} {fact['role'] or ''}"))
        # A page stored before roles had one name kept its own words: "Mixed and mastered by", "Tabla".
        parts = role_words(fact["role"]) or [("", "")]
        for name, words in parts:
            role = words if name == OTHER else name
            kind = _STANDARD_KINDS.get(role) or (None if role in _OFF_STAGE else PERFORMER)
            # Words of no known role put nobody on stage where they are a writer's or a maker's: "Liner notes", "Co-producer".
            # Beside another role, a guest's word is no role of its own.
            if kind and not (name == OTHER and words and not plays(words)) \
                    and not (len(parts) > 1 and _GUEST_WORDS.fullmatch(words.strip(". "))):
                credits.append((kind, person, None, None if kind != PERFORMER or role in _NO_ROLE else role or None,
                                guest, None if place == (None, None) else [place]))

    def first(field: str) -> str | None:
        return next((_page_name(fact) for fact in facts if fact["field"] == field and fact["track_number"] is None), None)

    label, number = first("label"), first("catalogue_number")
    alone = bool(label and _SELF_RELEASED.fullmatch(label.strip()))
    return _source(files, credits, labels=[(label, number)] if label and not alone else [], self_released=alone, date=first("date"))


def _page_name(fact: Mapping[str, object]) -> str:
    """A page's word; one of Discogs' own pages numbers artists and labels of one name, as its releases do."""
    value = str(fact["value"])
    return without_number(value) if "discogs." in f".{fact.get('site') or ''}" else value


def _gathered(credits: Iterable[tuple]) -> list[dict[str, object]]:
    """The credits by person, in order: every role, whether each is a guest's, and the files together."""
    people: dict[str, dict[str, object]] = {}
    for _kind, name, mbid, role, guest, places in credits:
        if places == []:
            continue
        person = people.setdefault(name_match_key(name) or name, {
            "name": name, "mbid": mbid, "roles": [], "guest": True, "places": set(), "whole": False, "unnamed": 0})
        if role and role not in person["roles"]:
            person["roles"].append(role)
        person["guest"] = person["guest"] and guest
        person["whole"] = person["whole"] or places is None
        person["places"].update(place for place in places or () if place)
        person["unnamed"] = max(person["unnamed"], (places or []).count(None))
    return list(people.values())


def _on(person: Mapping[str, object], source: Mapping[str, object]) -> int:
    """How many of the album's files the person is on."""
    return source["count"] if person["whole"] else len(person["places"]) + person["unnamed"]


def _numbers(person: Mapping[str, object], source: Mapping[str, object], *, always: bool = False) -> str:
    on = _on(person, source)
    if person["whole"] or person["unnamed"] or on >= source["count"] or (not always and on * 2 > source["count"]):
        return ""
    named = []
    for disc in sorted({disc for disc, _track in person["places"]}):
        tracks = {track for held, track in person["places"] if held == disc}
        shown = ", ".join(str(first) if first == last else f"{first}{'–' if last > first + 1 else ', '}{last}"
                          for first, last in _spans(tracks))
        # A bare number beside a name reads as part of the name.
        named.append(f"{'track' if len(tracks) == 1 else 'tracks'} {shown}" if len(source["discs"]) < 2
                     else f"CD {disc}" if len(tracks) == source["discs"].get(disc) else f"CD {disc}: {shown}")
    return f" ({'; '.join(named)})"


def _people(source: Mapping[str, object], members: Sequence[Mapping[str, object]]) -> dict[str, list[dict[str, str]]]:
    people = _gathered(credit for credit in source["credits"] if credit[0] == PERFORMER)
    ids, names = {member["mbid"] for member in members}, {name_match_key(str(member["name"] or "")) for member in members}
    for person in people:
        person["member"] = person["mbid"] in ids or name_match_key(person["name"]) in names
    if sum(person["member"] for person in people) >= _MEMBERS_KNOWN:
        for person in people:
            person["guest"] = not person["member"] and (person["guest"] or _on(person, source) * 2 <= source["count"])

    def place(person: Mapping[str, object]) -> tuple:
        role = person["roles"][0] if person["roles"] else ""
        rank = next((n for n, words in enumerate(_LINEUP_ORDER) if any(word in role for word in words)), len(_LINEUP_ORDER))
        return not person["member"], _on(person, source) * 2 <= source["count"], rank

    def line(person: Mapping[str, object]) -> dict[str, str]:
        return {"name": person["name"], "roles": ", ".join(person["roles"][:_ROLES_PER_PERSON]),
                "on": _numbers(person, source, always=person["guest"])[2:-1]}

    return {"lineup": [line(person) for person in sorted(people, key=place) if not person["guest"]],
            "guests": [line(person) for person in people if person["guest"]]}


def _people_said(people: Mapping[str, list[dict[str, str]]]) -> int:
    return sum(1 + bool(line["roles"]) for lines in people.values() for line in lines)


def _credit_lines(source: Mapping[str, object]) -> tuple[list[dict[str, object]], int]:
    """The lines, each the names under its own name, and how many names they hold."""
    lines, said = [], 0
    for kind, label in _CREDIT_LINES.items():
        people = sorted(_gathered(credit for credit in source["credits"] if credit[0] == kind),
                        key=lambda person: -_on(person, source))
        if people:
            lines.append({"label": label, "names": [person["name"] + _numbers(person, source) for person in people]})
            said += len(people)
    return lines, said


def _names_once(names: Iterable[str]) -> dict[str, str]:
    """The names by what a label's names share (``label_key``), each under the first one given."""
    once: dict[str, str] = {}
    for name in names:
        once.setdefault(label_key(name) or name, name)
    return once


def _release_lines(source: Mapping[str, object]) -> tuple[list[object], int]:
    """The lines, and how many facts they hold: when the album came out, its label, then whose it is. Rights stand as
    their source gives them; where it gives none, a label is the release's owner in the year it came out. What belongs
    to one edition (its country, its format and number of media, its catalogue number) is not the album's and stays
    with the editions."""
    labels = _names_once(name for name, _number in source["labels"])
    said: dict[tuple, list[str]] = {}
    for sign, year, name in source["rights"]:
        said.setdefault((sign, year), []).append(name)
    rights = {key: _names_once(names) for key, names in said.items()}
    date = _date(source["date"])
    year = date[-4:] if date and not rights else None
    named = {key for names in rights.values() for key in names}
    lines: list[object] = []
    # The year alone stands in the album's title line already.
    if date and (labels or rights or not re.fullmatch(r"\d{4}", date)):
        lines.append({"label": "Released", "names": [date]})
    # A label stands once: as the owner where it is one, else under its own name.
    if not year and (kept := [name for key, name in labels.items() if key not in named]):
        lines.append({"label": "Label", "names": kept})
    lines += [" ".join(filter(None, (sign, held, ", ".join(names.values()))))
              for (sign, held), names in sorted(rights.items(), key=lambda item: item[0][0] != "℗")]
    lines += [f"© {year} {name}" for name in labels.values()] if year else []
    # A whole date says more than a year.
    facts = len(labels) + bool(date) + sum(map(len, rights.values())) + str(source["date"] or "").count("-")
    return lines, facts if lines else 0


def _release_said(sources: Sequence[Mapping[str, object]]) -> list[object]:
    """The lines of the source that says more. Where it names neither a label nor an owner, the album is called
    self-released if any source says so; nothing is concluded from a label that is missing."""
    source = max(sources, key=lambda source: _release_lines(source)[1])
    lines = _release_lines(source)[0]
    if source["labels"] or source["rights"] or not any(other["self_released"] for other in sources):
        return lines
    return [*lines, {"label": "Label", "names": ["Self-released"]}]


def _date(value: object) -> str | None:
    parts = str(value or "").split("-")
    if not re.fullmatch(r"\d{4}", parts[0]) or any(not part.isdigit() for part in parts[1:]) or len(parts) > 3:
        return None
    month = _MONTHS[int(parts[1]) - 1] if len(parts) > 1 and 1 <= int(parts[1]) <= 12 else ""
    return " ".join(filter(None, (str(int(parts[2])) if month and len(parts) == 3 else "", month, parts[0])))
