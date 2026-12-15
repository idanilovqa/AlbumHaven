"""Track order against the matched MusicBrainz edition.

A local album certainly is a release when its titles and track count agree, in any order.
Its tracks are then paired with the release's by content, never by position alone (Dream
Evil's local track 11 "The Mirror" is the release's 12th): a title that agrees pairs first
where its length agrees too (or either is unknown), the closest length deciding between
same-titled tracks; lengths all off by one offset are measured from it. A title nearly a
leftover release track's ("Sledge", "The Sledge"; never another part number) pairs with it when
each is the other's best. The tracks still left, including a misnamed file (its title agrees
only with songs of another length), pair in order, each within the matcher's 3 seconds (or by
a similar title where the release has no length); a title naming a part or version of another
release song is that song, never the one its length happens to fit.

- ``order_exact``: every pair is at its own position; nothing to store, unless one flat folder
  holds a release on several discs (every pair is stored, for each track's disc).
- ``reordered``: every track paired, some elsewhere; the pairing is stored.
- ``ambiguous``: a local track and a release track are both left over; the certain pairs are
  stored and only the leftovers are unclear.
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
    _remote_title_forms,
    loosely_same_song,
    near_title,
    part_numbers,
    title_share,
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
# A release leftover without a length pairs in order only with a title this similar.
_LOOSE_TITLE_SHARE = 0.6


def same_track_title(local: object, remote: object, works: frozenset[str] = frozenset()) -> bool:
    """The matcher's own track-title agreement: brackets, spacing, ID3v1 truncation and a work
    title several tracks share (``works``) aside."""
    def forms(title: object) -> set[str]:
        return _track_title_forms(title) | _track_title_forms(without_work(title, works))

    numbers, remote_numbers = part_numbers(local), part_numbers(remote)
    if numbers and remote_numbers and numbers != remote_numbers:
        # A cut-off or bracketed title never pairs another part ("Part I" is not "Part III").
        return False
    folded, remote_folded = fold(local), fold(remote)
    compact, remote_compact = _compact(folded), _compact(remote_folded)
    return bool(forms(local) & (forms(remote) | _remote_title_forms(remote, works))) \
        or _starts_remote_title(local, {remote_compact} - {""}) \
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
    covered = _joined_pairs(local_tracks, remote, pairs, taken, titled)
    for index, others in titled.items():
        if index in pairs:
            continue
        agreeing = [other for other in others if other not in taken and length_agrees(index, other)]
        if agreeing:
            # The same title, brackets and all, before a version in brackets ("Wild Frontier" before
            # "Wild Frontier (12" Version)"); then the closest length and place.
            exact = fold(local_tracks[index].get("title"))
            best = min(agreeing, key=lambda other: (fold(remote[other].get("title")) != exact, gap(index, other),
                                                    abs(other - index)))
            pairs[index] = best
            taken.add(best)
        elif others:
            misnamed.add(index)
    # A title nearly another's ("Sledge", "The Sledge") pairs with the release leftover it names
    # best, when that one names it best too; where the lengths agree, as for a title pair.
    near = {index: {other: near_title(local_tracks[index].get("title"), remote[other].get("title"))
                    for other in range(len(remote)) if other not in taken and length_agrees(index, other)}
            for index in range(len(local_tracks)) if index not in pairs and index not in misnamed}
    for index, scores in near.items():
        best = max(scores.values(), default=0)
        others = [other for other, score in scores.items() if score == best]
        if best and len(others) == 1 and [rival for rival, rival_scores in near.items()
                                          if rival_scores.get(others[0], 0) >= best] == [index]:
            pairs[index] = others[0]
    taken = set(pairs.values()) | covered
    # The tracks still left pair in order, each within 3 s (or by a similar title where the release
    # has no length): the most such pairs. A title naming a part or version of another release
    # song is that song, never the one its length happens to fit.
    left = [index for index in range(len(local_tracks)) if index not in pairs]
    free = [other for other in range(len(remote)) if other not in taken]
    versions = {index: {other for other in range(len(remote)) if index not in misnamed and loosely_same_song(
        local_tracks[index].get("title"), remote[other].get("title"))} for index in left}

    def leftover_fits(index: int, other: int) -> bool:
        if versions[index] - {other}:
            return False
        if _difference(local_tracks[index], remote[other]) is None:
            return title_share(local_tracks[index].get("title"), remote[other].get("title")) >= _LOOSE_TITLE_SHARE
        return _fits(local_tracks[index], remote[other], offset)

    for index, other in _in_order_pairs(left, free, {(index, other) for index in left for other in free
                                                     if leftover_fits(index, other)}):
        pairs[index] = other
    taken = set(pairs.values()) | covered
    # A local track left unpaired while a release track is also left could be either. The certain
    # pairs are kept either way; only the leftovers are unclear.
    ambiguous = (any(index not in pairs for index in range(len(local_tracks))) and len(taken) < len(remote)
                 or any(index not in pairs for index in misnamed))
    aligned = _in_order([pairs[index] for index in sorted(pairs)])
    # The local tracks left without a release track (LOCAL EXTRAS).
    unpaired = [index for index in range(len(local_tracks)) if index not in pairs]
    quality = "ambiguous" if ambiguous else \
        "order_exact" if all(local == other for local, other in pairs.items()) else "reordered"
    untagged = untagged_disc(track.get("disc_number") for track in local_tracks)
    pairing = [{"disc_number": local_disc_number(local_tracks[index].get("disc_number"), untagged),
                "track_number": int(local_tracks[index].get("track_number") or 0),
                "release_disc": remote[other]["release_disc"], "release_position": remote[other]["release_position"]}
               for index, other in sorted(pairs.items())]
    # One flat folder of a release on several discs: every pair, so each track's disc can be proposed.
    flat = len({item["disc_number"] for item in pairing}) == 1 and len({item["release_disc"] for item in pairing}) > 1
    return {"quality": quality, "aligned": aligned, "unpaired": unpaired,
            "pairing": pairing if quality != "order_exact" or every_pair or flat else []}


def _joined_pairs(local_tracks: list[dict[str, object]], remote: list[dict[str, object]],
                  pairs: dict[int, int], taken: set[int], titled: dict[int, list[int]]) -> set[int]:
    """Songs one side joins in one track ("Quiet Harbour / Hidden Song") and the other holds as
    one file each, in order, their lengths adding up (within 3 s or 3 %): every such file pairs
    with the joined release track; a joined local file pairs with the first of its release
    tracks and covers the rest (returned). A shorter file named like a joined release track's
    first song (a hidden track after a silence) pairs with it too. A file with a same-titled
    release track of its own (``titled``) keeps it."""
    def adds_up(seconds: float, length: float) -> bool:
        return not seconds or not length or abs(seconds - length) <= max(_LENGTH_TOLERANCE_SECONDS,
                                                                         _TITLED_LENGTH_SHARE * length)

    covered: set[int] = set()
    for other, track in enumerate(remote):
        parts = _JOINED.split(str(track.get("title") or ""))
        if len(parts) < 2 or other in taken:
            continue
        length = float(track.get("length") or 0) / 1000
        for start in range(len(local_tracks) - len(parts) + 1):
            run = range(start, start + len(parts))
            if not any(index in pairs or set(titled[index]) - {other} for index in run) and all(
                    same_track_title(local_tracks[index].get("title"), part) for index, part in zip(run, parts)) \
                    and adds_up(sum(float(local_tracks[index].get("duration_seconds") or 0) for index in run), length):
                pairs.update({index: other for index in run})
                taken.add(other)
                break
        else:
            first = [index for index, local in enumerate(local_tracks) if index not in pairs
                     and not set(titled[index]) - {other}
                     and same_track_title(local.get("title"), parts[0]) and (_difference(local, track) or 0) < 0]
            if len(first) == 1:
                pairs[first[0]] = other
                taken.add(other)
    for index, local in enumerate(local_tracks):
        parts = _JOINED.split(str(local.get("title") or ""))
        if len(parts) < 2 or index in pairs:
            continue
        for start in range(len(remote) - len(parts) + 1):
            run = range(start, start + len(parts))
            if not any(other in taken for other in run) and all(
                    same_track_title(part, remote[other].get("title")) for part, other in zip(parts, run)) \
                    and adds_up(float(local.get("duration_seconds") or 0),
                                sum(float(remote[other].get("length") or 0) / 1000 for other in run)):
                pairs[index] = start
                taken.update(run)
                covered.update(run[1:])
                break
    return covered


def _in_order_pairs(locals_left: list[int], remotes_left: list[int],
                    fitting: set[tuple[int, int]]) -> list[tuple[int, int]]:
    """The most ``fitting`` pairs of ``locals_left`` with ``remotes_left`` that keep both orders."""
    rows, columns = len(locals_left), len(remotes_left)
    fits = [[(local, other) in fitting for other in remotes_left] for local in locals_left]
    best = [[0] * (columns + 1) for _row in range(rows + 1)]
    for row in range(rows - 1, -1, -1):
        for column in range(columns - 1, -1, -1):
            best[row][column] = max(best[row + 1][column], best[row][column + 1],
                                    best[row + 1][column + 1] + 1 if fits[row][column] else 0)
    found, row, column = [], 0, 0
    while row < rows and column < columns:
        if fits[row][column] and best[row][column] == best[row + 1][column + 1] + 1:
            found.append((locals_left[row], remotes_left[column]))
            row, column = row + 1, column + 1
        elif best[row + 1][column] >= best[row][column + 1]:
            row += 1
        else:
            column += 1
    return found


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
