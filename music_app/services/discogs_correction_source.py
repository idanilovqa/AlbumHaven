"""A Discogs release as the Edits Queue comparer reads a release.

An album MusicBrainz has no release for, matched to a Discogs release, is compared on the same
path as a MusicBrainz one (``compare_album``): the same kinds, approval modes and guards, with
``source`` "discogs" on every proposal. This maps a stored ``integration.discogs_releases`` row
(tracks as the Discogs client stores them, credits as 0400 stores them) into that input.
"""
from __future__ import annotations

from collections.abc import Mapping

from music_app.services.discogs_metadata import credited_name
from music_app.services.musicbrainz_correction_kinds import credited_album_artist, paired_tracks, perfect_match
from music_app.services.musicbrainz_track_order import same_track_title, track_length_agrees

SOURCE = "discogs"


def _join_phrase(join: object) -> str:
    """Discogs stores a join bare ("&", ",", "Feat."); MusicBrainz's carries its spaces."""
    join = str(join or "").strip()
    if not join:
        return ""
    return f"{join} " if join in {",", ";"} else f" {join} "


def _credit(artists: object) -> list[dict[str, object]]:
    parts = [artist for artist in artists or [] if isinstance(artist, Mapping)]
    return [{"name": credited_name(artist, artist.get("anv") or artist.get("name")),
             "artist_name": credited_name(artist, artist.get("name")),
             "join_phrase": "" if index == len(parts) - 1 else _join_phrase(artist.get("join")),
             "discogs_artist_id": artist.get("id")}
            for index, artist in enumerate(parts)]


def discogs_remote(release: Mapping[str, object]) -> dict[str, object]:
    """The comparer's release fields for one stored Discogs release."""
    credit = _credit(release.get("artists"))
    media: dict[int, list[dict[str, object]]] = {}
    for track in release.get("tracks") or []:
        if not isinstance(track, Mapping):
            continue
        disc = int(track.get("disc") or 1)
        tracks = media.setdefault(disc, [])
        tracks.append({"position": len(tracks) + 1, "title": str(track.get("title") or ""),
                       "length": track.get("length"), "artist_credit": _credit(track.get("artists")) or credit})
    return {
        "source": SOURCE,
        "release_title": str(release.get("title") or ""),
        "release_credit": credited_album_artist(credit) or None,
        "release_credit_parts": credit,
        "media": [{"position": disc, "tracks": tracks} for disc, tracks in sorted(media.items())],
    }


def discogs_pairing(tracks: list[Mapping[str, object]], media: list[Mapping[str, object]]) -> dict[str, object] | None:
    """A Discogs release stores no track pairing. Listing exactly the album's tracks at their places, each
    keeping its title or its length there, it pairs by position, as a MusicBrainz release in exact order
    does; else None, and tracks pair only where their titles agree."""
    remote = {(int(medium.get("position") or 1), int(track.get("position") or 0)): track
              for medium in media for track in medium.get("tracks") or []}
    places = {(int(track.get("disc_number") or 1), int(track.get("track_number") or 0)): track for track in tracks}
    if not places or places.keys() != remote.keys():
        return None
    for place, local in places.items():
        if not (same_track_title(local.get("title"), remote[place].get("title"))
                or track_length_agrees(dict(local), dict(remote[place]))):
            return None
    return {"match_quality": "order_exact", "pairing": {}}


def is_certain(tracks: list[Mapping[str, object]], release_tracks: object) -> bool:
    """Whether a Discogs release is certainly the album. Its match stores no certainty, so it is what the comparison takes
    for certain: exactly the album's tracks at their places, each with its title and its length."""
    media = discogs_remote({"tracks": release_tracks})["media"]
    if (pairing := discogs_pairing(tracks, media)) is None:
        return False
    album = {"tracks": tracks, "media": media, "pairing": pairing}
    return perfect_match(album, pairing["match_quality"], paired_tracks(album))


def known_facts(tracks: list[Mapping[str, object]], *, released: object, country: object, formats: list[object]) -> int:
    """How much a source knows of a release, of the four facts the app keeps from both MusicBrainz and Discogs: every
    track's length, a release date, a country and a format. Labels, catalogue numbers and credits do not count: they
    are kept from Discogs alone, which would then always know more."""
    return sum(map(bool, (tracks and all(track.get("length") for track in tracks), released, country, any(formats))))


def discogs_year_proposals(row: Mapping[str, object]) -> list[dict[str, object]]:
    """The original year of an album MusicBrainz knows nothing of: its Discogs master's, never the release's own, which
    can be a reissue's. A compilation came out later than its songs, so its year is none, as in MusicBrainz."""
    year, tagged = str(row.get("discogs_original_year") or ""), str(row.get("tag_year") or "")
    collects = any("Compilation" in (item.get("descriptions") or []) for item in row.get("discogs_formats") or []
                   if isinstance(item, Mapping))
    if not year or year == tagged or collects or row.get("state") in ("release", "release_group"):
        return []
    return [{"field": "year", "disc_number": 0, "track_number": 0, "current_value": tagged, "proposed_value": year,
             "kind": "original_year", "extra": False}]
