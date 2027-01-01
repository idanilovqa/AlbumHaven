"""LOCAL EXTRAS: an album's songs that its matched release lacks, searched on their own (0288).

Per album, after its release is decided: the local songs that do not pair with that release,
grouped by physical folder, each searched as a recording credited to the album's artists (a
bracketed version found nowhere by its bare title too); the releases every song of a set is on
(from five songs, all but one) are compared with the set by count, titles and lengths
(``same_tracklist``, the certain standard). Background matcher only, within a cap per album.

- ``edition_disc``: another edition of the album's release group has the set as one disc.
- ``own_release``: a release has exactly the set (an EP, a single, a live album, an album's second part); one
  that lists no lengths by every title in place, from five songs.
- ``other_edition``: another edition of the album's own release group holds every song of the set
  among its tracks (a bonus track of an anniversary or expanded edition), each song paired with
  that edition's track by title, its length preferred (``edition_tracks``); editions whose lengths
  fit come first, then the earliest (matcher 12). Shown as "BONUS FROM ANOTHER EDITION".
- ``none``: every search answered and nothing holds the set.
- ``waiting``: the cap, the request budget or an outage stopped the search (``candidate_cap`` names
  the cap), or the pairing with the release is ambiguous (``pairing_ambiguous``) and nothing else holds
  the set, so which songs the release lacks is not certain. It is asked again with the album.

A second edition of the album kept in a folder of its own (``editions_aside``) is one set: an edition's disc
that is exactly it, else the edition of the group holding all its songs, one listing them in order first; a copy of the matched release leaves nothing over; else the songs that release
lacks are searched as any set.

The album comes with its copies folded (``fold_copies``): a copy of a paired song is no leftover, and
a copy of a leftover joins its song's set. A file as long as the whole release is set aside.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from music_app.services.musicbrainz_evidence import fold, whole_release_length, without_brackets
from music_app.services.musicbrainz_track_order import pair_tracks, same_track_title, same_tracklist
from music_app.services.tracklist_sections import local_discs

MAX_SEARCHES = 30
MAX_CANDIDATES = 10
# From this many songs, a release holding all but one is compared too: a misspelt title's search finds nothing.
_ONE_UNFOUND_FROM = 5
# A release listing no lengths is a set's by its titles alone from this many songs.
_UNTIMED_FROM = 5
# A whole-album file beside its split tracks: 20 minutes or more and the release's length (whole_release_length).
_WHOLE_RELEASE_SECONDS = 20 * 60


def album_leftovers(album: dict[str, object], release: dict[str, object], artist_mbids: Iterable[object], mirror,
                    *, observed_at=None, found_releases: dict[str, object] | None = None) -> list[dict[str, object]]:
    """The album's leftover sets, one entry per folder, in folder order; [] when every song pairs. A second edition's
    set is apart from the other songs of its folder (a joined bonus album's, taken out before it was told apart).
    Each release a set is found on is added to ``found_releases`` (stored with its media, so its
    disc shows "CD N • <medium title>")."""
    tracks = [track for disc in local_discs(album.get("tracks") or []) for track in disc]
    paired = pair_tracks(tracks, release)
    release_tracks = [track for medium in release.get("media") or [] for track in medium.get("tracks") or []]
    # A file left at a release track's slot is that track, unconfirmed: never an extra.
    unpaired = [tracks[index] for index in paired["unpaired"]
                if index not in paired["unconfirmed"] and not _whole_release(tracks[index], release_tracks)]
    leftover = {id(track) for track in unpaired}
    unpaired += [copy for copy, song in album.get("copies") or () if id(song) in leftover]
    second = {track.get("id") for songs in album.get("editions_aside") or () for track in songs}
    sets: dict[str, list[dict[str, object]]] = {}
    for track in unpaired:
        if track.get("id") and track.get("folder") and track["id"] not in second:
            sets.setdefault(str(track["folder"]), []).append(track)
    artists = [mbid for mbid in artist_mbids if mbid]
    budget = {"searches": MAX_SEARCHES, "candidates": MAX_CANDIDATES}
    entries = []
    editions: list[dict[str, object]] | None = None

    def of_group() -> list[dict[str, object]]:
        nonlocal editions
        if editions is None:
            listed = mirror.call("release_group_editions", release["release_group_id"]) \
                if release.get("release_group_id") else None
            editions = (listed or {}).get("releases") or []
        return editions

    searched = [(folder, songs, None, False) for folder, songs in sets.items()]
    for songs in album.get("editions_aside") or ():
        lacking = [song for song in songs if not release_holds(release, song)]
        if lacking:
            whole = _edition_disc(songs, release, of_group()) or _other_edition(songs, release, of_group(), whole=True)
            searched.append((str(songs[0]["folder"]), songs if whole else lacking, whole, True))
    for folder, songs, found, aside in sorted(searched, key=lambda one: (one[0], one[3])):
        found = found or (_find(songs, release, artists, mirror, budget) if artists else {"outcome": "none"})
        if found["outcome"] == "none":
            found = _other_edition(songs, release, of_group()) or found
        if found["outcome"] == "none" and paired["quality"] == "ambiguous" and not aside:
            # Which songs the release lacks is not known yet: no "extra" until it is.
            found = {"outcome": "waiting", "diagnostic": "pairing_ambiguous"}
        holder = found.pop("release", None)
        if holder is not None and found_releases is not None:
            found_releases.setdefault(found["release_mbid"], holder)
        entries.append({"folder": folder, "track_ids": [int(track["id"]) for track in songs],
                        "release_mbid": None, "release_group_mbid": None, "disc_position": None, "signals": [],
                        "diagnostic": None, **found, **({"observed_at": observed_at} if observed_at else {})})
    return entries


def _edition_date(edition: dict[str, object]) -> tuple[bool, str]:
    """Dated editions first, then the earliest; "2001" sorts with its year, before "2001-03-27"."""
    date = str(edition.get("date") or "")
    return not date, date


def release_holds(release: dict[str, object], song: dict[str, object]) -> bool:
    """Whether the release has the song: its title at its length (within 3 s, or one of them unknown)."""
    seconds = float(song.get("duration_seconds") or 0)
    return any(same_track_title(song.get("title"), track.get("title"))
               and (not seconds or not track.get("length") or abs(seconds - track["length"] / 1000) <= 3)
               for medium in release.get("media") or [] for track in medium.get("tracks") or [])


def _edition_disc(songs: list[dict[str, object]], release: dict[str, object],
                  editions: list[dict[str, object]]) -> dict[str, object] | None:
    """The earliest edition of the release's group with a disc that is exactly the set."""
    discs = [(_edition_date(edition), str(edition.get("id")), int(medium["position"]))
             for edition in editions for medium in edition.get("media") or []
             if medium.get("position") and same_tracklist(songs, medium.get("tracks") or [])]
    if not discs:
        return None
    _date, mbid, position = min(discs)
    return {"outcome": "edition_disc", "release_mbid": mbid, "release_group_mbid": release.get("release_group_id"),
            "disc_position": position, "signals": ["track_list", "durations"]}


def _other_edition(songs: list[dict[str, object]], release: dict[str, object],
                   editions: list[dict[str, object]], *, whole: bool = False) -> dict[str, object] | None:
    """The edition of the release's group holding every song of the set among its tracks, each on a
    track of its own: by title, the closest length first; editions whose every length fits within
    3 s lead, then the earliest; for a ``whole`` second edition one listing the songs in their order leads, then
    one whose lengths fit, then one listing none. None when no edition holds them all, or when a song is one the matched
    release holds too (left over only by an unsure pairing): every edition has the release's own songs, and a
    ``whole`` edition shares them."""
    own = [track.get("title") for medium in release.get("media") or [] for track in medium.get("tracks") or []]
    if not whole and any(same_track_title(song.get("title"), title) for song in songs for title in own):
        return None
    best = None
    for edition in editions:
        if edition.get("id") == release.get("id"):
            continue
        tracks = [(int(medium.get("position") or 0), int(track.get("position") or 0), track)
                  for medium in edition.get("media") or [] for track in medium.get("tracks") or []]
        taken: set[tuple[int, int]] = set()
        chosen = []
        for song in songs:
            seconds = float(song.get("duration_seconds") or 0)
            fitting = sorted(((abs(seconds - (track.get("length") or 0) / 1000)
                               if seconds and track.get("length") else float("inf"), disc, position,
                               str(track.get("title") or ""))
                              for disc, position, track in tracks
                              if (disc, position) not in taken and same_track_title(song.get("title"),
                                                                                     track.get("title"))))
            if not fitting:
                break
            gap, disc, position, title = fitting[0]
            taken.add((disc, position))
            chosen.append((song, disc, position, gap, title))
        if len(chosen) != len(songs):
            continue
        lengths_fit = all(gap <= 3 for *_, gap, _title in chosen)
        places = [(disc, position) for _song, disc, position, _gap, _title in chosen]
        untimed = all(gap == float("inf") for *_, gap, _title in chosen)
        order = (places != sorted(places), 0 if lengths_fit else 1 if untimed else 2) if whole else (not lengths_fit,)
        key = (*order, _edition_date(edition), str(edition.get("id")))
        if best is None or key < best[0]:
            best = (key, edition, chosen, lengths_fit)
    if best is None:
        return None
    _, edition, chosen, lengths_fit = best
    return {"outcome": "other_edition", "release_mbid": edition.get("id"),
            "release_group_mbid": release.get("release_group_id"),
            "signals": ["durations", "track_list"] if lengths_fit else ["track_list"],
            "edition_tracks": [{"track_id": int(song["id"]), "release_disc": disc, "release_position": position,
                                "title": title} for song, disc, position, _gap, title in chosen]}


def edition_set(songs: list[dict[str, object]], release: dict[str, object],
                edition: dict[str, object]) -> dict[str, object] | None:
    """The leftover set of ``songs`` on ``edition``, another edition of the release's group that a decision names
    (a bonus-only join's record): "BONUS FROM ANOTHER EDITION" with that edition's places; None when it does not
    hold them all."""
    found = _other_edition(songs, release, [edition])
    return None if found is None else {
        "folder": str(songs[0].get("folder") or ""), "track_ids": [int(song["id"]) for song in songs],
        "release_mbid": None, "release_group_mbid": None, "disc_position": None, "signals": [], "diagnostic": None,
        **found}


def on_discogs_release(sets: list[dict[str, object]], album: dict[str, object],
                       discogs_release: dict[str, object] | None) -> list[dict[str, object]]:
    """Each set no MusicBrainz release holds ("none") whose every song's title key is a track of the album's
    stored Discogs release (its 0405 match, carried with the album) is a set of that release, "other_release"
    (matcher 12). Discogs is never searched for it."""
    listed = {fold(track.get("title")) for track in (discogs_release or {}).get("tracks") or []} - {""}
    titles = {track.get("id"): fold(track.get("title")) for track in album.get("tracks") or []}
    return [{**entry, "outcome": "other_release", "discogs_release_id": int(discogs_release["id"])}
            if listed and entry.get("outcome") == "none"
            and all(titles.get(track_id) in listed for track_id in entry.get("track_ids") or ())
            else entry for entry in sets]


def _whole_release(track: dict[str, object], release_tracks: list[dict[str, object]]) -> bool:
    seconds = float(track.get("duration_seconds") or 0)
    return seconds >= _WHOLE_RELEASE_SECONDS and whole_release_length(seconds, release_tracks)


def _same_untimed(songs: list[dict[str, object]], tracks: list[dict[str, object]]) -> bool:
    """A release that lists no length at all, its titles the set's one by one, from five songs."""
    return len(songs) == len(tracks) >= _UNTIMED_FROM and not any(track.get("length") for track in tracks) \
        and all(same_track_title(song.get("title"), track.get("title")) for song, track in zip(songs, tracks))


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
        bare = without_brackets(song.get("title"))
        if found is not None and not found.get("recordings") and bare \
                and bare != " ".join(str(song.get("title") or "").split()):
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
        else:
            tracks = [track for medium in media for track in medium.get("tracks") or []]
            timed = same_tracklist(songs, tracks)
            if timed or _same_untimed(songs, tracks):
                return {"outcome": "own_release", "release_mbid": candidate, "release": full,
                        "release_group_mbid": full.get("release_group_id"),
                        "signals": ["track_list", "durations"] if timed else ["lengths_unknown", "track_list"]}
    return {"outcome": "none"}
