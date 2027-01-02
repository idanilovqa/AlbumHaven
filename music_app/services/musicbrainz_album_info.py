"""MusicBrainz Info: what a typed or picked reference would make of one album. Provider lookups only;
storage is ``musicbrainz_album_info_postgres``."""
from __future__ import annotations

from music_app.services.musicbrainz_client import is_video_medium
from music_app.services.musicbrainz_evidence import album_signals, year_of
from music_app.services.musicbrainz_identity_references import read_musicbrainz_reference
from music_app.services.musicbrainz_original_year import new_recording_years
from music_app.services.musicbrainz_release_identity import preferred_release, unlike_every_edition
from music_app.services.musicbrainz_track_order import pair_tracks, release_signals
from music_app.services.tracklist_sections import local_discs

_CERTAIN_SIGNALS = frozenset({"track_list", "track_count"})
_UNAVAILABLE = {"status": "unavailable"}


def verify_reference(value: object, *, client, album: dict[str, object]) -> dict[str, object]:
    """``value`` read as a release or release group and looked up for ``album`` (title, year, tracks).
    A bare id is tried as a group, then as a release. A release pins that edition; a group pins the
    edition whose tracklist certainly fits, else stays a group. A merged id answers its target."""
    reference = read_musicbrainz_reference(value)
    if reference["status"] != "ok":
        return reference
    entity, mbid = reference["entity"], reference["mbid"]
    group = release = None
    if entity in {None, "release-group"}:
        found = client.lookup_release_group(mbid, artist_credit=True)
        if found.get("classification") not in {"complete", "not_found"}:
            return dict(_UNAVAILABLE)
        group = found.get("release_group")
    if group is None and entity in {None, "release"}:
        found = client.lookup_release_tracklist(mbid)
        if found.get("classification") not in {"complete", "not_found"}:
            return dict(_UNAVAILABLE)
        release = found.get("release")
        entity = "release" if release else entity
        if release and release.get("release_group_id"):
            found = client.lookup_release_group(release["release_group_id"], artist_credit=True)
            if found.get("classification") not in {"complete", "not_found"}:
                return dict(_UNAVAILABLE)
            group = found.get("release_group")
    if group is None:
        return {"status": "not_found"}
    editions = [release] if release else []
    group_mbid = group.get("canonical_id") or group["id"]
    tracks = [track for disc in local_discs(list(album.get("tracks") or [])) for track in disc]
    if release is None:
        listing = client.release_group_editions(group_mbid)
        if listing.get("classification") != "complete":
            return dict(_UNAVAILABLE)
        editions = listing.get("releases") or []
        choice = preferred_release(album, {"id": None, "media": []}, editions, (),
                                   new_years=new_recording_years(editions, group.get("title")))
        if choice:
            found = client.lookup_release_tracklist(choice["id"])
            release = found.get("release") if found.get("classification") == "complete" else None
            editions = [release] if release else editions
    decision = {"state": "release_group", "release_group_mbid": group_mbid, "release_mbid": None, "edition": None}
    if release is not None:
        paired = pair_tracks(tracks, release)
        decision = {"state": "release", "release_group_mbid": group_mbid,
                    "release_mbid": release.get("canonical_id") or release["id"],
                    "edition": {"match_quality": paired["quality"], "track_pairing": paired["pairing"],
                                "track_order_differs": paired["quality"] != "order_exact",
                                "unpaired_release_positions": paired["missing"],
                                "track_order_cause": paired["cause"]}}
    remote = [track for medium in (release or {}).get("media") or [] for track in medium.get("tracks") or []]
    return {
        "status": "ok", "entity": "release" if entity == "release" else "release_group",
        "title": (release or group).get("title"), "year": year_of(group.get("first_release_date"))
        or year_of((release or {}).get("date")),
        "credits": list((release or {}).get("artist_credit") or group.get("artist_credit") or []),
        "tracklist": {"local_count": len(tracks), "remote_count": len(remote),
                      "agrees": release is not None and _tracklist_agrees(tracks, remote)},
        "check": release_check(tracks, editions),
        "decision": decision, "release_group": group, "release": release,
    }


def release_check(tracks: list[dict[str, object]], editions: list[dict[str, object]]) -> dict[str, object]:
    """Whether a release a person picked is the album of these files, by the matcher's own comparison. Of a
    group's ``editions`` the one the most files pair with is compared. ``outcome``:

    - "match": its track list and count agree and every file pairs with a track, whatever the order;
    - "different": its tracks differ and no edition pairs a third of the files (another album);
    - "differs": anything between, or a release with no track list to compare.

    ``matching`` counts the files that pair; ``differences`` lists each place where one side has no pair, with
    both titles and lengths, None for a side that has nothing there."""
    # The files hold songs: a video disc beside the songs' own is no track they miss.
    editions = [{**edition, "media": [medium for medium in edition.get("media") or [] if not is_video_medium(medium)]
                 or edition.get("media") or []} for edition in editions]
    # Numbered here: the pairing names a file by it, and the caller's own tracks stay as they are.
    files = [{**track, "id": index} for index, track in enumerate(tracks)]
    edition, paired = max(((edition, pair_tracks(files, edition)) for edition in editions),
                          key=lambda compared: len(compared[1]["pairing"]), default=({}, None))
    listed = {(int(medium.get("position") or 1), int(track.get("position") or 0)): track
              for medium in edition.get("media") or [] for track in medium.get("tracks") or []}
    matching = len(paired["pairing"]) if paired else 0
    signals = release_signals({"tracks": files}, {"tracks": list(listed.values())}) if listed else set()
    if _CERTAIN_SIGNALS <= signals and "tracks_differ" not in signals and matching == len(files):
        outcome = "match"
    elif "tracks_differ" in signals and unlike_every_edition({"tracks": files}, editions):
        outcome = "different"
    else:
        outcome = "differs"
    missing = {(track["release_disc"], track["release_position"]) for track in paired["missing"]} if paired else set()
    rows = []
    for index in paired["unpaired"] if paired else ():
        track = files[index]
        place = int(track.get("disc_number") or 1), int(track.get("track_number") or 0)
        rows.append((place, {"title": track.get("title"), "seconds": track.get("duration_seconds")},
                     listed[place] if place in missing else None))
        missing.discard(place)
    rows += [(place, None, listed[place]) for place in missing]
    return {"outcome": outcome, "local_count": len(files), "remote_count": len(listed), "matching": matching,
            "differences": [{"disc": disc, "track": track, "local": local, "release": remote and {
                "title": remote.get("title"),
                "seconds": round(remote["length"] / 1000) if remote.get("length") else None}}
                            for (disc, track), local, remote in sorted(rows, key=lambda row: row[0])]}


def _tracklist_agrees(tracks: list[dict[str, object]], remote: list[dict[str, object]]) -> bool:
    signals = album_signals({"tracks": tracks}, {"tracks": remote})
    return _CERTAIN_SIGNALS <= signals and "tracks_differ" not in signals


def artist_line(credits: list[dict[str, object]], *, current: dict[str, object] | None,
                matches: bool = True) -> dict[str, object]:
    """The modal's band sentence: the first credited artist is the album's identity (S4 will belong,
    S5 belongs, S6 will change from ``current``); no credit names no band. A release of another artist that is not
    these files' album (``matches`` false) is stored and moves nothing: "stays", what saving it really does."""
    first = next((credit.get("artist_mbid") for credit in credits if credit.get("artist_mbid")), None)
    if not first:
        return {"case": "no_artist", "previous": None}
    if current is None:
        return {"case": "will_belong", "previous": None}
    if current.get("artist_mbid") == first:
        return {"case": "belongs", "previous": None}
    return {"case": "will_change" if matches else "stays", "previous": dict(current)}
