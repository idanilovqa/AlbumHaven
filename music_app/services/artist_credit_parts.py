"""An artist credit's parts as every credit reader takes them (owner, 2026-12-15).

A credit naming the same artist twice ("Fixture Duo > Fixture Duo", one MusicBrainz artist or one
Discogs artist on both parts) is malformed source data. Readers take it collapsed: the repeat goes,
with the join phrase that led to it, so nothing shown, compared or proposed comes from the repeat.
Stored credits keep the source's parts, so the album can be flagged "MBID: Remote info update needed".
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence


def _artist(part: Mapping[str, object]) -> str:
    """The part's artist: its MusicBrainz artist, else its Discogs artist; empty when unknown."""
    mbid = str(part.get("artist_mbid") or "").strip().lower()
    if mbid:
        return mbid
    discogs = part.get("discogs_artist_id")
    return f"discogs:{discogs}" if discogs not in (None, "", 0) else ""


def collapsed_credit(credit: Sequence[Mapping[str, object]] | None) -> list[Mapping[str, object]]:
    """The credit with each artist once: a repeat is dropped, and the part before it takes the repeat's
    join phrase ("A > A" is "A"; "A & B & A" is "A & B"). A part of an unknown artist always stays."""
    parts: list[Mapping[str, object]] = []
    seen: set[str] = set()
    for part in credit or ():
        if not isinstance(part, Mapping):
            continue
        artist = _artist(part)
        if artist and artist in seen:
            if parts:
                parts[-1] = {**parts[-1], "join_phrase": part.get("join_phrase") or ""}
            continue
        seen.add(artist)
        parts.append(part)
    return parts


def repeats_artist(credit: Sequence[Mapping[str, object]] | None) -> bool:
    artists = [_artist(part) for part in credit or () if isinstance(part, Mapping)]
    known = [artist for artist in artists if artist]
    return len(known) != len(set(known))


def collapsed_release(credit: Sequence[Mapping[str, object]] | None,
                      media: Sequence[Mapping[str, object]] | None) -> dict[str, object]:
    """A release's credit and its tracks' credits collapsed, and whether any of them repeated an artist."""
    tracks = [track for medium in media or () for track in medium.get("tracks") or ()]
    return {
        "release_credit_parts": collapsed_credit(credit),
        "media": [{**medium, "tracks": [{**track, "artist_credit": collapsed_credit(track.get("artist_credit"))}
                                        for track in medium.get("tracks") or ()]} for medium in media or ()],
        "credit_repeats_artist": repeats_artist(credit)
        or any(repeats_artist(track.get("artist_credit")) for track in tracks),
    }


def credit_artists_sql(credit: str, library_id: str) -> str:
    """A subquery: each artist a credit of several names credits, by MusicBrainz artist, to the name of its
    gallery in the library (its matched local artist, 0414 index); null for a credit of one artist."""
    return f"""(select jsonb_object_agg(credited.mbid, linked.name)
            from (select distinct part ->> 'artist_mbid' as mbid
                  from jsonb_array_elements({credit}) part
                  where jsonb_array_length({credit}) > 1
                    and part ->> 'artist_mbid' ~* '^[0-9a-f]{{8}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{4}}-[0-9a-f]{{12}}$') credited
            cross join lateral (
              select artists.name
              from library.local_artist_musicbrainz_matches matches
              join library.local_artists artists on artists.id = matches.local_artist_id
              where matches.library_id = {library_id} and matches.state = 'matched'
                and matches.artist_mbid = credited.mbid::uuid
              order by artists.name
              limit 1) linked)"""
