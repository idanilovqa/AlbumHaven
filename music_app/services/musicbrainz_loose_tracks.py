"""What MusicBrainz says of one loose track (Delivery 2, 0761).

A loose track is matched by itself: by its named album and its place there, else by its artist's recording of that
title. A title and a length alone fit many releases, so the rules are stricter than an album's, where the other songs
agree too: the length is known on both sides, the title agrees, and both name the same version. The track stays a
loose track whatever is found (``album_local_membership.keeps_loose_album``); no album decision is stored for it.

``decide_loose_track`` reads nothing: it is given the artist's recordings of the title, or the editions of the album
the file names.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.musicbrainz_evidence import _misspelt_with_its_length, version_kinds
from music_app.services.musicbrainz_track_order import same_track_title

# Seconds a file and a recording may differ: up to the first the match is certain, up to the second it waits for a
# person, beyond it nothing is proposed.
CERTAIN_SECONDS, REVIEW_SECONDS = 3, 15
_NOTHING = {"state": "none", "title": None, "album": None}


def decide_loose_track(track: Mapping[str, object], *, recordings: Iterable[Mapping[str, object]] = (),
                       editions: Iterable[Mapping[str, object]] = ()) -> dict[str, object]:
    """The ``state`` of one loose track ("certain", "review" or "none") with the ``title`` and the ``album`` to
    write, each None where the tag stays. ``editions``: those of the album the file names, each with its ``tracks``
    (title, length in ms); ``recordings``: the artist's recordings of the title, for a file naming no album, each
    with its ``length`` and the ``releases`` it is on."""
    if str(track.get("album") or "").strip():
        return _of_its_album(track, editions)
    fitting = [(apart, recording) for recording in recordings
               if (apart := _fits(track, recording)) is not None]
    if not fitting:
        return dict(_NOTHING)
    certain = [recording for apart, recording in fitting if apart <= CERTAIN_SECONDS]
    chosen = certain or [recording for _apart, recording in fitting]
    return {"state": "certain" if certain else "review", "title": _one_spelling(track, chosen),
            "album": _one_album(chosen)}


def _of_its_album(track: Mapping[str, object], editions: Iterable[Mapping[str, object]]) -> dict[str, object]:
    songs = []
    for edition in editions:
        held = [song for song in edition.get("tracks") or []
                if (apart := _fits(track, song)) is not None and apart <= CERTAIN_SECONDS]
        if len(held) > 1:  # Two songs of one edition fit: which one the file is, is not known.
            return dict(_NOTHING)
        songs.extend(held)
    return {"state": "certain", "title": _one_spelling(track, songs), "album": None} if songs else dict(_NOTHING)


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
# Release groups of the named album whose editions are read: more of one exact title is no certain album.
_MAX_ALBUM_GROUPS = 1


def search_evidence(track: Mapping[str, object], client) -> tuple[str, dict[str, object]]:
    """What ``decide_loose_track`` needs for ``track`` (its title, artist, album and ``artist_mbid``), asked of
    MusicBrainz: the provider's classification ("complete" also where nothing was found) and the evidence."""
    from music_app.services.musicbrainz_evidence import fold

    album = str(track.get("album") or "").strip()
    if not album:
        found = client.search_recordings(track.get("title"), [track.get("artist_mbid")])
        if found.get("classification") not in {"complete", "not_found", None} and not found.get("recordings"):
            return str(found.get("classification")), {}
        return "complete", {"recordings": found.get("recordings") or []}
    found = client.search_release_groups(album, track.get("artist"))
    if found.get("classification") not in {"complete", "not_found"}:
        return str(found.get("classification")), {}
    groups = [group for group in found.get("release_groups") or []
              if fold(group.get("title")) == fold(album)
              and any(credit.get("artist_mbid") == track.get("artist_mbid") for credit in group.get("credits") or [])]
    if len(groups) != _MAX_ALBUM_GROUPS:
        return "complete", {"editions": []}
    listing = client.release_group_editions(groups[0]["id"])
    if listing.get("classification") not in {"complete", "not_found"}:
        return str(listing.get("classification")), {}
    return "complete", {"editions": [
        {"title": release.get("title"),
         "tracks": [song for medium in release.get("media") or [] for song in medium.get("tracks") or []]}
        for release in listing.get("releases") or []]}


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
    """One job a step: claim, read the track by key, ask MusicBrainz, store what is certain. Nothing is written to
    a file here."""

    def __init__(self, *, jobs, client, now) -> None:
        self._jobs, self._client, self._now = jobs, client, now

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        from music_app.services.enrichment_job_leases import RENEWED_LEASE
        from music_app.services.musicbrainz_enrichment import retry_delay

        job = self._jobs.claim_due_job(worker_id=worker_id, now=self._now(), lease_duration=RENEWED_LEASE)
        if not job:
            return {"processed": False}
        job_id = int(job["id"])

        def finish(state: str, classification: str, **retry) -> dict[str, object]:
            self._jobs.finish(job_id=job_id, worker_id=worker_id, state=state, classification=classification,
                              observed_at=self._now(), **retry)
            return {"processed": True, "state": state, "classification": classification}

        track = self._jobs.load(job_id=job_id, worker_id=worker_id)
        if not track or not track.get("loose"):
            return finish("succeeded", "not_loose")
        if track.get("compared"):
            return finish("succeeded", "unchanged")
        reason = skipped_reason(track)
        if reason:
            self._jobs.store(track, dict(_NOTHING), reason=reason, observed_at=self._now())
            return finish("succeeded", reason)
        classification, evidence = search_evidence(track, self._client)
        if classification != "complete":
            delay = retry_delay(classification, attempt_count=int(job.get("attempt_count") or 1))
            if delay is None:
                return finish("exhausted", classification)
            return finish("retry_wait", classification, retry_at=self._now() + delay)
        decision = decide_loose_track(track, **evidence)
        self._jobs.store(track, decision, reason="matched" if decision["state"] != "none" else "no_certain_song",
                         observed_at=self._now())
        return finish("succeeded", str(decision["state"]))
