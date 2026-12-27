"""Measuring one-file albums in the background, one file at a time, in a lane of its own.

The file of each album the matcher decides is one file holding its whole release, whatever its format (and each file
of an album it decides is several files each holding a run of it), gets one job
of the kind ``one_file_levels`` in the shared enrichment queue (``ops.metadata_enrichment_jobs``, 0466), keyed by its
track file. The matcher queues it in the transaction that stores its decision, before the backfill's (0466 queued
the albums already decided once). The lane claims only this kind, and the matching lanes claim only theirs. A job
decodes its file (one_file_gaps.measure_levels) and stores its levels (0466), as the file was when the decode began,
then tells ``on_measured`` the album's key, after that commit (the Edits Queue writes the CUE sheet):

- a file that is gone, or whose album is no longer one file, ends quietly;
- a file changed during its decode stores nothing and is measured again at once;
- a file that cannot be decoded keeps its readable reason, and is not tried again until it changes.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from music_app.services.enrichment_job_leases import RENEWED_LEASE
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte, _positive_id
from music_app.services.musicbrainz_release_identity_postgres import EnrichmentJobQueue
from music_app.services.musicbrainz_one_file import NOT_LEFT_BEHIND_SQL, SEVERAL_FILES_SIGNAL, WHOLE_RELEASE_SIGNAL
from music_app.services.one_file_gaps import measure_levels
from music_app.services.one_file_levels_postgres import PostgresOneFileLevels, file_identity

JOB_KIND = "one_file_levels"
# Newly matched albums are measured before the backfill's, so their songs show soon after matching.
MATCHED_PRIORITY = 10
# An album the matcher decided is one file holding its whole release (musicbrainz_one_file), whatever its format:
# a release decision with that signal, and the album one track (a working CUE sheet makes it its tracks, so an album
# with one is never measured). Aliased ``albums``.
ONE_FILE_ALBUM_SQL = f"""exists (
      select 1 from library.local_album_musicbrainz_releases decision
      where decision.library_id = albums.library_id and decision.album_key = albums.album_key
        and decision.state = 'release' and '{WHOLE_RELEASE_SIGNAL}' = any(decision.signals))
    and (select count(*) from library.local_tracks every_track where every_track.album_id = albums.id
           and {NOT_LEFT_BEHIND_SQL}) = 1"""
# A file to measure (aliased ``tracks``, of ``albums``): the album's one file, or a file one of its decisions names
# in its runs (an album held as several files: its MusicBrainz decision's, or a Discogs match's), each by key.
LEVELS_FILE_SQL = f"""(({ONE_FILE_ALBUM_SQL}) or exists (
      select 1 from (
        select decision.file_runs, decision.signals from library.local_album_musicbrainz_releases decision
        where decision.library_id = albums.library_id and decision.album_key = albums.album_key
          and decision.state = 'release'
        union all
        select fallback.file_runs, fallback.signals from library.local_album_discogs_releases fallback
        where fallback.library_id = albums.library_id and fallback.album_key = albums.album_key
        union all
        select lookup.file_runs, lookup.signals from library.local_album_discogs_lookups lookup
        where lookup.library_id = albums.library_id and lookup.album_key = albums.album_key and lookup.state = 'found'
      ) found
      cross join lateral jsonb_array_elements(found.file_runs) run
      where '{SEVERAL_FILES_SIGNAL}' = any(found.signals) and (run ->> 'local_track_id')::bigint = tracks.id))"""
# A file is current while its stored row (levels or reason) has its size and, to the microsecond the scan keeps, its
# modification time.
_CURRENT_ROW_SQL = """
    select 1 from library.local_track_file_levels levels
    where levels.track_file_id = file.id and levels.file_size_bytes = file.file_size_bytes
      and (file.modified_at is null
           or abs(levels.modified_at_ns / 1000 - (extract(epoch from file.modified_at) * 1000000)::bigint) <= 1)"""

# The one file of each given album the matcher decided is one file (or each file its runs name), unless its stored
# row is current: one job each,
# by key, beside any it already has (a waiting backfill job takes the matched priority).
QUEUE_SQL = f"""
    insert into ops.metadata_enrichment_jobs (
      library_id, local_track_file_id, target_kind, job_kind, reason, state, priority, next_attempt_at, created_at,
      updated_at)
    select albums.library_id, file.id, 'track_file', '{JOB_KIND}', 'one_file_matched', 'queued', {MATCHED_PRIORITY},
           %(now)s, %(now)s, %(now)s
    from library.local_albums albums
    join library.local_tracks tracks on tracks.album_id = albums.id
    join library.local_track_files file on file.track_id = tracks.id and file.scan_cache_stale is false
    where albums.id = any(%(album_ids)s::bigint[]) and {LEVELS_FILE_SQL}
      and not exists ({_CURRENT_ROW_SQL})
    on conflict (library_id, local_track_file_id, job_kind)
      where state in ('queued', 'leased', 'retry_wait') and local_track_file_id is not null
    do update set priority = greatest(ops.metadata_enrichment_jobs.priority, excluded.priority)
"""

_LOAD_SQL = _active_library_cte() + f"""
    select file.id as track_file_id, file.private_path, roots.root_path, albums.album_key,
           {LEVELS_FILE_SQL} as one_file
    from active_library
    join ops.metadata_enrichment_jobs jobs
      on jobs.library_id = active_library.library_id and jobs.id = %(job_id)s and jobs.job_kind = '{JOB_KIND}'
     and jobs.state = 'leased' and jobs.lease_owner = %(worker_id)s
    join library.local_track_files file on file.id = jobs.local_track_file_id
    left join library.library_roots roots on roots.id = file.library_root_id
    join library.local_tracks tracks on tracks.id = file.track_id
    join library.local_albums albums on albums.id = tracks.album_id
"""

# A file changed during its decode (still being copied, say) is measured again after a pause; one on a library root
# that cannot be read (a drive not mounted) waits for its drive without being used up.
CHANGED_RETRY = timedelta(minutes=1)
OFFLINE_RETRY = timedelta(minutes=5)
# The measuring lanes running in this process: the Edits Queue counts the measuring only while one can measure.
_LANES: set[object] = set()


def measuring_available() -> bool:
    return bool(_LANES)


def _readable(root: str) -> bool:
    """Whether a library root (or, without one, the file's drive) can be read now: it lists."""
    try:
        with os.scandir(root) as entries:
            next(entries, None)
        return True
    except OSError:
        return False

# How far the measuring is, for the library aliased ``active_library``: this kind's jobs queued since the oldest one
# still waiting, done and all (none while nothing waits), on 0466's progress index.
PROGRESS_LATERAL_SQL = f"""
    left join lateral (
      select count(*) filter (where jobs.state not in ('queued', 'leased', 'retry_wait')) as checked,
             count(*) as total
      from ops.metadata_enrichment_jobs jobs
      where jobs.library_id = active_library.library_id and jobs.job_kind = '{JOB_KIND}'
        and jobs.local_track_file_id is not null
        and jobs.created_at >= (select min(waiting.created_at) from ops.metadata_enrichment_jobs waiting
                                where waiting.library_id = active_library.library_id
                                  and waiting.job_kind = '{JOB_KIND}' and waiting.local_track_file_id is not null
                                  and waiting.state in ('queued', 'leased', 'retry_wait'))
    ) measuring on true"""


def queue_one_file_levels(connection: Any, *, album_ids: list[int], now: datetime) -> int:
    """Queue the measuring of the given albums' one files, in the caller's transaction: the matcher's, as it stores
    its decisions."""
    if not album_ids:
        return 0
    return int(connection.execute(QUEUE_SQL, {"album_ids": album_ids, "now": now}).rowcount or 0)


class OneFileLevelsJobs(EnrichmentJobQueue):
    job_kind = JOB_KIND

    def load(self, *, job_id: int, worker_id: str) -> dict[str, object] | None:
        """The leased job's file (its id and path) and whether its album is still one file with a row."""
        params = {"job_id": _positive_id(job_id), "worker_id": str(worker_id)}
        return self._one(_LOAD_SQL, params) or None


class OneFileLevelsProcessor:
    """One job a step: claim, measure, store, finish (MusicBrainzEnrichmentWorker drives the lane)."""

    def __init__(self, *, jobs: OneFileLevelsJobs, store: PostgresOneFileLevels, ffmpeg_executable: str,
                 measure: Callable[..., object] = measure_levels,
                 on_measured: Callable[[str], object] | None = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._jobs, self._store, self._ffmpeg = jobs, store, ffmpeg_executable
        self._measure, self._on_measured, self._now = measure, on_measured, now

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        job = self._jobs.claim_due_job(worker_id=worker_id, now=self._now(), lease_duration=RENEWED_LEASE)
        if not job:
            return {"processed": False}
        job_id = int(job["id"])
        found = self._jobs.load(job_id=job_id, worker_id=worker_id)
        path = Path(str(found["private_path"])) if found else None
        if path is None or not found.get("one_file"):
            return self._finish(job_id, worker_id, "succeeded", "nothing_to_measure")
        try:
            measured = file_identity(path) if path.is_file() else None
        except OSError:
            measured = None
        if measured is None:
            # Gone from a root that reads ends quietly; a root that cannot be read is a drive away, not a gone file.
            if _readable(str(found.get("root_path") or path.anchor)):
                return self._finish(job_id, worker_id, "succeeded", "nothing_to_measure")
            return self._finish(job_id, worker_id, "retry_wait", "library_offline",
                                retry_at=self._now() + OFFLINE_RETRY)
        try:
            levels = self._measure(path, ffmpeg_executable=self._ffmpeg)
        except RuntimeError as error:
            if self._store.put_problem(path, str(error), measured):
                return self._finish(job_id, worker_id, "exhausted", "not_decoded", safe_error=str(error))
            return self._finish(job_id, worker_id, "retry_wait", "file_changed", retry_at=self._now() + CHANGED_RETRY)
        if not self._store.put(path, levels, measured):  # type: ignore[arg-type]
            return self._finish(job_id, worker_id, "retry_wait", "file_changed", retry_at=self._now() + CHANGED_RETRY)
        result = self._finish(job_id, worker_id, "succeeded", "measured")
        # After the levels' commit. A process that stops before this is not lost: the Edits Queue finds the albums
        # measured without a sheet by key at its next start.
        if self._on_measured is not None:
            try:
                self._on_measured(str(found["album_key"]))
            except Exception as error:
                _logger.warning(f"A measured one-file album was not handed on ({type(error).__name__}).")
        return result

    def _finish(self, job_id: int, worker_id: str, state: str, classification: str, *,
                retry_at: datetime | None = None, safe_error: str | None = None) -> dict[str, object]:
        self._jobs.finish(job_id=job_id, worker_id=worker_id, state=state, classification=classification,
                          observed_at=self._now(), retry_at=retry_at, safe_error=safe_error)
        return {"processed": True, "state": state, "classification": classification}


_logger = logging.getLogger(__name__)


def start_one_file_levels_worker(app, *, on_measured: Callable[[str], object] | None = None):
    """Start the measuring lane beside the MusicBrainz enrichment, whose Edits Queue rows it measures: with the same
    switch and database, and an FFmpeg to decode with."""
    existing = getattr(app.state, "one_file_levels_worker", None)
    if existing is not None:
        return existing
    config = app.state.config
    if (config.get("MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED", config.get("MUSICBRAINZ_ENRICHMENT_ENABLED")) is not True
            or not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()):
        return None
    worker = build_one_file_levels_worker(config=config, on_measured=on_measured)
    if worker is not None:
        app.state.one_file_levels_worker = worker
        worker.start()
        _LANES.add(worker)
    return worker


async def stop_one_file_levels_worker(app) -> bool:
    worker = getattr(app.state, "one_file_levels_worker", None)
    if worker is None:
        return False
    _LANES.discard(worker)
    try:
        await worker.stop()
    finally:
        app.state.one_file_levels_worker = None
    return True


def build_one_file_levels_worker(*, config: Mapping[str, object], on_measured: Callable[[str], object] | None = None):
    """The measuring lane: one worker, one file at a time, its leases renewed while a long decode runs."""
    import uuid

    from music_app.services.enrichment_job_leases import EnrichmentLeaseRepository
    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentWorker

    ffmpeg = resolve_ffmpeg_executable()
    if not ffmpeg:
        return None
    processor = OneFileLevelsProcessor(jobs=OneFileLevelsJobs(config), store=PostgresOneFileLevels(config),
                                       ffmpeg_executable=ffmpeg, on_measured=on_measured)
    return MusicBrainzEnrichmentWorker(processor=processor, worker_id=f"one-file-levels-{uuid.uuid4().hex[:12]}",
                                       batch_size=1, poll_seconds=30, concurrency=1,
                                       leases=EnrichmentLeaseRepository(config))
