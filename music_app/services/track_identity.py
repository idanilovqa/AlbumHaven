"""Which MusicBrainz recording a local track is, and what its works say about the album (Delivery 5).

Pure rules over loaded rows. An album's release decision (Delivery 2) already pairs its files with the
release's tracks; a track takes the recording at its place only where its title or its length agrees too.
Position alone, a title alone or the first search result never decide.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence

from music_app.services.musicbrainz_evidence import fold
from music_app.services.musicbrainz_track_order import same_track_title, track_length_agrees
from music_app.services.track_transliteration import _release_places, needs_transliteration
from music_app.services.tracklist_sections import local_disc_number, untagged_disc

TRACK_IDENTITY_VERSION = 1

# A track titled as the release's may differ from it by a few seconds; further off it is another edit or performance,
# however long the song (owner rule, 2026-12-23: a few seconds, never thirty).
_TITLED_GAP_SECONDS = 15

# MusicBrainz said nothing at all: what is known of a file, a reason included, outlives these.
OUTAGES = frozenset({"provider_unavailable", "mirror_catching_up", "provider_exhausted"})
# Answers that say nothing about the file: an identity already found outlives them.
_NO_ANSWER = OUTAGES | {"album_undecided", "edition_undecided", "position_unclear", "recording_missing", "release_missing"}

# The matcher's signals for files that each hold several of the release's songs.
_SEVERAL_SONGS_A_FILE = frozenset({"whole_release_in_one_file", "release_in_several_files"})

_VERSION = (r"live|demo|remaster(?:ed)?|mono|stereo|mix|remix|edit|version|acoustic|instrumental|alternate|take \d+|"
            r"session|rehearsal|outtake|unplugged|karaoke|a ?cappella|bonus|feat|featuring|ft|radio|single|\d{4}")
_VERSION_BRACKET = re.compile(rf"\s*[\(\[][^\)\]]*\b(?:{_VERSION})\b[^\)\]]*[\)\]]", re.IGNORECASE)
_VERSION_TAIL = re.compile(rf"\s+[-–—]\s+(?=[^-–—]*\b(?:{_VERSION})\b)[^-–—]*$", re.IGNORECASE)
# Titles many unrelated songs share: equal titles prove nothing.
_COMMON_TITLES = frozenset("intro outro interlude untitled prelude prologue epilogue introduction instrumental jam "
                           "skit reprise overture bonus track silence hidden".split()) | {
    "untitled track", "bonus track", "hidden track", "drum solo", "guitar solo", "band introduction", "band intro"}


def song_title_key(title: object) -> str:
    """A song's title without the words naming one version of it ("(Live)", "- 2011 Remaster")."""
    text = str(title or "")
    bare = _VERSION_TAIL.sub("", _VERSION_BRACKET.sub("", text))
    return fold(bare) or fold(text)


def version_words(title: object) -> str:
    """What ``song_title_key`` leaves out: "Live and Let Die (Demo)" is a demo, not a live version."""
    text = str(title or "")
    return " ".join([*_VERSION_BRACKET.findall(text), *_VERSION_TAIL.findall(_VERSION_BRACKET.sub("", text))])


def title_can_infer(title_key: str) -> bool:
    return bool(title_key) and title_key not in _COMMON_TITLES and not title_key.replace(" ", "").isdigit()


def english_work_title(title: object, languages: object, aliases: object) -> str | None:
    """MusicBrainz's English name for a work sung or titled in another language; its primary one first."""
    if "eng" in (languages or []):
        return None
    names = [alias for alias in aliases or [] if isinstance(alias, Mapping)
             and str(alias.get("locale") or "").split("_")[0] == "en" and str(alias.get("name") or "").strip()
             and not alias.get("ended")]
    names.sort(key=lambda alias: not alias.get("primary"))
    name = " ".join(str(names[0]["name"]).split()) if names else ""
    return name if name and fold(name) != fold(title) else None


def _length_gap(track: Mapping[str, object], remote: Mapping[str, object]) -> float | None:
    seconds, length = float(track.get("duration_seconds") or 0), float(remote.get("length_ms") or 0) / 1000
    return abs(seconds - length) if seconds and length else None


def _title_evidence(track: Mapping[str, object], remote_title: object) -> str | None:
    """Which of the track's titles agrees: the file's own, else the one a correction shows."""
    if same_track_title(track.get("title"), remote_title):
        return "title"
    return "corrected_title" if same_track_title(track.get("shown_title"), remote_title) else None


def _proves(title: str | None, track: Mapping[str, object]) -> bool:
    """A corrected title counts like the file's own, except on the release it was taken from."""
    return title == "title" or title == "corrected_title" and bool(track.get("corrected_elsewhere"))


# Words that join the artists of a credit, in the languages of most tags.
_CREDIT_JOINS = re.compile(r"\b(?:feat|featuring|ft|with|and|vs|versus|x|con|und|et|y|e)\b")


def credit_agrees(local: object, credited: object) -> bool | None:
    """Whether a file's artist names the credited artists, in their order. False only where the two share no
    name at all: a tag that spells, shortens or adds to the credit says nothing (None), as a missing one does."""
    ours, theirs = (_CREDIT_JOINS.sub(" ", fold(value)).split() for value in (local, credited))
    if not ours or not theirs:
        return None
    return True if ours == theirs else None if set(ours) & set(theirs) else False


def _judged(track: Mapping[str, object], remote: Mapping[str, object], place: str,
            other_credits: Iterable[object] = ()) -> dict[str, object]:
    """A file against the release track at its place. ``other_credits``: the artists credited at the release's
    other places."""
    title = _title_evidence(track, remote.get("title"))
    titled = _proves(title, track)
    timed = track_length_agrees(dict(track), {"length": remote.get("length_ms")})
    gap = _length_gap(track, remote)
    credited = credit_agrees(track.get("artist"), remote.get("artist_credit"))
    evidence = [place, *([title] if titled else []), *(["length"] if timed else []), *(["artist"] if credited else [])]
    if not titled and credited is False and any(credit_agrees(track.get("artist"), other) for other in other_credits):
        # The file names the artist of another track of this release, and not this one's: a length alone is no
        # proof against that. A name the release credits nowhere (a composer, another spelling) proves nothing.
        return {"reason": "credit_conflict", "evidence": evidence}
    if not titled and not timed:
        # Named although it proves nothing here: a match another source's correction proved stays (``outlives``).
        return {"reason": "title_conflict", "evidence": [*evidence, *([title] if title else [])]}
    if gap is not None and not timed and gap > _TITLED_GAP_SECONDS:
        return {"reason": "length_conflict", "evidence": evidence}
    return {"recording_mbid": remote["recording_mbid"], "evidence": evidence}


def release_identities(tracks: Sequence[Mapping[str, object]], decision: Mapping[str, object],
                       release_tracks: Iterable[Mapping[str, object]]) -> dict[int, dict[str, object]]:
    """Each track's recording on the album's decided release, by track id, or the reason there is none."""
    remote = {(int(track["medium_position"]), int(track["track_position"])): track for track in release_tracks}
    credits = {track.get("artist_credit") for track in remote.values() if track.get("artist_credit")}
    entries = list(decision.get("track_pairing") or [])
    by_track = {int(entry["local_track_id"]): entry for entry in entries if entry.get("local_track_id") is not None}
    # Files without track tags share a place, which then names neither.
    shared = Counter((int(entry["disc_number"]), int(entry["track_number"])) for entry in entries)
    by_place = {(int(entry["disc_number"]), int(entry["track_number"])): entry for entry in entries}
    by_position = {} if entries else _release_places(list(tracks), {**decision, "pairing": {}})
    untagged = untagged_disc(track.get("disc_number") for track in tracks)
    held = Counter((local_disc_number(track.get("disc_number"), untagged), int(track.get("track_number") or 0))
                   for track in tracks)
    # A file of several songs is no one recording: its songs have theirs (``file_songs``), and once a CUE sheet makes
    # them the album's tracks, each track has.
    if _holds_several_songs_a_file(tracks, decision, remote):
        return {track_id: {**answer, "release_mbid": decision.get("release_mbid")}
                for track_id, answer in unanswered(tracks, "joined_track").items()}
    found = {}
    for track in tracks:
        local = (local_disc_number(track.get("disc_number"), untagged), int(track.get("track_number") or 0))
        entry = by_track.get(int(track["id"]))
        if entry is None and shared[local] == 1 and held[local] == 1 \
                and by_place[local].get("local_track_id") is None:
            entry = by_place[local]
        if entry is not None:
            place, how = (int(entry["release_disc"]), int(entry["release_position"])), "pairing"
        else:
            place, how = by_position.get(local) if held[local] == 1 else None, "position"
        if place is None:
            reason = "not_on_release" if entries and decision.get("match_quality") != "ambiguous" else "position_unclear"
            result = {"reason": reason, "evidence": []}
        elif entry is not None and entry.get("joined"):
            # Several songs in one track, on one side: neither is the other's recording.
            result = {"reason": "joined_track", "evidence": ["pairing"]}
        elif place not in remote:
            result = {"reason": "recording_missing", "evidence": [how]}
        else:
            result = _judged(track, remote[place], how, credits - {remote[place].get("artist_credit")})
        found[int(track["id"])] = {**result, "release_mbid": decision.get("release_mbid"),
                                   "release_disc": place[0] if place else None,
                                   "release_position": place[1] if place else None}
    return found


# Reasons a file's own tags may still settle: its place said nothing, or said something its tags can outweigh.
_TAGS_MAY_SETTLE = frozenset({"album_undecided", "edition_undecided", "position_unclear", "not_on_release",
                              "title_conflict", "length_conflict", "credit_conflict", "recording_missing",
                              "release_missing"})
_AT_PLACE_CONFLICTS = frozenset({"title_conflict", "length_conflict", "credit_conflict"})


def _isrc(value: object) -> str:
    return re.sub(r"[^0-9A-Z]", "", str(value or "").upper())


def tags_may_settle(result: Mapping[str, object] | None) -> bool:
    return bool(result) and not result.get("recording_mbid") and result.get("reason") in _TAGS_MAY_SETTLE


def _seeded(track: Mapping[str, object], title: object, length_ms: object, *, both: bool) -> list[str] | None:
    """The evidence for a recording the file's tag names: its title, its length, or (``both``) the two."""
    titled = _proves(_title_evidence(track, title), track)
    timed = track_length_agrees(dict(track), {"length": length_ms})
    gap = _length_gap(track, {"length_ms": length_ms})
    if (both and not (titled and timed)) or not (titled or timed) or (
            not timed and gap is not None and gap > _TITLED_GAP_SECONDS):
        return None
    return ["embedded_id", *([_title_evidence(track, title)] if titled else []), *(["length"] if timed else [])]


def tagged_identities(tracks: Sequence[Mapping[str, object]], results: Mapping[int, Mapping[str, object]],
                      tags: Mapping[int, Mapping[str, str]],
                      release_tracks: Iterable[Mapping[str, object]]) -> dict[int, dict[str, object]]:
    """The tracks without a recording whose own tags name one on the album's release: an ISRC the recording at the
    track's place has, or an embedded recording id whose track there has the file's title or length. A tag never
    takes a recording away, and one the title and the length both contradict decides nothing."""
    remote = list(release_tracks)
    by_place = {(int(row["medium_position"]), int(row["track_position"])): row for row in remote}
    found = {}
    for track in tracks:
        result, held = results.get(int(track["id"])), tags.get(int(track["id"])) or {}
        if not tags_may_settle(result):
            continue
        place = (result.get("release_disc"), result.get("release_position"))
        at_place, isrc = by_place.get(place), _isrc(held.get("isrc"))
        if at_place and isrc and result["reason"] in _AT_PLACE_CONFLICTS \
                and isrc in {_isrc(value) for value in at_place.get("isrcs") or []}:
            found[int(track["id"])] = {
                # A corrected title named beside a title conflict proved nothing (``_judged``).
                "recording_mbid": at_place["recording_mbid"], "evidence": [
                    *(name for name in result.get("evidence", [])
                      if name != "corrected_title" or result["reason"] == "length_conflict"), "isrc"],
                "release_mbid": result.get("release_mbid"), "release_disc": place[0], "release_position": place[1]}
            continue
        named = str(held.get("musicbrainz_recording_id") or "").strip().lower()
        for row in remote if named else ():
            evidence = _seeded(track, row.get("title"), row.get("length_ms"), both=False) \
                if str(row["recording_mbid"]).lower() == named else None
            if evidence:
                found[int(track["id"])] = {
                    "recording_mbid": row["recording_mbid"], "evidence": evidence,
                    "release_mbid": result.get("release_mbid"), "release_disc": int(row["medium_position"]),
                    "release_position": int(row["track_position"])}
                break
    return found


def seeded_identity(track: Mapping[str, object], recording: Mapping[str, object]) -> dict[str, object] | None:
    """A recording only the file's tag names, on no release of the album: the file's, where its title and its
    length both agree."""
    evidence = _seeded(track, recording.get("title"), recording.get("length_ms"), both=True)
    return None if evidence is None else {
        "recording_mbid": recording["mbid"], "evidence": evidence, "release_mbid": None, "release_disc": None,
        "release_position": None}


def _run_slack(seconds: float) -> float:
    """How far a file may be from the tracks it holds: gaps and rounding."""
    return max(3.0, 0.01 * seconds)


def _holds_several_songs_a_file(tracks: Sequence[object], decision: Mapping[str, object],
                                remote: Sequence[object]) -> bool:
    return bool(_SEVERAL_SONGS_A_FILE & set(decision.get("signals") or [])) and 2 * len(tracks) <= len(remote)


def file_songs(tracks: Sequence[Mapping[str, object]], decision: Mapping[str, object],
               release_tracks: Iterable[Mapping[str, object]]) -> dict[int, list[dict[str, object]]]:
    """The songs inside each file of an album kept as one file, or as a few long files, of its release: by file
    (track id), in order, each with where it starts in the file, its length and its recording.

    THE PLACE TO SWAP: this reads no file. It lays the release's tracks end to end, the files in their own order
    taking the tracks whose lengths add up to theirs (1 %, 3 s at least). When Delivery 2's reader of such files
    names their songs and real starts, return its answer here; everything after this keeps working. A CUE sheet's
    songs are not listed here: they are the album's tracks already."""
    remote = sorted(release_tracks, key=lambda track: (int(track["medium_position"]), int(track["track_position"])))
    if not _holds_several_songs_a_file(tracks, decision, remote):
        return {}
    # An album that is one disc of its release holds that disc's tracks only.
    if decision.get("disc_position"):
        remote = [track for track in remote if int(track["medium_position"]) == int(decision["disc_position"])]
    untagged = untagged_disc(track.get("disc_number") for track in tracks)
    files = sorted(tracks, key=lambda track: (local_disc_number(track.get("disc_number"), untagged),
                                              int(track.get("track_number") or 0), int(track["id"])))
    lengths = [float(track.get("length_ms") or 0) / 1000 for track in remote]
    if not all(lengths) or not all(float(track.get("duration_seconds") or 0) for track in files):
        return {}
    found, taken = {}, 0
    for index, track in enumerate(files):
        seconds, last, run, total = float(track["duration_seconds"]), index == len(files) - 1, [], 0.0
        while taken < len(remote) and (last or total + lengths[taken] <= seconds + _run_slack(total + lengths[taken])):
            song = remote[taken]
            run.append({"ordinal": len(run) + 1, "release_mbid": decision.get("release_mbid"),
                        "release_disc": int(song["medium_position"]), "release_position": int(song["track_position"]),
                        "title": str(song["title"] or ""), "start_seconds": round(total, 3),
                        "seconds": lengths[taken], "recording_mbid": song["recording_mbid"]})
            total += lengths[taken]
            taken += 1
        # One file is its whole release by the matcher's word; of several, each must add up.
        if len(run) < 2 or (len(files) > 1 and abs(seconds - total) > _run_slack(total)):
            return {}
        found[int(track["id"])] = run
    return found if taken == len(remote) else {}


def edition_identities(tracks: Sequence[Mapping[str, object]], releases: Iterable[Mapping[str, object]],
                       ) -> dict[int, dict[str, object]]:
    """An album whose edition is undecided: a track's recording, where every edition listing a track of its
    title and length means the same recording."""
    listed = [(release["id"], medium["position"], track) for release in releases for medium in release["media"]
              for track in medium["tracks"] if track.get("recording_id")]
    found = {}
    for track in tracks:
        agreeing = [(release, disc, remote) for release, disc, remote in listed
                    if track_length_agrees(dict(track), remote)
                    and _proves(_title_evidence(track, remote["title"]), track)]
        recordings = {remote["recording_id"] for _release, _disc, remote in agreeing}
        if len(recordings) == 1:
            release, disc, remote = agreeing[0]
            found[int(track["id"])] = {"recording_mbid": remote["recording_id"],
                                       "release_mbid": release, "evidence": [
                                           "every_edition", _title_evidence(track, remote["title"]), "length"],
                                       "release_disc": disc, "release_position": remote["position"]}
        else:
            found[int(track["id"])] = {"reason": "edition_undecided", "evidence": []}
    return found


def unanswered(tracks: Iterable[Mapping[str, object]], reason: str) -> dict[int, dict[str, object]]:
    return {int(track["id"]): {"reason": reason, "evidence": []} for track in tracks}


def outlives(existing: Mapping[str, object] | None, result: Mapping[str, object], track: Mapping[str, object]) -> bool:
    """Whether a stored identity stays: the owner's always does, and any does while MusicBrainz does not answer. An
    automatic one outlives an answer that says nothing about the file, and new tags on the same file; another length
    is another file, and another artist's track at the place is an answer. One a corrected title proved ends with
    that correction; one the file's own tag named stays while that tag does."""
    if not existing or existing.get("state") != "matched":
        # What is known of a file without a recording is not lost to an outage either.
        return bool(existing and existing.get("state")) and result.get("reason") in OUTAGES \
            and existing.get("reason") not in OUTAGES
    if existing.get("decision_source") == "manual" or result.get("reason") in OUTAGES:
        return True
    if result.get("recording_mbid"):
        return False
    known, seconds = existing.get("matched_seconds"), track.get("duration_seconds")
    if known is not None and seconds is not None and abs(float(known) - float(seconds)) > 1:
        return False
    proof = existing.get("evidence") or []
    if "embedded_id" in proof:
        # The file's own tag named it: what the album's release says changes nothing. ``tag_recording`` is what the
        # file's tag names now, where the file was read again: corrected or removed, the match goes with it.
        named = result.get("tag_recording")
        return named is None or named == str(existing.get("recording_mbid") or "").lower()
    if "corrected_title" in proof and "corrected_title" not in result.get("evidence", ()) and result["reason"] in {
            "title_conflict", "credit_conflict", *(["edition_undecided"] if "every_edition" in proof else [])}:
        return False
    return result["reason"] in _NO_ANSWER or (
        result["reason"] in {"title_conflict", "not_on_release"}
        and str(result.get("release_mbid")) == str(existing.get("release_mbid")))


def _ancestors(work: str, parents: Mapping[str, Sequence[str]]) -> list[str]:
    """A work's larger works, nearest first."""
    found, level = [], [work]
    while level:
        level = [parent for child in level for parent in parents.get(child, ()) if parent not in found and parent != work]
        level = list(dict.fromkeys(level))
        found.extend(level)
    return found


def at_shown_places(tracks: Sequence[Mapping[str, object]],
                    shown: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """The tracks at the disc and number the album shows them at: a correction's (``album_display_rows``), else the
    tags'. A correction names its track, or the place its tags give it."""
    untagged = untagged_disc(track.get("disc_number") for track in tracks)
    moved = {(row.get("track_key") or (int(row["disc_number"] or 0), int(row["track_number"] or 0)), row["field"]):
             int(row["proposed_value"]) for row in shown
             if row["field"] in ("disc_number", "track_number") and str(row["proposed_value"]).isdigit()}
    placed = []
    for track in tracks:
        place = (local_disc_number(track.get("disc_number"), untagged), int(track.get("track_number") or 0))
        disc, number = (moved.get((track.get("track_key"), field)) or moved.get((place, field)) or tag
                        for field, tag in zip(("disc_number", "track_number"), place))
        placed.append({**track, "disc_number": disc, "track_number": number})
    return placed


def _shared_ancestors(works: object, parents: Mapping[str, Sequence[str]]) -> list[str]:
    """The larger works of a track's work, nearest first; of a track of several works (movements run together, a
    medley), the ones every one of them belongs to."""
    lists = [_ancestors(work, parents) for work in ([works] if isinstance(works, str) else works or [])]
    return [work for work in lists[0] if all(work in other for other in lists[1:])] if lists else []


def work_sections(tracks: Sequence[Mapping[str, object]], works: Mapping[int, str | Sequence[str]],
                  parents: Mapping[str, Sequence[str]], titles: Mapping[str, str]) -> dict[int, str]:
    """Each track's section: the nearest larger work it shares with a neighbour on its disc. An album whose
    every track shares one section has none, since the section would only repeat the album."""
    untagged = untagged_disc(track.get("disc_number") for track in tracks)
    discs: dict[int, list[int]] = defaultdict(list)
    for track in sorted(tracks, key=lambda track: (int(track.get("track_number") or 0), int(track["id"]))):
        discs[local_disc_number(track.get("disc_number"), untagged)].append(int(track["id"]))
    found: dict[int, str] = {}
    for ids in discs.values():
        larger = [_shared_ancestors(works.get(track_id), parents) for track_id in ids]
        for index, track_id in enumerate(ids):
            beside = {*(larger[index - 1] if index else ()), *(larger[index + 1] if index + 1 < len(ids) else ())}
            shared = next((work for work in larger[index] if work in beside and titles.get(work)), None)
            if shared:
                found[track_id] = titles[shared]
    return {} if len(found) == len(tracks) and len(set(found.values())) == 1 else found


def translated_title(title: object, work: Mapping[str, object] | None) -> str | None:
    """The English name of the track's work, where the track is titled otherwise."""
    english = (work or {}).get("english_title")
    return str(english) if english and not same_track_title(title, english) else None


def wants_details(work: Mapping[str, object], *, is_parent: bool) -> bool:
    """Whether a work is read on its own without a song page asking: for its English name, or for the larger
    work a parent belongs to. Every other work waits until its song page is opened."""
    languages = set(work.get("languages") or [])
    foreign = bool(languages - {"eng", "zxx", "mul"}) and "eng" not in languages
    return is_parent or foreign or needs_transliteration(work.get("title"))


def tag_proposals(tracks: Sequence[Mapping[str, object]],
                  tags: Mapping[int, Mapping[str, str]]) -> list[dict[str, object]]:
    """The tag changes that write each identified track's recording and work into its file. An id that differs is
    proposed; a composer or lyricist only where the file names none. A track whose place another track shares is
    left out: a change is named by its place. ``chosen`` says the library owner named the recording. Nothing else is
    ever proposed: a rating lives in the database only."""
    untagged = untagged_disc(track["disc_number"] for track in tracks)
    places = [(local_disc_number(track["disc_number"], untagged), int(track["track_number"] or 0)) for track in tracks]
    rows = []
    for track, place in zip(tracks, places):
        held = tags.get(int(track["track_id"]))
        if held is None or not place[1] or places.count(place) > 1:
            continue
        for field, tag in (("recording_id", "musicbrainz_recording_id"), ("work_id", "musicbrainz_work_id"),
                           ("composer", "composer"), ("lyricist", "lyricist")):
            wanted, current = str(track.get(field) or ""), held.get(tag, "").strip()
            if not wanted or current.casefold() == wanted.casefold() or (current and field in ("composer", "lyricist")):
                continue
            rows.append({"field": field, "disc_number": place[0], "track_number": place[1],
                         "current_value": current, "proposed_value": wanted, "chosen": bool(track.get("chosen"))})
    return rows
