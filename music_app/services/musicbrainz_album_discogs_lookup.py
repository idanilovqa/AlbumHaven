"""Discogs, asked about a matched band's album that MusicBrainz lacks (Delivery 2): an album counts
as not found only when neither provider has it. An album MusicBrainz decided only to a release
group is asked the same way, for the release its tracks fit. It also cross-checks a release MusicBrainz credits to
another artist, or decided for an artist it is unsure of; the answer, with Discogs' credits, is
stored beside the decision and never changes it.

The artist fallback asks only for artists MusicBrainz did not find, so this asks album by
album: the local artist name, then MusicBrainz's name, by the fallback's own rule for a
certain release. Only an answer is stored; an outage leaves the album waiting. A job covers
one artist and is queued for that artist alone, once its albums are decided: there is no sweep
over the library. It runs only while MusicBrainz's own queues are idle, through the fallback's
throttled client; each job logs how many albums it asked and found.
"""
from __future__ import annotations

import logging
import unicodedata
from datetime import datetime, timedelta, timezone

from music_app.services.album_copies_wait import CopiesOutOfDate, wait_for_copies
from music_app.services.discogs_album_search import NOT_AUDIO, closest_edition, further_release
from music_app.services.edition_placement import discogs_placement, discogs_songs, plain_edition
from music_app.services.musicbrainz_discogs_fallback import (
    job_retry_delay,
    pair_discogs_tracks,
    refresh_certain_release,
    release_by_lengths,
    search_album_alone,
    search_certain_release,
)

# A search and two releases for each of the two names and for the title alone, then one free-text search and three
# releases: thirteen requests (a release found before 0405 kept it whole costs one more, fetched again by its id).
# Only an album they do not find, or find in an edition its files are not track for track, costs up to
# MAX_FURTHER_REQUESTS more (discogs_album_search). An album whose
# files follow no MusicBrainz edition's order costs the master's versions and up to
# MAX_ORDER_VERSIONS of them more.
MAX_ALBUMS_PER_JOB = 20
MAX_ORDER_VERSIONS = 6
# The not-found answers of an earlier search looked at in one idle step.
SWEPT_PER_STEP = 20
# The matches whose edition is placed in one idle step, and how long the step rests once Discogs did not answer.
PLACED_PER_STEP = 10
_PLACING_RESTS = timedelta(minutes=10)
# An album whose artist neither MusicBrainz nor Discogs found: searched alone, strictly (``search_album_alone``).
NO_ARTIST_FOUND = "no_artist_found"


def lookup_album(album: dict[str, object], *, discogs, artists: dict | None = None) -> dict[str, object]:
    """``found`` with the release, ``not_found``, or why Discogs did not answer. The local and
    MusicBrainz names are searched first; then the title alone, for a release Discogs credits
    in another script, which counts only when its credit names the local artist. A release
    found before it was kept whole (``known_release_id``) is fetched again by its id, and
    searched for only when the album no longer certainly is it. An album whose files follow no
    MusicBrainz edition's order (``order_differs``) also gets ``order_release_id``: the found
    release, or a version of its master, in the files' order (``order_source``), or None.
    An answer also carries ``search_step``, the step of the search that found the release (None when none did),
    and ``request_count``, every request the lookup sent."""
    with discogs.counting() as sent:
        result = {"search_step": None, **_find_release(album, discogs=discogs, artists=artists)}
        if result["classification"] == "found" and album.get("order_differs"):
            order = order_source(album, result["album"], discogs=discogs)
            if order["classification"] != "complete":
                return order
            result["album"] = {**result["album"], "order_release_id": order["release_id"]}
    return {**result, "request_count": sent[0]}


def order_source(album: dict[str, object], found: dict[str, object], *, discogs) -> dict[str, object]:
    """The Discogs release the local files follow the order of: the found release, else the
    first of up to MAX_ORDER_VERSIONS audio versions of its master, by the matcher's own pairing.
    A release counts when the files keep its order and every one of its tracks pairs (more local
    files, such as a bonus track, are allowed). ``release_id`` None when none does; a one-disc
    match is never compared. Or why Discogs did not answer."""
    if found.get("disc_position") is not None:
        return {"classification": "complete", "release_id": None}
    if _in_local_order(album, found.get("tracks") or []):
        return {"classification": "complete", "release_id": int(found["discogs_release_id"])}
    if not found.get("discogs_master_id"):
        return {"classification": "complete", "release_id": None}
    listed = discogs.master_versions(int(found["discogs_master_id"]))
    if listed["classification"] != "complete":
        return listed
    versions = [version["id"] for version in listed["versions"] if version["id"] != found["discogs_release_id"]
                and not any(word in version["format"].casefold() for word in NOT_AUDIO)]
    for version in versions[:MAX_ORDER_VERSIONS]:
        looked_up = discogs.release(version)
        if looked_up["classification"] == "not_found":
            continue
        if looked_up["classification"] != "complete":
            return looked_up
        if _in_local_order(album, looked_up["release"]["tracks"]):
            return {"classification": "complete", "release_id": version}
    return {"classification": "complete", "release_id": None}


def _in_local_order(album: dict[str, object], tracks: list[dict[str, object]]) -> bool:
    paired = pair_discogs_tracks(album.get("tracks") or [], tracks) if tracks else None
    return bool(paired) and paired["quality"] == "order_exact" and not paired["missing"]


def _find_release(album: dict[str, object], *, discogs, artists: dict | None = None) -> dict[str, object]:
    """The title searches, then the further ones (``discogs_album_search``); a release the files are not
    track for track gives way to its edition they are (``order_source`` compares them for an album in another order)."""
    fetched: list = []
    result = _title_searches(album, fetched, discogs=discogs)
    if result["classification"] == "not_found":
        result = further_release(album, fetched, discogs=discogs, artists=artists,
                                 artist_known=album.get("reason") != NO_ARTIST_FOUND)
    elif result["classification"] == "found" and not (album.get("known_release_id") or album.get("order_differs")):
        result = {**closest_edition(album, result["album"], discogs=discogs), "search_step": result["search_step"]}
    return result if result["classification"] == "found" else {**result, "search_step": None}


def _same_spelling(name: str) -> str:
    """Two names with one key are one search: they differ only in case, in spacing or in the width or composed
    form of their characters. Other letters, accents or punctuation are another spelling, searched too."""
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def _title_searches(album: dict[str, object], fetched: list, *, discogs) -> dict[str, object]:
    if album.get("known_release_id"):
        result = refresh_certain_release(album, release_id=int(album["known_release_id"]), discogs=discogs)
        if result["classification"] != "not_found":
            return {**result, "search_step": "known_release"}
    if album.get("reason") == NO_ARTIST_FOUND:
        return {**search_album_alone(album, artist_name=str(album.get("local_name") or "").strip(), discogs=discogs,
                                     fetched=fetched), "search_step": "album_alone"}
    names = {}
    for value in (album.get("local_name"), album.get("canonical_name")):
        name = str(value or "").strip()
        if name:
            names.setdefault(_same_spelling(name), name)
    result = {"classification": "invalid_request"}
    for step, name in zip(("first_name", "second_name"), names.values()):
        result = search_certain_release(album, artist_name=name, barcode=None, discogs=discogs, fetched=fetched)
        if result["classification"] != "not_found":
            return {**result, "search_step": step}
    local_name = str(album.get("local_name") or "").strip()
    if local_name:
        result = {**search_certain_release(album, artist_name=local_name, barcode=None, discogs=discogs,
                                           title_alone=True, fetched=fetched), "search_step": "title_alone"}
    if result["classification"] == "not_found" and names:
        # Then one free-text search of the first name and the title (matcher 12).
        result = {**search_certain_release(album, artist_name=next(iter(names.values())), barcode=None,
                                           discogs=discogs, free_text=True, fetched=fetched), "search_step": "free_text"}
    if result["classification"] == "not_found" and (by_lengths := release_by_lengths(album, fetched)):
        # Last, a tracklist titled otherwise, among the releases already fetched: by track count and lengths (G8).
        result = {"classification": "found", "album": by_lengths, "search_step": "fetched_by_lengths"}
    return result


def musicbrainz_lacks_edition(album: dict[str, object], found: dict[str, object] | None) -> str | None:
    """What a lookup's answer says MusicBrainz lacks (0452, "MBID: Edition missing on MusicBrainz"):
    ``discogs_edition``, an edition Discogs lists where MusicBrainz has no release, or only one missing some of
    the files' tracks; ``files_edition``, with no Discogs release, the edition only the files hold of an album
    MusicBrainz knows (a release group, no edition fits); else None. A match asked about only because something
    of it is uncertain (``tracks_over_or_missing`` False) lacks nothing."""
    state, reason = album.get("mb_state"), album.get("reason")
    if found:
        lacking = state in ("unresolved", "release_group") or (
            reason == "musicbrainz_tracks_missing" and album.get("tracks_over_or_missing", True))
        return "discogs_edition" if lacking else None
    return "files_edition" if state == "release_group" else None


def place_edition(match: dict[str, object], *, discogs, masters: dict[int, dict | None]) -> dict[str, object]:
    """Where the songs only the matched edition has stand in the album (0777): ``placement`` and ``own_tracks``, both
    empty where that is not known. Compared with the album's MusicBrainz release group where its stored releases settle
    it, else with the main release of the Discogs master (``masters``: those already asked for), or why Discogs did not
    answer. An unsure pairing asks nothing."""
    unknown = {"classification": "complete", "placement": None, "own_tracks": []}
    if not match["track_pairing"] or match["match_quality"] == "ambiguous":
        return unknown
    placed = {"disc_position": match["disc_position"], "pairing": match["track_pairing"]}
    settled = discogs_placement(match["tracks"], [release for release in match["group_releases"] or []
                                                  if plain_edition([release])], **placed)
    if settled is None and match["master_id"]:
        master = int(match["master_id"])
        if master not in masters:
            found = _main_release(master, discogs=discogs)
            if found["classification"] != "complete":
                return found
            masters[master] = found["release"]
        if main := masters[master]:
            settled = discogs_placement(match["tracks"], [{"tracks": discogs_songs(main["tracks"])}], **placed)
    placement, own = settled or (None, [])
    return {"classification": "complete", "placement": placement, "own_tracks": own}


def _main_release(master_id: int, *, discogs) -> dict[str, object]:
    """``release``: the release Discogs shows for the master, None when it has none any more."""
    listed = discogs.master_main_release(master_id)
    if listed["classification"] == "complete" and listed["release_id"]:
        listed = discogs.release(listed["release_id"])
    if listed["classification"] not in {"complete", "not_found"}:
        return listed
    return {"classification": "complete", "release": listed.get("release")}


class AlbumDiscogsLookupProcessor:
    """Runs one queued artist's lookups, or one album's when it has no local artist."""

    def __init__(self, *, repository, discogs, now=None, max_attempts: int = 6) -> None:
        self._repository = repository
        self._discogs = discogs
        self._now = now or (lambda: datetime.now(timezone.utc))
        # MAX_ALBUMS_PER_JOB albums at their most requests, one request a second.
        self._lease = timedelta(minutes=30)
        self._max_attempts = max_attempts
        # Where the sweep for answers of an earlier search is (``_queue_outdated``); None once it reached the end.
        self._swept_to: tuple[int, str] | None = (0, "")
        self._place_from = datetime.min.replace(tzinfo=timezone.utc)

    def queue_artist(self, local_artist_id: int) -> int:
        """Once an artist's albums are decided: its job, when one of its albums is due."""
        return self._repository.enqueue(local_artist_id=local_artist_id, reason="album_releases_decided",
                                        observed_at=self._now())

    def queue_album(self, local_album_id: int) -> int:
        """Once an album without an artist is decided: its own job, when it is due."""
        return self._repository.enqueue(local_album_id=local_album_id, reason="album_releases_decided",
                                        observed_at=self._now())

    def _queue_outdated(self, observed_at: datetime) -> int:
        """While nothing is due: the artists of the next few albums an earlier search did not find, queued. One pass
        for each start of the worker, as a search's version changes only with the program."""
        if self._swept_to is None:
            return 0
        targets, self._swept_to = self._repository.outdated_targets(after=self._swept_to, limit=SWEPT_PER_STEP)
        return sum(self._repository.enqueue(**target, reason="earlier_search", observed_at=observed_at)
                   for target in targets)

    def _place_editions(self, observed_at: datetime) -> dict[str, object]:
        """While no album is due: the next few matches of an album whose edition waits to be placed (0777), each master
        asked for once."""
        if observed_at < self._place_from:
            return {"processed": False, "state": "idle"}
        batch = self._repository.unplaced_editions(limit=PLACED_PER_STEP)
        masters, placed = dict(batch["masters"]), []
        for match in batch["matches"]:
            result = place_edition(match, discogs=self._discogs, masters=masters)
            if result["classification"] != "complete":
                self._place_from = observed_at + _PLACING_RESTS
                break
            placed.append({**match, **result})
        if not placed:
            return {"processed": False, "state": "idle"}
        left = self._repository.store_edition_placements(
            placed, masters={key: release for key, release in masters.items() if key not in batch["masters"]},
            observed_at=observed_at)
        logging.getLogger(__name__).info("Discogs editions: %d matches placed, %d left.", len(placed), left)
        return {"processed": True, "state": "succeeded", "placed": len(placed), "left": left}

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        observed_at = self._now()
        job = self._repository.claim_due_job(worker_id=worker_id, now=observed_at, lease_duration=self._lease)
        if not job and self._queue_outdated(observed_at):
            job = self._repository.claim_due_job(worker_id=worker_id, now=observed_at, lease_duration=self._lease)
        if not job:
            return self._place_editions(observed_at)
        job_id, attempts = int(job["id"]), int(job.get("attempt_count") or 0)
        try:
            albums = self._repository.load_albums(job_id=job_id, worker_id=worker_id, limit=MAX_ALBUMS_PER_JOB,
                                                  observed_at=observed_at)
        except CopiesOutOfDate:
            return wait_for_copies(self._repository, job_id=job_id, worker_id=worker_id, observed_at=observed_at)
        found, artists = 0, {}
        for album in albums:
            result = lookup_album(album, discogs=self._discogs, artists=artists)
            classification = str(result["classification"])
            if classification not in {"found", "not_found"}:
                delay = job_retry_delay(classification, attempts=attempts, max_attempts=self._max_attempts)
                state = "exhausted" if delay is None else "retry_wait"
                self._repository.finish(job_id=job_id, worker_id=worker_id, state=state,
                                        classification=classification, observed_at=observed_at,
                                        retry_at=None if delay is None else observed_at + delay)
                return {"processed": True, "state": state, "classification": classification, "job_id": job_id}
            self._repository.record(job_id=job_id, worker_id=worker_id, album=album, found=result.get("album"),
                                    observed_at=observed_at,
                                    mb_needs_update=musicbrainz_lacks_edition(album, result.get("album")),
                                    search_step=result["search_step"], request_count=result["request_count"])
            found += classification == "found"
        self._repository.finish(job_id=job_id, worker_id=worker_id, state="succeeded", classification="complete",
                                observed_at=observed_at)
        if len(albums) == MAX_ALBUMS_PER_JOB and job.get("local_artist_id"):
            self._repository.enqueue(local_artist_id=int(job["local_artist_id"]), observed_at=observed_at,
                                     reason="album_discogs_lookup_continues")
        again = sum(bool(album.get("known_release_id")) for album in albums)
        logging.getLogger(__name__).info("Discogs album lookups: %d asked (%d found releases fetched again), "
                                         "%d found (job %d).", len(albums), again, found, job_id)
        return {"processed": True, "state": "succeeded", "job_id": job_id, "asked": len(albums), "found": found,
                "local_artist_id": job.get("local_artist_id")}
