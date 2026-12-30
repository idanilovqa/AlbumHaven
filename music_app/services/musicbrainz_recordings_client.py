"""MusicBrainz lookups about recordings and works (Delivery 5), over ``MusicBrainzClient``'s transport.

Each function sends one request and returns ``{"classification": ...}``: ``complete`` with its data,
``not_found``/``invalid_request`` as a final answer, anything else as "ask again later".
"""
from __future__ import annotations

import urllib.parse
from collections.abc import Mapping

from music_app.services.musicbrainz_client import (
    MusicBrainzClient,
    _artist_credit,
    _audio_tracks,
    _canonical_id,
    _integer,
    _text,
    _transport_classification,
    _valid_mbid,
)
from music_app.services.album_details_facts import release_facts
from music_app.services.album_lineup import release_performers
from music_app.services.track_identity import english_work_title

_RELEASE_INCLUDES = ("recordings artist-credits isrcs labels recording-level-rels work-level-rels work-rels artist-rels "
                     "recording-rels label-rels place-rels")
_RECORDING_INCLUDES = "artist-credits work-level-rels work-rels artist-rels recording-rels"
_WORK_INCLUDES = "aliases artist-credits artist-rels work-rels recording-rels"
# MusicBrainz's work relationships by type; the entity a "forward" one starts from comes first.
_WORK_RELATIONS = {
    "parts": ("part_of", "backward"),
    "based on": ("based_on", "backward"),
    "other version": ("based_on", "backward"),
    "arrangement": ("arrangement_of", "backward"),
    "orchestration": ("arrangement_of", "backward"),
    "medley": ("medley_of", "forward"),
}
_WORK_CREDITS = frozenset({"composer", "lyricist", "writer", "librettist", "arranger", "translator"})
# How much of one entity is kept: a standard has thousands of performances.
MAX_PERFORMANCES = 200
MAX_PARTS = 300
MAX_RECORDING_RELATIONS = 50
MAX_RECORDING_RELEASES = 100


def joined_credit(value: object) -> tuple[str, str | None]:
    """An artist credit as one line, and its first artist."""
    credit = _artist_credit(value)
    return "".join(f"{part['name']}{part['join_phrase']}" for part in credit).strip(), \
        credit[0]["artist_mbid"] if credit else None


def _get(client: MusicBrainzClient, path: str, **query: object) -> tuple[object, dict[str, object]]:
    return client.get_json(f"{client.base_url}/{path}?{urllib.parse.urlencode({**query, 'fmt': 'json'})}",
                           client.user_agent)


def _relations(entity: Mapping[str, object], target: str) -> list[tuple[Mapping[str, object], Mapping[str, object]]]:
    return [(relation, relation[target]) for relation in entity.get("relations") or []
            if isinstance(relation, Mapping) and relation.get("target-type") == target
            and isinstance(relation.get(target), Mapping) and _valid_mbid(relation[target].get("id"))]


def _attributes(relation: Mapping[str, object]) -> list[str]:
    return sorted({_text(value).casefold() for value in relation.get("attributes") or [] if _text(value)})


def _work(raw: Mapping[str, object]) -> dict[str, object]:
    return {"mbid": _valid_mbid(raw.get("id")), "title": _text(raw.get("title")), "type": _text(raw.get("type")) or None,
            "languages": sorted({_text(value) for value in raw.get("languages") or [] if _text(value)}),
            "disambiguation": _text(raw.get("disambiguation")) or None}


def _work_links(raw: Mapping[str, object]) -> dict[str, list[dict[str, object]]]:
    """A work's credits and its links to other works, each written from the dependent work's side."""
    mbid = _valid_mbid(raw.get("id"))
    credits = [{"work_mbid": mbid, "artist_mbid": _valid_mbid(artist.get("id")), "role": relation.get("type"),
                "name": _text(artist.get("name"))}
               for relation, artist in _relations(raw, "artist") if relation.get("type") in _WORK_CREDITS]
    links, works, parts = [], [], 0
    for relation, other in _relations(raw, "work"):
        kind = _WORK_RELATIONS.get(str(relation.get("type")))
        # A collection ("Gradus ad Parnassum", a hymnal) is no larger work its parts are movements of.
        if kind is None or "part of collection" in _attributes(relation) or _valid_mbid(other.get("id")) == mbid:
            continue
        name, dependent_side = kind
        own = relation.get("direction") == dependent_side
        if name == "part_of" and not own:
            parts += 1
            if parts > MAX_PARTS:
                continue
        first, second = (mbid, _valid_mbid(other.get("id"))) if own else (_valid_mbid(other.get("id")), mbid)
        works.append(_work(other))
        links.append({"work_mbid": first, "related_mbid": second, "relation": name,
                      "position": _integer(relation.get("ordering-key")) or None})
    return {"credits": credits, "relations": links, "works": works}


def _recording(raw: Mapping[str, object]) -> dict[str, object]:
    credit, artist_mbid = joined_credit(raw.get("artist-credit"))
    return {"mbid": _valid_mbid(raw.get("id")), "title": _text(raw.get("title")),
            "length_ms": _integer(raw.get("length")) or None,
            "disambiguation": _text(raw.get("disambiguation")) or None,
            "first_release_date": _text(raw.get("first-release-date")) or None,
            "artist_credit": credit, "artist_mbid": artist_mbid}


class _Found:
    """What one answer says, each row once."""

    def __init__(self) -> None:
        self.recordings: dict[str, dict[str, object]] = {}
        self.works: dict[str, dict[str, object]] = {}
        self.recording_works: dict[tuple, dict[str, object]] = {}
        self.work_relations: dict[tuple, dict[str, object]] = {}
        self.work_credits: dict[tuple, dict[str, object]] = {}
        self.recording_relations: dict[tuple, dict[str, object]] = {}

    def add_work(self, raw: Mapping[str, object]) -> str:
        work = _work(raw)
        self.works[work["mbid"]] = work
        links = _work_links(raw)
        for other in links["works"]:
            self.works.setdefault(other["mbid"], other)
        self.work_relations.update({(row["work_mbid"], row["related_mbid"], row["relation"]): row
                                    for row in links["relations"]})
        self.work_credits.update({(row["work_mbid"], row["artist_mbid"], row["role"]): row
                                  for row in links["credits"]})
        return work["mbid"]

    def link(self, recording_mbid: str, work_mbid: str, relation: Mapping[str, object]) -> None:
        held = self.recording_works.setdefault((recording_mbid, work_mbid), {
            "recording_mbid": recording_mbid, "work_mbid": work_mbid, "attributes": [],
            "begin_date": None, "end_date": None})
        held["attributes"] = sorted({*held["attributes"], *_attributes(relation)})
        held["begin_date"] = held["begin_date"] or _text(relation.get("begin")) or None
        held["end_date"] = held["end_date"] or _text(relation.get("end")) or None

    def add_recording(self, raw: Mapping[str, object]) -> str:
        """A recording read with its relations: its works, their credits and parents, and its own relations."""
        recording = {**_recording(raw), "works_read": True}
        mbid = recording["mbid"]
        self.recordings[mbid] = recording
        for relation, work in _relations(raw, "work"):
            if relation.get("type") == "performance":
                self.link(mbid, self.add_work(work), relation)
        for relation, other in _relations(raw, "recording")[:MAX_RECORDING_RELATIONS]:
            key = (mbid, _text(relation.get("type")), relation.get("direction"), _valid_mbid(other.get("id")))
            self.recording_relations[key] = {
                "recording_mbid": mbid, "relation": key[1], "direction": key[2], "related_mbid": key[3],
                "title": _text(other.get("title")), "artist_credit": joined_credit(other.get("artist-credit"))[0],
                # Kept with the relation (0573): the related recording is not looked up for them.
                "first_release_date": _text(other.get("first-release-date")) or None,
                "video": other.get("video") if isinstance(other.get("video"), bool) else None}
        return mbid

    def rows(self) -> dict[str, list[dict[str, object]]]:
        return {name: list(getattr(self, name).values()) for name in (
            "recordings", "works", "recording_works", "work_relations", "work_credits", "recording_relations")}


def lookup_release_recordings(client: MusicBrainzClient, release_mbid: object) -> dict[str, object]:
    """A release's tracks by recording, each recording's works, and those works' credits and parents."""
    normalized = _valid_mbid(release_mbid)
    if not normalized:
        return {"classification": "invalid_request"}
    payload, transport = _get(client, f"release/{normalized}", inc=_RELEASE_INCLUDES)
    if not isinstance(payload, dict):
        return {"classification": _transport_classification(transport)}
    found, tracks = _Found(), []
    for medium in payload.get("media") or []:
        if not isinstance(medium, dict):
            continue
        # Positions count audio tracks only, as the stored release's do.
        for position, track in enumerate(_audio_tracks(medium), start=1):
            recording = track.get("recording")
            if isinstance(recording, dict) and _valid_mbid(recording.get("id")):
                mbid = found.add_recording(recording)
                tracks.append({"medium_position": _integer(medium.get("position")) or 1, "track_position": position,
                               "recording_mbid": mbid, "title": _text(track.get("title")),
                               "length_ms": _integer(track.get("length")) or None,
                               "artist_credit": found.recordings[mbid]["artist_credit"],
                               "isrcs": sorted({_text(value) for value in recording.get("isrcs") or [] if _text(value)})})
    # The same answer says who performs on the release, for the albums' lineups (0625), and what Album Details shows
    # below the tracks (0725): no second request.
    return {"classification": "complete", "release_mbid": normalized, "tracks": tracks, **found.rows(),
            **release_performers(payload), "facts": release_facts(payload)}


def lookup_recording(client: MusicBrainzClient, recording_mbid: object) -> dict[str, object]:
    """One recording with its works, for a recording the library owner names."""
    normalized = _valid_mbid(recording_mbid)
    if not normalized:
        return {"classification": "invalid_request"}
    payload, transport = _get(client, f"recording/{normalized}", inc=_RECORDING_INCLUDES)
    if not isinstance(payload, dict):
        return {"classification": _transport_classification(transport)}
    if not _valid_mbid(payload.get("id")):
        return {"classification": "invalid_response"}
    found = _Found()
    # A merged recording answers with the one it was merged into.
    mbid = found.add_recording(payload)
    return {"classification": "complete", "recording_mbid": mbid, **found.rows()}


def lookup_work(client: MusicBrainzClient, work_mbid: object) -> dict[str, object]:
    """A work's English name, credits, parents, parts and related works, and its performances."""
    normalized = _valid_mbid(work_mbid)
    if not normalized:
        return {"classification": "invalid_request"}
    payload, transport = _get(client, f"work/{normalized}", inc=_WORK_INCLUDES)
    if not isinstance(payload, dict):
        return {"classification": _transport_classification(transport)}
    found = _Found()
    # A merged work answers under its new id; the links stored under the old one are read again by it.
    canonical = _canonical_id(payload, normalized)
    found.add_work({**payload, "id": canonical})
    performances = [(relation, recording) for relation, recording in _relations(payload, "recording")
                    if relation.get("type") == "performance"]
    for relation, recording in performances[:MAX_PERFORMANCES]:
        row = {**_recording(recording), "works_read": False}
        found.recordings[row["mbid"]] = row
        found.link(row["mbid"], canonical, relation)
    return {"classification": "complete", "work_mbid": normalized, "canonical_mbid": canonical,
            "english_title": english_work_title(payload.get("title"), payload.get("languages"), payload.get("aliases")),
            "performance_count": len(performances), **found.rows()}


def browse_recording_releases(client: MusicBrainzClient, recording_mbid: object) -> dict[str, object]:
    """The releases a recording is on: the first page, and how many there are in all."""
    normalized = _valid_mbid(recording_mbid)
    if not normalized:
        return {"classification": "invalid_request"}
    payload, transport = _get(client, "release", recording=normalized, inc="release-groups artist-credits",
                              limit=MAX_RECORDING_RELEASES)
    if not isinstance(payload, dict):
        return {"classification": _transport_classification(transport)}
    releases = []
    for raw in payload.get("releases") or []:
        if not isinstance(raw, dict) or not _valid_mbid(raw.get("id")):
            continue
        group = raw.get("release-group") if isinstance(raw.get("release-group"), dict) else {}
        releases.append({"release_mbid": _valid_mbid(raw["id"]), "release_group_mbid": _valid_mbid(group.get("id")),
                         "title": _text(raw.get("title")), "artist_credit": joined_credit(raw.get("artist-credit"))[0],
                         "release_date": _text(raw.get("date")) or None, "country": _text(raw.get("country")) or None,
                         "primary_type": _text(group.get("primary-type")) or None,
                         "secondary_types": [_text(value) for value in group.get("secondary-types") or []
                                             if _text(value)]})
    return {"classification": "complete", "recording_mbid": normalized, "releases": releases,
            "release_count": max(len(releases), _integer(payload.get("release-count")))}
