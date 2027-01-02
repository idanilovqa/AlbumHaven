"""Album Details of an album MusicBrainz has no release for: its matched Discogs release names the
release type, as MusicBrainz's release group does for other albums (``release_type_label``)."""
from __future__ import annotations

from collections.abc import Mapping

from music_app.services.musicbrainz_release_identity import release_type_label

# Discogs format descriptions that name a MusicBrainz primary or secondary release type.
_PRIMARY = {"album": "Album", "lp": "Album", "ep": "EP", "mini-album": "EP", "single": "Single"}
_SECONDARY = {"compilation": "Compilation", "live": "Live", "soundtrack": "Soundtrack", "remix": "Remix"}


def discogs_album_details(release: Mapping[str, object] | None) -> dict[str, object] | None:
    """{"source": "discogs", "album_key"?, "type_label"?} for Album Details, or None without a release. A
    release whose formats name no type leaves the type out, so the local tag keeps showing. The album's key
    lets Edit Tags ask before a rename makes a new album (row 11)."""
    if not release:
        return None
    descriptions = [str(item).strip().casefold() for fmt in release.get("formats") or []
                    if isinstance(fmt, Mapping) for item in fmt.get("descriptions") or []]
    primary = next((_PRIMARY[item] for item in descriptions if item in _PRIMARY), None)
    secondary = list(dict.fromkeys(_SECONDARY[item] for item in descriptions if item in _SECONDARY))
    details: dict[str, object] = {"source": "discogs"}
    if release.get("album_key"):
        details["album_key"] = str(release["album_key"])
    if label := release_type_label(primary or ("Album" if secondary else None), secondary):
        details["type_label"] = label
    return details
