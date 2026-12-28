"""What MusicBrainz says of one loose track (Delivery 2, 0761).

A loose track is matched by itself: by its named album and its song there, else by its artist's recording of that
title. The album tag is trusted, also where it is spelled nearly right. A title and a length alone fit many releases,
so the rules are stricter than an album's, where the other songs agree too: the length is known on both sides, the
title agrees, and both name the same version. Only its very title, album and length may name another artist than its
tag, for a person to approve. The track stays a loose track whatever is found
(``album_local_membership.keeps_loose_album``); no album decision is stored for it.

``decide_loose_track`` reads nothing: it is given the artist's recordings of the title, or the editions of the album
the file names. A file without an artist tag named "Artist - Title" gives both by its name (``named_by_its_file``).
A copy of an album's song asks nothing: it is the song its original is matched to (``decide_copy``).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.filename_evidence import is_placeholder, parse_file_name, title_candidates, title_missing
from music_app.services.musicbrainz_correction_kinds import (
    VARIOUS_ARTISTS_MBID,
    classify,
    edit_distance,
    one_tag_change,
    plain_letters,
)
from music_app.services.musicbrainz_evidence import (
    _misspelt_with_its_length,
    name_relation,
    title_agreement,
    version_kinds,
)
from music_app.services.musicbrainz_original_year import album_years
from music_app.services.musicbrainz_track_order import same_track_title

# Seconds a file and a recording may differ: up to the first the match is certain, up to the second it waits for a
# person, beyond it nothing is proposed.
CERTAIN_SECONDS, REVIEW_SECONDS = 3, 15
# ``year``: the first-release year of the album found; ``group``: the release group to read it from where it is not
# known yet; ``credited``: whether every song found is the track's artist's alone.
_NOTHING = {"state": "none", "title": None, "album": None, "year": None, "group": None, "credited": False}


def decide_loose_track(track: Mapping[str, object], *, recordings: Iterable[Mapping[str, object]] = (),
                       editions: Iterable[Mapping[str, object]] = ()) -> dict[str, object]:
    """The ``state`` of one loose track ("certain", "review" or "none") with the ``title`` and the ``album`` to
    write, each None where the tag stays. ``editions``: those of the album the file names, each with its ``tracks``
    (title, length in ms), ``near``, the album's title, where the tag spells it otherwise, its first-release ``year``
    and the artists ``credited`` with it; ``recordings``: the artist's recordings of the title, each with its
    ``length`` and the ``releases`` it is on. The named album decides where it holds the song; a file naming none, or
    one that does not, is its artist's recording."""
    album = str(track.get("album") or "").strip()
    held = _of_its_album(track, editions) if album else None
    if held:
        return held
    fitting = [(apart, recording) for recording in recordings
               if (apart := _fits(track, recording)) is not None]
    if not fitting:
        return dict(_NOTHING)
    certain = [recording for apart, recording in fitting if apart <= CERTAIN_SECONDS]
    chosen = certain or [recording for _apart, recording in fitting]
    if album:
        named = [(recording, group, how) for recording in chosen for group, how in _named_groups(album, recording)]
        chosen = [recording for recording, _group, _how in named] or chosen
        near = bool(named) and all(how != "exact" for _recording, _group, how in named)
        filled = _one_text(group["title"] for _recording, group, _how in named) if certain and near else None
        found = _one_text(group["id"] for _recording, group, _how in named) if filled or not near else None
    else:
        group = _one_album(chosen) or {}
        filled, found = group.get("title"), group.get("id")
    return {"state": "certain" if certain else "review", "title": _one_spelling(track, chosen), "album": filled,
            "year": None, "group": found,
            "credited": all(_credited_alone(track, recording.get("artist_mbids")) for recording in chosen)}


def decide_copy(track: Mapping[str, object]) -> dict[str, object]:
    """A copy as the song its original is matched to, as ``decide_loose_track`` says it: "none" where no original has
    a match. ``originals``: the matched release track of each (``title``, ``artists``, ``certain``), with its ``album``,
    ``year`` and ``group`` and the ``local_album`` holding it. The original on the album the copy names comes first; a
    copy naming none takes the album of its originals where they are of one."""
    originals, album = track.get("originals") or [], str(track.get("album") or "").strip()
    if not originals:
        return dict(_NOTHING)
    how = [_names_album(album, original["album"]) for original in originals] if album else []
    same = [album.casefold() == str(original["local_album"]).strip().casefold() for original in originals]
    named = [original for original, name, held in zip(originals, how, same) if name == "exact" or held] \
        or [original for original, name in zip(originals, how) if name]
    if not album and len({original["group"] for original in originals}) == 1:
        named = originals
    chosen = named or originals
    near = not album or not any(_names_album(album, original["album"]) == "exact" for original in named)
    titles = [original["album"] for original in named if not album or _names_album(album, original["album"])]
    years = {original["year"] for original in named if original["year"]}
    certain = all(original["certain"] and version_kinds(track.get("title")) == version_kinds(original["title"])
                  and (same_track_title(track.get("title"), original["title"])
                       or title_agreement(track.get("title"), original["title"]) == "typo") for original in chosen)
    return {"state": "certain" if certain else "review", "title": _one_spelling(track, chosen),
            "album": _one_text(titles) if near else None, "year": str(years.pop()) if len(years) == 1 else None,
            "group": None, "credited": all(_credited_alone(track, original["artists"]) for original in chosen)}


def _credited_alone(track: Mapping[str, object], artists: Iterable[object] | None) -> bool:
    return bool(track.get("artist_mbid")) and list(artists or ()) == [track["artist_mbid"]]


def _of_its_album(track: Mapping[str, object], editions: Iterable[Mapping[str, object]]) -> dict[str, object] | None:
    """The track as the song of the album it names; None where no edition holds the song. Up to ``REVIEW_SECONDS``
    off it waits for a person, but not on an album only spelled nearly so."""
    certain, waiting = [], []
    for edition in editions:
        held = [(apart, song) for song in edition.get("tracks") or [] if (apart := _fits(track, song)) is not None]
        close = [song for apart, song in held if apart <= CERTAIN_SECONDS]
        if len(close) > 1 or not close and len(held) > 1:
            return dict(_NOTHING)  # Two songs of one edition fit: which one the file is, is not known.
        if close:
            certain.append((edition, close[0]))
        elif held and not edition.get("near"):
            waiting.append((edition, held[0][1]))
    songs = certain or waiting
    if not songs:
        return None
    near = all(edition.get("near") for edition, _song in songs)
    named = _one_text(edition["near"] for edition, _song in songs) if near else None
    years = {edition.get("year") for edition, _song in songs}
    return {"state": "certain" if certain else "review",
            "title": _one_spelling(track, [song for _edition, song in songs]), "album": named,
            "year": next(iter(years)) if len(years) == 1 and (named or not near) else None, "group": None,
            "credited": all(_credited_alone(track, edition.get("credited")) for edition, _song in songs)}


def _named_groups(album: str, recording: Mapping[str, object]) -> list[tuple[Mapping[str, object], str]]:
    """The release groups a recording is on that the album tag names, each with how its title agrees."""
    groups = {str(group["id"]): group for release in recording.get("releases") or []
              for group in [release.get("release_group") or {}] if group.get("id") and group.get("title")}
    return [(group, how) for group in groups.values() if (how := _names_album(album, group["title"]))]


# How far a misspelt artist may be from the name matched, and the letters it takes for that to mean anything.
_ARTIST_EDITS, _ARTIST_LETTERS = 2, 6
_MAX_VALUE = 1024  # As a correction stores it (0939).
_SPELLINGS = frozenset({"case", "spacing", "case_spacing", "punctuation", "accents", "leading_the"})


def tag_changes(track: Mapping[str, object], decision: Mapping[str, object]) -> list[dict[str, object]]:
    """The tags ``decision`` corrects, each with its ``field``, ``current_value``, ``proposed_value`` and ``state``.
    An artist is corrected in its spelling alone (one misspelt waits for a person), and only where the song is that
    artist's own: another name of the act, or a tag that names others too, stays. With ``untitled`` the file has no
    title tag and gets the title as it is (``title_for_name``)."""
    state = decision["state"]
    if state == "none":
        return []
    proposed = {field: (decision[field], state) for field in ("title", "album", "year")}
    if is_placeholder("artist", track.get("artist")):
        track = {**track, "artist": ""}  # The scan's own word for a missing tag.
    if decision["year"] and str(track.get("year") or "").startswith(str(decision["year"])):
        del proposed["year"]  # A full date of that year.
    name = track.get("artist_name")
    if decision.get("artist"):
        proposed["artist"] = (decision["artist"], state)
    elif decision["credited"] and name:
        if classify("artist", track.get("artist"), name) in _SPELLINGS:
            proposed["artist"] = (name, state)
        elif len(letters := plain_letters(str(name))) >= _ARTIST_LETTERS and edit_distance(
                plain_letters(str(track.get("artist") or "")), letters, limit=_ARTIST_EDITS) <= _ARTIST_EDITS:
            proposed["artist"] = (name, "review")
    def change(field: str, found: object) -> str | None:
        if field == "title" and decision.get("untitled"):
            return str(found) if found and found != track.get("title") else None
        return one_tag_change(field, track.get(field), found)

    return [{"field": field, "current_value": str(track.get(field) or ""), "proposed_value": value, "state": how}
            for field, (found, how) in proposed.items()
            if (value := change(field, found)) is not None and len(value) <= _MAX_VALUE]


def title_for_name(name: object, found: str) -> str:
    """The title of a song without a title tag whose file name gives ``name``: the one found, by the rules a tag
    follows (version words and a richer title kept), else the name's own; the one found where the name gives none."""
    if is_placeholder("title", name):
        return found
    return one_tag_change("title", name, found) or str(name)


def _names_album(album: str, title: object) -> str | None:
    """How an album tag names a release group's title: "exact", "fuzzy" or "typo"; None where it does not. A title
    that only holds the other's words is another album."""
    how = title_agreement(album, title)
    return how if how in {"exact", "fuzzy", "typo"} else None


def _one_text(values: Iterable[object]) -> str | None:
    found = {str(value) for value in values}
    return found.pop() if len(found) == 1 else None


def _fits(track: Mapping[str, object], remote: Mapping[str, object]) -> float | None:
    """Seconds between the file and a recording or release track that is its song, None where it is not: a length is
    missing or more than ``REVIEW_SECONDS`` apart, the titles differ (a slip of a letter or two counts only within
    ``CERTAIN_SECONDS``), or one names a version (live, remix, instrumental) the other does not."""
    seconds, length = float(track.get("duration_seconds") or 0), float(remote.get("length") or 0) / 1000
    if not (seconds and length) or version_kinds(track.get("title")) != version_kinds(remote.get("title")):
        return None
    apart = abs(seconds - length)
    same = same_track_title(track.get("title"), remote.get("title")) or _misspelt_with_its_length(
        dict(track), dict(remote))
    return apart if same and apart <= REVIEW_SECONDS else None


def _one_spelling(track: Mapping[str, object], songs: Iterable[Mapping[str, object]]) -> str | None:
    """The title all of ``songs`` spell alike, where the file's differs."""
    spellings = {" ".join(str(song.get("title") or "").split()) for song in songs}
    title = next(iter(spellings)) if len(spellings) == 1 else ""
    return title if title and title != " ".join(str(track.get("title") or "").split()) else None


def _one_album(recordings: Iterable[Mapping[str, object]]) -> Mapping[str, object] | None:
    """The one official album the recordings are on, else the one official single or EP; a compilation, a live album
    or any other secondary type never, and of several candidates none."""
    groups = {str(group.get("id")): group
              for recording in recordings for release in recording.get("releases") or []
              if release.get("status") == "Official"
              for group in [release.get("release_group") or {}]
              if group.get("id") and group.get("title") and not group.get("secondary_types")}
    for kinds in (("Album",), ("Single", "EP")):
        found = [group for group in groups.values() if group.get("type") in kinds]
        if found:
            return found[0] if len(found) == 1 else None
    return None


# -- the lane: one job a track ------------------------------------------------------------------------------------------
JOB_KIND = "musicbrainz_loose_track"
# Raised when the rules above change what is decided, so every stored match is asked again.
LOOSE_TRACK_MATCHER_VERSION = 2
# Release groups of the named album whose editions are read: an album and its single may share the title.
_MAX_ALBUM_GROUPS = 3
_ANSWERED = frozenset({"complete", "not_found", None})


def match_loose_track(track: Mapping[str, object], client) -> tuple[str, dict[str, object]]:
    """What MusicBrainz says of ``track`` (its title, artist, album and ``artist_mbid``): the provider's classification
    ("complete" also where nothing was found) and the decision. Where its artist has no certain match, or no such
    song, the album, title and length may name another artist."""
    if track.get("file_artist"):
        classification, decision = _of_its_files_artist(track, client)
        if classification != "complete" or decision["state"] != "none":
            return classification, decision
    elif track.get("artist_mbid"):
        classification, decision = _of_its_artist(track, client)
        if classification != "complete" or decision["state"] != "none":
            return classification, decision
    return _of_another_artist(track, client) if _names_a_song(track) else ("complete", dict(_NOTHING))


def _names_a_song(track: Mapping[str, object]) -> bool:
    """Whether the tags name one song without its artist: a title and an album of their own, and a length."""
    return bool(track.get("duration_seconds")) and not any(
        is_placeholder(field, track.get(field)) for field in ("title", "album"))


def named_by_its_file(track: Mapping[str, object]) -> dict[str, object]:
    """The track with the ``file_artist`` and ``file_title`` its file name gives ("Artist - Title", with or without a
    number), where no artist is tagged and the title tag, if any, is the name's own title; else as it is."""
    name = str(track.get("file_name") or "")
    if not is_placeholder("artist", track.get("artist")) or not (parsed := parse_file_name(name)) \
            or not parsed["title"]:
        return dict(track)
    title, artist = (parsed["title"], parsed["artist"]) if parsed["artist"] else title_candidates(parsed["title"])[-1]
    if not artist or is_placeholder("artist", artist) or is_placeholder("title", title) or not (
            title_missing(track.get("title"), name) or same_track_title(track.get("title"), title)):
        return dict(track)
    return {**track, "file_artist": artist, "file_title": title}


def _of_its_files_artist(track: Mapping[str, object], client) -> tuple[str, dict[str, object]]:
    """The song the file is named by, where exactly one artist of that very name has one of that title and length."""
    named = {**track, "title": track["file_title"], "artist": track["file_artist"]}
    found = client.search_recordings(named["title"], [], credit_name=named["artist"])
    if found.get("classification") not in _ANSWERED and not found.get("recordings"):
        return str(found.get("classification")), dict(_NOTHING)
    by_artist: dict[tuple[object, str], list[Mapping[str, object]]] = {}
    for recording in found.get("recordings") or []:
        credit = list(zip(recording.get("artist_mbids") or (), recording.get("artist_names") or ()))
        if len(credit) == 1 and plain_letters(str(credit[0][1])) == plain_letters(str(named["artist"])) \
                and _fits(named, recording) is not None:
            by_artist.setdefault(credit[0], []).append(recording)
    if len(by_artist) != 1:
        return "complete", dict(_NOTHING)
    [((mbid, name), recordings)] = by_artist.items()
    decision = decide_loose_track({**named, "artist_mbid": mbid}, recordings=recordings)
    if decision["state"] == "none":
        return "complete", decision
    decision |= {"artist": name}
    if title_missing(track.get("title"), str(track["file_name"])):
        decision |= {"title": title_for_name(named["title"], decision["title"] or named["title"]), "untitled": True}
    return _with_its_year(track, decision, client)


def _of_another_artist(track: Mapping[str, object], client) -> tuple[str, dict[str, object]]:
    """The one artist whose song of exactly this title and length is on an album of exactly this title, to replace a
    wrong artist tag: always for a person to approve. None where the songs that fit are of several artists, or the tag
    names that artist among others."""
    found = client.search_recordings(track.get("title"), [], on_release=track.get("album"))
    if found.get("classification") not in _ANSWERED:
        return str(found.get("classification")), dict(_NOTHING)
    fitting = [recording for recording in found.get("recordings") or []
               if (apart := _fits(track, recording)) is not None and apart <= CERTAIN_SECONDS
               and title_agreement(track.get("title"), recording.get("title")) == "exact"
               and any(how == "exact" for _group, how in _named_groups(str(track["album"]), recording))]
    artists = {tuple(zip(recording.get("artist_mbids") or (), recording.get("artist_names") or ()))
               for recording in fitting}
    if len(artists) != 1 or len(credit := next(iter(artists))) != 1:
        return "complete", dict(_NOTHING)
    [(mbid, name)] = credit
    if mbid in (track.get("artist_mbid"), VARIOUS_ARTISTS_MBID) or name_relation(
            track.get("artist"), {"canonical_name": name}) in {"contains", "collaboration"}:
        return "complete", dict(_NOTHING)
    return "complete", {**_NOTHING, "state": "review", "artist": name}


def _of_its_artist(track: Mapping[str, object], client) -> tuple[str, dict[str, object]]:
    """The album the file names is asked first; its artist's recordings where the file names none or that album does
    not hold the song."""
    if str(track.get("album") or "").strip():
        classification, editions = _named_editions(track, client)
        if classification != "complete":
            return classification, dict(_NOTHING)
        held = _of_its_album(track, editions)
        if held:
            return "complete", held
    found = client.search_recordings(track.get("title"), [track.get("artist_mbid")])
    if found.get("classification") not in _ANSWERED and not found.get("recordings"):
        return str(found.get("classification")), dict(_NOTHING)
    return _with_its_year(track, decide_loose_track(track, recordings=found.get("recordings") or []), client)


def _with_its_year(track: Mapping[str, object], decision: dict[str, object],
                   client) -> tuple[str, dict[str, object]]:
    if decision["group"]:
        # A recording's releases do not say when the album first came out: one read of the album found.
        read = client.lookup_release_group(decision["group"])
        if read.get("classification") not in _ANSWERED:
            return str(read.get("classification")), dict(_NOTHING)
        decision["year"] = _first_year(read.get("release_group") or {}, decision["album"] or track.get("album"))
    return "complete", decision


def _first_year(group: Mapping[str, object], album: object) -> str | None:
    year = album_years(group, None, album_title=album)[0]
    return str(year) if year else None


def _named_editions(track: Mapping[str, object], client) -> tuple[str, list[dict[str, object]]]:
    """The editions of the artist's release groups the album tag names: those of its very title, else those spelled
    nearly so (``near``)."""
    album = str(track.get("album") or "").strip()
    found = client.search_release_groups(album, track.get("artist"))
    if found.get("classification") not in _ANSWERED:
        return str(found.get("classification")), []
    named = [(group, _names_album(album, group.get("title"))) for group in found.get("release_groups") or []
             if any(credit.get("artist_mbid") == track.get("artist_mbid") for credit in group.get("credits") or [])]
    groups = [(group, None) for group, how in named if how == "exact"] \
        or [(group, group.get("title")) for group, how in named if how]
    editions = []
    for group, near in groups[:_MAX_ALBUM_GROUPS]:
        listing = client.release_group_editions(group["id"])
        if listing.get("classification") not in _ANSWERED:
            return str(listing.get("classification")), []
        editions.extend({"near": near, "year": _first_year(group, group.get("title")),
                         "credited": [part.get("artist_mbid") for part in release.get("artist_credit") or []],
                         "tracks": [song for medium in release.get("media") or []
                                    for song in medium.get("tracks") or []]}
                        for release in listing.get("releases") or [])
    return "complete", editions


def skipped_reason(track: Mapping[str, object]) -> str | None:
    """Why a track is not asked about at all: a person set it apart (an interview, a rarity, a collection), it is a
    copy whose original has no match, its tags name no title, or no artist with a certain MusicBrainz match and no
    album to know the song by."""
    if track.get("set_apart"):
        return "set_apart"
    if track.get("known_copy"):
        return None if track.get("originals") else "known_copy"
    if not str(track.get("title") or "").strip():
        return "missing_tags"
    if _names_a_song(track) or track.get("file_artist"):
        return None
    if not str(track.get("artist") or "").strip():
        return "missing_tags"
    return None if track.get("artist_mbid") else "artist_not_matched"


class LooseTrackProcessor:
    """One job a step: claim, read the track by key, ask MusicBrainz, store what is certain. With no job left, the
    tracks asked longest ago are queued again (``queue_due``). Nothing is written to a file here."""

    def __init__(self, *, jobs, client, now) -> None:
        self._jobs, self._client, self._now = jobs, client, now

    def queue_artist(self, local_artist_id: int) -> None:
        """The artist or its albums were matched: its loose tracks that waited for its match are asked about, and its
        copies compared with their originals."""
        self._jobs.queue_artist(local_artist_id, observed_at=self._now())

    def queue_album(self, local_album_id: int) -> None:
        """As ``queue_artist``, for the artist of one album matched by itself."""
        self._jobs.queue_album(local_album_id, observed_at=self._now())

    def process_next(self, *, worker_id: str, min_priority: int | None = None) -> dict[str, object]:
        """With ``min_priority`` only the songs of an album a person looks up, and nothing is queued."""
        from music_app.services.enrichment_job_leases import RENEWED_LEASE
        from music_app.services.musicbrainz_enrichment import retry_delay

        def claim():
            return self._jobs.claim_due_job(worker_id=worker_id, now=self._now(), lease_duration=RENEWED_LEASE,
                                             min_priority=min_priority)

        job = claim()
        if not job and min_priority is None and self._jobs.queue_due(observed_at=self._now()):
            job = claim()
        if not job:
            return {"processed": False}
        job_id = int(job["id"])

        def finish(state: str, classification: str, **retry) -> dict[str, object]:
            self._jobs.finish(job_id=job_id, worker_id=worker_id, state=state, classification=classification,
                              observed_at=self._now(), **retry)
            return {"processed": True, "state": state, "classification": classification}

        track = self._jobs.load(job_id=job_id, worker_id=worker_id)
        if not track or not track.get("loose"):
            if track:
                self._jobs.asked(track, observed_at=self._now())
            return finish("succeeded", "not_loose")
        if track.get("of_folder"):  # Its untagged folder is matched as a whole (musicbrainz_untagged_folders).
            self._jobs.asked(track, observed_at=self._now())
            return finish("succeeded", "of_folder")
        copy = bool(track.get("known_copy"))
        if track.get("compared") and not copy:  # A copy costs no request, and its original's match may have changed.
            return finish("succeeded", "unchanged")
        track = track if copy else named_by_its_file(track)
        reason = skipped_reason(track)
        if reason:
            self._jobs.store(track, dict(_NOTHING), [], reason=reason, observed_at=self._now())
            return finish("succeeded", reason)
        if copy:
            decision = decide_copy(track)
            self._jobs.store(track, decision, tag_changes(track, decision), reason="original_matched",
                             observed_at=self._now())
            return finish("succeeded", str(decision["state"]))
        classification, decision = match_loose_track(track, self._client)
        if classification != "complete":
            delay = retry_delay(classification, attempt_count=int(job.get("attempt_count") or 1))
            if delay is None:
                self._jobs.asked(track, observed_at=self._now())
                return finish("exhausted", classification)
            return finish("retry_wait", classification, retry_at=self._now() + delay)
        # Asked again once its artist is matched (``queue_artist``), whatever the album said of it.
        reason = "artist_not_matched" if not (track.get("artist_mbid") or track.get("file_artist")) \
            else "matched" if decision["state"] != "none" else "no_certain_song"
        self._jobs.store(track, decision, tag_changes(track, decision), reason=reason, observed_at=self._now())
        return finish("succeeded", str(decision["state"]))
