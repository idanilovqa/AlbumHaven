from __future__ import annotations

import re
import time
from collections.abc import Callable

from music_app.services.cover_provider_cache import _NEGATIVE_CACHE_TTL_SECONDS, cover_query_key
from music_app.services.cover_provider_matching import MIN_AUTHORITATIVE_COVER_EDGE
from music_app.services.cover_refresh_policy import automatic_cover_repair_minimum_edge
from music_app.services.metadata import NON_ALBUM_EXCEPTION_VALUES, normalize_exception_value
from music_app.services.non_album_view_payloads import is_loose_track_album_value

CoverJob = dict[str, object]
BuildCoverJobs = Callable[..., list[CoverJob]]
CoverRefreshResult = dict[str, object]
CoverRefreshLogger = Callable[..., None]


def _job_query_key(job: CoverJob) -> str:
    year = job.get("year")
    return cover_query_key(
        str(job.get("artist") or "").strip(),
        str(job.get("album") or "").strip(),
        str(job.get("edition") or "").strip() or None,
        year if isinstance(year, int) else None,
    )


def _recent_miss(entry: dict[str, object] | None, job: CoverJob, now: float) -> bool:
    """The "not found" rule the search applies before asking providers (ensure_best_cover_for_folder)."""
    if not isinstance(entry, dict) or not entry.get("missing"):
        return False
    user_controls_cover = str(job.get("cover_selection_origin") or "").casefold() == "user"
    minimum_edge = MIN_AUTHORITATIVE_COVER_EDGE if user_controls_cover else automatic_cover_repair_minimum_edge()
    updated_at = float(entry.get("updated_at") or 0.0)
    return bool(updated_at) and now - updated_at <= _NEGATIVE_CACHE_TTL_SECONDS and entry.get(
        "minimum_cover_edge", MIN_AUTHORITATIVE_COVER_EDGE,
    ) == minimum_edge


# A folder whose songs carry this many different album names is a pile of songs,
# not one album (two can still be one release with differently named discs).
_NOT_AN_ALBUM_DISTINCT_ALBUM_NAMES = 3
_DISC_MARKER = re.compile(r"[(\[]?\s*\b(?:cd|disc|disk)\s*\d+\b\s*[)\]]?", re.IGNORECASE)


def _is_non_album_track(entry: dict[str, object]) -> bool:
    exception_type = entry.get("exception_type")
    return bool(
        exception_type and normalize_exception_value(exception_type) in NON_ALBUM_EXCEPTION_VALUES.values()
    ) or is_loose_track_album_value(entry.get("album"))


def _album_name_key(album: object) -> str:
    return re.sub(r"[\W_]+", " ", _DISC_MARKER.sub(" ", str(album or ""))).strip().casefold()


def _not_an_album(job: CoverJob, file_cache: dict[str, dict[str, object]]) -> bool:
    """Loose tracks, a custom collection, or songs from many albums: no one album cover.

    Checked only for albums queued for a search, so it never walks the whole library.
    """
    entries = [
        entry for path in job.get("track_paths") or ()
        if isinstance(entry := file_cache.get(str(path)), dict)
    ]
    if not entries:
        return False
    album_names: set[str] = set()
    for entry in entries:
        if not _is_non_album_track(entry):
            if album_name := _album_name_key(entry.get("album")):
                album_names.add(album_name)
            if len(album_names) >= _NOT_AN_ALBUM_DISTINCT_ALBUM_NAMES:
                return True
    return not album_names and all(_is_non_album_track(entry) for entry in entries)


def select_background_cover_refresh_jobs(
    *,
    file_cache: dict[str, dict[str, object]],
    user_owned_track_paths: set[str] | None = None,
    cover_cache,
    build_cover_jobs: BuildCoverJobs,
    logger,
    scan_generation: int,
) -> list[CoverJob]:
    planned_jobs = [job for job in build_cover_jobs(file_cache) if job.get("needs_cover_fetch")]
    owned_paths = {str(path) for path in (user_owned_track_paths or set())}
    query_keys = {id(job): _job_query_key(job) for job in planned_jobs}
    # One read for the whole queue: an album searched recently without a match waits
    # out its "not found" period instead of taking a place in every run.
    remembered = cover_cache.get_many(query_keys.values()) if cover_cache is not None else {}
    now = time.time()
    jobs: list[CoverJob] = []
    remembered_misses = 0
    not_albums = 0
    for job in planned_jobs:
        if _not_an_album(job, file_cache):
            not_albums += 1
            continue
        belongs_to_user_owned_album = any(
            str(path) in owned_paths
            for path in (job.get("track_paths") or [])
        )
        if belongs_to_user_owned_album:
            job["cover_selection_origin"] = "user"
        if _recent_miss(remembered.get(query_keys[id(job)]), job, now):
            remembered_misses += 1
            continue
        jobs.append(job)
    logger.verbose(
        "Cover refresh background job selection queued=%s remembered_misses=%s not_albums=%s user_owned=%s scan_generation=%s file_cache_entries=%s",
        len(jobs),
        remembered_misses,
        not_albums,
        sum(
            1
            for job in jobs
            if str(job.get("cover_selection_origin") or "").strip().casefold() == "user"
        ),
        scan_generation,
        len(file_cache),
    )
    return jobs


def select_manual_bulk_cover_refresh_jobs(
    *,
    file_cache: dict[str, dict[str, object]],
    build_cover_jobs: BuildCoverJobs,
    logger,
    force_search: bool,
) -> list[CoverJob]:
    jobs = build_cover_jobs(file_cache, require_missing_cover=True)
    logger.verbose(
        "Cover refresh manual bulk job selection queued=%s file_cache_entries=%s force_search=%s",
        len(jobs),
        len(file_cache),
        force_search,
    )
    return jobs


def select_manual_track_cover_refresh_jobs(
    *,
    file_cache: dict[str, dict[str, object]],
    track_paths: set[str],
    build_cover_jobs: BuildCoverJobs,
    logger,
) -> list[CoverJob]:
    all_jobs = build_cover_jobs(file_cache)
    jobs: list[CoverJob] = []
    for job in all_jobs:
        matched = any(str(path) in track_paths for path in (job.get("track_paths") or []))
        if matched:
            jobs.append(job)
            logger.verbose(
                "Cover refresh manual single queued artist=%r album=%r folder=%r matched_track_count=%s requested_track_count=%s",
                str(job.get("artist") or ""),
                str(job.get("album") or ""),
                str(job.get("folder") or ""),
                len(job.get("track_paths") or []),
                len(track_paths),
            )
        else:
            logger.verbose(
                "Cover refresh manual single skipped artist=%r album=%r folder=%r reason=%s",
                str(job.get("artist") or ""),
                str(job.get("album") or ""),
                str(job.get("folder") or ""),
                "track_paths_not_requested",
            )
    return jobs


def log_cover_refresh_completion(
    *,
    config,
    logger,
    log_app_event: CoverRefreshLogger,
    jobs: list[CoverJob],
    result: CoverRefreshResult,
    mode: str,
    force_search: bool = False,
) -> None:
    first_result = next((item for item in (result.get("job_results") or []) if isinstance(item, dict)), {})
    event_kwargs: dict[str, object] = {
        "level": "info",
        "history": True,
        "album_count": len(jobs),
        "processed": result.get("processed", 0),
        "downloaded": result.get("downloaded", 0),
        "skipped": result.get("skipped", 0),
        "failed": result.get("failed", 0),
        "not_touched": result.get("skipped", 0),
        "not_found": result.get("failed", 0),
        "downloaded_paths": result.get("downloaded_paths", []),
        "files": result.get("downloaded_paths", []),
        "mode": mode,
    }
    if mode != "background":
        event_kwargs["force_search"] = force_search
    if mode == "manual-single":
        event_kwargs["artist"] = str(first_result.get("artist") or "")
        event_kwargs["album"] = str(first_result.get("album") or "")
        event_kwargs["year"] = first_result.get("year")
        event_kwargs["reason"] = str(first_result.get("reason") or "")
        event_kwargs["source"] = str(first_result.get("source") or "")
        message = "Manual cover fetch completed"
    else:
        message = "Cover art update completed"
    if result.get("summary"):
        # Offline library roots and missing cover files, said plainly.
        event_kwargs["summary"] = str(result["summary"])
    log_app_event(config, logger, message, **event_kwargs)
