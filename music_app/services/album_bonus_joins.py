"""The bonus-only join (MusicBrainz Delivery 2, album grouping): an album holding only bonus songs of another
local album's edition is that album's, without moving a file.

``bonus_join_decisions`` decides it in the MusicBrainz matcher's job for one artist, from the albums, their
results and the releases the job read. For an album B and each larger album M of the artist in B's release
group:

- B and M are both matched to a certain edition (state ``release``); otherwise B stays apart
  (``uncertain_match``): an ambiguous edition or a match by titles only never joins.
- No song of B is one of M's recordings: the same title within SAME_RECORDING_SECONDS, or the same recording
  of the edition (``songs_overlap``). Another version of a song under the same title is a bonus only when the
  edition lists both.
- One edition, B's or M's, pairs every song of M and every song of B with a track of its own, B's songs with
  tracks M's songs don't take (``not_on_one_edition`` otherwise).
- Exactly one M fits (``several_mains`` otherwise).

Each B with a larger album in its group gets one decision: ``joined`` (with M and the edition) or ``apart``
(with the reason). The decision is stored (library.album_bonus_joins, 0476); the separation pass applies it.

A joined decision also says where the edition holds B's songs (``bonus_places``, one disc and position per song),
which Album Details shows them by, and ``bonus_disc``: the edition's disc they fill as a bonus disc. That is a disc
none of M's songs is on, after the discs the matcher counts as M's main album (its ``main_disc`` result: read,
never decided here). Without it the songs are loose bonus tracks of the edition.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from decimal import Decimal

from music_app.services.musicbrainz_track_order import pair_tracks, same_track_title

# A song of the bonus album this close to a main song of the same title is that recording again.
SAME_RECORDING_SECONDS = 2.0


def bonus_join_decisions(albums: list[Mapping[str, object]], results: list[Mapping[str, object]],
                         releases: Mapping[str, Mapping[str, object]]) -> list[dict[str, object]]:
    """One decision per album that has a larger album of the artist in its release group (see the module)."""
    grouped = [(album, result) for album, result in zip(albums, results)
               if result.get("release_group_mbid") and album.get("tracks")]
    decisions = []
    for bonus, bonus_result in grouped:
        songs = list(bonus.get("tracks") or [])
        mains = [(album, result) for album, result in grouped
                 if album is not bonus and result["release_group_mbid"] == bonus_result["release_group_mbid"]
                 and len(album.get("tracks") or []) > len(songs)]
        if not mains:
            continue
        certain = [(album, result) for album, result in mains if result.get("state") == "release"]
        if bonus_result.get("state") != "release" or not certain:
            decisions.append(_apart(bonus, "uncertain_match"))
            continue
        fits, reasons = [], []
        for main, main_result in certain:
            editions = [releases.get(str(result.get("release_mbid") or "")) for result in (bonus_result, main_result)]
            reason, fit = _fit(list(main.get("tracks") or []), songs, [edition for edition in editions if edition])
            if reason is None:
                fits.append((main, main_result, fit))
            else:
                reasons.append(reason)
        if len(fits) == 1:
            main, main_result, (edition, main_places, bonus_places) = fits[0]
            decisions.append({"bonus_album_id": bonus.get("id"), "main_album_id": main.get("id"),
                              "state": "joined", "reason": None, "release_mbid": str(edition),
                              "bonus_places": bonus_places,
                              "bonus_disc": _bonus_disc(main_places, bonus_places, main_result.get("main_disc"))})
        else:
            decisions.append(_apart(bonus, "several_mains" if fits else (
                "songs_overlap" if "songs_overlap" in reasons else "not_on_one_edition")))
    return decisions


def _apart(bonus: Mapping[str, object], reason: str) -> dict[str, object]:
    return {"bonus_album_id": bonus.get("id"), "main_album_id": None, "state": "apart", "reason": reason,
            "release_mbid": None, "bonus_places": None, "bonus_disc": None}


def _bonus_disc(main_places: list[tuple[int, int]], bonus_places: list[tuple[int, int]],
                main_disc: object) -> int | None:
    """The edition's disc the bonus songs fill as a bonus disc, else None (see the module)."""
    count = main_disc.get("main_disc_count") if isinstance(main_disc, Mapping) else None
    discs = {disc for disc, _position in bonus_places}
    main_discs = sorted({disc for disc, _position in main_places})
    if not count or len(discs) != 1 or discs & set(main_discs) or len(main_discs) > int(count):
        return None
    disc = next(iter(discs))
    return disc if disc > main_discs[-1] else None


def _fit(main: list[Mapping[str, object]], bonus: list[Mapping[str, object]],
         editions: list[Mapping[str, object]]) -> tuple[str | None, object]:
    """(None, (the edition's id, the main songs' places, the bonus songs' places)) when one of ``editions`` holds
    both albums' songs apart; else (the reason, None)."""
    if any(_same_recording(song, other) for song in bonus for other in main):
        return "songs_overlap", None
    overlap = False
    for edition in editions:
        main_places, bonus_places = _places(main, edition), _places(bonus, edition)
        if main_places is None or bonus_places is None:
            continue
        recordings = _recordings(edition)
        if set(main_places) & set(bonus_places) or {recordings.get(place) for place in main_places} & {
                recordings.get(place) for place in bonus_places} - {None}:
            overlap = True
            continue
        return None, (edition.get("id"), main_places, bonus_places)
    return ("songs_overlap" if overlap else "not_on_one_edition"), None


def _same_recording(song: Mapping[str, object], other: Mapping[str, object]) -> bool:
    if not same_track_title(song.get("title"), other.get("title")):
        return False
    seconds, others = float(song.get("duration_seconds") or 0), float(other.get("duration_seconds") or 0)
    # Another version is told apart by its length; without lengths, the same title is the same song.
    return not (seconds and others) or abs(seconds - others) <= SAME_RECORDING_SECONDS


def _places(songs: list[Mapping[str, object]], edition: Mapping[str, object]) -> list[tuple[int, int]] | None:
    """Each song's place on the edition, one track for one song; None unless every song pairs for certain."""
    paired = pair_tracks([dict(song) for song in songs], dict(edition))
    pairs = paired["pairing"]
    if len(pairs) != len(songs) or paired["unpaired"] or paired["unconfirmed"] or any(pair["joined"] for pair in pairs):
        return None
    return [(int(pair["release_disc"]), int(pair["release_position"])) for pair in pairs]


def _recordings(edition: Mapping[str, object]) -> dict[tuple[int, int], object]:
    return {(int(medium.get("position") or 1), int(track.get("position") or 0)): track.get("recording_id")
            for medium in edition.get("media") or [] for track in medium.get("tracks") or []}


def add_bonus_joins(albums: list[Mapping[str, object]], outcome: dict[str, object]) -> None:
    """The matcher's outcome for one artist gets ``bonus_joins``: each decision with the bonus songs' track ids
    and the signature (songs_signature) of each side's songs as decided, which the separation pass compares."""
    if outcome.get("classification") != "complete":
        return
    by_id = {album.get("id"): album for album in albums}
    rows = []
    for decision in bonus_join_decisions(albums, list(outcome.get("albums") or []), outcome.get("releases") or {}):
        bonus, main = by_id[decision["bonus_album_id"]], by_id.get(decision["main_album_id"])
        places = decision.pop("bonus_places")
        rows.append({**decision, "bonus_track_ids": sorted(int(track["id"]) for track in bonus["tracks"]),
                     "bonus_places": places and [{"track_id": int(track["id"]), "disc": disc, "position": position}
                                                 for track, (disc, position) in zip(bonus["tracks"], places)],
                     "bonus_signature": songs_signature(bonus["tracks"]),
                     "main_signature": None if main is None else songs_signature(main["tracks"])})
    outcome["bonus_joins"] = rows


def songs_signature(tracks) -> str:
    """One side's songs as decided: each song's track id, title, disc, number and length (whole milliseconds), in
    one canonical form whatever order or read they come in. No path or folder: a rename or move by the app keeps
    the same songs, and so the decision."""
    def canonical(track) -> str:
        length = track.get("duration_seconds")
        milliseconds = None if length is None else int((Decimal(str(length)) * 1000).to_integral_value())
        return json.dumps([_whole(track.get("id", track.get("track_id"))), str(track.get("title") or ""),
                           _whole(track.get("disc_number")), _whole(track.get("track_number")), milliseconds])

    return hashlib.sha1("\n".join(sorted(map(canonical, tracks))).encode("utf-8")).hexdigest()


def _whole(value: object) -> int | None:
    return None if value is None else int(value)


def set_joined_aside(albums: list[dict[str, object]]) -> dict[object, tuple[list[dict[str, object]], list]]:
    """Each main album's joined bonus songs (its ``bonus_joins`` records), taken out of its tracks so that they
    take no part in choosing its edition; by album id, the songs and the records. ``_put_joined_back``
    (musicbrainz_release_identity) returns them once the edition is chosen. An album left with none of its own
    songs keeps them: no album is matched without tracks, and the pass ends such a join
    (album_bonus_join_apply)."""
    aside = {}
    for album in albums:
        records = [record for record in album.get("bonus_joins") or [] if isinstance(record, Mapping)]
        ids = {int(track_id) for record in records for track_id in record.get("track_ids") or []}
        songs = [track for track in album.get("tracks") or [] if int(track.get("id") or 0) in ids]
        if songs and len(songs) < len(album["tracks"]):
            album["tracks"] = [track for track in album["tracks"] if int(track.get("id") or 0) not in ids]
            aside[album.get("id")] = (songs, records)
    return aside


def joined_leftovers(entries: list[dict[str, object]], songs: list[dict[str, object]], records,
                     release: Mapping[str, object]) -> list[dict[str, object]]:
    """The album's leftover sets with its joined bonus songs as their records name them: the songs its edition
    lacks, each record's, are BONUS FROM ANOTHER EDITION on the record's edition; a song the edition lists is
    no leftover. A record whose edition does not hold its songs keeps the sets as found."""
    from music_app.services.musicbrainz_leftovers import edition_set

    left = {int(track_id) for entry in entries for track_id in entry.get("track_ids") or []}
    labelled, taken = [], set()
    for record in records:
        ids = {int(track_id) for track_id in record.get("track_ids") or []}
        lacking = [song for song in songs if int(song["id"]) in ids & left]
        found = edition_set(lacking, dict(release), dict(record["edition"])) if lacking and record.get("edition") else None
        if found is not None:
            labelled.append(found)
            taken |= set(found["track_ids"])
    kept = [{**entry, "track_ids": [track_id for track_id in entry["track_ids"] if int(track_id) not in taken]}
            for entry in entries]
    return [entry for entry in kept if entry["track_ids"]] + labelled
