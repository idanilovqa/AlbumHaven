"""LOCAL EXTRAS: an album's songs that its matched release lacks, searched on their own (0288).

Per album, after its release is decided: the local songs that do not pair with that release,
grouped by physical folder, each searched as a recording credited to the album's artists (a
bracketed version found nowhere by its bare title too); the releases every song of a set is on
(from five songs, all but one) are compared with the set by count, titles and lengths
(``same_tracklist``, the certain standard). Background matcher only, within a cap per album.

- ``edition_disc``: another edition of the album's release group has the set as one disc.
- ``own_release``: a release has exactly the set (an EP, a single, a live album).
- ``none``: every search answered and nothing holds the set.
- ``waiting``: the cap, the request budget or an outage stopped the search (``candidate_cap`` names
  the cap), or the pairing with the release is ambiguous (``pairing_ambiguous``) and nothing else holds
  the set, so which songs the release lacks is not certain. It is asked again with the album.

The album comes with its copies folded (``fold_copies``): a copy of a paired song is no leftover, and
a copy of a leftover joins its song's set. A file as long as the whole release is set aside.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from music_app.services.musicbrainz_evidence import fold
from music_app.services.musicbrainz_track_order import pair_tracks, same_track_title, same_tracklist
from music_app.services.tracklist_sections import local_discs

MAX_SEARCHES = 30
MAX_CANDIDATES = 10
# From this many songs, a release holding all but one is compared too: a misspelt title's search finds nothing.
_ONE_UNFOUND_FROM = 5
_BRACKETS = re.compile(r"\s*[(\[][^)\]]*[)\]]")
# A whole-album file: 20 minutes or more, within 1% of the release's length.
_WHOLE_RELEASE_SECONDS = 20 * 60
_WHOLE_RELEASE_SHARE = 0.01


def album_leftovers(album: dict[str, object], release: dict[str, object], artist_mbids: Iterable[object], mirror,
                    *, observed_at=None, found_releases: dict[str, object] | None = None) -> list[dict[str, object]]:
    """The album's leftover sets, one entry per folder, in folder order; [] when every song pairs.
    Each release a set is found on is added to ``found_releases`` (stored with its media, so its
    disc shows "CD N • <medium title>")."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    paired = pair_tracks(tracks, release)
    release_seconds = sum((track.get("length") or 0) / 1000 for medium in release.get("media") or []
                          for track in medium.get("tracks") or [])
    # A file left at a release track's slot is that track, unconfirmed: never an extra.
    unpaired = [tracks[index] for index in paired["unpaired"]
                if index not in paired["unconfirmed"] and not _whole_release(tracks[index], release_seconds)]
    leftover = {id(track) for track in unpaired}
    unpaired += [copy for copy, song in album.get("copies") or () if id(song) in leftover]
    sets: dict[str, list[dict[str, object]]] = {}
    for track in unpaired:
        if track.get("id") and track.get("folder"):
            sets.setdefault(str(track["folder"]), []).append(track)
    artists = [mbid for mbid in artist_mbids if mbid]
    budget = {"searches": MAX_SEARCHES, "candidates": MAX_CANDIDATES}
    entries = []
    for folder in sorted(sets):
        found = _find(sets[folder], release, artists, mirror, budget) if artists else {"outcome": "none"}
        if found["outcome"] == "none" and paired["quality"] == "ambiguous":
            # Which songs the release lacks is not known yet: no "extra" until it is.
            found = {"outcome": "waiting", "diagnostic": "pairing_ambiguous"}
        holder = found.pop("release", None)
        if holder is not None and found_releases is not None:
            found_releases.setdefault(found["release_mbid"], holder)
        entries.append({"folder": folder, "track_ids": [int(track["id"]) for track in sets[folder]],
                        "release_mbid": None, "release_group_mbid": None, "disc_position": None, "signals": [],
                        "diagnostic": None, **found, **({"observed_at": observed_at} if observed_at else {})})
    return entries


def _whole_release(track: dict[str, object], release_seconds: float) -> bool:
    seconds = float(track.get("duration_seconds") or 0)
    return seconds >= _WHOLE_RELEASE_SECONDS \
        and abs(seconds - release_seconds) <= _WHOLE_RELEASE_SHARE * release_seconds


def _find(songs: list[dict[str, object]], release: dict[str, object], artists: list[str], mirror,
          budget: dict[str, int]) -> dict[str, object]:
    waiting = {"outcome": "waiting"}
    if len(songs) > budget["searches"]:
        return waiting
    shared: Counter[str] = Counter()
    # Fit, per release: how many songs it holds under their exact title, and how high the search ranked them.
    exact: Counter[str] = Counter()
    rank: Counter[str] = Counter()
    for song in songs:
        budget["searches"] -= 1
        found = mirror.call("search_recordings", song.get("title"), artists)
        bare = _BRACKETS.sub("", str(song.get("title") or "")).strip()
        if found is not None and not found.get("recordings") and bare and bare != song.get("title"):
            # A version is often the release track's title only, its recording titled bare: "Starfield
            # (Instrumental)" is the recording "Starfield" (matcher 12).
            if budget["searches"] <= 0:
                return waiting
            budget["searches"] -= 1
            found = mirror.call("search_recordings", bare, artists)
        if found is None:
            return waiting
        hits: dict[str, tuple[bool, int]] = {}
        for position, recording in enumerate(found.get("recordings") or []):
            if not same_track_title(song.get("title"), recording.get("title")):
                continue
            same = fold(song.get("title")) == fold(recording.get("title"))
            for mbid in recording.get("release_mbids") or []:
                best = hits.get(mbid)
                if best is None or (same and not best[0]):
                    hits[mbid] = (same, best[1] if best else position)
        for mbid, (same, position) in hits.items():
            shared[mbid] += 1
            exact[mbid] += same
            rank[mbid] += position
    # Every song, or from five songs all but one; ``same_tracklist`` below still compares the whole set.
    least = len(songs) - (1 if len(songs) >= _ONE_UNFOUND_FROM else 0)
    candidates = sorted((mbid for mbid, count in shared.items() if count >= least and mbid != release.get("id")),
                        key=lambda mbid: (-shared[mbid], -exact[mbid], rank[mbid], mbid))
    for candidate in candidates:
        if budget["candidates"] <= 0:
            return {"outcome": "waiting", "diagnostic": "candidate_cap"}
        budget["candidates"] -= 1
        found = mirror.call("lookup_release_tracklist", candidate)
        if found is None:
            return waiting
        full = found.get("release") or {}
        media = full.get("media") or []
        if full.get("release_group_id") == release.get("release_group_id"):
            disc = next((medium for medium in media if same_tracklist(songs, medium.get("tracks") or [])), None)
            if disc and disc.get("position"):
                return {"outcome": "edition_disc", "release_mbid": candidate, "release": full,
                        "release_group_mbid": full.get("release_group_id"), "disc_position": int(disc["position"]),
                        "signals": ["track_list", "durations"]}
        elif same_tracklist(songs, [track for medium in media for track in medium.get("tracks") or []]):
            return {"outcome": "own_release", "release_mbid": candidate, "release": full,
                    "release_group_mbid": full.get("release_group_id"), "signals": ["track_list", "durations"]}
    return {"outcome": "none"}
