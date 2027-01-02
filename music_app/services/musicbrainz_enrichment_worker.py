from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone

from music_app.services.album_lineup_postgres import AlbumMemberPresence
from music_app.services.artist_biography import ArtistBiographyProcessor
from music_app.services.artist_biography_postgres import ArtistBiographyPostgresRepository
from music_app.services.discogs_metadata import DiscogsMetadataClient, discogs_get_json, discogs_rests, has_discogs_key
from music_app.services import foreground_requests
from music_app.services.enrichment_job_leases import RENEW_SECONDS, EnrichmentLeaseRepository, lane_at_work
from music_app.services.gallery_projection_postgres import (
    queue_journaled_relation_drain,
    refresh_gallery_projection_if_out_of_date,
)
from music_app.services.musicbrainz_artist_family import ArtistFamilyProcessor
from music_app.services.musicbrainz_artist_family_postgres import ArtistFamilyLinks, ArtistFamilyPostgresRepository
from music_app.services.musicbrainz_client import MusicBrainzClient
from music_app.services.musicbrainz_contributions_postgres import MusicBrainzContributionsPostgresRepository
from music_app.services.musicbrainz_enrichment import (
    MusicBrainzArtistEnrichmentProcessor,
    resolve_artist,
)
from music_app.services.musicbrainz_enrichment_postgres import (
    MusicBrainzEnrichmentPostgresRepository,
)
from music_app.services.musicbrainz_http import _set_block
from music_app.services.musicbrainz_lookup_queue_postgres import (
    MANUAL_LOOKUP_PRIORITY,
    MusicBrainzLookupQueuePostgresRepository,
)
from music_app.services.musicbrainz_refused_data import CLASSIFICATION, REFUSED, refusal_text
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from music_app.services.musicbrainz_decision_passes import OneTimeDecisionPasses
from music_app.services.musicbrainz_release_identity_postgres import (
    MusicBrainzReleaseIdentityPostgresRepository,
)
from music_app.services.musicbrainz_series_wikipedia import SeriesWikipediaProcessor
from music_app.services.musicbrainz_series_wikipedia_postgres import SeriesWikipediaPostgresRepository
from music_app.services.track_identity_postgres import TrackIdentityPostgresRepository
from music_app.services.track_identity_worker import TrackIdentityProcessor, track_identity_enabled

_READINGS_EVERY = timedelta(minutes=1)


class MusicBrainzEnrichmentWorker:
    def __init__(
        self,
        *,
        processor,
        worker_id: str,
        batch_size: int = 10,
        poll_seconds: float = 30,
        set_provider_cooldown: Callable[[float], None] | None = None,
        logger=None,
        concurrency: int = 1,
        after_busy_pass: Callable[[], object] | None = None,
        leases: EnrichmentLeaseRepository | None = None,
        renew_seconds: float = RENEW_SECONDS,
    ) -> None:
        if (
            isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size < 1
        ):
            raise ValueError("MusicBrainz worker batch size must be positive.")
        if (
            isinstance(poll_seconds, bool)
            or not isinstance(poll_seconds, (int, float))
            or poll_seconds <= 0
        ):
            raise ValueError("MusicBrainz worker poll interval must be positive.")
        if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
            raise ValueError("MusicBrainz worker concurrency must be positive.")
        self._processor = processor
        self._worker_id = str(worker_id)
        self._concurrency = concurrency
        self._batch_size = batch_size
        self._poll_seconds = float(poll_seconds)
        self._set_provider_cooldown = set_provider_cooldown or (lambda _seconds: None)
        self._logger = logger or logging.getLogger(__name__)
        self._after_busy_pass = after_busy_pass
        self._leases = leases
        self._renew_seconds = float(renew_seconds)
        self._stopping, self._woken = asyncio.Event(), asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.task: asyncio.Task | None = None

    async def run_once(self) -> dict[str, int]:
        """One pass: each lane claims and resolves up to ``batch_size`` artists."""
        summary = {
            "processed": 0,
            "succeeded": 0,
            "needs_review": 0,
            "retry_wait": 0,
            "exhausted": 0,
            "rate_limited": 0,
        }
        lanes = lane_ids(self._worker_id, self._concurrency)
        failed: list[Exception] = []
        await asyncio.gather(*(self._run_lane(worker_id, summary, failed) for worker_id in lanes))
        if failed:
            raise failed[0]
        return summary

    async def _run_lane(self, worker_id: str, summary: dict[str, int], failed: list[Exception]) -> None:
        """A step that fails ends the pass once every other lane has ended the job it is at; none takes another."""
        for _index in range(self._batch_size):
            if self._stopping.is_set() or summary["rate_limited"] or failed:
                break
            try:
                result = await self._process_next(worker_id)
            except Exception as error:
                failed.append(error)
                break
            if not result.get("processed"):
                break
            summary["processed"] += 1
            state = str(result.get("state") or "")
            if state in summary:
                summary[state] += 1
            if result.get("classification") == "rate_limited":
                summary["rate_limited"] += 1
                self._set_provider_cooldown(float(result.get("cooldown_seconds") or 30))
                break

    async def _process_next(self, worker_id: str) -> dict[str, object]:
        """One step of a lane; its job's lease is renewed for as long as the step takes."""
        with lane_at_work():
            step = asyncio.create_task(asyncio.to_thread(self._processor.process_next, worker_id=worker_id))
            while not (await asyncio.wait({step}, timeout=self._renew_seconds))[0]:
                if self._leases is None:
                    continue
                try:
                    await asyncio.to_thread(self._leases.renew, worker_id=worker_id, now=datetime.now(timezone.utc))
                except Exception as error:
                    self._logger.warning(f"MusicBrainz job lease was not renewed ({type(error).__name__}).")
            try:
                return step.result()
            except REFUSED as error:
                return await self._end_refused(worker_id, error)

    async def _end_refused(self, worker_id: str, error: Exception) -> dict[str, object]:
        """The database refused what the step stores: its job ends and names the rule, and the lane goes on. A step
        that holds no job has none to end, and its error ends the pass as any other does."""
        ended = [] if self._leases is None else await asyncio.to_thread(
            self._leases.end, worker_id=worker_id, now=datetime.now(timezone.utc), classification=CLASSIFICATION,
            safe_error=refusal_text(error))
        if not ended:
            raise error
        for job in ended:
            self._logger.warning(f"Enrichment job {job['id']} ({job['job_kind']}) ended: the database refused what it "
                                 f"stores ({refusal_text(error)}).")
        return {"processed": True, "state": "exhausted", "classification": CLASSIFICATION, "job_id": ended[0]["id"]}

    def start(self) -> None:
        if self.task is None and not self._stopping.is_set():
            self.task = asyncio.create_task(
                self._run(),
                name="albumhaven-musicbrainz-enrichment",
            )

    def wake(self) -> None:
        """The next pass starts now, or right after the one going on. From any thread."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._woken.set)

    async def stop(self) -> None:
        self._stopping.set()
        self._woken.set()
        if self.task is None:
            return
        task = self.task
        try:
            await task
        finally:
            if self.task is task:
                self.task = None

    async def _run(self) -> None:
        self._loop = asyncio.get_running_loop()
        while not self._stopping.is_set():
            busy = False
            self._woken.clear()
            # A pass never starts beside a request in flight, a start's first pages included.
            await asyncio.to_thread(foreground_requests.wait_between_requests, self._stopping)
            if self._stopping.is_set():
                return
            try:
                summary = await self.run_once()
                # Work was found and nothing asked to back off: claim the next batch at once.
                busy = summary["processed"] > 0 and not summary["rate_limited"]
                if summary["processed"] and self._after_busy_pass is not None:
                    await asyncio.to_thread(self._after_busy_pass)
            except Exception as error:
                # Name the error type only: its message can carry a provider payload.
                self._logger.warning(
                    f"MusicBrainz enrichment pass failed safely ({type(error).__name__})."
                )
            if busy:
                continue
            try:
                await asyncio.wait_for(
                    self._woken.wait(),
                    timeout=self._poll_seconds,
                )
            except asyncio.TimeoutError:
                pass


def _loose_tracks_processor(config: Mapping[str, object], client):
    from music_app.services.musicbrainz_loose_tracks import LooseTrackProcessor
    from music_app.services.musicbrainz_loose_tracks_postgres import LooseTrackJobs

    return LooseTrackProcessor(jobs=LooseTrackJobs(config), client=client, now=lambda: datetime.now(timezone.utc))


def _untagged_folders_processor(config: Mapping[str, object], client):
    from music_app.services.musicbrainz_untagged_folders import UntaggedFolderProcessor
    from music_app.services.musicbrainz_untagged_folders_postgres import UntaggedFolderJobs

    return UntaggedFolderProcessor(jobs=UntaggedFolderJobs(config), client=client,
                                   now=lambda: datetime.now(timezone.utc))


def lane_ids(worker_id: str, concurrency: int) -> list[str]:
    """The lease owner of each lane of a worker; a lone lane is the worker itself."""
    return [worker_id] if concurrency == 1 else [f"{worker_id}-lane{lane}" for lane in range(concurrency)]


class MusicBrainzEnrichmentChain:
    """Artists first (Delivery 1), then their albums (Delivery 2), then the one-time original-year
    repair while it runs, then the folders of untagged songs, each matched as one release (0952), then the
    loose tracks, each matched by itself (0761), then the Discogs fallback
    for artists MusicBrainz lacks, then the Discogs lookups of single albums (each queued once its
    artist's albums are decided), then the Wikipedia introductions of the library's series, then the artists'
    MusicBrainz relationships and biographies and their members' Discogs pages (Delivery 7), then the recordings and works of the albums' tracks
    (Delivery 5), and last of all every album's best Discogs edition (Delivery 4), in one enrichment queue. While Discogs asks for a rest, its steps are skipped. What an open song page
    asked for goes first, then the family links of artists whose facts changed and the lineups of albums whose facts changed, then the library owner's manual
    lookups (S5): each step gives waiting lookups their job
    and settles finished lookups, manual album jobs run before the artist backlog, and manual artist jobs lead
    it by priority. An edit the user says they submitted to MusicBrainz has its artist asked about again (Delivery 8).

    The Discogs lookups of single albums do not wait for MusicBrainz to go idle: the lane ``discogs_lane`` takes one
    first whenever their queue has entries, and a ``lone_lane`` takes one after each MusicBrainz step. No other
    lane asks Discogs while MusicBrainz work is queued, so none waits on Discogs' request pacing.

    ``store_latin_readings`` (no request to anyone) stores one batch of due Latin readings after a job, at most once a
    minute for all lanes, so a title corrected during a long queue does not wait for its end. An idle queue stores
    them in the albums' own step."""

    def __init__(self, artist_processor, album_processor, fallback_processor=None, lookups=None,
                 now: Callable[[], datetime] | None = None, series_processor=None, decision_passes=None,
                 album_discogs_processor=None, discogs_identity_processor=None, discogs_editions_processor=None,
                 discogs_rests: Callable[[], bool] | None = None, track_identity_processor=None,
                 family_processor=None, biography_processor=None, family_links=None, family_discogs_processor=None,
                 album_presence=None, contributions=None, ask_artist: Callable[[int], object] | None = None,
                 ask_discogs_link: Callable[[int], Mapping[str, object]] | None = None,
                 ask_release_group: Callable[[str], Mapping[str, object]] | None = None,
                 discogs_lane: str | None = None, lone_lane: bool = False, loose_tracks_processor=None,
                 untagged_folders_processor=None,
                 store_latin_readings: Callable[[], object] | None = None) -> None:
        self._store_latin_readings = store_latin_readings
        self._readings_lock, self._readings_after = threading.Lock(), None
        self._untagged_folders = untagged_folders_processor
        self._loose_tracks = loose_tracks_processor
        self._discogs_lane, self._lone_lane, self._discogs_was_last = discogs_lane, lone_lane, False
        self._artists = artist_processor
        self._albums = album_processor
        self._fallback = fallback_processor
        self._album_discogs = album_discogs_processor
        self._discogs_identity = discogs_identity_processor
        self._discogs_editions = discogs_editions_processor
        self._family_discogs = family_discogs_processor
        self._asking_discogs = (fallback_processor, album_discogs_processor, discogs_identity_processor,
                                discogs_editions_processor, family_discogs_processor)
        self._discogs_rests = discogs_rests or (lambda: False)
        self._series = series_processor
        self._family = family_processor
        self._biographies = biography_processor
        self._family_links = family_links
        self._album_presence = album_presence
        self._track_identity = track_identity_processor
        self._decision_passes = decision_passes
        self._lookups = lookups
        self._contributions = contributions
        self._ask_artist = ask_artist
        self._ask_discogs_link = ask_discogs_link
        self._ask_release_group = ask_release_group
        self._now = now or (lambda: datetime.now(timezone.utc))

    def _check_series(self, series: Mapping[str, object]) -> None:
        """Which of the albums users submitted to a series MusicBrainz lists there, at most as many as its page takes.
        Each is asked about: a user may have left one out there. Without an answer the rest waits for the next due day."""
        listed = []
        for mbid in series["release_groups"]:
            group = self._ask_release_group(mbid).get("release_group")
            if group is None:
                break
            if series["mbid"] in {part["mbid"] for part in group["series"]}:
                listed.append(mbid)
        if listed:
            self._contributions.store_series_albums(
                library_id=series["library_id"], series_mbid=series["mbid"], release_group_mbids=listed)

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        result = self._next_step(worker_id=worker_id)
        if result.get("processed"):
            self._store_due_readings()
        return result

    def _store_due_readings(self) -> None:
        if self._store_latin_readings is None or not self._readings_lock.acquire(blocking=False):
            return
        try:
            now = self._now()
            if self._readings_after is not None and now < self._readings_after:
                return
            self._readings_after = now + _READINGS_EVERY
            self._store_latin_readings()
        except Exception as error:
            # The job is done and its matching goes on. The type only: a message can carry a title.
            logging.getLogger(__name__).warning("Latin readings were not stored (%s).", type(error).__name__)
        finally:
            self._readings_lock.release()

    def _next_step(self, *, worker_id: str) -> dict[str, object]:
        if self._track_identity is not None:
            # A song page somebody has open waits for this answer.
            result = self._track_identity.process_asked()
            if result is not None:
                return result
        if self._contributions is not None:
            if self._contributions.fill_next():
                # The list's one-time fill: the next batch follows at once, not a poll later.
                return {"processed": True, "state": "contributions_filled"}
            due = self._contributions.take_due_lookups(now=self._now())
            for discogs_release_id in due["discogs_releases"]:
                # A failed answer names no release; the next due day asks again.
                self._contributions.store_discogs_link(
                    discogs_release_id=discogs_release_id,
                    release_mbids=self._ask_discogs_link(discogs_release_id)["release_mbids"])
            for series in due["series"]:
                self._check_series(series)
            for local_artist_id in due["artists"]:
                # Its own names and links, then its albums: the first alone queues no album of a decided artist.
                self._ask_artist(local_artist_id)
                self._albums.queue_artist(local_artist_id)
        if self._lookups is not None:
            self._lookups.advance(observed_at=self._now())
            result = self._albums.process_next(worker_id=worker_id, min_priority=MANUAL_LOOKUP_PRIORITY)
            if result.get("processed"):
                return self._after_albums(result)
            if self._untagged_folders is not None:
                # A folder whose release was just approved or undone.
                result = self._untagged_folders.process_next(worker_id=worker_id, min_priority=MANUAL_LOOKUP_PRIORITY)
                if result.get("processed"):
                    return result
            if self._loose_tracks is not None:
                # The songs of a looked up album of loose tracks, once its artist's albums are decided.
                result = self._loose_tracks.process_next(worker_id=worker_id, min_priority=MANUAL_LOOKUP_PRIORITY)
                if result.get("processed"):
                    return result
        for kept in (self._family_links, self._album_presence):
            if kept is not None:
                # Stored facts only, no provider: behind a lookup somebody asked for, never behind the backlog, whose
                # answers change them.
                result = kept.process_next(worker_id=worker_id)
                if result.get("processed"):
                    return result
        if self._album_discogs is not None and worker_id == self._discogs_lane \
                and not (self._lone_lane and self._discogs_was_last) and not self._discogs_rests():
            result = self._album_discogs.process_next(worker_id=worker_id)
            if result.get("processed"):
                self._discogs_was_last = True
                return self._after_idle_step(self._album_discogs, result)
        self._discogs_was_last = False
        result = self._artists.process_next(worker_id=worker_id)
        if result.get("processed"):
            if result.get("state") == "succeeded" and result.get("local_artist_id"):
                self._albums.queue_artist(int(result["local_artist_id"]))
                self._queue_identity(result["local_artist_id"])
                self._queue_loose_tracks(result["local_artist_id"])
            return result
        result = self._albums.process_next(worker_id=worker_id)
        if result.get("processed"):
            return self._after_albums(result)
        for idle_step in (self._decision_passes, self._fallback, self._album_discogs, self._discogs_identity,
                          self._untagged_folders, self._loose_tracks, self._series, self._family, self._biographies,
                          self._family_discogs, self._track_identity, self._discogs_editions):
            asks_discogs = idle_step in self._asking_discogs
            if idle_step is not None and not (asks_discogs and self._discogs_rests()):
                result = idle_step.process_next(worker_id=worker_id)
                if result.get("processed"):
                    return self._after_idle_step(idle_step, result)
        return result

    def _after_idle_step(self, idle_step, result: dict[str, object]) -> dict[str, object]:
        found_discogs = (idle_step is self._fallback and result.get("classification") == "found") \
            or (idle_step is self._album_discogs and result.get("found"))
        if found_discogs and result.get("local_artist_id"):
            # The MusicBrainz release each found Discogs release is may decide its album (0446).
            self._albums.queue_discogs_found(int(result["local_artist_id"]))
        if idle_step is self._fallback and self._album_discogs is not None \
                and result.get("classification") in ("found", "not_found") and result.get("local_artist_id"):
            # Discogs answered for the artist MusicBrainz lacks: each album is asked of Discogs too, on
            # its own when Discogs did not find the artist either (G8).
            self._album_discogs.queue_artist(int(result["local_artist_id"]))
        if idle_step in (self._album_discogs, self._discogs_editions) and result.get("found"):
            # The albums' Discogs releases may name the artist's Discogs identity.
            self._queue_identity(result.get("local_artist_id"))
        if idle_step in self._asking_discogs and result.get("classification") == "rate_limited" \
                and self._discogs_rests():
            # Discogs' limit, not MusicBrainz's: the worker must not make MusicBrainz wait for it.
            return {**result, "classification": "discogs_rate_limited"}
        return result

    def _queue_identity(self, local_artist_id) -> None:
        """The artist's Discogs identity, once its MusicBrainz match or its albums' Discogs releases change."""
        if self._discogs_identity is not None and local_artist_id:
            self._discogs_identity.queue_artist(int(local_artist_id))

    def _queue_loose_tracks(self, local_artist_id) -> None:
        if self._loose_tracks is not None:
            self._loose_tracks.queue_artist(int(local_artist_id))

    def _after_albums(self, result: dict[str, object]) -> dict[str, object]:
        """Albums that all credit one MusicBrainz artist match their artist, whose albums are
        then compared again under that match, as after any artist check. The copies among the loose tracks take their
        originals' new matches."""
        local_artist_id, local_album_id = result.get("local_artist_id"), result.get("local_album_id")
        if result.get("state") == "succeeded" and self._album_discogs is not None:
            if local_artist_id:
                self._album_discogs.queue_artist(int(local_artist_id))
            elif local_album_id:
                self._album_discogs.queue_album(int(local_album_id))
        if result.get("state") == "succeeded" and self._discogs_editions is not None:
            if local_artist_id:
                self._discogs_editions.queue_artist(int(local_artist_id))
            elif local_album_id:
                self._discogs_editions.queue_album(int(local_album_id))
        if result.get("state") == "succeeded" and local_artist_id:
            if self._artists.match_from_album_credits(local_artist_id=int(local_artist_id)):
                self._albums.queue_artist(int(local_artist_id))
            self._queue_loose_tracks(local_artist_id)
        elif result.get("state") == "succeeded" and local_album_id and self._loose_tracks is not None:
            self._loose_tracks.queue_album(int(local_album_id))
        return result


def build_musicbrainz_enrichment_worker(*, config: Mapping[str, object], progress=None):
    repository = MusicBrainzEnrichmentPostgresRepository(config)
    client = MusicBrainzClient(
        base_url=str(config.get("MUSICBRAINZ_BASE_URL") or ""),
        user_agent=str(config.get("MUSICBRAINZ_USER_AGENT") or "Album Haven"),
    )
    discogs = discogs_client(config)
    releases = MusicBrainzReleaseIdentityPostgresRepository(config)
    worker_id = f"musicbrainz-{uuid.uuid4()}"
    concurrency = int(config.get("MUSICBRAINZ_ENRICHMENT_CONCURRENCY") or 1)
    processor = MusicBrainzEnrichmentChain(
        MusicBrainzArtistEnrichmentProcessor(
            repository=repository,
            client=client,
            resolve_artist=resolve_artist,
        ),
        MusicBrainzAlbumReleaseProcessor(
            repository=releases,
            client=client,
            discogs=discogs,
        ),
        _discogs_fallback_processor(config, client, discogs),
        MusicBrainzLookupQueuePostgresRepository(config),
        album_discogs_processor=_album_discogs_processor(config, discogs),
        discogs_identity_processor=_discogs_identity_processor(config, discogs),
        discogs_editions_processor=_discogs_editions_processor(config, client, discogs),
        family_discogs_processor=_family_discogs_processor(config, discogs, progress),
        discogs_rests=discogs_rests,
        loose_tracks_processor=_loose_tracks_processor(config, client),
        untagged_folders_processor=_untagged_folders_processor(config, client),
        series_processor=SeriesWikipediaProcessor(repository=SeriesWikipediaPostgresRepository(config),
                                                  musicbrainz=client),
        family_processor=ArtistFamilyProcessor(repository=ArtistFamilyPostgresRepository(config), musicbrainz=client),
        family_links=ArtistFamilyLinks(config),
        album_presence=AlbumMemberPresence(config, progress=progress),
        biography_processor=ArtistBiographyProcessor(repository=ArtistBiographyPostgresRepository(config),
                                                     discogs=discogs),
        decision_passes=OneTimeDecisionPasses(releases, client=client),
        store_latin_readings=releases.refresh_latin_titles,
        track_identity_processor=TrackIdentityProcessor(repository=TrackIdentityPostgresRepository(config),
                                                        client=client, progress=progress)
        if track_identity_enabled(config) else None,
        contributions=MusicBrainzContributionsPostgresRepository(config),
        ask_artist=lambda local_artist_id: repository.enqueue_artist(
            local_artist_id=local_artist_id, reason="contribution_submitted", observed_at=datetime.now(timezone.utc)),
        ask_discogs_link=client.lookup_discogs_release_link,
        ask_release_group=client.lookup_release_group,
        discogs_lane=lane_ids(worker_id, concurrency)[0], lone_lane=concurrency == 1,
    )
    return MusicBrainzEnrichmentWorker(
        processor=processor,
        worker_id=worker_id,
        batch_size=int(config.get("MUSICBRAINZ_ENRICHMENT_BATCH_SIZE") or 10),
        poll_seconds=float(config.get("MUSICBRAINZ_ENRICHMENT_POLL_SECONDS") or 30),
        concurrency=concurrency,
        set_provider_cooldown=lambda seconds: _set_block(
            "rate_limited",
            cooldown_seconds=seconds,
        ),
        after_busy_pass=lambda: _publish_after_pass(config),
        leases=EnrichmentLeaseRepository(config),
    )


def _publish_after_pass(config):
    """A match can label a split name ("Twin Name (Poland)"): the albums it relabels are journaled (0424) and
    published by key; a source that still invalidates the whole gallery republishes the tree for open pages.
    A Discogs release or a repaired year only marks its album: the Edits Queue compares the marked ones here."""
    from music_app.services.musicbrainz_corrections_postgres import request_correction_refresh

    queue_journaled_relation_drain(config)
    request_correction_refresh(config)
    refresh_gallery_projection_if_out_of_date(config)


def discogs_client(config: Mapping[str, object]):
    """Only with the operator's Discogs key."""
    if not has_discogs_key(config):
        return None
    user_agent = str(config.get("MUSICBRAINZ_USER_AGENT") or "Album Haven")
    return DiscogsMetadataClient(lambda path, params: discogs_get_json(path, params, user_agent=user_agent))


def _discogs_fallback_processor(config: Mapping[str, object], client: MusicBrainzClient, discogs):
    if discogs is None:
        return None
    from music_app.services.musicbrainz_discogs_fallback import DiscogsFallbackProcessor
    from music_app.services.musicbrainz_discogs_fallback_postgres import DiscogsFallbackPostgresRepository

    return DiscogsFallbackProcessor(repository=DiscogsFallbackPostgresRepository(config), discogs=discogs,
                                    musicbrainz=client)


def _album_discogs_processor(config: Mapping[str, object], discogs):
    if discogs is None:
        return None
    from music_app.services.musicbrainz_album_discogs_lookup import AlbumDiscogsLookupProcessor
    from music_app.services.musicbrainz_album_discogs_lookup_postgres import AlbumDiscogsLookupPostgresRepository

    return AlbumDiscogsLookupProcessor(repository=AlbumDiscogsLookupPostgresRepository(config), discogs=discogs)


def _family_discogs_processor(config: Mapping[str, object], discogs, progress):
    if discogs is None:
        return None
    from music_app.services.artist_family_discogs_pages import FamilyDiscogsPagesProcessor, FamilyDiscogsPagesRepository

    return FamilyDiscogsPagesProcessor(repository=FamilyDiscogsPagesRepository(config), discogs=discogs,
                                       progress=progress)


def _discogs_identity_processor(config: Mapping[str, object], discogs):
    if discogs is None:
        return None
    from music_app.services.discogs_artist_identity import DiscogsArtistIdentityProcessor
    from music_app.services.discogs_artist_identity_postgres import DiscogsArtistIdentityPostgresRepository

    return DiscogsArtistIdentityProcessor(repository=DiscogsArtistIdentityPostgresRepository(config), discogs=discogs)


def _discogs_editions_processor(config: Mapping[str, object], client: MusicBrainzClient, discogs):
    if discogs is None:
        return None
    from music_app.services.discogs_album_editions import DiscogsAlbumEditionsProcessor
    from music_app.services.discogs_album_editions_postgres import DiscogsAlbumEditionsPostgresRepository

    return DiscogsAlbumEditionsProcessor(repository=DiscogsAlbumEditionsPostgresRepository(config), discogs=discogs,
                                         musicbrainz=client)


def start_musicbrainz_enrichment_worker(app):
    existing = getattr(app.state, "musicbrainz_enrichment_worker", None)
    if existing is not None:
        return existing
    config = app.state.config
    if (
        config.get(
            "MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED",
            config.get("MUSICBRAINZ_ENRICHMENT_ENABLED"),
        ) is not True
        or not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    ):
        return None
    library_state = getattr(app.state, "library_state", None)
    worker = build_musicbrainz_enrichment_worker(
        config=config, **({"progress": library_state.update} if library_state is not None else {}))
    app.state.musicbrainz_enrichment_worker = worker
    worker.start()
    return worker


async def stop_musicbrainz_enrichment_worker(app) -> bool:
    worker = getattr(app.state, "musicbrainz_enrichment_worker", None)
    if worker is None:
        return False
    try:
        await worker.stop()
    finally:
        app.state.musicbrainz_enrichment_worker = None
    return True
