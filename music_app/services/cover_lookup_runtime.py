from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Mapping
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from dataclasses import replace
from functools import partial
from datetime import datetime, timezone
import hashlib
import inspect
from io import BytesIO
import logging
from types import MethodType
import os
import re
from pathlib import Path
from threading import Event, Lock
import time

from PIL import Image, ImageOps, UnidentifiedImageError

from music_app.services import cover_provider_matching
from music_app.services.album_cover_candidate_publisher import AlbumCoverCandidatePublisher
from music_app.services.album_cover_candidate_snapshots_postgres import (
    AlbumCoverCandidateSnapshotRepository,
)
from music_app.services.app_logging import log_app_event
from music_app.services.runtime_shutdown import create_daemon_executor
from music_app.services.cover_lookup_jobs import CoverLookupRuntimeJob, build_cover_lookup_job_contract
from music_app.services.cover_lookup_tasks import (
    admit_cover_lookup_task,
    claim_cover_lookup_completion,
    cover_lookup_admission_state,
    cover_lookup_result,
    discard_cover_lookup_future,
    finalize_cover_lookup_task_canceled,
    register_cover_lookup_future,
    request_cover_lookup_task_stop,
    update_cover_lookup_task,
    wait_for_cover_lookup_workers,
)
from music_app.services.cover_provider_cache import cover_cache_writable
from music_app.services.cover_provider_candidates import (
    SelectedRemoteImage,
    normalize_remote_image_url,
    selected_remote_image_from_lookup_match,
)
from music_app.services.cover_provider_deadline import (
    cover_lookup_provider_deadline_at as build_cover_lookup_provider_deadline_at,
    cover_lookup_provider_deadline_reached,
)
from music_app.services.cover_provider_registry import (
    COVER_LOOKUP_PROVIDER_REGISTRY,
    CoverLookupProviderQuery,
)
from music_app.services.cover_remote_image_downloads import fetch_remote_image
from music_app.services.cover_workflow import (
    begin_external_cover_write_promotion,
    complete_local_image_promotion,
    download_remote_cover_to_folder,
    prepare_remote_cover_bytes_for_authoritative_write,
    record_external_cover_write,
    resolve_album_write_root_from_track_paths,
    rollback_local_image_promotion,
    run_serialized_cover_selection,
)
from music_app.services.foreground_requests import mark_request_step
from music_app.services.postgres_connections import leased_connection
from music_app.services.user_cover_save import plan_user_cover_file, save_user_cover_file


_LOGGER = logging.getLogger(__name__)
_COVER_LOOKUP_EXECUTOR = create_daemon_executor(max_workers=4, thread_name_prefix="albumhaven-cover-lookup")
_COVER_LOOKUP_SAVE_EXECUTOR = create_daemon_executor(
    max_workers=2,
    thread_name_prefix="albumhaven-cover-save",
)
_COVER_LOOKUP_PROVIDER_EXECUTOR = create_daemon_executor(
    max_workers=4,
    thread_name_prefix="albumhaven-cover-provider",
)
_COVER_LOOKUP_BANDCAMP_EXECUTOR = create_daemon_executor(
    max_workers=4,
    thread_name_prefix="albumhaven-cover-bandcamp",
)
_CANDIDATE_LOOKUP_JOB_CONTRACT = build_cover_lookup_job_contract("candidate_lookup")
_COVER_LOOKUP_ADMISSION_LOCK = Lock()
_COVER_LOOKUP_FINISH_WAIT_SECONDS = 5.0


class CoverLookupFinishingError(RuntimeError):
    pass


_RUNTIME_PHASE_NAMES = ("discovery", "fetch", "scoring", "persistence")


def _new_runtime_phase_metrics() -> tuple[dict[str, float], dict[str, int]]:
    return (
        {phase_name: 0.0 for phase_name in _RUNTIME_PHASE_NAMES},
        {phase_name: 0 for phase_name in _RUNTIME_PHASE_NAMES},
    )


def _runtime_phase_metrics_for_task(task_id: str) -> tuple[dict[str, float], dict[str, int]]:
    timings, counts = _new_runtime_phase_metrics()
    task = cover_lookup_result(task_id)
    stored_timings = task.get("phase_timings_ms") if isinstance(task, dict) else None
    stored_counts = task.get("phase_counts") if isinstance(task, dict) else None
    for phase_name in _RUNTIME_PHASE_NAMES:
        try:
            timings[phase_name] = max(
                0.0,
                float(stored_timings.get(phase_name) or 0.0) if isinstance(stored_timings, dict) else 0.0,
            )
        except (TypeError, ValueError):
            timings[phase_name] = 0.0
        try:
            counts[phase_name] = max(
                0,
                int(stored_counts.get(phase_name) or 0) if isinstance(stored_counts, dict) else 0,
            )
        except (TypeError, ValueError):
            counts[phase_name] = 0
    return timings, counts


def _record_runtime_phase(
    timings: dict[str, float],
    counts: dict[str, int],
    phase_name: str,
    started: float,
    *,
    count: int = 0,
) -> None:
    timings[phase_name] = timings.get(phase_name, 0.0) + max(
        0.0,
        (time.perf_counter() - started) * 1000,
    )
    counts[phase_name] = counts.get(phase_name, 0) + max(0, int(count))


def _runtime_phase_payload(
    timings: dict[str, float],
    counts: dict[str, int],
) -> dict[str, dict[str, float] | dict[str, int]]:
    return {
        "phase_timings_ms": {
            phase_name: round(max(0.0, float(timings.get(phase_name, 0.0))), 2)
            for phase_name in _RUNTIME_PHASE_NAMES
        },
        "phase_counts": {
            phase_name: max(0, int(counts.get(phase_name, 0)))
            for phase_name in _RUNTIME_PHASE_NAMES
        },
    }


def _publish_candidate_runtime_phase_metrics(
    task_id: str,
    *,
    config: Mapping[str, object],
    timings: dict[str, float],
    counts: dict[str, int],
    expected_search_generation: str = "",
) -> None:
    if not cover_lookup_result(task_id):
        return
    _update_candidate_lookup_task(
        task_id,
        config=config,
        **_runtime_phase_payload(timings, counts),
        expected_search_generation=expected_search_generation,
    )


def _publish_save_runtime_phase_metrics(
    task_id: str,
    *,
    config: Mapping[str, object],
    timings: dict[str, float],
    counts: dict[str, int],
) -> None:
    if not cover_lookup_result(task_id):
        return
    update_cover_lookup_task(
        task_id,
        config=config,
        **_runtime_phase_payload(timings, counts),
    )


def _update_candidate_lookup_task(
    task_id: str,
    *,
    config: Mapping[str, object] | None = None,
    **changes,
) -> None:
    if "possible_matches" in changes:
        changes["candidate_updated_at"] = datetime.now(timezone.utc).isoformat()
    update_cover_lookup_task(
        task_id,
        config=config,
        job_contract=_CANDIDATE_LOOKUP_JOB_CONTRACT,
        **changes,
    )


def _path_key(path: Path | object) -> str:
    return os.path.normcase(str(Path(str(path)).resolve(strict=False)))


def _validated_remote_selection_album_root(
    config: dict[str, object],
    album_root,
    requested_track_paths: set[str],
) -> Path | None:
    resolved_album_root = resolve_album_write_root_from_track_paths(
        config,
        requested_track_paths,
    )
    if resolved_album_root is None:
        return None
    if _path_key(resolved_album_root) != _path_key(album_root):
        return None
    return resolved_album_root


def merge_lookup_matches(
    existing: list[dict[str, object]] | None,
    incoming: list[dict[str, object]] | None,
) -> list[dict[str, object]]:
    merged: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in [*(existing or []), *(incoming or [])]:
        if not isinstance(item, dict):
            continue
        key = str(item.get("id") or item.get("url") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(item)
    return merged


def _lookup_match_is_acceptable(match: dict[str, object]) -> bool:
    try:
        candidate = selected_remote_image_from_lookup_match(match)
    except (TypeError, ValueError):
        return False
    return cover_provider_matching.cover_candidate_is_acceptable(candidate)


def queue_cover_lookup_task(
    album: dict[str, object],
    requested_track_paths: set[str],
    manual_urls: list[str] | None = None,
    *,
    config: Mapping[str, object],
    logger,
    user_agent: str | None = None,
    preferred_task_id: str = "",
    allow_preferred_path_rebind: bool = False,
    prepare: Callable[
        [dict[str, object], set[str], Event],
        tuple[dict[str, object], set[str]],
    ]
    | None = None,
) -> str:
    deadline = time.monotonic() + _COVER_LOOKUP_FINISH_WAIT_SECONDS
    while True:
        with _COVER_LOOKUP_ADMISSION_LOCK:
            active_task_id, finishing_task_id = cover_lookup_admission_state(
                requested_track_paths, preferred_task_id=preferred_task_id,
            )
            if active_task_id and (
                not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
                or not cover_lookup_result(active_task_id).get("search_generation")
            ):
                return active_task_id
            if not finishing_task_id:
                task_id, cancel_event, claimed = admit_cover_lookup_task(
                    album,
                    requested_track_paths,
                    manual_urls,
                    config=config,
                    preferred_task_id=preferred_task_id,
                    allow_preferred_path_rebind=allow_preferred_path_rebind,
                )
                if not claimed:
                    return task_id
                resolved_user_agent = str(user_agent or config["MUSICBRAINZ_USER_AGENT"])
                runtime_job = CoverLookupRuntimeJob(
                    task_id,
                    config,
                    logger,
                    resolved_user_agent,
                    album,
                    requested_track_paths,
                    cancel_event,
                    manual_urls,
                    build_cover_lookup_job_contract("candidate_lookup"),
                    search_generation=str(cover_lookup_result(task_id).get("search_generation") or ""),
                )
                future = _COVER_LOOKUP_EXECUTOR.submit(
                    _run_prepared_cover_lookup_job if prepare is not None else _run_cover_lookup_job,
                    runtime_job,
                    *([prepare] if prepare is not None else []),
                )
                register_cover_lookup_future(task_id, future, config=config)
                return task_id
        # A terminal worker may still publish metrics; drain it before resetting its task.
        if not wait_for_cover_lookup_workers(finishing_task_id, max(0.0, deadline - time.monotonic())):
            raise CoverLookupFinishingError("Previous cover search is still finishing. Try again shortly.")


def queue_cover_lookup_save_remote_task(
    task_id: str,
    album_root,
    requested_track_paths: set[str],
    candidate_id: str,
    selected_match: dict[str, object],
    *,
    config: Mapping[str, object],
    logger,
    library_state: dict[str, object],
    user_agent: str | None = None,
    save_generation: str,
    cover_selection_origin: str = "user",
    notification_action_taken: bool = True,
    apply_cover_selection_for_tracks,
    persist_cover_selection_for_tracks=None,
    accepted_order: int | None = None,
) -> None:
    resolved_user_agent = str(user_agent or config["MUSICBRAINZ_USER_AGENT"])
    update_cover_lookup_task(
        task_id,
        config=config,
        status="running",
        progress=100,
        progress_label="Saving art",
        message="Saving selected cover art.",
        result_kind="",
        finished_at=None,
        selected_candidate_id=candidate_id,
        save_generation=save_generation,
        job_contract=build_cover_lookup_job_contract("save_remote_selection"),
    )
    future = _COVER_LOOKUP_SAVE_EXECUTOR.submit(
        _run_cover_lookup_save_remote_task,
        task_id,
        config,
        logger,
        library_state,
        resolved_user_agent,
        album_root,
        requested_track_paths,
        candidate_id,
        selected_remote_image_from_lookup_match(selected_match),
        cover_selection_origin=cover_selection_origin,
        notification_action_taken=notification_action_taken,
        apply_cover_selection_for_tracks=apply_cover_selection_for_tracks,
        persist_cover_selection_for_tracks=persist_cover_selection_for_tracks,
        accepted_order=accepted_order,
    )
    register_cover_lookup_future(task_id, future, config=config)
    track_album_cover_save(album_root, future)


# Each album folder's queued save-remote workers (FTC-COVERS-019). Save answers before its worker downloads,
# writes and selects the cover, so the lookup's next read of that album waits for them instead of showing the
# selection the save replaces. Held in memory only while a worker runs; a finished one forgets itself.
_ALBUM_COVER_SAVES: dict[str, set[Future]] = {}
_ALBUM_COVER_SAVES_LOCK = Lock()


def _album_cover_save_key(album_root) -> str:
    return os.path.normcase(os.path.normpath(str(album_root)))


def track_album_cover_save(album_root, future: Future) -> None:
    key = _album_cover_save_key(album_root)
    with _ALBUM_COVER_SAVES_LOCK:
        _ALBUM_COVER_SAVES.setdefault(key, set()).add(future)

    def forget(finished: Future) -> None:
        with _ALBUM_COVER_SAVES_LOCK:
            saves = _ALBUM_COVER_SAVES.get(key)
            if saves is not None:
                saves.discard(finished)
                if not saves:
                    del _ALBUM_COVER_SAVES[key]

    future.add_done_callback(forget)


def pending_album_cover_saves(album_root) -> list[Future]:
    with _ALBUM_COVER_SAVES_LOCK:
        return list(_ALBUM_COVER_SAVES.get(_album_cover_save_key(album_root), ()))


def _run_cover_lookup_job(runtime_job: CoverLookupRuntimeJob) -> None:
    provider_deadline_at = build_cover_lookup_provider_deadline_at(runtime_job.config)
    _run_cover_lookup_task(
        runtime_job.task_id,
        runtime_job.config,
        runtime_job.logger,
        runtime_job.user_agent,
        runtime_job.album,
        runtime_job.requested_track_paths,
        runtime_job.cancel_event,
        runtime_job.manual_urls,
        provider_deadline_at=provider_deadline_at,
        search_generation=getattr(runtime_job, "search_generation", ""),
    )


def _run_prepared_cover_lookup_job(
    runtime_job: CoverLookupRuntimeJob,
    prepare: Callable[
        [dict[str, object], set[str], Event],
        tuple[dict[str, object], set[str]],
    ],
) -> None:
    try:
        album, track_paths = prepare(
            runtime_job.album,
            runtime_job.requested_track_paths,
            runtime_job.cancel_event,
        )
    except Exception as exc:
        log_app_event(
            runtime_job.config,
            runtime_job.logger,
            "Cover lookup preparation failed",
            level="error",
            task_id=runtime_job.task_id,
            error=str(exc),
        )
        _update_candidate_lookup_task(
            runtime_job.task_id,
            config=runtime_job.config,
            expected_search_generation=runtime_job.search_generation,
            status="failed",
            progress=100,
            progress_label="Failed",
            finished_at=datetime.now(timezone.utc).isoformat(),
            message=str(exc),
        )
        return
    if runtime_job.cancel_event.is_set():
        return
    _update_candidate_lookup_task(
        runtime_job.task_id,
        config=runtime_job.config,
        expected_search_generation=runtime_job.search_generation,
        artist=str(album.get("album_artist") or ""),
        album=str(album.get("name") or album.get("album") or ""),
        year=album.get("year"),
        album_payload=album,
        track_paths=sorted(track_paths),
    )
    _run_cover_lookup_job(
        replace(
            runtime_job,
            album=album,
            requested_track_paths=track_paths,
        )
    )


_COVER_ART_ARCHIVE_IMAGE = re.compile(
    r"https?://coverartarchive\.org/release/([0-9a-f-]{36})/(\d+)(?:-(250|500|1200))?\.(jpg|png|gif)", re.I)


def cover_art_archive_store_url(image_url: str) -> str:
    """Where the Cover Art Archive keeps this picture; '' for any other address.

    The archive's own address answers only with a redirect there, and takes 7 to 12 seconds to do so (2026-12-30).
    """
    found = _COVER_ART_ARCHIVE_IMAGE.fullmatch(image_url)
    if not found:
        return ""
    release, picture, size, extension = found.groups()
    name = f"{picture}_thumb{size}.jpg" if size else f"{picture}.{extension}"
    return f"https://archive.org/download/mbid-{release}/mbid-{release}-{name}"


def fetch_remote_cover_bytes(
    image_url: str,
    *,
    config: Mapping[str, object] | None = None,
    user_agent: str | None = None,
) -> tuple[bytes | None, str | None]:
    normalized_url = normalize_remote_image_url(image_url)
    resolved_user_agent = user_agent
    if resolved_user_agent is None and config is not None:
        resolved_user_agent = str(config["MUSICBRAINZ_USER_AGENT"])
    if resolved_user_agent is None:
        raise ValueError("fetch_remote_cover_bytes requires explicit config or user_agent")
    for address in filter(None, (cover_art_archive_store_url(normalized_url), normalized_url)):
        result = fetch_remote_image(
            address,
            user_agent=resolved_user_agent,
            service="manual-remote",
            context=f"remote-image:{normalized_url}",
        )
        if result.payload is not None:
            break
    return result.payload, result.mime_type


# Every Cover Look Up open downloaded each remote card's image from its
# provider again. The proxy keeps recent images in a bounded in-process cache
# (provider images are re-fetchable, so nothing is persisted); failures are not
# cached, so a retry still reaches the provider.
_REMOTE_IMAGE_CACHE_MAX_BYTES = 64 * 1024 * 1024
_REMOTE_IMAGE_CACHE: OrderedDict[str, tuple[bytes, str | None]] = OrderedDict()
_REMOTE_IMAGE_CACHE_BYTES = 0
_REMOTE_IMAGE_CACHE_LOCK = Lock()


# Apple, Deezer and YouTube Music offer no thumbnail, so a REMOTE card received the full original
# (Apple up to 6 MB). A card asks for this edge instead; the lightbox still opens the original.
REMOTE_COVER_PREVIEW_EDGE = 480


def remote_cover_preview(payload: bytes, mime_type: str | None) -> tuple[bytes, str | None]:
    """The card-sized preview of a remote image; anything Pillow cannot shrink is served as it came."""
    edge = REMOTE_COVER_PREVIEW_EDGE
    try:
        with Image.open(BytesIO(payload)) as image:
            if max(image.size) <= edge or getattr(image, "is_animated", False):
                return payload, mime_type
            if image.format == "JPEG":
                image.draft("RGB", (edge, edge))
            image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            # The re-encoded preview carries no EXIF, so it is turned the way a browser shows the original.
            preview = ImageOps.exif_transpose(image)
            alpha = "A" in preview.getbands() or "transparency" in preview.info
            output = BytesIO()
            if alpha:
                preview.convert("RGBA").save(output, "WEBP", quality=85)
                return output.getvalue(), "image/webp"
            preview.convert("RGB").save(output, "JPEG", quality=85)
            return output.getvalue(), "image/jpeg"
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return payload, mime_type


def _remote_image_cache_key(image_url: str, preview: bool) -> str:
    key = normalize_remote_image_url(image_url)
    return f"preview:{key}" if preview else key


def cached_remote_cover_image(image_url: str, *, preview: bool = False) -> tuple[bytes, str | None] | None:
    key = _remote_image_cache_key(image_url, preview)
    with _REMOTE_IMAGE_CACHE_LOCK:
        cached = _REMOTE_IMAGE_CACHE.get(key)
        if cached is not None:
            _REMOTE_IMAGE_CACHE.move_to_end(key)
        return cached


def remember_remote_cover_image(
    image_url: str, payload: bytes, mime_type: str | None, *, preview: bool = False,
) -> None:
    global _REMOTE_IMAGE_CACHE_BYTES
    key = _remote_image_cache_key(image_url, preview)
    with _REMOTE_IMAGE_CACHE_LOCK:
        previous = _REMOTE_IMAGE_CACHE.pop(key, None)
        if previous is not None:
            _REMOTE_IMAGE_CACHE_BYTES -= len(previous[0])
        _REMOTE_IMAGE_CACHE[key] = (payload, mime_type)
        _REMOTE_IMAGE_CACHE_BYTES += len(payload)
        while _REMOTE_IMAGE_CACHE_BYTES > _REMOTE_IMAGE_CACHE_MAX_BYTES and len(_REMOTE_IMAGE_CACHE) > 1:
            _evicted_key, evicted = _REMOTE_IMAGE_CACHE.popitem(last=False)
            _REMOTE_IMAGE_CACHE_BYTES -= len(evicted[0])


# The memory above empties when the app restarts, so every card of the next Cover Look Up waited on its
# provider again (seconds each). Card previews are also kept as one Postgres row per image (migration 0301),
# read by key; a browse-only app reads them but never writes. A preview Pillow could not shrink (animated,
# undecodable) is served as it came but never stored, so a row stays card-sized. Each write first deletes a
# bounded batch of rows older than REMOTE_PREVIEW_TTL through the updated_at index (migration 0313); a
# deleted preview is fetched from its provider again on the next open.
_STORED_REMOTE_PREVIEW_MAX_BYTES = 1024 * 1024
REMOTE_PREVIEW_TTL = "30 days"
_EXPIRED_REMOTE_PREVIEWS_PER_WRITE = 100
_SELECT_REMOTE_PREVIEW_SQL = "select payload, mime_type from library.remote_cover_previews where cache_key = %s"
_DELETE_EXPIRED_REMOTE_PREVIEWS_SQL = """
    delete from library.remote_cover_previews
    where cache_key in (
      select cache_key from library.remote_cover_previews
      where updated_at < now() - %s::interval
      order by updated_at
      limit %s
    )
"""
_UPSERT_REMOTE_PREVIEW_SQL = """
    insert into library.remote_cover_previews (cache_key, payload, mime_type, updated_at)
    values (%s, %s, %s, now())
    on conflict (cache_key) do update
    set payload = excluded.payload, mime_type = excluded.mime_type, updated_at = excluded.updated_at
"""


def _remote_preview_row_key(image_url: str) -> str:
    return hashlib.sha256(normalize_remote_image_url(image_url).encode("utf-8")).hexdigest()


def _stored_remote_cover_preview(database_url: str, image_url: str, connect) -> tuple[bytes, str | None] | None:
    try:
        with connect(database_url) as connection:
            row = connection.execute(_SELECT_REMOTE_PREVIEW_SQL, (_remote_preview_row_key(image_url),)).fetchone()
    except Exception:
        _LOGGER.warning("Remote cover preview read failed", exc_info=True)
        return None
    if row is None:
        return None
    payload, mime_type = (row["payload"], row["mime_type"]) if isinstance(row, Mapping) else row
    return bytes(payload), mime_type


def _store_remote_cover_preview(database_url: str, image_url: str, preview: tuple[bytes, str | None], connect) -> None:
    try:
        with connect(database_url) as connection:
            connection.execute(
                _DELETE_EXPIRED_REMOTE_PREVIEWS_SQL, (REMOTE_PREVIEW_TTL, _EXPIRED_REMOTE_PREVIEWS_PER_WRITE),
            )
            connection.execute(_UPSERT_REMOTE_PREVIEW_SQL, (_remote_preview_row_key(image_url), *preview))
    except Exception:
        _LOGGER.warning("Remote cover preview write failed", exc_info=True)


def kept_remote_cover_card_preview(
    image_url: str, *, config: Mapping[str, object], connect=None,
) -> tuple[bytes, str | None] | None:
    """A card preview this app already has, in this process or its stored row; never asks the provider."""
    cached = cached_remote_cover_image(image_url, preview=True)
    if cached is not None:
        return cached
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    stored = _stored_remote_cover_preview(database_url, image_url, connect or leased_connection) if database_url else None
    mark_request_step("remote_cover_row_read")
    if stored is not None:
        remember_remote_cover_image(image_url, *stored, preview=True)
    return stored


def remote_cover_card_preview(
    image_url: str,
    *,
    config: Mapping[str, object],
    connect=None,
    fetch=None,
) -> tuple[bytes | None, str | None]:
    """A remote candidate's card preview: from this process, else its stored row, else its provider."""
    connect = connect or leased_connection
    kept = kept_remote_cover_card_preview(image_url, config=config, connect=connect)
    if kept is not None:
        return kept
    original = cached_remote_cover_image(image_url)
    if original is None:
        original = (fetch or fetch_remote_cover_bytes)(
            image_url, config=config, user_agent=str(config["MUSICBRAINZ_USER_AGENT"]),
        )
        if original[0] is None:
            return None, None
        mark_request_step("remote_cover_downloaded")
        # The lightbox opens this original after its card, so it stays remembered too.
        remember_remote_cover_image(image_url, *original)
    return remember_remote_cover_card_preview(image_url, original, config=config, connect=connect)


def remember_remote_cover_card_preview(
    image_url: str,
    original: tuple[bytes, str | None],
    *,
    config: Mapping[str, object],
    connect=None,
) -> tuple[bytes, str | None]:
    """Shrink an already downloaded original into its card preview and keep it in this process and its row."""
    preview = remote_cover_preview(*original)
    mark_request_step("remote_cover_shrunk")
    remember_remote_cover_image(image_url, *preview, preview=True)
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if database_url and cover_cache_writable(config) and len(preview[0]) <= _STORED_REMOTE_PREVIEW_MAX_BYTES:
        _store_remote_cover_preview(database_url, image_url, preview, connect or leased_connection)
        mark_request_step("remote_cover_row_written")
    return preview


_REMOTE_PREVIEW_PREPARATION_EXECUTOR = create_daemon_executor(
    max_workers=2,
    thread_name_prefix="albumhaven-cover-preview",
)


def _remote_card_image_urls(candidates) -> list[str]:
    """The image each REMOTE card shows, as the gallery asks for it (its thumbnail, else its original)."""
    urls = []
    for candidate in candidates or ():
        if not isinstance(candidate, Mapping):
            continue
        url = str(candidate.get("thumbnail_url") or candidate.get("url") or "").strip()
        if url and url not in urls:
            urls.append(url)
    return urls


def prepare_remote_cover_card_previews(candidates, *, config: Mapping[str, object]) -> None:
    """After a lookup finishes, its cards' previews are stored in the background, so the first opening of
    its notification reads rows instead of waiting on every provider. Failures are left to that opening."""
    if not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip() or not cover_cache_writable(config):
        return
    for url in _remote_card_image_urls(candidates):
        _REMOTE_PREVIEW_PREPARATION_EXECUTOR.submit(_prepare_remote_cover_card_preview, url, config)


def _prepare_remote_cover_card_preview(image_url: str, config: Mapping[str, object]) -> None:
    try:
        remote_cover_card_preview(image_url, config=config)
    except Exception:
        _LOGGER.debug("Remote cover preview preparation failed", exc_info=True)


def _callback_accepts_parameter(callback, parameter_name: str) -> bool:
    try:
        signature = inspect.signature(callback)
    except (TypeError, ValueError):
        return False
    return parameter_name in signature.parameters


def _provider_call_kwargs(
    callback,
    *,
    cancel_event: Event,
    deadline_at: float,
) -> dict[str, object]:
    kwargs: dict[str, object] = {}
    if _callback_accepts_parameter(callback, "should_cancel"):
        def should_cancel(event: Event) -> bool:
            return event.is_set() or cover_lookup_provider_deadline_reached(deadline_at)

        kwargs["should_cancel"] = MethodType(should_cancel, cancel_event)
    if _callback_accepts_parameter(callback, "deadline_at"):
        kwargs["deadline_at"] = deadline_at
    return kwargs


def _terminalize_canceled_cover_lookup_task(
    task_id: str,
    *,
    config: Mapping[str, object],
    candidate_publisher: object | None,
    candidate_snapshot_published: bool,
    close_candidate_publication: Callable[[], None] | None = None,
    expected_search_generation: str = "",
) -> None:
    if close_candidate_publication is not None:
        close_candidate_publication()
    if candidate_publisher is not None and candidate_snapshot_published:
        try:
            candidate_publisher.fail()
        except Exception:
            pass
    finalize_cover_lookup_task_canceled(
        task_id, config=config, expected_search_generation=expected_search_generation,
    )


def _run_provider_call_until_deadline(
    callback: Callable[[], object],
    *,
    deadline_at: float,
    cancel_event: Event,
    fallback: object,
) -> tuple[object, bool]:
    if cancel_event.is_set():
        return fallback, False
    if cover_lookup_provider_deadline_reached(deadline_at):
        return fallback, True

    future = _COVER_LOOKUP_PROVIDER_EXECUTOR.submit(callback)
    return _await_provider_future_until_deadline(
        future,
        deadline_at=deadline_at,
        cancel_event=cancel_event,
        fallback=fallback,
    )


def _await_provider_future_until_deadline(
    future,
    *,
    deadline_at: float,
    cancel_event: Event,
    fallback: object,
) -> tuple[object, bool]:
    while True:
        remaining_seconds = max(0.0, deadline_at - time.perf_counter())
        try:
            return future.result(timeout=min(0.05, remaining_seconds)), False
        except FutureTimeoutError:
            if future.done():
                return future.result(), False
        if cancel_event.is_set():
            future.cancel()
            return fallback, False
        if cover_lookup_provider_deadline_reached(deadline_at):
            future.cancel()
            return fallback, True


def _apply_cover_selection_for_tracks(
    apply_cover_selection_for_tracks,
    track_paths: set[str],
    *,
    config: Mapping[str, object],
    logger,
    library_state: dict[str, object],
    committed: bool = False,
    **changes,
):
    """Applies the selection to the runtime state. A `committed` selection (already persisted) answers with its
    albums read back by key (design slice 3), never from the runtime mirror, which a worker-run scan never fills."""
    dependency_kwargs: dict[str, object] = {}
    if _callback_accepts_parameter(apply_cover_selection_for_tracks, "config"):
        dependency_kwargs["config"] = config
    if _callback_accepts_parameter(apply_cover_selection_for_tracks, "logger"):
        dependency_kwargs["logger"] = logger
    if _callback_accepts_parameter(apply_cover_selection_for_tracks, "library_state"):
        dependency_kwargs["library_state"] = library_state
    applied = apply_cover_selection_for_tracks(track_paths, **changes, **dependency_kwargs)
    from music_app.services.library_browse_postgres import (
        PostgresLibraryBrowseRepository,
        is_library_browse_postgres_available,
    )

    if not committed or not is_library_browse_postgres_available(dict(config)):
        return applied
    repository = PostgresLibraryBrowseRepository(dict(config))
    return (repository.build_album_payloads_by_track_paths(set(track_paths)),
            repository.build_problematic_album_payload_by_track_paths(set(track_paths)))


def _run_cover_lookup_task(
    task_id: str,
    config: Mapping[str, object],
    logger,
    user_agent: str,
    album: dict[str, object],
    requested_track_paths: set[str],
    cancel_event: Event,
    manual_urls: list[str] | None = None,
    *,
    provider_deadline_at: float | None = None,
    search_generation: str = "",
) -> None:
    update_candidate = partial(_update_candidate_lookup_task, expected_search_generation=search_generation)
    publish_metrics = partial(_publish_candidate_runtime_phase_metrics, expected_search_generation=search_generation)
    terminalize_canceled = partial(_terminalize_canceled_cover_lookup_task, expected_search_generation=search_generation)
    phase_timings, phase_counts = _new_runtime_phase_metrics()
    candidate_publisher = None
    candidate_snapshot_published = False
    candidate_snapshot_diagnostic = ""
    retained_candidates = list(cover_lookup_result(task_id).get("possible_matches") or [])
    try:
        repository = AlbumCoverCandidateSnapshotRepository(
            config, **({"task_id": task_id} if search_generation else {}),
        )
        album_id = int(album.get("id") or 0)
        if album_id <= 0:
            album_id = int(
                repository.resolve_album_id_for_track_paths(
                    track_paths=requested_track_paths
                )
                or 0
            )
        if album_id > 0:
            candidate_publisher = AlbumCoverCandidatePublisher(
                repository,
                album_id=album_id,
                search_generation=search_generation or task_id,
                search_kind="manual",
            )
    except Exception:
        candidate_publisher = None
        candidate_snapshot_diagnostic = "durable_candidate_persistence_failed"

    def publish_candidate_snapshot(candidates: list[dict[str, object]]) -> list[dict[str, object]]:
        """Persist candidates and return them in the order the reopened snapshot shows them."""
        nonlocal candidate_publisher, candidate_snapshot_diagnostic
        nonlocal candidate_snapshot_published
        if candidate_publisher is None or not candidates:
            return candidates
        try:
            candidate_snapshot_published = bool(
                candidate_publisher.publish_candidates(
                    merge_lookup_matches(retained_candidates, candidates),
                    preserve_order=bool(retained_candidates),
                )
            ) or candidate_snapshot_published
        except Exception:
            candidate_publisher = None
            candidate_snapshot_diagnostic = "durable_candidate_persistence_failed"
            return candidates
        return candidate_publisher.display_ordered(candidates)

    def candidate_snapshot_changes() -> dict[str, object]:
        if candidate_snapshot_diagnostic:
            return {"candidate_snapshot_diagnostic": candidate_snapshot_diagnostic}
        # The notification shows the snapshot's best candidate, the one the lookup suggests.
        best_candidate_id = candidate_publisher.best_candidate_id if candidate_snapshot_published else None
        return {"best_candidate_id": best_candidate_id} if best_candidate_id else {}

    provider_deadline_at = (
        float(provider_deadline_at)
        if provider_deadline_at is not None
        else build_cover_lookup_provider_deadline_at(config)
    )
    provider_deadline_exhausted = False
    progressive_candidates_lock = Lock()
    candidate_publication_closed = Event()

    def close_candidate_publication() -> None:
        with progressive_candidates_lock:
            candidate_publication_closed.set()

    try:
        if cancel_event.is_set():
            terminalize_canceled(
                task_id,
                config=config,
                candidate_publisher=candidate_publisher,
                candidate_snapshot_published=candidate_snapshot_published,
                close_candidate_publication=close_candidate_publication,
            )
            return
        log_app_event(
            config,
            logger,
            "Cover lookup task started",
            level="info",
            task_id=task_id,
            artist=str(album.get("album_artist") or ""),
            album=str(album.get("name") or album.get("album") or ""),
            year=album.get("year"),
            edition=str(album.get("edition") or ""),
            track_count=len(requested_track_paths),
        )
        publish_candidate_snapshot(retained_candidates)
        update_candidate(
            task_id,
            config=config,
            status="running",
            progress=12,
            progress_label="Searching music services...",
        )
        if cancel_event.is_set():
            terminalize_canceled(
                task_id,
                config=config,
                candidate_publisher=candidate_publisher,
                candidate_snapshot_published=candidate_snapshot_published,
                close_candidate_publication=close_candidate_publication,
            )
            return
        update_candidate(
            task_id,
            config=config,
            progress=52,
            progress_label="Collecting service matches...",
        )
        lookup_query = CoverLookupProviderQuery(
            artist=str(album.get("album_artist") or ""),
            album=str(album.get("name") or album.get("album") or ""),
            edition=str(album.get("edition") or "").strip() or None,
            year=int(album.get("year")) if isinstance(album.get("year"), int) else None,
            user_agent=user_agent,
            enabled_provider_groups=config.get("COVER_PROVIDER_GROUPS"),
            enabled_music_services=config.get("ENABLED_MUSIC_SERVICES"),
        )
        bandcamp_search = COVER_LOOKUP_PROVIDER_REGISTRY.search_bandcamp_matches
        bandcamp_stop_event = Event()
        bandcamp_search_kwargs = _provider_call_kwargs(
            bandcamp_search,
            cancel_event=cancel_event,
            deadline_at=provider_deadline_at,
        )
        bandcamp_should_cancel = bandcamp_search_kwargs.get("should_cancel")
        if callable(bandcamp_should_cancel):
            bandcamp_search_kwargs["should_cancel"] = lambda: (
                bandcamp_stop_event.is_set()
                or bandcamp_should_cancel()
            )
        bandcamp_future = _COVER_LOOKUP_BANDCAMP_EXECUTOR.submit(
            lambda: bandcamp_search(
                lookup_query,
                **bandcamp_search_kwargs,
            )
        )
        progressive_service_candidates: list[dict[str, object]] = []
        progressive_later_candidates: list[dict[str, object]] = []
        progressive_candidate_signature: tuple[str, ...] = ()

        def publish_progressive_candidates() -> None:
            nonlocal progressive_candidate_signature
            with progressive_candidates_lock:
                candidates = merge_lookup_matches(
                    progressive_service_candidates,
                    progressive_later_candidates,
                )
                signature = tuple(
                    str(candidate.get("id") or candidate.get("url") or "")
                    for candidate in candidates
                )
                if not candidates or signature == progressive_candidate_signature:
                    return
                progressive_candidate_signature = signature
                if cancel_event.is_set() or candidate_publication_closed.is_set():
                    return
                candidates = publish_candidate_snapshot(candidates)
                update_candidate(
                    task_id,
                    config=config,
                    possible_matches=merge_lookup_matches(retained_candidates, candidates),
                    **candidate_snapshot_changes(),
                )

        def retain_later_candidates(
            discogs_candidates: list[dict[str, object]],
            archive_candidates: list[dict[str, object]],
        ) -> None:
            with progressive_candidates_lock:
                progressive_later_candidates[:] = merge_lookup_matches(
                    discogs_candidates,
                    archive_candidates,
                )
            publish_progressive_candidates()

        later_provider_search = (
            COVER_LOOKUP_PROVIDER_REGISTRY.search_discogs_and_cover_art_archive_matches
        )
        later_provider_search_kwargs = _provider_call_kwargs(
            later_provider_search,
            cancel_event=cancel_event,
            deadline_at=provider_deadline_at,
        )
        if _callback_accepts_parameter(later_provider_search, "on_candidates"):
            later_provider_search_kwargs["on_candidates"] = retain_later_candidates
        later_provider_future = _COVER_LOOKUP_PROVIDER_EXECUTOR.submit(
            lambda: later_provider_search(
                lookup_query,
                **later_provider_search_kwargs,
            )
        )
        phase_started = time.perf_counter()
        service_search = COVER_LOOKUP_PROVIDER_REGISTRY.search_music_service_matches

        def retain_service_candidates(candidates: list[dict[str, object]]) -> None:
            with progressive_candidates_lock:
                progressive_service_candidates[:] = merge_lookup_matches(
                    progressive_service_candidates,
                    candidates,
                )
            publish_progressive_candidates()

        service_search_kwargs = _provider_call_kwargs(
            service_search,
            cancel_event=cancel_event,
            deadline_at=provider_deadline_at,
        )
        if _callback_accepts_parameter(service_search, "on_candidates"):
            service_search_kwargs["on_candidates"] = retain_service_candidates
        service_result, service_timed_out = _run_provider_call_until_deadline(
            lambda: service_search(
                lookup_query,
                manual_urls=manual_urls,
                **service_search_kwargs,
            ),
            deadline_at=provider_deadline_at,
            cancel_event=cancel_event,
            fallback=([], []),
        )
        service_candidates, manual_candidates = service_result
        if service_timed_out and not service_candidates:
            with progressive_candidates_lock:
                service_candidates = list(progressive_service_candidates)
        provider_deadline_exhausted = (
            service_timed_out
            or cover_lookup_provider_deadline_reached(provider_deadline_at)
        )
        _record_runtime_phase(
            phase_timings,
            phase_counts,
            "discovery",
            phase_started,
            count=len(service_candidates) + len(manual_candidates),
        )
        if cancel_event.is_set():
            terminalize_canceled(
                task_id,
                config=config,
                candidate_publisher=candidate_publisher,
                candidate_snapshot_published=candidate_snapshot_published,
                close_candidate_publication=close_candidate_publication,
            )
            return
        phase_started = time.perf_counter()
        combined_service_candidates = merge_lookup_matches(service_candidates, manual_candidates)
        _record_runtime_phase(
            phase_timings,
            phase_counts,
            "scoring",
            phase_started,
            count=len(combined_service_candidates),
        )
        phase_started = time.perf_counter()
        with progressive_candidates_lock:
            progressive_service_candidates[:] = combined_service_candidates
        publish_progressive_candidates()
        _record_runtime_phase(phase_timings, phase_counts, "persistence", phase_started, count=1)
        publish_metrics(
            task_id,
            config=config,
            timings=phase_timings,
            counts=phase_counts,
        )
        log_app_event(
            config,
            logger,
            "Cover lookup service candidates collected",
            level="info",
            task_id=task_id,
            artist=str(album.get("album_artist") or ""),
            album=str(album.get("name") or album.get("album") or ""),
            candidate_count=len(combined_service_candidates),
            manual_candidate_count=len(manual_candidates),
        )
        update_candidate(
            task_id,
            config=config,
            progress=62,
            progress_label="Checking Bandcamp...",
        )
        phase_started = time.perf_counter()
        bandcamp_candidates: list[dict[str, object]] = []
        collect_bandcamp_result = bandcamp_future.done() or (
            not combined_service_candidates
            and not provider_deadline_exhausted
        )
        if not collect_bandcamp_result and not provider_deadline_exhausted:
            try:
                bandcamp_candidates = bandcamp_future.result(timeout=0.02)
                collect_bandcamp_result = True
            except FutureTimeoutError:
                pass
        if collect_bandcamp_result:
            bandcamp_timed_out = False
            if not bandcamp_candidates:
                bandcamp_result, bandcamp_timed_out = _await_provider_future_until_deadline(
                    bandcamp_future,
                    deadline_at=provider_deadline_at,
                    cancel_event=cancel_event,
                    fallback=[],
                )
                bandcamp_candidates = bandcamp_result
            provider_deadline_exhausted = (
                bandcamp_timed_out
                or cover_lookup_provider_deadline_reached(provider_deadline_at)
            )
        else:
            bandcamp_stop_event.set()
            bandcamp_future.cancel()
        _record_runtime_phase(
            phase_timings,
            phase_counts,
            "discovery",
            phase_started,
            count=len(bandcamp_candidates),
        )
        if cancel_event.is_set():
            terminalize_canceled(
                task_id,
                config=config,
                candidate_publisher=candidate_publisher,
                candidate_snapshot_published=candidate_snapshot_published,
                close_candidate_publication=close_candidate_publication,
            )
            return
        phase_started = time.perf_counter()
        combined_service_candidates = merge_lookup_matches(combined_service_candidates, bandcamp_candidates)
        _record_runtime_phase(
            phase_timings,
            phase_counts,
            "scoring",
            phase_started,
            count=len(combined_service_candidates),
        )
        phase_started = time.perf_counter()
        with progressive_candidates_lock:
            progressive_service_candidates[:] = combined_service_candidates
        publish_progressive_candidates()
        _record_runtime_phase(phase_timings, phase_counts, "persistence", phase_started, count=1)
        publish_metrics(
            task_id,
            config=config,
            timings=phase_timings,
            counts=phase_counts,
        )
        log_app_event(
            config,
            logger,
            "Cover lookup Bandcamp search completed",
            level="info",
            task_id=task_id,
            artist=str(album.get("album_artist") or ""),
            album=str(album.get("name") or album.get("album") or ""),
            candidate_count=len(bandcamp_candidates),
        )
        if cancel_event.is_set():
            terminalize_canceled(
                task_id,
                config=config,
                candidate_publisher=candidate_publisher,
                candidate_snapshot_published=candidate_snapshot_published,
                close_candidate_publication=close_candidate_publication,
            )
            return
        update_candidate(
            task_id,
            config=config,
            progress=72,
            progress_label="Searching Discogs and Cover Art Archive...",
        )
        phase_started = time.perf_counter()
        discogs_candidates: list[dict[str, object]] = []
        archive_candidates: list[dict[str, object]] = []
        later_provider_result, later_provider_timed_out = _await_provider_future_until_deadline(
            later_provider_future,
            deadline_at=provider_deadline_at,
            cancel_event=cancel_event,
            fallback=([], []),
        )
        discogs_candidates, archive_candidates = later_provider_result
        provider_deadline_exhausted = (
            provider_deadline_exhausted
            or later_provider_timed_out
            or cover_lookup_provider_deadline_reached(provider_deadline_at)
        )
        _record_runtime_phase(
            phase_timings,
            phase_counts,
            "discovery",
            phase_started,
            count=len(discogs_candidates) + len(archive_candidates),
        )
        log_app_event(
            config,
            logger,
            "Cover lookup CAA search completed",
            level="info",
            task_id=task_id,
            artist=lookup_query.artist,
            album=lookup_query.album,
            candidate_count=len(archive_candidates),
        )
        log_app_event(
            config,
            logger,
            "Cover lookup Discogs search completed",
            level="info",
            task_id=task_id,
            artist=lookup_query.artist,
            album=lookup_query.album,
            candidate_count=len(discogs_candidates),
        )
        if cancel_event.is_set():
            terminalize_canceled(
                task_id,
                config=config,
                candidate_publisher=candidate_publisher,
                candidate_snapshot_published=candidate_snapshot_published,
                close_candidate_publication=close_candidate_publication,
            )
            return
        phase_started = time.perf_counter()
        combined_candidates = merge_lookup_matches(combined_service_candidates, discogs_candidates)
        combined_candidates = merge_lookup_matches(combined_candidates, archive_candidates)
        _record_runtime_phase(
            phase_timings,
            phase_counts,
            "scoring",
            phase_started,
            count=len(combined_candidates),
        )
        combined_candidates = publish_candidate_snapshot(combined_candidates)
        update_candidate(
            task_id,
            config=config,
            possible_matches=merge_lookup_matches(retained_candidates, combined_candidates),
            **candidate_snapshot_changes(),
        )
        artist_website_candidates: list[dict[str, object]] = []
        if not provider_deadline_exhausted:
            update_candidate(
                task_id,
                config=config,
                progress=78,
                progress_label="Checking artist website...",
            )
            phase_started = time.perf_counter()
            artist_website_search = COVER_LOOKUP_PROVIDER_REGISTRY.search_artist_website_matches
            artist_website_result, artist_website_timed_out = _run_provider_call_until_deadline(
                lambda: artist_website_search(
                    lookup_query,
                    **_provider_call_kwargs(
                        artist_website_search,
                        cancel_event=cancel_event,
                        deadline_at=provider_deadline_at,
                    ),
                ),
                deadline_at=provider_deadline_at,
                cancel_event=cancel_event,
                fallback=[],
            )
            artist_website_candidates = artist_website_result
            provider_deadline_exhausted = (
                artist_website_timed_out
                or cover_lookup_provider_deadline_reached(provider_deadline_at)
            )
            _record_runtime_phase(
                phase_timings,
                phase_counts,
                "discovery",
                phase_started,
                count=len(artist_website_candidates),
            )
            if cancel_event.is_set():
                terminalize_canceled(
                    task_id,
                    config=config,
                    candidate_publisher=candidate_publisher,
                    candidate_snapshot_published=candidate_snapshot_published,
                    close_candidate_publication=close_candidate_publication,
                )
                return
            log_app_event(
                config,
                logger,
                "Cover lookup artist website search completed",
                level="info",
                task_id=task_id,
                artist=lookup_query.artist,
                album=lookup_query.album,
                candidate_count=len(artist_website_candidates),
            )
            phase_started = time.perf_counter()
            combined_candidates = merge_lookup_matches(combined_candidates, artist_website_candidates)
            _record_runtime_phase(
                phase_timings,
                phase_counts,
                "scoring",
                phase_started,
                count=len(combined_candidates),
            )
            combined_candidates = publish_candidate_snapshot(combined_candidates)
            update_candidate(
                task_id,
                config=config,
                possible_matches=merge_lookup_matches(retained_candidates, combined_candidates),
                **candidate_snapshot_changes(),
            )
        # Decided under the task lock: a cancel accepted before this ends the search canceled, and one after it
        # answers that the search had already finished, never "Canceling..." on a finished search.
        if not claim_cover_lookup_completion(task_id, cancel_event):
            terminalize_canceled(
                task_id,
                config=config,
                candidate_publisher=candidate_publisher,
                candidate_snapshot_published=candidate_snapshot_published,
                close_candidate_publication=close_candidate_publication,
            )
            return
        if provider_deadline_exhausted:
            log_app_event(
                config,
                logger,
                "Cover lookup provider deadline reached",
                level="info",
                task_id=task_id,
                artist=lookup_query.artist,
                album=lookup_query.album,
                candidate_count=len(combined_candidates),
            )
        # An empty retry has no replacement inventory. Keep already discovered
        # artwork available when providers return nothing or time out.
        combined_candidates = combined_candidates or retained_candidates
        caa_empty_notice = not archive_candidates
        close_candidate_publication()
        if candidate_publisher is not None and candidate_snapshot_published:
            try:
                if retained_candidates:
                    candidate_publisher.complete(final_candidates=combined_candidates)
                else:
                    candidate_publisher.complete()
            except Exception:
                candidate_snapshot_diagnostic = "durable_candidate_persistence_failed"
        phase_started = time.perf_counter()
        update_candidate(
            task_id,
            config=config,
            status="completed",
            progress=100,
            progress_label="Completed",
            finished_at=datetime.now(timezone.utc).isoformat(),
            message=(
                "Possible matches are ready."
                if combined_candidates
                else "We cannot guarantee Cover Art Archive results. Its API is flaky, you can try doing the same search later and might see good matches here"
            )
            if caa_empty_notice
            else ("Possible matches are ready." if combined_candidates else "No better results found on the Internet."),
            result_kind="possible-matches" if combined_candidates else "no-results",
            possible_matches=combined_candidates,
            caa_empty_notice=caa_empty_notice,
            **candidate_snapshot_changes(),
        )
        _record_runtime_phase(phase_timings, phase_counts, "persistence", phase_started, count=1)
        publish_metrics(
            task_id,
            config=config,
            timings=phase_timings,
            counts=phase_counts,
        )
        if candidate_snapshot_published:
            prepare_remote_cover_card_previews(combined_candidates, config=config)
    except Exception as exc:
        close_candidate_publication()
        if candidate_publisher is not None and candidate_snapshot_published:
            try:
                candidate_publisher.fail()
            except Exception:
                candidate_snapshot_diagnostic = "durable_candidate_persistence_failed"
        log_app_event(
            config,
            logger,
            "Cover lookup task failed",
            level="error",
            task_id=task_id,
            artist=str(album.get("album_artist") or ""),
            album=str(album.get("name") or album.get("album") or ""),
            error=str(exc),
        )
        phase_started = time.perf_counter()
        update_candidate(
            task_id,
            config=config,
            status="failed",
            progress=100,
            progress_label="Failed",
            finished_at=datetime.now(timezone.utc).isoformat(),
            message=str(exc),
            error=str(exc),
            **candidate_snapshot_changes(),
        )
        _record_runtime_phase(phase_timings, phase_counts, "persistence", phase_started, count=1)
        publish_metrics(
            task_id,
            config=config,
            timings=phase_timings,
            counts=phase_counts,
        )
    finally:
        discard_cover_lookup_future(task_id)


def _run_cover_lookup_save_remote_task(
    task_id: str,
    config: Mapping[str, object],
    logger,
    library_state: dict[str, object],
    user_agent: str,
    album_root,
    requested_track_paths: set[str],
    candidate_id: str,
    selected_image: SelectedRemoteImage,
    *,
    cover_selection_origin: str = "user",
    notification_action_taken: bool = True,
    apply_cover_selection_for_tracks,
    persist_cover_selection_for_tracks=None,
    accepted_order: int | None = None,
) -> None:
    phase_timings, phase_counts = _runtime_phase_metrics_for_task(task_id)
    try:
        validated_album_root = _validated_remote_selection_album_root(
            config,
            album_root,
            requested_track_paths,
        )
        if validated_album_root is None:
            phase_started = time.perf_counter()
            update_cover_lookup_task(
                task_id,
                config=config,
                status="failed",
                progress=100,
                progress_label="Save failed",
                finished_at=datetime.now(timezone.utc).isoformat(),
                message="Album root could not be resolved",
                result_kind="save-failed",
            )
            _record_runtime_phase(phase_timings, phase_counts, "persistence", phase_started, count=1)
            _publish_save_runtime_phase_metrics(
                task_id,
                config=config,
                timings=phase_timings,
                counts=phase_counts,
            )
            return
        if selected_image.display_only:
            phase_started = time.perf_counter()
            def persist_and_apply_linked_cover():
                if persist_cover_selection_for_tracks is not None:
                    persist_cover_selection_for_tracks(
                        requested_track_paths,
                        cover_path=None,
                        cover_selection_origin=cover_selection_origin,
                        explicit_selection=cover_selection_origin == "user",
                        remote_cover_url=selected_image.url,
                        remote_cover_thumbnail_url=selected_image.thumbnail_url or selected_image.url,
                        remote_cover_source=selected_image.source,
                        remote_cover_source_label=selected_image.source_label,
                        remote_cover_album_url=selected_image.album_url,
                        remote_cover_width=selected_image.width,
                        remote_cover_height=selected_image.height,
                        config=config,
                        logger=logger,
                    )
                apply_changes = {
                    "cover_path": None,
                    "remote_cover_url": selected_image.url,
                    "remote_cover_thumbnail_url": selected_image.thumbnail_url or selected_image.url,
                    "remote_cover_source": selected_image.source,
                    "remote_cover_source_label": selected_image.source_label,
                    "remote_cover_album_url": selected_image.album_url,
                    "remote_cover_width": selected_image.width,
                    "remote_cover_height": selected_image.height,
                }
                if (
                    persist_cover_selection_for_tracks is not None
                    and _callback_accepts_parameter(
                        apply_cover_selection_for_tracks,
                        "schedule_cache_update",
                    )
                ):
                    apply_changes["schedule_cache_update"] = False
                return _apply_cover_selection_for_tracks(
                    apply_cover_selection_for_tracks,
                    requested_track_paths,
                    config=config,
                    logger=logger,
                    library_state=library_state,
                    committed=persist_cover_selection_for_tracks is not None,
                    **apply_changes,
                )

            updated_albums, updated_problematic_album = run_serialized_cover_selection(
                validated_album_root,
                persist_and_apply_linked_cover,
            )
            update_cover_lookup_task(
                task_id,
                config=config,
                status="completed",
                progress=100,
                progress_label="Completed",
                finished_at=datetime.now(timezone.utc).isoformat(),
                selected_candidate_id=candidate_id,
                notification_action_taken=notification_action_taken,
                message="Selected remote cover art saved as a linked artwork source.",
                result_kind="cover-updated",
                updated_albums=updated_albums,
                updated_problematic_album=updated_problematic_album,
            )
            _record_runtime_phase(phase_timings, phase_counts, "persistence", phase_started, count=1)
            request_cover_lookup_task_stop(task_id)
            _publish_save_runtime_phase_metrics(
                task_id,
                config=config,
                timings=phase_timings,
                counts=phase_counts,
            )
            return
        phase_started = time.perf_counter()
        committed_updates = None
        # The album file found holding the same artwork, which the lookup highlights (owner 2026-12-06).
        matched_cover: Path | None = None

        def persist_downloaded_cover(written_cover: Path, *, cover_file_written: bool = True, **file_changes) -> None:
            if persist_cover_selection_for_tracks is not None:
                persist_cover_selection_for_tracks(
                    requested_track_paths,
                    cover_path=written_cover,
                    cover_selection_origin=cover_selection_origin,
                    explicit_selection=cover_selection_origin == "user",
                    cover_file_written=cover_file_written,
                    remote_cover_url=None,
                    remote_cover_thumbnail_url=None,
                    remote_cover_source=None,
                    remote_cover_source_label=None,
                    remote_cover_album_url=None,
                    remote_cover_width=None,
                    remote_cover_height=None,
                    config=config,
                    logger=logger,
                    **file_changes,
                )
            elif file_changes:
                file_changes["commit_guard"](lambda: None)  # no saved selection: only the file is written

        def apply_downloaded_cover(written_cover: Path):
            apply_changes = {"cover_path": written_cover}
            if (
                persist_cover_selection_for_tracks is not None
                and _callback_accepts_parameter(
                    apply_cover_selection_for_tracks,
                    "schedule_cache_update",
                )
            ):
                apply_changes["schedule_cache_update"] = False
            return _apply_cover_selection_for_tracks(
                apply_cover_selection_for_tracks,
                requested_track_paths,
                config=config,
                logger=logger,
                library_state=library_state,
                committed=persist_cover_selection_for_tracks is not None,
                **apply_changes,
            )

        def persist_then_apply_downloaded_cover(written_cover: Path):
            persist_downloaded_cover(written_cover)
            return apply_downloaded_cover(written_cover)

        def write_persist_and_apply(folder: Path, raw_bytes: bytes) -> Path | None:
            prepared_bytes = prepare_remote_cover_bytes_for_authoritative_write(raw_bytes)
            if prepared_bytes is None:
                return None

            def save_and_apply() -> Path:
                nonlocal committed_updates, matched_cover
                # A user's save of art the album already has selects that file.
                file = plan_user_cover_file(
                    folder, prepared_bytes, reuse_matching_local=cover_selection_origin == "user")
                promotion = save_user_cover_file(
                    file, persist_downloaded_cover, library_state=library_state, accepted_order=accepted_order)
                if promotion is None:
                    raise RuntimeError("The downloaded cover was not saved.")
                committed_updates = apply_downloaded_cover(promotion.cover_path)
                if promotion.matched_existing:
                    matched_cover = promotion.cover_path
                return promotion.cover_path

            return run_serialized_cover_selection(folder, save_and_apply)

        download_kwargs = {
            "folder": validated_album_root,
            "image_url": selected_image.url,
            "user_agent": user_agent,
        }
        downloader_accepts_writer = _callback_accepts_parameter(
            download_remote_cover_to_folder,
            "write_cover_func",
        )
        if downloader_accepts_writer:
            download_kwargs["write_cover_func"] = write_persist_and_apply
            written, detail = download_remote_cover_to_folder(**download_kwargs)
        else:
            promotion = begin_external_cover_write_promotion(validated_album_root)
            try:
                written, detail = download_remote_cover_to_folder(**download_kwargs)
            except Exception:
                try:
                    record_external_cover_write(promotion)
                finally:
                    rollback_local_image_promotion(promotion)
                raise
            if written is None:
                complete_local_image_promotion(promotion)
                promotion = None
            else:
                try:
                    record_external_cover_write(promotion)
                    persist_downloaded_cover(written)
                except Exception:
                    rollback_local_image_promotion(promotion)
                    promotion = None
                    raise
                complete_local_image_promotion(promotion)
                promotion = None
                committed_updates = apply_downloaded_cover(written)
        _record_runtime_phase(phase_timings, phase_counts, "fetch", phase_started, count=1)
        if written is None:
            phase_started = time.perf_counter()
            update_cover_lookup_task(
                task_id,
                config=config,
                status="failed",
                progress=100,
                progress_label="Save failed",
                finished_at=datetime.now(timezone.utc).isoformat(),
                message="Selected cover could not be downloaded.",
                result_kind="save-failed",
            )
            _record_runtime_phase(phase_timings, phase_counts, "persistence", phase_started, count=1)
            _publish_save_runtime_phase_metrics(
                task_id,
                config=config,
                timings=phase_timings,
                counts=phase_counts,
            )
            return
        phase_started = time.perf_counter()
        if committed_updates is None:
            committed_updates = run_serialized_cover_selection(
                validated_album_root,
                lambda: persist_then_apply_downloaded_cover(written),
            )
        updated_albums, updated_problematic_album = committed_updates
        update_cover_lookup_task(
            task_id,
            config=config,
            status="completed",
            progress=100,
            progress_label="Completed",
            finished_at=datetime.now(timezone.utc).isoformat(),
            selected_candidate_id=candidate_id,
            notification_action_taken=notification_action_taken,
            message="Selected cover art saved.",
            result_kind="cover-updated",
            updated_albums=updated_albums,
            updated_problematic_album=updated_problematic_album,
            **({"matched_cover_path": str(matched_cover)} if matched_cover is not None else {}),
        )
        _record_runtime_phase(phase_timings, phase_counts, "persistence", phase_started, count=1)
        request_cover_lookup_task_stop(task_id)
        _publish_save_runtime_phase_metrics(
            task_id,
            config=config,
            timings=phase_timings,
            counts=phase_counts,
        )
    except Exception as exc:
        log_exception = getattr(logger, "exception", None)
        if callable(log_exception):
            log_exception(
                "Remote cover selection failed task_id=%s candidate_id=%s source=%s",
                task_id,
                candidate_id,
                selected_image.source,
            )
        from music_app.services.user_cover_choice import ChosenImageChanged

        phase_started = time.perf_counter()
        update_cover_lookup_task(
            task_id,
            config=config,
            status="failed",
            progress=100,
            progress_label="Save failed",
            finished_at=datetime.now(timezone.utc).isoformat(),
            # A pick accepted after this one already applied: it stays, and this save says why it did not.
            message=str(exc) if isinstance(exc, ChosenImageChanged) else "Failed to save selected cover art.",
            result_kind="save-failed",
        )
        _record_runtime_phase(phase_timings, phase_counts, "persistence", phase_started, count=1)
        _publish_save_runtime_phase_metrics(
            task_id,
            config=config,
            timings=phase_timings,
            counts=phase_counts,
        )
