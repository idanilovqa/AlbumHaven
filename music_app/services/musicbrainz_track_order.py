"""Track order against the matched MusicBrainz edition.

A local album certainly is a release when its titles and track count agree, in any order.
Its tracks are then paired with the release's by content, never by position alone (Dream
Evil's local track 11 "The Mirror" is the release's 12th): a title that agrees pairs first,
the closest length deciding between same-titled tracks; a track whose title agrees with
none pairs by length within the matcher's 3 seconds, only when that length fits one track
and that track fits it alone.

- ``order_exact``: every pair is at its own position; nothing to store.
- ``reordered``: every track paired, some elsewhere; the pairing is stored.
- ``ambiguous``: a track could not be paired with certainty; the pairing is not trusted.
"""
from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Mapping

from music_app.services.musicbrainz_evidence import _compact, _starts_remote_title, _track_title_forms, fold
from music_app.services.tracklist_sections import local_disc_number, untagged_disc

# The matcher's own per-track length agreement (album_signals' "durations").
_LENGTH_TOLERANCE_SECONDS = 3


def same_track_title(local: object, remote: object) -> bool:
    """The matcher's own track-title agreement: brackets, spacing and ID3v1 truncation aside."""
    return bool(_track_title_forms(local) & _track_title_forms(remote)) or _starts_remote_title(
        local, {_compact(fold(remote))} - {""})


def _flat_remote(release: dict[str, object]) -> list[dict[str, object]]:
    return [{**track, "release_disc": int(medium.get("position") or 1),
             "release_position": int(track.get("position") or 0)}
            for medium in release.get("media") or [] if isinstance(medium, dict)
            for track in medium.get("tracks") or [] if isinstance(track, dict)]


def _gap(local: dict[str, object], remote: dict[str, object]) -> float | None:
    seconds, length = float(local.get("duration_seconds") or 0), float(remote.get("length") or 0) / 1000
    return abs(seconds - length) if seconds and length else None


def _fits(local: dict[str, object], remote: dict[str, object]) -> bool:
    gap = _gap(local, remote)
    return gap is not None and gap <= _LENGTH_TOLERANCE_SECONDS


def track_length_agrees(local: dict[str, object], remote: dict[str, object]) -> bool:
    """Whether a local track's length agrees with a release track's, as the matcher's durations do."""
    return _fits(local, remote)


def same_tracklist(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """Every song and every length the same, in order: the same recordings, whoever is credited."""
    return bool(local_tracks) and len(local_tracks) == len(remote_tracks) and all(
        same_track_title(local.get("title"), remote.get("title")) and _fits(local, remote)
        for local, remote in zip(local_tracks, remote_tracks))


def _in_order(targets: list[int]) -> int:
    """How many pairs keep the release's order: the longest increasing run of positions."""
    tails: list[int] = []
    for target in targets:
        index = bisect_left(tails, target)
        tails[index:index + 1] = [target]
    return len(tails)


def pair_tracks(local_tracks: list[dict[str, object]], release: dict[str, object]) -> dict[str, object]:
    """``local_tracks`` in disc and track order against ``release`` (its ``media``)."""
    remote = _flat_remote(release)
    pairs: dict[int, int] = {}
    taken: set[int] = set()
    for index, track in enumerate(local_tracks):
        titled = [other for other in range(len(remote)) if other not in taken
                  and same_track_title(track.get("title"), remote[other].get("title"))]
        if titled:
            best = min(titled, key=lambda other: (_gap(track, remote[other]) or 0, abs(other - index)))
            pairs[index] = best
            taken.add(best)
    untitled = [index for index in range(len(local_tracks)) if index not in pairs]
    fits = {index: [other for other in range(len(remote)) if other not in taken
                    and _fits(local_tracks[index], remote[other])] for index in untitled}
    for index in untitled:
        if len(fits[index]) == 1 and sum(fits[index][0] in others for others in fits.values()) == 1:
            pairs[index] = fits[index][0]
    taken = set(pairs.values())
    # A local track left unpaired while a release track is also left could be either.
    ambiguous = any(index not in pairs for index in range(len(local_tracks))) and len(taken) < len(remote)
    aligned = _in_order([pairs[index] for index in sorted(pairs)])
    # The local tracks left without a release track (LOCAL EXTRAS).
    unpaired = [index for index in range(len(local_tracks)) if index not in pairs]
    if ambiguous:
        return {"quality": "ambiguous", "pairing": [], "aligned": aligned, "unpaired": unpaired}
    if all(local == other for local, other in pairs.items()):
        return {"quality": "order_exact", "pairing": [], "aligned": aligned, "unpaired": unpaired}
    untagged = untagged_disc(track.get("disc_number") for track in local_tracks)
    return {"quality": "reordered", "aligned": aligned, "unpaired": unpaired, "pairing": [
        {"disc_number": local_disc_number(local_tracks[index].get("disc_number"), untagged),
         "track_number": int(local_tracks[index].get("track_number") or 0),
         "release_disc": remote[other]["release_disc"], "release_position": remote[other]["release_position"]}
        for index, other in sorted(pairs.items())]}


def track_order_proposals(pairing: list[dict[str, object]], *, one_disc: bool,
                          extras: Iterable[tuple[int, int]] = (),
                          disc_counts: Mapping[int, int] | None = None) -> list[dict[str, object]]:
    """The changes that put a reordered album's files in its edition's order, at their local
    places: each moved track's new number and, where the album spans discs, its new disc. One
    disc of a larger release (``one_disc``) is reordered within that disc. An untagged disc
    beside a tagged one is its own disc, so which release disc it stands for is not certain:
    such an album moves no disc. Files that share a place (two tagged disc 1, track 3) cannot be
    told apart by it, so such an album proposes nothing.

    Owner, 2026-12-16: a paired track takes its edition number even where the album lacks
    tracks before it (the gaps stay). ``extras``, the album's own tracks the edition lacks, keep
    their order after the whole edition (``disc_counts``: its track count per release disc) on
    the release disc their local disc stands for, each row marked ``extra``. Extras on a disc
    holding tracks of two release discs have no certain place: such an album proposes nothing."""
    places = [(int(item["disc_number"]), int(item["track_number"])) for item in pairing]
    extras = sorted({(int(disc), int(number)) for disc, number in extras} - set(places))
    if len(set(places)) != len(places):
        return []
    local_discs = {disc for disc, _number in places}
    certain_discs = not one_disc and not (0 in local_discs and len(local_discs) > 1)
    spans_discs = certain_discs and len({disc or 1 for disc in local_discs}
                                        | {int(item["release_disc"]) for item in pairing}) > 1
    # Each track's place: (local disc, number) -> (release disc, position, extra).
    targets = {(disc, number): (int(item["release_disc"]), int(item["release_position"]), False)
               for (disc, number), item in zip(places, pairing)}
    stands_for: dict[int, set[int]] = {}
    for (disc, _number), (release_disc, _position, _extra) in targets.items():
        stands_for.setdefault(disc, set()).add(release_disc)
    last = {release_disc: int((disc_counts or {}).get(release_disc) or 0) for release_disc in
            {release_disc for release_discs in stands_for.values() for release_disc in release_discs}}
    for release_disc, position, _extra in targets.values():
        last[release_disc] = max(last[release_disc], position)
    for disc, number in extras:
        release_discs = stands_for.get(disc, set())
        if len(release_discs) != 1:
            return []
        (release_disc,) = release_discs
        last[release_disc] += 1
        targets[(disc, number)] = (release_disc, last[release_disc], True)
    rows = []
    for (disc, number), (release_disc, position, extra) in sorted(targets.items()):
        place = {"disc_number": disc, "track_number": number}
        if position != number:
            rows.append({"field": "track_number", **place, "current_value": str(number),
                         "proposed_value": str(position), "extra": extra})
        if spans_discs and release_disc != (disc or 1):
            rows.append({"field": "disc_number", **place, "current_value": str(disc),
                         "proposed_value": str(release_disc), "extra": extra})
    return rows
