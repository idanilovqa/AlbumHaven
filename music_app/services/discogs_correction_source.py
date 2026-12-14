"""A Discogs release as the Edits Queue comparer reads a release (owner, 2026-12-14).

An album MusicBrainz has no release for, matched to a Discogs release, is compared on the same
path as a MusicBrainz one (``compare_album``): the same kinds, approval modes and guards, with
``source`` "discogs" on every proposal. This maps a stored ``integration.discogs_releases`` row
(tracks as the Discogs client stores them, credits as 0400 stores them) into that input.
"""
from __future__ import annotations

from collections.abc import Mapping

from music_app.services.discogs_metadata import artist_name
from music_app.services.musicbrainz_correction_kinds import credited_album_artist

SOURCE = "discogs"


def _join_phrase(join: object) -> str:
    """Discogs stores a join bare ("&", ",", "Feat."); MusicBrainz's carries its spaces."""
    join = str(join or "").strip()
    if not join:
        return ""
    return f"{join} " if join in {",", ";"} else f" {join} "


def _credit(artists: object) -> list[dict[str, object]]:
    parts = [artist for artist in artists or [] if isinstance(artist, Mapping)]
    return [{"name": artist_name(artist.get("anv") or artist.get("name")),
             "artist_name": artist_name(artist.get("name")),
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
