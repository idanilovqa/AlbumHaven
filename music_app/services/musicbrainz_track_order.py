"""Track order against the matched MusicBrainz edition.

A local album certainly is a release when its titles and track count agree, in any order.
Its tracks are then paired with the release's by content, never by position alone (Dream
Evil's local track 11 "The Mirror" is the release's 12th): a title that agrees pairs first
where its length agrees too (or either is unknown), the closest length deciding between
same-titled tracks; lengths all off by one offset are measured from it. A track whose title
agrees with none, or only with songs of another length (a misnamed file), pairs by length
within the matcher's 3 seconds, only when that length fits one track and that track fits it
alone, and never when its title names a part or version of another release song. A misnamed
file that fits no single track leaves the album ambiguous.

- ``order_exact``: every pair is at its own position; nothing to store, unless one flat folder
  holds a release on several discs (every pair is stored, for each track's disc).
- ``reordered``: every track paired, some elsewhere; the pairing is stored.
- ``ambiguous``: a track could not be paired with certainty; the pairing is not trusted.
"""
from __future__ import annotations

import re
from bisect import bisect_left

from music_app.services.musicbrainz_evidence import (
    _compact,
    _starts_remote_title,
    _track_title_forms,
    _within_typo_distance,
    consistent_offset,
    fold,
    greeklish_same,
    loosely_same_song,
    without_work,
    work_titles,
)
from music_app.services.tracklist_sections import local_disc_number, untagged_disc

# The matcher's own per-track length agreement (album_signals' "durations").
_LENGTH_TOLERANCE_SECONDS = 3
_TITLED_LENGTH_SHARE = 0.03
# A title two letters off is the same song only from this many letters, never another part of
# it ("Anthem, Pt.2" is not "Anthem (pt. I)"); its length decides.
_TYPO_TITLE_LENGTH = 10
_JOINED = re.compile(r"\s+/\s+")


def same_track_title(local: object, remote: object, works: frozenset[str] = frozenset()) -> bool:
    """The matcher's own track-title agreement: brackets, spacing, ID3v1 truncation and a work
    title several tracks share (``works``) aside."""
    def forms(title: object) -> set[str]:
        return _track_title_forms(title) | _track_title_forms(without_work(title, works))

    folded, remote_folded = fold(local), fold(remote)
    compact, remote_compact = _compact(folded), _compact(remote_folded)
    return bool(forms(local) & forms(remote)) or _starts_remote_title(local, {remote_compact} - {""}) \
        or greeklish_same(local, remote) \
        or folded in works and remote_folded.startswith(folded + " ") \
        or min(len(compact), len(remote_compact)) >= _TYPO_TITLE_LENGTH \
        and _within_typo_distance(compact, remote_compact) and not loosely_same_song(local, remote)


def _flat_remote(release: dict[str, object]) -> list[dict[str, object]]:
    return [{**track, "release_disc": int(medium.get("position") or 1),
             "release_position": int(track.get("position") or 0)}
            for medium in release.get("media") or [] if isinstance(medium, dict)
            for track in medium.get("tracks") or [] if isinstance(track, dict)]


def _difference(local: dict[str, object], remote: dict[str, object]) -> float | None:
    seconds, length = float(local.get("duration_seconds") or 0), float(remote.get("length") or 0) / 1000
    return seconds - length if seconds and length else None


def _fits(local: dict[str, object], remote: dict[str, object], offset: float = 0) -> bool:
    difference = _difference(local, remote)
    return difference is not None and abs(difference - offset) <= _LENGTH_TOLERANCE_SECONDS


def lengths_agree_in_place(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """Tracks already known to be the same, place by place, by the "durations" rule with a title
    pair's tolerance: nearly all (80 %) within 3 s or 3 % (another transfer's speed), none past
    15 s, every length known on both sides."""
    if not local_tracks or len(local_tracks) != len(remote_tracks):
        return False
    differences = [(_difference(local, remote), float(remote.get("length") or 0) / 1000)
                   for local, remote in zip(local_tracks, remote_tracks)]
    if any(difference is None for difference, _length in differences):
        return False
    close = sum(abs(difference) <= max(_LENGTH_TOLERANCE_SECONDS, _TITLED_LENGTH_SHARE * length)
                for difference, length in differences)
    return close >= 0.8 * len(differences) and max(abs(difference) for difference, _length in differences) <= 15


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


def pair_tracks(local_tracks: list[dict[str, object]], release: dict[str, object], *,
                every_pair: bool = False) -> dict[str, object]:
    """``local_tracks`` in disc and track order against ``release`` (its ``media``). The pairing
    lists the reordered tracks' pairs; with ``every_pair``, every pair of an unambiguous one."""
    remote = _flat_remote(release)
    works = work_titles(track.get("title") for track in remote) | work_titles(
        track.get("title") for track in local_tracks)
    titled = {index: [other for other in range(len(remote))
                      if same_track_title(track.get("title"), remote[other].get("title"), works)]
              for index, track in enumerate(local_tracks)}
    # Every length off by one offset (another master, trimmed gaps) is measured from that offset.
    offset = consistent_offset([difference for index, others in titled.items() if len(others) == 1
                                for difference in [_difference(local_tracks[index], remote[others[0]])]
                                if difference is not None]) or 0

    def gap(index: int, other: int) -> float:
        difference = _difference(local_tracks[index], remote[other])
        return 0 if difference is None else abs(difference - offset)

    def length_agrees(index: int, other: int) -> bool:
        # A title pair holds within 3 s or 3 % (another transfer's speed); length alone needs 3 s.
        difference = _difference(local_tracks[index], remote[other])
        length = float(remote[other].get("length") or 0) / 1000
        return difference is None or abs(difference - offset) <= max(
            _LENGTH_TOLERANCE_SECONDS, _TITLED_LENGTH_SHARE * length)

    pairs: dict[int, int] = {}
    taken: set[int] = set()
    # A title pair holds only where the lengths agree too (or one is unknown); a title that
    # agrees with a song of another length is a misnamed file, paired by its length below.
    misnamed: set[int] = set()
    for index, others in titled.items():
        agreeing = [other for other in others if other not in taken and length_agrees(index, other)]
        if agreeing:
            best = min(agreeing, key=lambda other: (gap(index, other), abs(other - index)))
            pairs[index] = best
            taken.add(best)
        elif others:
            misnamed.add(index)
    # A release track joining two songs ("Quiet Harbour / Hidden Song", a hidden track after a
    # silence) pairs with a shorter file named like its first song.
    for index, track in enumerate(local_tracks):
        if index in pairs or titled[index]:
            continue
        joined = [other for other in range(len(remote)) if other not in taken
                  and _JOINED.search(str(remote[other].get("title") or ""))
                  and same_track_title(track.get("title"), _JOINED.split(str(remote[other].get("title")))[0])
                  and (_difference(track, remote[other]) or 0) < 0]
        if len(joined) == 1:
            pairs[index] = joined[0]
            taken.add(joined[0])
    untitled = [index for index in range(len(local_tracks)) if index not in pairs]
    fits = {index: [other for other in range(len(remote)) if other not in taken
                    and _fits(local_tracks[index], remote[other], offset)] for index in untitled}
    for index in untitled:
        if len(fits[index]) != 1 or sum(fits[index][0] in others for others in fits.values()) != 1:
            continue
        # A track whose title names a part or version of another release song is that song,
        # never the one its length happens to fit.
        title = local_tracks[index].get("title")
        if index not in misnamed and any(other != fits[index][0] and loosely_same_song(title, remote[other].get("title"))
                                         for other in range(len(remote))):
            continue
        pairs[index] = fits[index][0]
    taken = set(pairs.values())
    # A local track left unpaired while a release track is also left could be either.
    ambiguous = (any(index not in pairs for index in range(len(local_tracks))) and len(taken) < len(remote)
                 or any(index not in pairs for index in misnamed))
    aligned = _in_order([pairs[index] for index in sorted(pairs)])
    # The local tracks left without a release track (LOCAL EXTRAS).
    unpaired = [index for index in range(len(local_tracks)) if index not in pairs]
    if ambiguous:
        return {"quality": "ambiguous", "pairing": [], "aligned": aligned, "unpaired": unpaired}
    quality = "order_exact" if all(local == other for local, other in pairs.items()) else "reordered"
    untagged = untagged_disc(track.get("disc_number") for track in local_tracks)
    pairing = [{"disc_number": local_disc_number(local_tracks[index].get("disc_number"), untagged),
                "track_number": int(local_tracks[index].get("track_number") or 0),
                "release_disc": remote[other]["release_disc"], "release_position": remote[other]["release_position"]}
               for index, other in sorted(pairs.items())]
    # One flat folder of a release on several discs: every pair, so each track's disc can be proposed.
    flat = len({item["disc_number"] for item in pairing}) == 1 and len({item["release_disc"] for item in pairing}) > 1
    return {"quality": quality, "aligned": aligned, "unpaired": unpaired,
            "pairing": pairing if quality == "reordered" or every_pair or flat else []}


def track_order_proposals(pairing: list[dict[str, object]], *, one_disc: bool) -> list[dict[str, object]]:
    """The changes that put a reordered album's files in its edition's order, at their local
    places: each moved track's new number and, where the album spans discs, its new disc. One
    disc of a larger release (``one_disc``) is reordered within that disc. An untagged disc
    beside a tagged one is its own disc, so which release disc it stands for is not certain:
    such an album moves no disc. Files that share a place (two tagged disc 1, track 3) cannot be
    told apart by it, so such an album proposes nothing."""
    places = [(int(item["disc_number"]), int(item["track_number"])) for item in pairing]
    if len(set(places)) != len(places):
        return []
    local_discs = {disc for disc, _number in places}
    certain_discs = not one_disc and not (0 in local_discs and len(local_discs) > 1)
    spans_discs = certain_discs and len({disc or 1 for disc in local_discs}
                                        | {int(item["release_disc"]) for item in pairing}) > 1
    rows = []
    for item in pairing:
        disc, number = int(item["disc_number"]), int(item["track_number"])
        place = {"disc_number": disc, "track_number": number}
        if int(item["release_position"]) != number:
            rows.append({"field": "track_number", **place, "current_value": str(number),
                         "proposed_value": str(item["release_position"])})
        if spans_discs and int(item["release_disc"]) != (disc or 1):
            rows.append({"field": "disc_number", **place, "current_value": str(disc),
                         "proposed_value": str(item["release_disc"])})
    return rows
