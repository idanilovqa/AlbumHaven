"""What MusicBrainz says of one loose track (Delivery 2, 0761).

A loose track is matched by itself: by its named album and its song there, else by its artist's recording of that
title. The album tag is trusted, also where it is spelled nearly right. A title and a length alone fit many releases, so the rules are stricter than an album's, where the other songs
agree too: the length is known on both sides, the title agrees, and both name the same version. The track stays a
loose track whatever is found (``album_local_membership.keeps_loose_album``); no album decision is stored for it.

``decide_loose_track`` reads nothing: it is given the artist's recordings of the title, or the editions of the album
the file names.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.musicbrainz_evidence import _misspelt_with_its_length, title_agreement, version_kinds
from music_app.services.musicbrainz_track_order import same_track_title

# Seconds a file and a recording may differ: up to the first the match is certain, up to the second it waits for a
# person, beyond it nothing is proposed.
CERTAIN_SECONDS, REVIEW_SECONDS = 3, 15
_NOTHING = {"state": "none", "title": None, "album": None}


def decide_loose_track(track: Mapping[str, object], *, recordings: Iterable[Mapping[str, object]] = (),
                       editions: Iterable[Mapping[str, object]] = ()) -> dict[str, object]:
    """The ``state`` of one loose track ("certain", "review" or "none") with the ``title`` and the ``album`` to
    write, each None where the tag stays. ``editions``: those of the album the file names, each with its ``tracks``
    (title, length in ms), and ``near``, the album's title, where the tag spells it otherwise; ``recordings``: the
    artist's recordings of the title, each with its ``length`` and the ``releases`` it is on. The named album decides
    where it holds the song; a file naming none, or one that does not, is its artist's recording."""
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
    filled = _one_album(chosen) if not album else None
    if album:
        named = [(recording, title, how) for recording in chosen for title, how in _named_groups(album, recording)]
        chosen = [recording for recording, _title, _how in named] or chosen
        filled = _one_text(title for _recording, title, _how in named) \
            if certain and named and all(how != "exact" for _recording, _title, how in named) else None
    return {"state": "certain" if certain else "review", "title": _one_spelling(track, chosen), "album": filled}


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
            certain.append((edition.get("near"), close[0]))
        elif held and not edition.get("near"):
            waiting.append((None, held[0][1]))
    songs = certain or waiting
    if not songs:
        return None
    names = [near for near, _song in songs]
    return {"state": "certain" if certain else "review", "title": _one_spelling(track, [song for _near, song in songs]),
            "album": _one_text(names) if all(names) else None}


def _named_groups(album: str, recording: Mapping[str, object]) -> list[tuple[str, str]]:
    """The release groups a recording is on that the album tag names, each title with how it agrees."""
    titles = {str((release.get("release_group") or {}).get("title") or "") for release in recording.get("releases") or []}
    return [(title, how) for title in sorted(titles) if title and (how := _names_album(album, title))]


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


def _one_album(recordings: Iterable[Mapping[str, object]]) -> str | None:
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
            return str(found[0]["title"]) if len(found) == 1 else None
    return None


# -- the lane: one job a track ------------------------------------------------------------------------------------------
JOB_KIND = "musicbrainz_loose_track"
# Raised when the rules above change what is decided, so every stored match is asked again.
LOOSE_TRACK_MATCHER_VERSION = 1
# Release groups of the named album whose editions are read: an album and its single may share the title.
_MAX_ALBUM_GROUPS = 3
_ANSWERED = frozenset({"complete", "not_found", None})


def match_loose_track(track: Mapping[str, object], client) -> tuple[str, dict[str, object]]:
    """What MusicBrainz says of ``track`` (its title, artist, album and ``artist_mbid``): the provider's classification
    ("complete" also where nothing was found) and the decision. The album the file names is asked first; its artist's
    recordings where the file names none or that album does not hold the song."""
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
    return "complete", decide_loose_track(track, recordings=found.get("recordings") or [])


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
        editions.extend({"near": near, "tracks": [song for medium in release.get("media") or []
                                                  for song in medium.get("tracks") or []]}
                        for release in listing.get("releases") or [])
    return "complete", editions


def skipped_reason(track: Mapping[str, object]) -> str | None:
    """Why a track is not asked about at all: it is a known copy, its tags name no artist or no title, its artist has
    no certain MusicBrainz match, or a person set it apart (an interview, a rarity, a collection)."""
    if track.get("known_copy"):
        return "known_copy"
    if track.get("set_apart"):
        return "set_apart"
    if not str(track.get("title") or "").strip() or not str(track.get("artist") or "").strip():
        return "missing_tags"
    if not track.get("artist_mbid"):
        return "artist_not_matched"
    return None


class LooseTrackProcessor:
    """One job a step: claim, read the track by key, ask MusicBrainz, store what is certain. With no job left, the
    tracks asked longest ago are queued again (``queue_due``). Nothing is written to a file here."""

    def __init__(self, *, jobs, client, now) -> None:
        self._jobs, self._client, self._now = jobs, client, now

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        from music_app.services.enrichment_job_leases import RENEWED_LEASE
        from music_app.services.musicbrainz_enrichment import retry_delay

        def claim():
            return self._jobs.claim_due_job(worker_id=worker_id, now=self._now(), lease_duration=RENEWED_LEASE)

        job = claim()
        if not job and self._jobs.queue_due(observed_at=self._now()):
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
        if track.get("compared"):
            return finish("succeeded", "unchanged")
        reason = skipped_reason(track)
        if reason:
            self._jobs.store(track, dict(_NOTHING), reason=reason, observed_at=self._now())
            return finish("succeeded", reason)
        classification, decision = match_loose_track(track, self._client)
        if classification != "complete":
            delay = retry_delay(classification, attempt_count=int(job.get("attempt_count") or 1))
            if delay is None:
                self._jobs.asked(track, observed_at=self._now())
                return finish("exhausted", classification)
            return finish("retry_wait", classification, retry_at=self._now() + delay)
        self._jobs.store(track, decision, reason="matched" if decision["state"] != "none" else "no_certain_song",
                         observed_at=self._now())
        return finish("succeeded", str(decision["state"]))
