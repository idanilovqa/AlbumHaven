"""The enrichment worker's track identity step (Delivery 5): one album, work or recording per call.

What an open song page asked for goes before all other enrichment (``process_asked``). In idle time: albums that
are new or changed, then the one-time pass over the albums already there, then the works whose English name or
larger work is still unread.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path

from music_app.services.metadata import FILE_ONLY_TAG_FIELDS, FILE_ONLY_TAG_SUFFIXES, read_editable_tag_values
from music_app.services.musicbrainz_recordings_client import (
    browse_recording_releases,
    lookup_recording,
    lookup_release_recordings,
    lookup_work,
)
from music_app.services.track_identity import (
    edition_identities,
    file_songs,
    outlives,
    release_identities,
    seeded_identity,
    tag_proposals,
    tagged_identities,
    tags_may_settle,
    unanswered,
)

JOB_KIND = "track_identity"
_FINAL = frozenset({"complete", "not_found", "invalid_request"})
# Editions read for an album whose edition is undecided: the ones holding most of its recordings.
_EDITIONS_READ = 2
# Recordings named only by files' tags that one album may ask MusicBrainz about in one step: within the claim's
# hold at a request a second.
_SEEDS_READ = 200
_IDENTITY_TAGS = frozenset({"musicbrainz_recording_id", "isrc"})
# An album MusicBrainz keeps failing on waits for its next change or the owner's Sync.
_LAST_ATTEMPT = 6


def track_identity_enabled(config: Mapping[str, object]) -> bool:
    """The rollback switch (``MUSICBRAINZ_TRACK_IDENTITY_ENABLED``, on unless set off): off, no album's tracks are
    looked up and no song page is read or changed. Everything stored stays, and playback never depended on it.
    The marks of changed albums (0560's triggers) keep arriving unread: for a long rollback, drop the triggers."""
    return config.get("MUSICBRAINZ_TRACK_IDENTITY_ENABLED", True) is not False


class TrackIdentityProcessor:
    def __init__(self, *, repository, client, now: Callable[[], datetime] | None = None,
                 progress: Callable[[dict[str, object]], None] | None = None,
                 read_tags: Callable[[Path, set[str]], dict[str, str]] = read_editable_tag_values) -> None:
        self._repository = repository
        self._client = client
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._progress = progress
        self._read_tags = read_tags
        self._backfill_open = True
        self._told = False
        self._titles_untold = True

    def process_asked(self) -> dict[str, object] | None:
        """What an open song page asked for, or None."""
        if not self._told:
            # The pass's own turn comes after every other lane's, which can be hours after a start.
            self._told = True
            self._report()
        now = self._now()
        return self._work(now, asked_only=True) or self._releases(now)

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        now = self._now()
        self._repository.fold_marks(now=now)
        if self._titles_untold:
            self._titles_untold = self._repository.tell_title_languages()
        result = self._album(now) or self._work(now, asked_only=False)
        return result or {"processed": False, "state": "idle"}

    def _album(self, now: datetime) -> dict[str, object] | None:
        claim = self._repository.claim_album(now=now)
        if claim is None:
            if self._backfill_open:
                self._repository.complete_backfill(now=now)
                self._report()
            return None
        again = int(claim["failure_count"] or 0) + 1 < _LAST_ATTEMPT
        try:
            album = self._repository.load_album(int(claim["album_id"]), now=now)
            results, found, failed, songs = self._identify(album, last=not again)
            unnamed = None
            if failed is None:
                results, found, unnamed = self._by_tags(album, results, found)
            decision = album["decision"]
            asked = bool(album["tracks"]) and decision is not None and decision["state"] == "release"
            self._repository.finish_album(
                claim, results=results, found=found, retry=(failed or unnamed) is not None and again, observed_at=now, songs=songs,
                release_read=(decision["release_mbid"], "failed" if failed else "asked") if asked else None)
        except Exception:
            # An album that cannot be worked out is not asked about every ten minutes for ever.
            self._repository.fail_album(claim, retry=again, observed_at=now)
            raise
        self._propose_tags(int(claim["album_id"]), now)
        if claim["in_backfill"]:
            self._report()
        return _outcome(failed or unnamed)

    def _propose_tags(self, album_id: int, now: datetime) -> None:
        """The album's files' tags against its tracks' identities. Files are only read."""
        tracks = self._repository.tag_proposal_tracks(album_id)
        tags = {}
        for track in tracks:
            if track["path"] and Path(track["path"]).suffix.lower() in FILE_ONLY_TAG_SUFFIXES:
                try:
                    tags[int(track["track_id"])] = self._read_tags(Path(track["path"]), set(FILE_ONLY_TAG_FIELDS))
                except (OSError, RuntimeError):
                    continue  # An unreadable file is proposed nothing.
        self._repository.store_tag_proposals(album_id, tag_proposals(tracks, tags), observed_at=now)

    def _report(self) -> None:
        """The one-time pass's progress, for the Library status line."""
        progress = self._repository.backfill_progress()
        self._backfill_open = bool(progress["track_identity_backfill_in_progress"])
        if self._progress is not None:
            self._progress(progress)

    def _identify(self, album: Mapping[str, object], *, last: bool) -> tuple[dict, list, str | None, dict | None]:
        """Each track's result, what was read for it, the classification of a lookup without an answer, and the
        songs inside the album's files (none without a decided release; None where MusicBrainz did not answer, which
        keeps the ones known)."""
        tracks, decision = album["tracks"], album["decision"]
        if not tracks:
            return {}, [], None, {}
        if decision is None or decision["state"] == "unresolved":
            return unanswered(tracks, "album_undecided"), [], None, {}
        if decision["state"] == "release_group":
            return (*self._from_editions(tracks, decision, last=last), {})
        recordings, found = album["release_recordings"], []
        if recordings is None:
            answer = lookup_release_recordings(self._client, decision["release_mbid"])
            if answer["classification"] != "complete":
                reason, failed = _unanswered(str(answer["classification"]), last=last)
                return unanswered(tracks, reason), [], failed, {} if reason == "release_missing" else None
            recordings, found = answer["tracks"], [answer]
        return release_identities(tracks, decision, recordings), found, None, file_songs(tracks, decision, recordings)

    def _by_tags(self, album: Mapping[str, object], results: dict, found: list) -> tuple[dict, list, str | None]:
        """The second look, for the tracks left without a recording only: what their files' own tags name (an ISRC,
        an embedded recording id). Files are only read, and none is opened for a track whose identity is settled.
        The third value: the classification of a lookup MusicBrainz did not answer, to ask again under."""
        # A match a file's tag named is looked at again too: the tag may have been corrected or removed since.
        doubted = [track for track in album["tracks"] if tags_may_settle(results.get(int(track["id"])))
                   and (not outlives(track, results[int(track["id"])], track)
                        or (track.get("decision_source") != "manual" and "embedded_id" in (track.get("evidence") or [])))]
        if not doubted:
            return results, found, None
        tags = {}
        for track_id, path in self._repository.track_paths([int(track["id"]) for track in doubted]).items():
            try:
                held = self._read_tags(Path(path), set(_IDENTITY_TAGS))
            except (OSError, RuntimeError):
                continue  # An unreadable file names nothing.
            results = {**results, int(track_id): {
                **results[int(track_id)], "tag_recording": str(held.get("musicbrainz_recording_id") or "").strip().lower()}}
            if any(held.values()):
                tags[int(track_id)] = held
        if not tags:
            return results, found, None
        decision, recordings, unread = album["decision"], [], None
        if decision is not None and decision["state"] == "release":
            recordings = found[0]["tracks"] if found else album["release_recordings"] or []
            if not found and any(row.get("isrcs") is None for row in album["release_recordings"] or []) \
                    and any(held.get("isrc") for held in tags.values()):
                # The release was stored before its ISRCs were kept (0570): it is read once more, for the files in
                # doubt, and its rows hold them from then on.
                answer = lookup_release_recordings(self._client, decision["release_mbid"])
                if answer["classification"] == "complete":
                    recordings, found = answer["tracks"], [answer]
                elif answer["classification"] not in _FINAL:
                    # Not answered: a file with an ISRC is not called a conflict meanwhile, and what it had stays.
                    unread = str(answer["classification"])
                    results = {**results, **{track_id: {**results[track_id], "reason": "provider_unavailable"}
                                             for track_id, held in tags.items() if held.get("isrc")}}
        results = {**results, **tagged_identities(doubted, results, tags, recordings)}
        seeds = [(track, tags[int(track["id"])].get("musicbrainz_recording_id", "").strip().lower()) for track in doubted
                 if int(track["id"]) in tags and not results[int(track["id"])].get("recording_mbid")]
        answers, failed = {}, unread
        for track, mbid in [seed for seed in seeds if seed[1]]:
            if mbid not in answers:
                if len(answers) == _SEEDS_READ:
                    continue
                answers[mbid] = lookup_recording(self._client, mbid)
                if answers[mbid]["classification"] == "complete":
                    found = [*found, answers[mbid]]
                elif answers[mbid]["classification"] not in _FINAL:
                    failed = str(answers[mbid]["classification"])
            answer = answers[mbid]
            named = next((row for row in answer.get("recordings") or []
                          if row["mbid"] == answer.get("recording_mbid")), None)
            seeded = seeded_identity(track, named) if answer["classification"] == "complete" and named else None
            if seeded:
                results[int(track["id"])] = seeded
        return results, found, failed

    def _from_editions(self, tracks, decision, *, last: bool) -> tuple[dict, list, str | None]:
        listing = self._client.release_group_editions(decision["release_group_mbid"])
        if listing["classification"] != "complete":
            reason, failed = _unanswered(str(listing["classification"]), last=last)
            return unanswered(tracks, reason), [], failed
        results = edition_identities(tracks, listing["releases"])
        wanted = {result["recording_mbid"] for result in results.values() if result.get("recording_mbid")}
        found = []
        while wanted and len(found) < _EDITIONS_READ:
            held = Counter({release["id"]: len(wanted & _recordings(release)) for release in listing["releases"]})
            release_mbid, count = held.most_common(1)[0]
            if not count:
                break
            answer = lookup_release_recordings(self._client, release_mbid)
            if answer["classification"] != "complete":
                return unanswered(tracks, "provider_exhausted" if last else "provider_unavailable"), [], \
                    str(answer["classification"])
            found.append(answer)
            read = {row["mbid"] for row in answer["recordings"]}
            if not wanted & read:
                break
            wanted -= read
        # A recording none of the read editions holds keeps its name only; its works stay unread.
        if wanted:
            names = {track["recording_id"]: track for release in listing["releases"] for medium in release["media"]
                     for track in medium["tracks"] if track.get("recording_id") in wanted}
            found.append({"recordings": [{"mbid": mbid, "title": names[mbid]["title"], "length_ms": names[mbid]["length"],
                                          "works_read": False} for mbid in sorted(wanted)]})
        return results, found, None

    def _work(self, now: datetime, *, asked_only: bool) -> dict[str, object] | None:
        mbid = self._repository.claim_work(now=now, asked_only=asked_only)
        if mbid is None:
            return None
        try:
            answer = lookup_work(self._client, mbid)
            if answer["classification"] in _FINAL:
                self._repository.store_work(work_mbid=mbid, answer=answer, observed_at=now)
                return _outcome(None)
        except Exception:
            self._repository.rest(kind="work", mbid=mbid, observed_at=now)
            raise
        self._repository.rest(kind="work", mbid=mbid, observed_at=now)
        return _outcome(str(answer["classification"]))

    def _releases(self, now: datetime) -> dict[str, object] | None:
        mbid = self._repository.claim_recording_releases(now=now)
        if mbid is None:
            return None
        try:
            answer = browse_recording_releases(self._client, mbid)
            if answer["classification"] in _FINAL:
                self._repository.store_recording_releases(recording_mbid=mbid, answer=answer, observed_at=now)
                return _outcome(None)
        except Exception:
            self._repository.rest(kind="recording", mbid=mbid, observed_at=now)
            raise
        self._repository.rest(kind="recording", mbid=mbid, observed_at=now)
        return _outcome(str(answer["classification"]))


def _unanswered(classification: str, *, last: bool) -> tuple[str, str | None]:
    """Why a release or release group the album was matched to gave no tracks, and the classification to ask
    again under (None: this was the answer). MusicBrainz named the release itself, so one it does not know is its
    mirror catching up, until the last attempt."""
    if classification == "not_found" and not last:
        return "mirror_catching_up", "catch_up_pending"
    if classification in _FINAL:
        return "release_missing", None
    return ("provider_exhausted" if last else "provider_unavailable"), classification


def _recordings(release: Mapping[str, object]) -> set[object]:
    return {track.get("recording_id") for medium in release["media"] for track in medium["tracks"]}


def _outcome(failed: str | None) -> dict[str, object]:
    return {"processed": True, "state": "retry_wait" if failed else "succeeded", "job_kind": JOB_KIND,
            **({"classification": failed} if failed else {})}
