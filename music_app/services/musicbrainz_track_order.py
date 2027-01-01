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

Order is judged by the release positions the files pair with, in the files' own order, never
by list places; every pair is stored either way.

- ``order_exact``: the pairs keep the release's order. A gap (a release track no file holds),
  an extra file, one disc of a larger release, an untagged disc beside a tagged one that is
  wholly another release disc, and a file left at the slot of a release track left too (that
  track, unconfirmed) are all in order. At least half the files pair.
- ``reordered``: every track paired, some elsewhere; ``cause`` says when the files are numbered
  by title or their title tags are crossed while the audio is in order.
- ``ambiguous``: files and release tracks left over that no slot places; the certain pairs are
  stored and only the leftovers are unclear.
"""
from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable, Iterable, Mapping
from functools import lru_cache
from itertools import permutations

from music_app.services.musicbrainz_evidence import (
    album_signals,
    joined_suites,
    RELEASE_IN_SEVERAL_FILES,
    release_runs,
    _compact,
    _contained_with_its_length,
    _scripts,
    _starts_remote_title,
    _track_title_forms,
    _within_typo_distance,
    consistent_offset,
    fold,
    greeklish_same,
    is_filler,
    lengths_prove,
    _remote_title_forms,
    loosely_same_song,
    medley_agrees,
    near_title,
    part_numbers,
    title_share,
    without_work,
    work_titles,
)
from music_app.services.musicbrainz_musical_keys import keys_differ
from music_app.services.release_versions import (
    holds_other_take, marked_files, may_pair, mostly_other_recordings, one_sided_performance, whole_performance)
from music_app.services.track_transliteration import romaji_reads_as
from music_app.services.tracklist_sections import local_disc_number, local_discs, untagged_disc

# The matcher's own per-track length agreement (album_signals' "durations").
_LENGTH_TOLERANCE_SECONDS = 3
_TITLED_LENGTH_SHARE = 0.03
# A title two letters off is the same song only from this many letters, never another part of
# it ("Anthem, Pt.2" is not "Anthem (pt. I)"); its length decides.
_TYPO_TITLE_LENGTH = 10


def lengths_agree(seconds: float, length: float) -> bool:
    """Whether a track's length agrees with a release track's, as the matcher compares them: within 3 s or 3 %."""
    return abs(seconds - length) <= max(_LENGTH_TOLERANCE_SECONDS, _TITLED_LENGTH_SHARE * length)
_JOINED = re.compile(r"\s+/\s+")
_NOT_LETTERS = re.compile(r"[\W_]+")


def _letters_only(title: object) -> str:
    return _NOT_LETTERS.sub("", fold(title))
# A release leftover without a length pairs in order only with a title this similar.
_LOOSE_TITLE_SHARE = 0.6


# A tag cut off inside a bracket it opened, on digits ("... (2").
_CUT_IN_BRACKETS = re.compile(r"\(\d+$")
# A name that is no name ("Track 3", "Untitled", "?"), in letters only.
_UNNAMED = re.compile(r"^(?:(?:hidden|bonus|audio)?track|piste|titel|untitled|unknown|part|pt)?(?:\d*|[ivx]+)$")
_LINK_WORDS = frozenset("the a an of and in on to at for de la le les el du des der die das und".split())
# A title naming a release track pairs with it off in length (a name beats a length) up to this far.
_TITLED_OFF_SECONDS = 30
_TITLED_OFF_SHARE = 0.3


def _titles_contradict(local: object, remote: object, works: frozenset[str] = frozenset()) -> bool:
    """Two real titles in one script that share no word and are not one spelling apart: a length
    alone never makes them one song ("Coral Gate" is not "Lantern Lies"). A name that is no name
    ("Track 3", or a work's part alone: "Lantern Vale, Part 3"), or a title in another script (a
    translation), leaves the length to decide."""
    texts = [str(local or ""), str(remote or "")]

    def unnamed(text: str) -> bool:
        part = without_work(text, works)
        return bool(_UNNAMED.match(_letters_only(text)) or part and _UNNAMED.match(_letters_only(part)))

    if any(unnamed(text) for text in texts):
        return False
    scripts = [_scripts(text) for text in texts]
    if not scripts[0] or scripts[0] != scripts[1]:
        return False
    words = [set(re.findall(r"\w+", fold(text))) - _LINK_WORDS for text in texts]
    return not words[0] & words[1] and title_share(*texts) < _LOOSE_TITLE_SHARE


def same_track_title(local: object, remote: object, works: frozenset[str] = frozenset()) -> bool:
    """The matcher's own track-title agreement: brackets, spacing, ID3v1 truncation, a work
    title several tracks share (``works``) and a medley's slashes aside."""
    return _same_track_title(str(local or ""), str(remote or ""), works)


# The same pairs come back for every edition that lists a song under the same title.
@lru_cache(maxsize=32768)
def _same_track_title(local: str, remote: str, works: frozenset[str]) -> bool:
    def forms(title: str) -> frozenset[str]:
        return _track_title_forms(title) | _track_title_forms(without_work(title, works))

    numbers, remote_numbers = part_numbers(local), part_numbers(remote)
    if numbers and remote_numbers and numbers != remote_numbers \
            and not (_CUT_IN_BRACKETS.search(local)
                     and _starts_remote_title(local, {_compact(fold(remote))} - {""})):
        # A cut-off or bracketed title never pairs another part ("Part I" is not "Part III"); a tag
        # cut off inside the number the release title goes on with ("(2" of "(2004 version)") is it.
        return False
    if keys_differ(local, remote):
        # Another key is another work, however close the rest ("in C major" is not "en Ré majeur").
        return False
    folded, remote_folded = fold(local), fold(remote)
    compact, remote_compact = _compact(folded), _compact(remote_folded)
    remote_forms = forms(remote) | _remote_title_forms(remote, works)
    return bool(forms(local) & remote_forms) \
        or _starts_remote_title(local, {remote_compact} - {""}) \
        or greeklish_same(local, remote) \
        or romaji_reads_as(local, remote) \
        or folded in works and remote_folded.startswith(folded + " ") \
        or len(compact) >= _TYPO_TITLE_LENGTH and not loosely_same_song(local, remote) and any(
            len(other) >= _TYPO_TITLE_LENGTH and _within_typo_distance(compact, other)
            for other in {remote_compact} | {_compact(form) for form in remote_forms}) \
        or medley_agrees(local, remote, forms)


def _flat_remote(release: dict[str, object]) -> list[dict[str, object]]:
    """The release's tracks with their disc and place; filler tracks (``is_filler``) are no songs to pair."""
    return [{**track, "release_disc": int(medium.get("position") or 1),
             "release_position": int(track.get("position") or 0)}
            for medium in release.get("media") or [] if isinstance(medium, dict)
            for track in medium.get("tracks") or [] if isinstance(track, dict) and not is_filler(track)]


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
    return paired_lengths_agree(differences)[1]


def paired_lengths_agree(differences: list[tuple[float, float]]) -> tuple[int, bool]:
    """The one rule for the lengths of songs already paired, each as (seconds apart, the listed length in seconds):
    how many are close, within 3 s or 3 % (another transfer's speed), and whether the lengths agree: nearly all
    (80 %) close and none past 15 s."""
    close = sum(abs(difference) <= max(_LENGTH_TOLERANCE_SECONDS, _TITLED_LENGTH_SHARE * length)
                for difference, length in differences)
    return close, bool(differences) and close >= 0.8 * len(differences) and max(
        abs(difference) for difference, _length in differences) <= 15


def track_length_agrees(local: dict[str, object], remote: dict[str, object]) -> bool:
    """Whether a local track's length agrees with a release track's, as the matcher's durations do."""
    return _fits(local, remote)


def same_tracklist(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """Every song and every length the same, in order: the same recordings, whoever is credited."""
    return bool(local_tracks) and len(local_tracks) == len(remote_tracks) and all(
        same_track_title(local.get("title"), remote.get("title")) and _fits(local, remote)
        for local, remote in zip(local_tracks, remote_tracks)) and not mostly_other_recordings(local_tracks, remote_tracks)


# Another artist's release is the album's on the same recordings from this many songs (matcher 12).
_SAME_RECORDINGS_SONGS = 5


def same_recordings(local_tracks: list[dict[str, object]], remote_tracks: list[dict[str, object]]) -> bool:
    """The same recordings, in order, written another way (matcher 12): from five songs, every title agrees
    in place, a title inside the other with its length counting, but for at most one whose length agrees
    within 3 s, and the lengths agree in place as "durations" has it (within 3 s or 3 %)."""
    if len(local_tracks) < _SAME_RECORDINGS_SONGS or not lengths_agree_in_place(local_tracks, remote_tracks) \
            or mostly_other_recordings(local_tracks, remote_tracks):
        return False
    renamed = [(local, remote) for local, remote in zip(local_tracks, remote_tracks)
               if not (same_track_title(local.get("title"), remote.get("title"))
                       or _contained_with_its_length(local, remote))]
    return len(renamed) <= 1 and all(_fits(local, remote) for local, remote in renamed)


def _in_order(targets: list[int]) -> int:
    """How many pairs keep the release's order: the longest increasing run of positions."""
    tails: list[int] = []
    for target in targets:
        index = bisect_left(tails, target)
        tails[index:index + 1] = [target]
    return len(tails)


def pair_tracks(local_tracks: list[dict[str, object]], release: dict[str, object]) -> dict[str, object]:
    """``local_tracks`` in disc and track order against ``release`` (its ``media``). The pairing
    lists every pair: the local and release places, the local length minus the release's in
    seconds (``length_delta_s``, summed over a joined track; None when a length is unknown) and
    ``joined``: "merged" where the release joins songs the local side holds as files of their own,
    "split" where one file holds several release tracks, else False. ``missing`` lists the
    release tracks no file holds; one a file left at its slot holds unconfirmed names that file
    (``disc_number``, ``track_number``), and ``unconfirmed`` lists such files. ``cause``: why a
    reordered album differs (``_order_cause``), or "titles_on_wrong_files" for one in order (``_titles_crossed``)."""
    remote = _flat_remote(release)
    whole = whole_performance(local_tracks) | whole_performance(remote, *(
        source.get(key) for source in (release, *(release.get("media") or ())) if isinstance(source, dict)
        for key in ("title", "disambiguation")))

    def same_take(index: int, other: int) -> bool:
        """A version (live, demo, instrumental) one title alone names may only have been left out of the other: the
        songs pair unless their lengths disagree or, for an instrumental, the release holds the other take too."""
        local, listed = local_tracks[index], remote[other]
        either_take = may_pair(local, listed)
        if either_take and not one_sided_performance(local, listed, whole):
            return True
        difference = _difference(local, listed)
        return (difference is None or abs(difference) <= max(
            _LENGTH_TOLERANCE_SECONDS, _TITLED_LENGTH_SHARE * float(listed["length"]) / 1000)) \
            and (either_take or not holds_other_take(remote, listed))

    works = work_titles(track.get("title") for track in remote) | work_titles(
        track.get("title") for track in local_tracks)
    titled = {index: [other for other in range(len(remote))
                      if same_track_title(track.get("title"), remote[other].get("title"), works)
                      and same_take(index, other)]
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

    untagged = untagged_disc(track.get("disc_number") for track in local_tracks)
    pairs: dict[int, int] = {}
    taken: set[int] = set()
    # A title pair holds only where the lengths agree too (or one is unknown); a title that
    # agrees with a song of another length is a misnamed file, paired by its length below.
    misnamed: set[int] = set()
    splits = _joined_pairs(local_tracks, remote, pairs, taken, titled)
    covered = {other for run in splits.values() for other in run[1:]}
    # A file titled exactly like a release track claims it first: "Starfield" before "Starfield
    # (Instrumental)" listed ahead of it at a shared place (matcher 12).
    exactly_titled = sorted(titled.items(), key=lambda item: not any(
        fold(local_tracks[item[0]].get("title")) == fold(remote[other].get("title")) for other in item[1]))
    for index, others in exactly_titled:
        if index in pairs:
            continue
        agreeing = [other for other in others if other not in taken and length_agrees(index, other)]
        if agreeing:
            # The same title, brackets and all, before a version in brackets ("Glass Harbour" before
            # "Glass Harbour (12" Version)"); then the copy at the file's own disc and number (a song
            # a release repeats on another disc); then the closest length and place.
            exact = fold(local_tracks[index].get("title"))
            place = (local_disc_number(local_tracks[index].get("disc_number"), untagged),
                     int(local_tracks[index].get("track_number") or 0))
            best = min(agreeing, key=lambda other: (
                fold(remote[other].get("title")) != exact,
                (remote[other]["release_disc"], remote[other]["release_position"]) != place,
                gap(index, other), abs(other - index)))
            pairs[index] = best
            taken.add(best)
        elif others:
            misnamed.add(index)
    # A title nearly another's ("Sledge", "The Sledge") pairs with the release leftover it names
    # best, when that one names it best too; where the lengths agree, as for a title pair.
    near = {index: {other: near_title(local_tracks[index].get("title"), remote[other].get("title"))
                    for other in range(len(remote)) if other not in taken and length_agrees(index, other)
                    and same_take(index, other)}
            for index in range(len(local_tracks)) if index not in pairs and index not in misnamed}
    for index, scores in near.items():
        best = max(scores.values(), default=0)
        others = [other for other, score in scores.items() if score == best]
        if best and len(others) == 1 and [rival for rival, rival_scores in near.items()
                                          if rival_scores.get(others[0], 0) >= best] == [index]:
            pairs[index] = others[0]
    taken = set(pairs.values()) | covered
    # A file titled like one free release track whose length it misses pairs with it all the same (a name
    # beats a length: another transfer, a split point shifted), where its length fits no other free track
    # (else the name is on the wrong file), the gap stays within 30 s or 30 % and the pair keeps the order.
    # A joined release track ("… / Hidden Song") has its own length rule (_joined_pairs).
    for index in sorted(misnamed - set(pairs)):
        own = [other for other in titled[index] if other not in taken]
        if len(own) != 1 or _JOINED.search(str(remote[own[0]].get("title") or "")) or any(
                _fits(local_tracks[index], remote[other], offset) for other in range(len(remote)) if other not in taken):
            continue
        length = float(remote[own[0]].get("length") or 0) / 1000
        if gap(index, own[0]) <= max(_TITLED_OFF_SECONDS, _TITLED_OFF_SHARE * length) \
                and all(pairs[other] < own[0] for other in pairs if other < index) \
                and all(pairs[other] > own[0] for other in pairs if other > index):
            pairs[index] = own[0]
            taken.add(own[0])
            misnamed.discard(index)
    # The tracks still left pair in order, each within 3 s (or by a similar title where the release
    # has no length): the most such pairs. A title naming a part or version of another release
    # song is that song, never the one its length happens to fit.
    left = [index for index in range(len(local_tracks)) if index not in pairs]
    free = [other for other in range(len(remote)) if other not in taken]
    named = {other for others in titled.values() for other in others}
    versions = {index: {other for other in range(len(remote)) if index not in misnamed and loosely_same_song(
        local_tracks[index].get("title"), remote[other].get("title"))} for index in left}

    def leftover_fits(index: int, other: int) -> bool:
        if versions[index] - {other} or not same_take(index, other):
            return False
        if _difference(local_tracks[index], remote[other]) is None:
            return title_share(local_tracks[index].get("title"), remote[other].get("title")) >= _LOOSE_TITLE_SHARE
        # Names crossed between files (a misnamed file whose length fits a track another file names) pair
        # by length; any other title that contradicts the release's never pairs by length alone.
        return _fits(local_tracks[index], remote[other], offset) and (
            index in misnamed and other in named
            or not _titles_contradict(local_tracks[index].get("title"), remote[other].get("title"), works))

    for index, other in _in_order_pairs(left, free, {(index, other) for index in left for other in free
                                                     if leftover_fits(index, other)}):
        pairs[index] = other
    # Every title the release's at its own place, some said twice ("Glass Harbour" at 2 and 8) and another
    # transfer's lengths: the places say which is which, where the lengths would leave songs over.
    over = [index for index in range(len(local_tracks)) if index not in pairs]
    if over and len(local_tracks) == len(remote) and all(len(titled[index]) > 1 for index in over) and not splits and all(
            index in titled[index] and gap(index, index) <= max(
                _TITLED_OFF_SECONDS, _TITLED_OFF_SHARE * float(remote[index].get("length") or 0) / 1000)
            for index in range(len(local_tracks))):
        pairs, misnamed = {index: index for index in range(len(local_tracks))}, set()
    # Every title the release's at its own place and no length more than 30 s off: a file is the song at its place,
    # though its length fits another song better and would leave one over. Not where two songs' lengths are exchanged:
    # their names are on the wrong files.
    if over and len(local_tracks) == len(remote) and all(
            index in titled[index] and gap(index, index) <= _TITLED_OFF_SECONDS for index in range(len(remote))):
        far = [index for index in range(len(remote)) if gap(index, index) >= _EXCHANGED_SECONDS]
        if not any(_fits(local_tracks[one], remote[two], offset) and _fits(local_tracks[two], remote[one], offset)
                   for one in far for two in far if one < two):
            pairs, misnamed, over = {index: index for index in range(len(remote))}, set(), []
            splits, covered = {}, set()
    # Where most titles are not the release's (a translation, the album's own name on every file), lengths in place
    # that prove the release (matcher 18) say which track each file left is. One odd title among the release's own
    # names stays unpaired.
    if over and not splits and lengths_prove(local_tracks, remote) \
            and all(index == other for index, other in pairs.items()) \
            and 2 * len({fold(local_tracks[index].get("title")) for index in range(len(remote))
                         if index in titled[index]}) < len(remote) \
            and all(same_take(index, index) for index in over):
        pairs.update((index, index) for index in over)
        misnamed -= set(over)
    taken = set(pairs.values()) | covered
    # Order is judged by the release positions the files pair with, in the files' own order: a
    # gap (a release track no file holds), an extra file or one disc of a larger release is no
    # reorder. A file left where a release track is left too (same slot) is that track,
    # unconfirmed; files left on both sides in other numbers, or beside a moved pair, are unclear.
    order = _judged_order(local_tracks, remote, pairs, untagged)
    ends = {index: (splits[index][-1] if index in splits else other) for index, other in pairs.items()}
    slots = _slots(order, pairs, ends, taken, len(remote)) if order is not None else None
    leftover_both = (any(index not in pairs for index in range(len(local_tracks))) and len(taken) < len(remote)
                     or any(index not in pairs for index in misnamed))
    aligned = _in_order([pairs[index] for index in sorted(pairs)])
    # The local tracks left without a release track (LOCAL EXTRAS, or unconfirmed at their slot).
    unpaired = [index for index in range(len(local_tracks)) if index not in pairs]
    if order is None:
        # A reorder is proven only where each file fits its one release track: another of the same title
        # whose length fits the file as well (two recordings seconds apart) leaves the order unclear.
        rivalled = any(rival != other and fold(remote[rival].get("title")) == fold(remote[other].get("title"))
                       and _fits(local_tracks[index], remote[rival]) for index, other in pairs.items()
                       for rival in range(len(remote)))
        quality = "ambiguous" if leftover_both or rivalled else "reordered"
    else:
        # Half the files pair, or they open with the whole release, more songs after it (matcher 18).
        opening = 2 <= len(pairs) == len(remote) and all(index == other for index, other in pairs.items())
        quality = "order_exact" if slots is not None and (opening or 2 * len(pairs) >= len(local_tracks)) \
            else "ambiguous"
    sharing = {other: [index for index in sorted(pairs) if pairs[index] == other] for other in set(pairs.values())}

    def delta(index: int, other: int) -> float | None:
        seconds = [float(local_tracks[shared].get("duration_seconds") or 0) for shared in sharing[other]]
        lengths = [float(remote[part].get("length") or 0) / 1000 for part in splits.get(index, [other])]
        return round(sum(seconds) - sum(lengths), 1) if all(seconds) and all(lengths) else None

    def joined(index: int, other: int) -> str | bool:
        if index in splits:
            return "split"
        # A release track joining parts ("Andante / Long Road") whose file names only some of them; a file naming
        # every part, joined its own way ("Andante&Long Road"), is that one track (matcher 12).
        hidden = _JOINED.search(str(remote[other].get("title") or "")) \
            and not _JOINED.search(str(local_tracks[index].get("title") or "")) \
            and _letters_only(local_tracks[index].get("title")) != _letters_only(remote[other].get("title"))
        return "merged" if len(sharing[other]) > 1 or hidden else False

    pairing = [{"disc_number": local_disc_number(local_tracks[index].get("disc_number"), untagged),
                "track_number": int(local_tracks[index].get("track_number") or 0),
                "release_disc": remote[other]["release_disc"], "release_position": remote[other]["release_position"],
                "length_delta_s": delta(index, other), "joined": joined(index, other),
                # The file itself: untagged files can share a place (matcher 12).
                **({"local_track_id": local_tracks[index]["id"]} if local_tracks[index].get("id") is not None else {})}
               for index, other in sorted(pairs.items())]
    at_slot = {other: index for index, other in (slots or {}).items()}
    missing = [{"release_disc": track["release_disc"], "release_position": track["release_position"],
                **({"disc_number": local_disc_number(local_tracks[at_slot[other]].get("disc_number"), untagged),
                    "track_number": int(local_tracks[at_slot[other]].get("track_number") or 0),
                    **({"local_track_id": local_tracks[at_slot[other]]["id"]}
                       if local_tracks[at_slot[other]].get("id") is not None else {})}
                   if other in at_slot and quality == "order_exact" else {})}
               for other, track in enumerate(remote) if other not in taken]
    cause = _order_cause(local_tracks, remote, pairs) if quality == "reordered" else None
    if quality == "order_exact" and _titles_crossed(pairs, titled, lambda index, other: _fits(
            local_tracks[index], remote[other], offset)):
        cause = "titles_on_wrong_files"
    return {"quality": quality, "aligned": aligned, "unpaired": unpaired, "pairing": pairing, "missing": missing,
            "unconfirmed": sorted(slots) if slots and quality == "order_exact" else [], "cause": cause}


def pair_copies(album: dict[str, object], pairing: list[dict[str, object]] | None) -> None:
    """Each folded copy takes its song's release track in the pairing, at the copy's own place (an untagged
    copy beside a tagged disc is at disc 0), so the pairing names every copy's file: a place two files share
    is never one file's move."""
    if not pairing or not album.get("copies"):
        return
    # By the song's file, else (a caller without ids) by its place, where an untagged disc is disc 1.
    found = {item.get("local_track_id") or (int(item["disc_number"] or 1), int(item["track_number"])): item
             for item in pairing}
    untagged = untagged_disc(track.get("disc_number") for track in [*album["tracks"], *(copy for copy, _song in album["copies"])])
    for copy, song in album["copies"]:
        paired = found.get(song.get("id") or (int(song.get("disc_number") or 1), int(song.get("track_number") or 0)))
        if paired:
            delta = paired.get("length_delta_s")
            if delta is not None:
                delta = round(delta + float(copy.get("duration_seconds") or 0) - float(song.get("duration_seconds") or 0), 1)
            pairing.append({**paired, "length_delta_s": delta, "track_number": int(copy.get("track_number") or 0),
                            "disc_number": local_disc_number(copy.get("disc_number"), untagged),
                            **({"local_track_id": copy["id"]} if copy.get("id") is not None else {})})


# Known lengths refuse a release from this many songs; this share of the songs at one speed is
# another transfer of it, each within this share of that speed.
_REFUSING_SONGS = 3
_ONE_SPEED_SHARE = 0.8
_ONE_SPEED_AGREEMENT = 0.015
# One file of a whole release, or long works joining its tracks, are compared by their sums, never song by song.
# A release whose tracks differ already is no match.
_NOT_BY_SONG_LENGTHS = frozenset({"whole_release_in_one_file", RELEASE_IN_SEVERAL_FILES, "long_works_in_place",
                                  "tracks_differ"})

_TRACKLIST_EVIDENCE = frozenset({"track_list", "durations", "superset", "incomplete", "renamed_track", "lengths_proven"})


def release_signals(album: dict[str, object], remote: dict[str, object]) -> set[str]:
    """``album_signals`` for deciding on a release: one whose lengths refuse it (``refusing_lengths``) shows no
    tracklist evidence, "tracks_differ" and "lengths_refused" instead, the latter also with its counts
    ("lengths_refused:8/12": the songs fitting no track of those with a known length). An instrumental release of a
    vocal album, or the other way round, shows none either, whatever its titles and lengths."""
    signals = album_signals(album, remote)
    if mostly_other_recordings(marked_files(album.get("tracks") or [], album.get("title")), remote.get("tracks") or []):
        return (signals - _TRACKLIST_EVIDENCE - _NOT_BY_SONG_LENGTHS - {"album_version"}) | {"tracks_differ"}
    refused = None if signals & _NOT_BY_SONG_LENGTHS else refusing_lengths(
        album.get("tracks") or [], remote.get("tracks") or [])
    if refused is None:
        return signals
    return (signals - _TRACKLIST_EVIDENCE) \
        | {"tracks_differ", "lengths_refused", "lengths_refused:{}/{}".format(*refused)}


def refusing_lengths(local_tracks: list[dict[str, object]],
                     remote_tracks: list[dict[str, object]]) -> tuple[int, int] | None:
    """The songs fitting no track of the release and those whose length is known on both sides, where the
    first are more than half; else None. A song fits none when it is neither paired with one (``pair_tracks``)
    nor as long as one left over. Unknown lengths count neither way, and songs off by one common speed are the
    release's."""
    timed = [track for track in remote_tracks if isinstance(track, dict) and track.get("length") and not is_filler(track)]
    seconds = [float(track.get("duration_seconds") or 0) for track in local_tracks]
    known = min(sum(map(bool, seconds)), len(timed))
    if known < _REFUSING_SONGS or 2 * _as_long(seconds, timed) >= known:
        return None
    songs = [track for disc in local_discs(local_tracks) for track in disc]
    remote = [{**track, "position": place} for place, track in enumerate(
        (track for track in remote_tracks if isinstance(track, dict) and not is_filler(track)), 1)]
    if len(local_tracks) == len(remote) and 2 * _as_long(seconds, timed, titled=True) < known:
        # Even paired by title, song for song, these lengths are too far apart: no title need be compared.
        return None if _one_speed(songs, remote) else (known - _as_long(seconds, timed), known)
    paired = pair_tracks(songs, {"media": [{"position": 1, "tracks": remote}]})
    left = [index for index in paired["unpaired"] if songs[index].get("duration_seconds")]
    free = [remote[track["release_position"] - 1] for track in paired["missing"]]
    free = [track for track in free if track.get("length")]
    both = min(len(left), len(free))
    known = sum(pair["length_delta_s"] is not None for pair in paired["pairing"]) + both
    if known < _REFUSING_SONGS:
        return None
    unfit = both - _as_long([float(songs[index]["duration_seconds"]) for index in left], free)
    return (unfit, known) if 2 * unfit > known and not _one_speed(songs, remote) else None


def _as_long(seconds: list[float], tracks: list[dict[str, object]], *, titled: bool = False) -> int:
    """The most files and release tracks, one to one, whose lengths agree; ``titled``: as far apart as a pair
    of the same title may be."""
    files, lengths = sorted(filter(None, seconds)), sorted(float(track["length"]) / 1000 for track in tracks)
    file = track = agreeing = 0
    while file < len(files) and track < len(lengths):
        apart = max(_TITLED_OFF_SECONDS, _TITLED_OFF_SHARE * lengths[track]) if titled else _LENGTH_TOLERANCE_SECONDS
        if abs(files[file] - lengths[track]) <= apart:
            agreeing, file, track = agreeing + 1, file + 1, track + 1
        elif files[file] < lengths[track]:
            file += 1
        else:
            track += 1
    return agreeing


def _one_speed(songs: list[dict[str, object]], remote: list[dict[str, object]]) -> bool:
    """Whether most of the songs last one common ratio of their release track: the one titled alike, the one at
    their own place before any other."""
    ratios = []
    for place, song in enumerate(songs):
        own = remote[place:place + 1]
        track = next((track for track in own + remote if same_track_title(song.get("title"), track.get("title"))),
                     own[0] if own else {})
        if song.get("duration_seconds") and track.get("length"):
            ratios.append(float(song["duration_seconds"]) * 1000 / float(track["length"]))
    middle = sorted(ratios)[len(ratios) // 2] if ratios else 1
    return len(ratios) >= _REFUSING_SONGS and sum(
        abs(ratio / middle - 1) <= _ONE_SPEED_AGREEMENT for ratio in ratios) >= _ONE_SPEED_SHARE * len(ratios)


def _keeps_order(order: list[int], pairs: dict[int, int]) -> bool:
    targets = [pairs[index] for index in order if index in pairs]
    return all(first <= second for first, second in zip(targets, targets[1:]))


def _judged_order(local_tracks: list[dict[str, object]], remote: list[dict[str, object]],
                  pairs: dict[int, int], untagged: int) -> list[int] | None:
    """The local tracks in the order whose pairs keep the release's, or None. An untagged disc
    beside a tagged one (disc 0) whose every pair is at its own position of one release disc no
    tagged disc names is that disc (its disc tag is missing), wherever its files sort."""
    order = list(range(len(local_tracks)))
    if _keeps_order(order, pairs):
        return order
    if untagged:
        return None
    discs = [local_disc_number(track.get("disc_number"), 0) for track in local_tracks]
    bare = [index for index in order if discs[index] == 0 and index in pairs]
    release_discs = {remote[pairs[index]]["release_disc"] for index in bare}
    if len(release_discs) != 1 or release_discs & set(discs) or any(
            remote[pairs[index]]["release_position"] != int(local_tracks[index].get("track_number") or 0)
            for index in bare):
        return None
    (disc,) = release_discs
    order.sort(key=lambda index: (discs[index] or disc, index))
    return order if _keeps_order(order, pairs) else None


def _slots(order: list[int], pairs: dict[int, int], ends: dict[int, int], taken: set[int],
           remote_count: int) -> dict[int, int] | None:
    """Between two pairs in ``order`` (``ends``: the last release track each pair holds), the files
    left matched one to one with the release tracks left, where both sides leave as many. None
    where a gap leaves files on both sides in other numbers."""
    slots: dict[int, int] = {}
    previous, waiting = -1, []

    def close(upto: int) -> bool:
        free = [other for other in range(previous + 1, upto) if other not in taken]
        if waiting and free:
            if len(waiting) != len(free):
                return False
            slots.update(zip(waiting, free))
        return True

    for index in order:
        if index not in pairs:
            waiting.append(index)
            continue
        if not close(pairs[index]):
            return None
        previous, waiting = max(previous, ends[index]), []
    return slots if close(remote_count) else None


def file_runs(pairing: list[dict[str, object]], missing: list[object], unpaired: list[object],
              media: Mapping[int, int]) -> list[dict[str, object]]:
    """Which file holds which release tracks, where two or more files each hold two or more and together the whole
    release (``media``: its track count per disc): ``{local_track_id, release_disc, release_position, count}`` in the
    release's order. Empty for any other album, and where a file runs over from one disc to the next."""
    entries = sorted(pairing, key=lambda entry: (entry["release_disc"], entry["release_position"]))
    if len(entries) < 2 or missing or unpaired or any(
            entry["joined"] != "split" or entry.get("local_track_id") is None for entry in entries):
        return []
    starts = {(entry["release_disc"], entry["release_position"]) for entry in entries}
    if len(starts) < len(entries) or any(count and (disc, 1) not in starts for disc, count in media.items()):
        return []
    runs = []
    for entry, after in zip(entries, [*entries[1:], None]):
        disc, first = entry["release_disc"], entry["release_position"]
        end = after["release_position"] if after and after["release_disc"] == disc else media[disc] + 1
        runs.append({"local_track_id": entry["local_track_id"], "release_disc": disc, "release_position": first,
                     "count": end - first})
    return runs if all(run["count"] >= 2 for run in runs) else []


# Two songs' audio exchanged: each file misses its own title's track by at least this many seconds.
_EXCHANGED_SECONDS = 15


def exchanged_songs(local_tracks: list[dict[str, object]], release: dict[str, object],
                    editions: Iterable[dict[str, object]] = ()) -> dict[str, object] | None:
    """The pairing (``pair_tracks``) of an album two of whose files hold each other's song: "Low Fern" is as long as
    the release's "Paper Heron" and the other way round. None unless that is certain: as many files as tracks; every
    other file agrees with the track at its place in title and length (3 s); each of the two is titled as its own
    place, fits the other's track within 3 s and misses its own by ``_EXCHANGED_SECONDS`` or more; and every edition
    of the group listing these songs with known lengths (``editions``) says the same. The pair crosses:
    "reordered", for ``cause`` "songs_exchanged"."""
    crossed = _crossed_places(local_tracks, _flat_remote(release))
    if not crossed:
        return None
    for edition in editions:
        listed = _flat_remote(edition)
        if any(_fits(local_tracks[index], track) and fold(local_tracks[index].get("title")) == fold(track.get("title"))
               for index in crossed for track in listed):
            return None
        if len(listed) == len(local_tracks) and all(track.get("length") for track in listed) \
                and all(same_track_title(track.get("title"), other.get("title")) for track, other in zip(local_tracks, listed)) \
                and _crossed_places(local_tracks, listed) != crossed:
            return None
    first, second = crossed
    held = list(local_tracks)
    held[first] = {**held[first], "title": local_tracks[second].get("title")}
    held[second] = {**held[second], "title": local_tracks[first].get("title")}
    paired = pair_tracks(held, release)
    return {**paired, "cause": "songs_exchanged"} if paired["quality"] == "reordered" and not paired["unpaired"] else None


def _crossed_places(local_tracks: list[dict[str, object]], remote: list[dict[str, object]]) -> tuple[int, int] | None:
    if len(local_tracks) != len(remote) or len(remote) < 3:
        return None
    if not all(same_track_title(local.get("title"), track.get("title")) for local, track in zip(local_tracks, remote)):
        return None
    apart = [index for index in range(len(remote)) if not _fits(local_tracks[index], remote[index])]
    if len(apart) != 2:
        return None
    first, second = apart
    if fold(local_tracks[first].get("title")) == fold(local_tracks[second].get("title")) or any(
            fold(local_tracks[index].get("title")) != fold(remote[index].get("title")) for index in apart):
        return None
    if not (_fits(local_tracks[first], remote[second]) and _fits(local_tracks[second], remote[first])):
        return None
    gaps = [_difference(local_tracks[index], remote[index]) for index in apart]
    return (first, second) if all(gap is not None and abs(gap) >= _EXCHANGED_SECONDS for gap in gaps) else None


# More files or discs than this at one number are no second run of an album's discs.
_MOST_RUNS = 4


def on_release_discs(local_tracks: list[dict[str, object]], release: dict[str, object]) -> list[dict[str, object]] | None:
    """An album without any disc tag whose numbers start again (1 to 16, then 1 to 8), each file on the release's disc
    that lists it: at its own number, by title and length or by a length within 3 s. None unless every file has one such
    place, one way alone, on at least two discs, and at least half of each disc's files have its titles: at most half
    of a disc is placed by length only."""
    media = {int(medium.get("position") or 1): {int(track.get("position") or 0): track for track in medium.get("tracks") or []}
             for medium in release.get("media") or []}
    numbers: dict[int, list[int]] = {}
    for index, track in enumerate(local_tracks):
        numbers.setdefault(int(track.get("track_number") or 0), []).append(index)
    if not 2 <= len(media) <= _MOST_RUNS or any(track.get("disc_number") for track in local_tracks) \
            or 0 in numbers or not any(len(held) > 1 for held in numbers.values()):
        return None

    def cost(index: int, disc: int, number: int) -> tuple[int, float] | None:
        """How well the file is the disc's track of its number (its title first, then its length), or None."""
        local, listed = local_tracks[index], media[disc].get(number)
        if listed is None or not may_pair(local, listed) or not _fits(local, listed) and not (
                same_track_title(local.get("title"), listed.get("title")) and track_length_agrees(local, listed)):
            return None
        return (not same_track_title(local.get("title"), listed.get("title")), abs(_difference(local, listed) or 0))

    placed: dict[int, int] = {}
    for number, held in numbers.items():
        if len(held) > len(media):
            return None
        ways = []
        for discs in permutations(media, len(held)):
            costs = [cost(index, disc, number) for index, disc in zip(held, discs)]
            if None not in costs:
                ways.append((sum(renamed for renamed, _gap in costs), round(sum(gap for _renamed, gap in costs), 3), discs))
        ways.sort()
        if not ways or len(ways) > 1 and ways[0][:2] == ways[1][:2]:
            return None
        placed.update(zip(held, ways[0][2]))
    discs = sorted(set(placed.values()))
    runs = [[index for index, disc in placed.items() if disc == one] for one in discs]
    if len(runs) < 2 or any(2 * sum(same_track_title(local_tracks[index].get("title"), media[placed[index]][
            int(local_tracks[index]["track_number"])].get("title")) for index in run) < len(run) for run in runs):
        return None
    return sorted(({**track, "disc_number": placed[index]} for index, track in enumerate(local_tracks)),
                  key=lambda track: (track["disc_number"], int(track["track_number"])))


def _titles_crossed(pairs: dict[int, int], titled: dict[int, list[int]], fits: Callable[[int, int], bool]) -> bool:
    """Whether two or more files of an album in order hold each other's titles: each one's length fits the release
    track it pairs with and none its title names, and that title is the track another such file pairs with. The
    lengths say which recording is where; the titles wait for approval."""
    named = {index: titled[index] for index, other in pairs.items() if titled[index] and other not in titled[index]
             and fits(index, other) and not any(fits(index, rival) for rival in titled[index])}
    held = {pairs[index] for index in named}
    return sum(any(other in held for other in others) for others in named.values()) >= 2


def _order_cause(local_tracks: list[dict[str, object]], remote: list[dict[str, object]],
                 pairs: dict[int, int]) -> str | None:
    """Why a reordered album's files differ, where it is not simply another order:
    ``alphabetical_order`` (files numbered by title), or ``titles_on_wrong_files`` (each moved
    file's audio fits the release track at its own place, within 3 s and closer than the track
    its title names: the title tags are crossed, the files are in order)."""
    titles = [str(track.get("title") or "").casefold() for track in local_tracks]
    paired_titles = [str(remote[other].get("title") or "").casefold() for other in sorted(set(pairs.values()))]
    if len(titles) >= 4 and titles == sorted(titles) and paired_titles != sorted(paired_titles):
        return "alphabetical_order"
    moved = [index for index, other in pairs.items() if other != index]
    if moved and len(local_tracks) == len(remote) and all(
            _fits(local_tracks[index], remote[index]) and abs(_difference(local_tracks[index], remote[index]))
            < abs(_difference(local_tracks[index], remote[pairs[index]]) or 0) for index in moved):
        return "titles_on_wrong_files"
    return None


def _joined_pairs(local_tracks: list[dict[str, object]], remote: list[dict[str, object]],
                  pairs: dict[int, int], taken: set[int], titled: dict[int, list[int]]) -> dict[int, list[int]]:
    """Songs one side joins in one track ("Quiet Harbour / Hidden Song") and the other holds as
    one file each, in order, their lengths adding up (within 3 s or 3 %): every such file pairs
    with the joined release track; a joined local file pairs with the first of its release
    tracks and covers the rest (returned: each such file's run of release tracks). A shorter file
    named like a joined release track's first song (a hidden track after a silence) pairs with it
    too. A file with a same-titled release track of its own (``titled``) keeps it."""
    def adds_up(seconds: float, length: float) -> bool:
        return not seconds or not length or lengths_agree(seconds, length)

    splits: dict[int, list[int]] = {}
    # A suite's parts against the one track naming it, either way (matcher 12).
    merged, split = joined_suites(local_tracks, remote)
    if not merged and not split:
        split = list(enumerate(release_runs(local_tracks, remote)))
    for run, other in merged:
        if other not in taken and not any(index in pairs for index in run):
            pairs.update({index: other for index in run})
            taken.add(other)
    for index, run in split:
        if index not in pairs and not any(other in taken for other in run):
            pairs[index] = run.start
            taken.update(run)
            splits[index] = list(run)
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
                splits[index] = list(run)
                break
    return splits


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


def track_order_proposals(pairing: list[dict[str, object]], *, one_disc: bool, in_order: bool = False,
                          extras: Iterable[tuple[int, int]] = (),
                          disc_counts: Mapping[int, int] | None = None) -> list[dict[str, object]]:
    """The changes that put a reordered album's files in its edition's order, at their local
    places: each moved track's new number and, where the album spans discs, its new disc. One
    disc of a larger release (``one_disc``) is reordered within that disc. An untagged disc
    beside a tagged one is its own disc, so which release disc it stands for is not certain:
    such an album moves no disc. Files that share a place (two tagged disc 1, track 3) cannot be
    told apart by it, so such an album proposes nothing. An album already in order
    (``in_order``) proposes only the disc of an untagged disc beside a tagged one whose every pair
    is on one release disc, each tagged disc being its own: its disc tag is missing.

    A paired track takes its edition number even where the album lacks
    tracks before it (the gaps stay). ``extras``, the album's own tracks the edition lacks, keep
    their order after the whole edition (``disc_counts``: its track count per release disc) on
    the release disc their local disc stands for, each row marked ``extra``. Extras on a disc
    holding tracks of two release discs have no certain place: such an album proposes nothing."""
    places = [(int(item["disc_number"]), int(item["track_number"])) for item in pairing]
    extras = sorted({(int(disc), int(number)) for disc, number in extras} - set(places))
    if len(set(places)) != len(places):
        return []
    if in_order:
        bare = [item for item in pairing if int(item["disc_number"]) == 0]
        discs = {int(item["release_disc"]) for item in bare}
        if one_disc or len(discs) != 1 or any(int(item["release_disc"]) != int(item["disc_number"])
                                              for item in pairing if int(item["disc_number"])):
            return []
        return [{"field": "disc_number", "disc_number": 0, "track_number": int(item["track_number"]),
                 "current_value": "0", "proposed_value": str(item["release_disc"]), "extra": False} for item in bare]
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
