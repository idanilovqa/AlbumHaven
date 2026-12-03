from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from functools import partial
import time

from music_app.services.cover_provider_cache import CoverSearchCache, cover_search_cache_for
from music_app.services.library_album_index import library_album_index
from music_app.services.scan_cache_persistence import select_scan_cache_adapter


def cover_pass_file_cache_snapshot(file_cache, config):
    """Read canonical selection once per pass without retaining a runtime alias."""
    snapshot = {path: dict(entry) for path, entry in file_cache.items()}
    album_ids = {
        entry["album_id"] for entry in snapshot.values()
        if type(entry.get("album_id")) is int and entry["album_id"] > 0
    }
    selections = select_scan_cache_adapter(config).load_cover_selections(album_ids) if album_ids else {}
    # An album without a persisted selection has no canonical override yet.
    # Treat that as an unselected album instead of aborting the whole refresh;
    # explicit rows still supply the authoritative path and origin below.
    for entry in snapshot.values():
        entry.pop("selected_cover_path", None)
        entry.pop("selected_cover_origin", None)
        for field in ("selected_cover_provenance", "selected_cover_revision", "selected_remote_cover_url", "selected_remote_cover_width", "selected_remote_cover_height"):
            entry.pop(field, None)
        if type(entry.get("album_id")) is int and entry["album_id"] > 0:
            selection = selections.get(entry["album_id"])
            entry["selected_cover_path"] = selection.get("selected_cover_path") if selection else None
            if selection:
                entry["selected_cover_origin"] = selection.get("cover_selection_origin")
                entry["selected_cover_provenance"] = selection.get("cover_selection_provenance")
                entry["selected_cover_revision"] = selection.get("cover_revision")
                for field in ("remote_cover_url", "remote_cover_width", "remote_cover_height"):
                    entry[f"selected_{field}"] = selection.get(field)
    return snapshot

StateGetter = Callable[[], dict[str, object]]
ExecutorSubmitter = Callable[..., object]
BuildCoverJobs = Callable[..., list[dict[str, object]]]
FileCacheSnapshotGetter = Callable[[], dict[str, dict[str, object]]]
RefreshRunner = Callable[[], None]
RefreshRunnerWithForceSearch = Callable[..., dict[str, object]]
BackgroundRefreshStarter = Callable[..., None]
CoverRefreshJobSelector = Callable[..., list[dict[str, object]]]
CoverRefreshExecutor = Callable[..., dict[str, object]]
CoverRefreshLogger = Callable[..., None]


@dataclass(frozen=True)
class CoverRefreshContext:
    library_state: dict[str, object]
    file_cache: dict[str, dict[str, object]]
    separate_release_keys: set[str]
    cover_cache: CoverSearchCache
    image_extensions: set[str]
    user_agent: str
    scan_generation: int
    cover_generation: int


PreparedCoverRefresh = tuple[CoverRefreshContext, list[dict[str, object]]]


# A rescan's pass over the albums whose art is missing or poor (state._run_poor_art_cover_lookup): the scan's
# cover phase, shown and cancellable like a cover run, without holding the cover-run slot other runs check.
RESCAN_COVER_PASS_KEY = "rescan_cover_pass_in_progress"


def is_cover_refresh_busy(library_state: dict[str, object]) -> bool:
    return bool(
        library_state.get("covers_in_progress")
        or library_state.get("post_scan_cover_refresh_pending")
        or library_state.get(RESCAN_COVER_PASS_KEY)
    )


def is_cover_refresh_cancelable(library_state: dict[str, object]) -> bool:
    return bool(library_state.get("covers_in_progress") or library_state.get(RESCAN_COVER_PASS_KEY))


def build_cover_progress_status(library_state: dict[str, object], *, now=None) -> dict[str, object]:
    """Project monotonic run timing without inventing estimates for older workers."""
    now = time.monotonic() if now is None else now
    pending_handoff = bool(
        library_state.get("post_scan_cover_refresh_pending")
        and not library_state.get("covers_in_progress")
    )
    started = None if pending_handoff else library_state.get("covers_started_monotonic")
    execution = None if pending_handoff else library_state.get("covers_execution_started_monotonic")
    finished = None if pending_handoff else library_state.get("covers_finished_monotonic")
    elapsed = max(0.0, (finished or now) - started) if started is not None else None
    processed = 0 if pending_handoff else int(library_state.get("covers_processed") or 0)
    current_folder = "" if pending_handoff else str(library_state.get("covers_current_folder") or "")
    completed = 0 if pending_handoff else int(
        library_state.get("covers_completed", processed) or 0
    )
    total = 0 if pending_handoff else int(library_state.get("covers_total") or 0)
    covers_in_progress = is_cover_refresh_busy(library_state)
    remaining = None
    if covers_in_progress and execution is not None and completed > 0 and total >= completed:
        remaining = max(0.0, (finished or now) - execution) / completed * (total - completed)
    return {
        "covers_in_progress": covers_in_progress,
        "covers_cancelable": is_cover_refresh_cancelable(library_state),
        "covers_spotify_quota_exceeded": False if pending_handoff else bool(
            library_state.get("covers_spotify_quota_exceeded")
        ),
        "covers_elapsed_seconds": elapsed,
        "covers_estimated_remaining_seconds": remaining,
        "covers_run_mode": "unknown" if pending_handoff else library_state.get("covers_run_mode") or "unknown",
        "covers_outcome": "running" if pending_handoff else library_state.get("covers_outcome") or "unknown",
        "covers_phase": ("preparing" if execution is None else "fetching")
        if covers_in_progress else ("finished" if finished is not None else "idle"),
        "covers_processed": processed,
        "covers_completed": completed,
        "covers_total": total,
        "covers_downloaded": 0 if pending_handoff else int(library_state.get("covers_downloaded") or 0),
        "covers_change_revision": int(library_state.get("covers_change_revision") or 0),
        "covers_current_folder": current_folder,
        # Anyone may see the folder's name; its location only actors who may read paths.
        "covers_current_folder_name": current_folder.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1],
    }


def _reset_cover_refresh_progress(library_state: dict[str, object], *, in_progress: bool) -> None:
    if in_progress:
        library_state["covers_started_monotonic"] = time.monotonic()
        library_state["covers_execution_started_monotonic"] = None
        library_state["covers_finished_monotonic"] = None
        library_state["covers_run_mode"] = "unknown"
    else:
        library_state["covers_finished_monotonic"] = time.monotonic()
    library_state["covers_in_progress"] = in_progress
    library_state["covers_outcome"] = "running" if in_progress else "cancelled"
    library_state["covers_processed"] = 0
    library_state["covers_completed"] = 0
    library_state["covers_spotify_quota_exceeded"] = False
    library_state["covers_total"] = 0
    library_state["covers_downloaded"] = 0
    library_state["covers_current_folder"] = ""
    library_state["covers_last_error"] = None


def record_cover_change(library_state: dict[str, object]) -> None:
    """Advance the revision open pages compare to decide whether covers changed."""
    library_state["covers_change_revision"] = int(library_state.get("covers_change_revision") or 0) + 1


def _handle_cover_refresh_failure(library_state: dict[str, object], exc: Exception) -> None:
    # A failed run may have changed covers before it stopped.
    record_cover_change(library_state)
    library_state["covers_last_error"] = str(exc)
    library_state["covers_in_progress"] = False
    library_state["covers_finished_monotonic"] = time.monotonic()
    library_state["covers_outcome"] = "failed"
    library_state["covers_current_folder"] = ""


def _empty_cover_refresh_result(*, include_job_results: bool = False) -> dict[str, object]:
    result: dict[str, object] = {
        "changed": False,
        "processed": 0,
        "downloaded": 0,
        "failed": 0,
    }
    if include_job_results:
        result["job_results"] = []
    return result


def _start_cover_refresh_progress(
    library_state: dict[str, object],
    *,
    queued_count: int,
    current_folder: str = "",
) -> None:
    library_state["covers_in_progress"] = True
    library_state["covers_outcome"] = "running"
    library_state["covers_processed"] = 0
    library_state["covers_completed"] = 0
    library_state["covers_spotify_quota_exceeded"] = False
    library_state["covers_total"] = queued_count
    library_state["covers_downloaded"] = 0
    library_state["covers_current_folder"] = current_folder


def _selected_album_file_cache(
    library_state: dict[str, object],
    track_paths: set[str],
) -> dict[str, dict[str, object]]:
    """The cache entries of the albums holding `track_paths`, read by key."""
    paths = {str(path) for path in track_paths}
    for album in library_album_index(library_state).albums_with_any_track(paths):
        tracks = album.get("tracks", []) if isinstance(album, dict) else getattr(album, "tracks", [])
        for track in tracks or []:
            path = track.get("path") if isinstance(track, dict) else getattr(track, "path", None)
            if str(path or "").strip():
                paths.add(str(path))
    file_cache = library_state.get("file_cache") or {}
    return {path: entry for path in sorted(paths) if isinstance(entry := file_cache.get(path), dict)}


def build_cover_refresh_context(
    *,
    get_state: StateGetter,
    config,
    bump_cover_generation: bool = False,
    track_paths: set[str] | None = None,
) -> CoverRefreshContext:
    """The pass context; `track_paths` limits it to the albums holding them."""
    library_state = get_state()
    if bump_cover_generation:
        library_state["cover_generation"] = int(library_state.get("cover_generation") or 0) + 1
    if bump_cover_generation or not library_state.get("covers_in_progress"):
        library_state["covers_started_monotonic"] = time.monotonic()
        library_state["covers_execution_started_monotonic"] = None
        library_state["covers_finished_monotonic"] = None
    return CoverRefreshContext(
        library_state=library_state,
        file_cache=cover_pass_file_cache_snapshot(
            library_state.get("file_cache") or {}
            if track_paths is None
            else _selected_album_file_cache(library_state, track_paths),
            config,
        ),
        separate_release_keys=set(library_state.get("separate_release_keys") or set()),
        cover_cache=cover_search_cache_for(config),
        image_extensions=config["IMAGE_EXTENSIONS"],
        user_agent=str(config["MUSICBRAINZ_USER_AGENT"]),
        scan_generation=int(library_state.get("scan_generation") or 0),
        cover_generation=int(library_state.get("cover_generation") or 0),
    )


def _user_owned_track_paths(albums: list[object]) -> set[str]:
    track_paths: set[str] = set()
    for album in albums:
        origin = (
            album.get("cover_selection_origin")
            if isinstance(album, dict)
            else getattr(album, "cover_selection_origin", None)
        )
        if str(origin or "").strip().casefold() != "user":
            continue
        tracks = album.get("tracks", []) if isinstance(album, dict) else getattr(album, "tracks", [])
        for track in tracks or []:
            path = track.get("path") if isinstance(track, dict) else getattr(track, "path", None)
            if path is not None and str(path).strip():
                track_paths.add(str(path))
    return track_paths


def execute_cover_refresh_request(
    *,
    context: CoverRefreshContext,
    cache_lock,
    jobs: list[dict[str, object]],
    run_cover_jobs: CoverRefreshExecutor,
    log_cover_refresh_completion: CoverRefreshLogger,
    config,
    logger,
    log_app_event,
    mode: str,
    force_search: bool = False,
    allow_apple_web_fallback: bool,
    allow_apple_web_fallback_when_has_cover: bool,
    negative_cache_ttl_seconds: float | None = None,
    job_workers: int = 1,
    include_job_results_when_empty: bool = False,
    empty_log_result: dict[str, object] | None = None,
    prepared_get_state: StateGetter | None = None,
    run_get_state: StateGetter | None = None,
) -> dict[str, object]:
    if prepared_get_state is not None:
        with cache_lock:
            current = prepared_get_state()
            same_request = (
                current is context.library_state
                and int(current.get("cover_generation") or 0) == context.cover_generation
            )
            if (
                not same_request
                or int(current.get("scan_generation") or 0) != context.scan_generation
                or current.get("scan_in_progress")
                or not current.get("covers_in_progress")
            ):
                if same_request:
                    _reset_cover_refresh_progress(current, in_progress=False)
                return _empty_cover_refresh_result(include_job_results=include_job_results_when_empty)
            _start_cover_refresh_progress(current, queued_count=len(jobs))
    else:
        with cache_lock:
            # A cancelled pass must not mark covers busy again: its finish leaves a generation
            # that moved on untouched. It was cancelled once the generation moved on since it read
            # the library, or, read after the cancel, since its lookup was started.
            current_generation = int(context.library_state.get("cover_generation") or 0)
            claimed_generation = context.library_state.get("covers_claimed_generation")
            if current_generation != context.cover_generation or (
                mode == "background" and claimed_generation is not None
                and int(claimed_generation) != context.cover_generation
            ):
                return _empty_cover_refresh_result(include_job_results=include_job_results_when_empty)
            _start_cover_refresh_progress(context.library_state, queued_count=len(jobs))
    with cache_lock:
        if int(context.library_state.get("cover_generation") or 0) == context.cover_generation:
            context.library_state["covers_execution_started_monotonic"] = time.monotonic()
            context.library_state["covers_run_mode"] = mode
    if not jobs:
        log_cover_refresh_completion(
            config=config,
            logger=logger,
            log_app_event=log_app_event,
            jobs=jobs,
            result=empty_log_result or {
                "processed": 0,
                "downloaded": 0,
                "skipped": 0,
                "failed": 0,
                "downloaded_paths": [],
            },
            mode=mode,
            force_search=force_search,
        )
        if prepared_get_state is None:
            context.library_state["covers_in_progress"] = False
            context.library_state["covers_finished_monotonic"] = time.monotonic()
            context.library_state["covers_outcome"] = "completed"
        else:
            with cache_lock:
                current = prepared_get_state()
                if current is context.library_state and current.get("cover_generation") == context.cover_generation:
                    current["covers_in_progress"] = False
                    current["covers_finished_monotonic"] = time.monotonic()
                    current["covers_outcome"] = "completed"
        return _empty_cover_refresh_result(include_job_results=include_job_results_when_empty)

    result = None
    try:
        result = run_cover_jobs(
            get_state=run_get_state or (lambda: context.library_state),
            config=config,
            logger=logger,
            cache_lock=cache_lock,
            jobs=jobs,
            file_cache=context.file_cache,
            separate_release_keys=context.separate_release_keys,
            image_extensions=context.image_extensions,
            user_agent=context.user_agent,
            cover_cache=context.cover_cache,
            scan_generation=context.scan_generation if mode == "background" else None,
            cover_generation=context.cover_generation,
            force_search=force_search,
            allow_apple_web_fallback=allow_apple_web_fallback,
            allow_apple_web_fallback_when_has_cover=allow_apple_web_fallback_when_has_cover,
            negative_cache_ttl_seconds=negative_cache_ttl_seconds,
            job_workers=job_workers,
        )
    finally:
        with cache_lock:
            if (
                int(context.library_state.get("cover_generation") or 0) == context.cover_generation
                and int(context.library_state.get("scan_generation") or 0) == context.scan_generation
            ):
                context.library_state["covers_finished_monotonic"] = time.monotonic()
                context.library_state["covers_in_progress"] = False
                context.library_state["covers_outcome"] = "completed" if result is not None else "failed"
                if result is None:
                    # A failed run may have changed covers before it stopped.
                    record_cover_change(context.library_state)
    log_cover_refresh_completion(
        config=config,
        logger=logger,
        log_app_event=log_app_event,
        jobs=jobs,
        result=result,
        mode=mode,
        force_search=force_search,
    )
    return result


def run_background_cover_refresh_worker(
    *,
    get_state: StateGetter,
    refresh_cover_artwork: RefreshRunner,
    cache_lock=None,
) -> None:
    with cache_lock if cache_lock is not None else nullcontext():
        library_state = get_state()
        cover_generation = int(library_state.get("cover_generation") or 0)
        scan_generation = int(library_state.get("scan_generation") or 0)
    try:
        refresh_cover_artwork()
    except Exception as exc:
        with cache_lock if cache_lock is not None else nullcontext():
            current = get_state()
            if (
                current is library_state
                and int(current.get("cover_generation") or 0) == cover_generation
                and int(current.get("scan_generation") or 0) == scan_generation
            ):
                _handle_cover_refresh_failure(current, exc)
        raise


def run_manual_cover_refresh_worker(
    *,
    force_search: bool,
    get_state: StateGetter,
    refresh_unsuccessful_cover_artwork: RefreshRunnerWithForceSearch,
    prepared: PreparedCoverRefresh | None = None,
    cache_lock=None,
) -> None:
    with cache_lock if cache_lock is not None else nullcontext():
        library_state = prepared[0].library_state if prepared is not None else get_state()
        cover_generation = (
            prepared[0].cover_generation if prepared is not None
            else int(library_state.get("cover_generation") or 0)
        )
        scan_generation = (
            prepared[0].scan_generation if prepared is not None
            else int(library_state.get("scan_generation") or 0)
        )
    try:
        if prepared is None:
            refresh_unsuccessful_cover_artwork(force_search=force_search)
        else:
            refresh_unsuccessful_cover_artwork(force_search=force_search, prepared=prepared)
    except Exception as exc:
        with cache_lock if cache_lock is not None else nullcontext():
            current = get_state()
            if (
                current is library_state
                and int(current.get("cover_generation") or 0) == cover_generation
                and int(current.get("scan_generation") or 0) == scan_generation
            ):
                _handle_cover_refresh_failure(current, exc)
        raise


def build_cover_jobs_for_snapshot(
    *,
    get_file_cache_snapshot: FileCacheSnapshotGetter,
    logger,
    **kwargs,
) -> list[dict[str, object]]:
    from music_app.services.cover_refresh_planning import build_cover_refresh_jobs

    return build_cover_refresh_jobs(
        get_file_cache_snapshot(),
        logger=logger,
        **kwargs,
    )


def build_background_cover_refresh_runner(
    *,
    get_state: StateGetter,
    refresh_cover_artwork: RefreshRunner,
    cache_lock=None,
) -> Callable[[], None]:
    def _runner() -> None:
        run_background_cover_refresh_worker(
            get_state=get_state,
            refresh_cover_artwork=refresh_cover_artwork,
            cache_lock=cache_lock,
        )

    return _runner


def build_manual_cover_refresh_runner(
    *,
    get_state: StateGetter,
    refresh_unsuccessful_cover_artwork: RefreshRunnerWithForceSearch,
    cache_lock=None,
) -> Callable[..., None]:
    def _runner(force_search: bool, prepared: PreparedCoverRefresh | None = None) -> None:
        run_manual_cover_refresh_worker(
            force_search=force_search,
            get_state=get_state,
            refresh_unsuccessful_cover_artwork=refresh_unsuccessful_cover_artwork,
            prepared=prepared,
            cache_lock=cache_lock,
        )

    return _runner


def start_background_cover_refresh(
    *,
    get_state: StateGetter,
    submit_cover_job: ExecutorSubmitter,
    refresh_cover_artwork_worker: Callable[[], None],
    app=None,
    cache_lock=None,
    scan_generation: int | None = None,
) -> None:
    # A scan starting its lookup claims it under the lock and only while that scan
    # still runs, so a scan cancelled meanwhile leaves no lookup behind.
    with cache_lock if scan_generation is not None and cache_lock is not None else nullcontext():
        library_state = get_state()
        if scan_generation is not None and (
            int(library_state.get("scan_generation") or 0) != scan_generation
            or not library_state.get("scan_in_progress")
        ):
            return
        if library_state.get("covers_in_progress"):
            # Asked again while a pass runs (a scan started or saved): run once more
            # after it, so albums the scan just found are looked up too.
            library_state["background_cover_refresh_requested"] = True
            return
        library_state["background_cover_refresh_requested"] = False
        claimed_generation = int(library_state.get("cover_generation") or 0) + 1
        library_state["cover_generation"] = claimed_generation
        # The pass reads its generation once it runs; this is the one it was started under.
        library_state["covers_claimed_generation"] = claimed_generation
        _reset_cover_refresh_progress(library_state, in_progress=True)
        library_state["covers_run_mode"] = "background"

    def run_unless_cancelled() -> None:
        # Cancelled while still queued (Cancel Scan right after the scan claimed it), the
        # lookup runs no pass: the library is idle and Full Rescan is offered.
        with cache_lock if cache_lock is not None else nullcontext():
            if int(get_state().get("cover_generation") or 0) != claimed_generation:
                return
        refresh_cover_artwork_worker()

    try:
        submit_cover_job(run_unless_cancelled)
    except Exception as exc:
        _handle_cover_refresh_failure(library_state, exc)
        raise


def start_background_cover_refresh_request(
    *,
    get_state: StateGetter,
    submit_cover_job: ExecutorSubmitter,
    refresh_cover_artwork: RefreshRunner,
    app=None,
    cache_lock=None,
    scan_generation: int | None = None,
) -> None:
    runner = build_background_cover_refresh_runner(
        get_state=get_state,
        refresh_cover_artwork=refresh_cover_artwork,
        cache_lock=cache_lock,
    )

    def run_then_rerun_if_requested() -> None:
        try:
            runner()
        finally:
            with cache_lock if cache_lock is not None else nullcontext():
                library_state = get_state()
                rerun = bool(library_state.get("background_cover_refresh_requested")) and not library_state.get(
                    "covers_in_progress"
                )
            if rerun:
                start_background_cover_refresh_request(
                    get_state=get_state, submit_cover_job=submit_cover_job,
                    refresh_cover_artwork=refresh_cover_artwork, app=app, cache_lock=cache_lock,
                )

    start_background_cover_refresh(
        get_state=get_state,
        submit_cover_job=submit_cover_job,
        refresh_cover_artwork_worker=run_then_rerun_if_requested,
        app=app,
        cache_lock=cache_lock,
        scan_generation=scan_generation,
    )


def start_manual_cover_refresh(
    *,
    config,
    logger,
    cache_lock,
    get_state: StateGetter,
    start_background_refresh: BackgroundRefreshStarter,
    build_cover_jobs: BuildCoverJobs,
    submit_cover_job: ExecutorSubmitter,
    refresh_manual_cover_artwork_worker: Callable[..., None],
    get_file_cache_snapshot: FileCacheSnapshotGetter | None = None,
    force_search: bool = False,
    defer_preparation: bool = False,
    _reservation: tuple[dict[str, object], int, int] | None = None,
    app=None,
) -> dict[str, object]:
    if _reservation is None:
        with cache_lock:
            library_state = get_state()
            if library_state.get("covers_in_progress"):
                return {"started": False, "already_running": True, "queued_after_indexing": False}
            needs_indexing = (
                bool(library_state.get("scan_in_progress"))
                or (
                    get_file_cache_snapshot is None
                    and (
                        not bool(library_state.get("file_cache"))
                        or not bool(library_state.get("albums"))
                    )
                )
            )
            if needs_indexing:
                library_state["pending_cover_refresh_after_scan"] = True
                library_state["pending_cover_refresh_force_search"] = bool(force_search)
                start_indexing = not library_state.get("scan_in_progress")
            else:
                library_state["cover_generation"] = int(library_state.get("cover_generation") or 0) + 1
                generation = library_state["cover_generation"]
                scan_generation = int(library_state.get("scan_generation") or 0)
                _reset_cover_refresh_progress(library_state, in_progress=True)
                library_state["covers_run_mode"] = "manual-bulk"
        if needs_indexing:
            if start_indexing:
                start_background_refresh(force=True, scan_mode="background")
            return {
                "started": True,
                "already_running": False,
                "queued_after_indexing": True,
                "queued_count": 0,
                "current_folder": "",
            }
        if defer_preparation:
            try:
                submit_cover_job(partial(
                    start_manual_cover_refresh,
                    config=config,
                    logger=logger,
                    cache_lock=cache_lock,
                    get_state=get_state,
                    start_background_refresh=start_background_refresh,
                    build_cover_jobs=build_cover_jobs,
                    submit_cover_job=submit_cover_job,
                    refresh_manual_cover_artwork_worker=refresh_manual_cover_artwork_worker,
                    get_file_cache_snapshot=get_file_cache_snapshot,
                    force_search=force_search,
                    _reservation=(library_state, generation, scan_generation),
                    app=app,
                ))
            except Exception as exc:
                with cache_lock:
                    if get_state() is library_state and library_state.get("cover_generation") == generation:
                        _handle_cover_refresh_failure(library_state, exc)
                raise
            return {
                "started": True,
                "already_running": False,
                "queued_after_indexing": False,
                "queued_count": 0,
                "current_folder": "",
            }
    else:
        library_state, generation, scan_generation = _reservation
        with cache_lock:
            if (
                get_state() is not library_state
                or library_state.get("cover_generation") != generation
                or int(library_state.get("scan_generation") or 0) != scan_generation
                or library_state.get("scan_in_progress")
                or not library_state.get("covers_in_progress")
            ):
                return {
                    "started": False,
                    "already_running": False,
                    "queued_after_indexing": False,
                    "queued_count": 0,
                    "current_folder": "",
                }
    try:
        file_cache = (
            get_file_cache_snapshot() if get_file_cache_snapshot is not None
            else {path: dict(entry) for path, entry in (library_state.get("file_cache") or {}).items()}
        )
        file_cache = cover_pass_file_cache_snapshot(file_cache, config)
        context = CoverRefreshContext(
            library_state=library_state,
            file_cache=file_cache,
            separate_release_keys=set(library_state.get("separate_release_keys") or set()),
            cover_cache=cover_search_cache_for(config),
            image_extensions=config["IMAGE_EXTENSIONS"],
            user_agent=str(config["MUSICBRAINZ_USER_AGENT"]),
            scan_generation=scan_generation,
            cover_generation=generation,
        )
        jobs = build_cover_jobs(file_cache=file_cache, require_missing_cover=True)
    except Exception as exc:
        with cache_lock:
            if get_state() is library_state and library_state.get("cover_generation") == generation:
                _handle_cover_refresh_failure(library_state, exc)
        raise
    with cache_lock:
        if (
            get_state() is not library_state
            or library_state.get("cover_generation") != generation
            or int(library_state.get("scan_generation") or 0) != scan_generation
            or library_state.get("scan_in_progress")
        ):
            if get_state() is library_state and library_state.get("cover_generation") == generation:
                _reset_cover_refresh_progress(library_state, in_progress=False)
            return {
                "started": False,
                "already_running": False,
                "queued_after_indexing": False,
                "queued_count": 0,
                "current_folder": "",
            }
        if not library_state.get("file_cache"):
            library_state["file_cache"] = file_cache
        first_folder = str((jobs[0] or {}).get("folder") or "").strip() if jobs else ""
        _start_cover_refresh_progress(library_state, queued_count=len(jobs), current_folder=first_folder)
        if not jobs:
            library_state["covers_in_progress"] = False
            library_state["covers_finished_monotonic"] = time.monotonic()
            library_state["covers_outcome"] = "completed"
            return {
                "started": True,
                "already_running": False,
                "queued_after_indexing": False,
                "queued_count": 0,
                "current_folder": "",
            }
    try:
        submit_cover_job(
            refresh_manual_cover_artwork_worker,
            bool(force_search),
            (context, jobs),
        )
    except Exception as exc:
        with cache_lock:
            if get_state() is library_state and library_state.get("cover_generation") == generation:
                _handle_cover_refresh_failure(library_state, exc)
        raise
    return {
        "started": True,
        "already_running": False,
        "queued_after_indexing": False,
        "queued_count": len(jobs),
        "current_folder": first_folder,
    }


def start_manual_cover_refresh_request(
    *,
    config,
    logger,
    cache_lock,
    get_state: StateGetter,
    start_background_refresh: BackgroundRefreshStarter,
    get_file_cache_snapshot: FileCacheSnapshotGetter,
    submit_cover_job: ExecutorSubmitter,
    refresh_unsuccessful_cover_artwork: RefreshRunnerWithForceSearch,
    force_search: bool = False,
    defer_preparation: bool = False,
    app=None,
) -> dict[str, object]:
    return start_manual_cover_refresh(
        config=config,
        logger=logger,
        cache_lock=cache_lock,
        get_state=get_state,
        start_background_refresh=start_background_refresh,
        get_file_cache_snapshot=get_file_cache_snapshot,
        build_cover_jobs=lambda file_cache, **kwargs: build_cover_jobs_for_snapshot(
            get_file_cache_snapshot=lambda: file_cache,
            logger=logger,
            **kwargs,
        ),
        submit_cover_job=submit_cover_job,
        refresh_manual_cover_artwork_worker=build_manual_cover_refresh_runner(
            get_state=get_state,
            refresh_unsuccessful_cover_artwork=refresh_unsuccessful_cover_artwork,
            cache_lock=cache_lock,
        ),
        force_search=force_search,
        defer_preparation=defer_preparation,
        app=app,
    )


def cancel_cover_refresh(get_state: StateGetter, *, cache_lock=None) -> bool:
    with cache_lock if cache_lock is not None else nullcontext():
        library_state = get_state()
        # A cancelled lookup does not come back as the follow-up pass.
        library_state["background_cover_refresh_requested"] = False
        if not is_cover_refresh_cancelable(library_state):
            return False
        library_state["cover_generation"] = int(library_state.get("cover_generation") or 0) + 1
        library_state["covers_in_progress"] = False
        library_state[RESCAN_COVER_PASS_KEY] = False
        library_state["covers_current_folder"] = ""
        library_state["covers_finished_monotonic"] = time.monotonic()
        library_state["covers_outcome"] = "cancelled"
        return True


def cancel_cover_refresh_status(*, get_state: StateGetter, cache_lock=None) -> dict[str, object]:
    with cache_lock if cache_lock is not None else nullcontext():
        cancelled = cancel_cover_refresh(get_state)
        library_state = get_state()
        return {
            "cancelled": bool(cancelled),
            "covers_in_progress": is_cover_refresh_busy(library_state),
        }


def refresh_cover_artwork_request(
    *,
    get_state: StateGetter,
    cache_lock,
    config,
    logger,
    log_app_event,
    select_background_cover_refresh_jobs: CoverRefreshJobSelector,
    build_cover_jobs: BuildCoverJobs,
    run_cover_jobs: CoverRefreshExecutor,
    log_cover_refresh_completion: CoverRefreshLogger,
    bulk_negative_cache_ttl_seconds: float,
    job_workers: int,
    force_search: bool = False,
) -> dict[str, object]:
    context = build_cover_refresh_context(get_state=get_state, config=config)
    # This pass has read the library, so a request made before this point is
    # already served; only a later one needs another pass.
    context.library_state["background_cover_refresh_requested"] = False
    jobs = select_background_cover_refresh_jobs(
        file_cache=context.file_cache,
        user_owned_track_paths=_user_owned_track_paths(
            list(context.library_state.get("albums") or [])
        ),
        cover_cache=context.cover_cache,
        build_cover_jobs=lambda current_file_cache, **kwargs: build_cover_jobs(
            current_file_cache,
            logger=logger,
            **kwargs,
        ),
        logger=logger,
        scan_generation=context.scan_generation,
    )
    return execute_cover_refresh_request(
        context=context,
        cache_lock=cache_lock,
        jobs=jobs,
        run_cover_jobs=run_cover_jobs,
        log_cover_refresh_completion=log_cover_refresh_completion,
        config=config,
        logger=logger,
        log_app_event=log_app_event,
        mode="background",
        force_search=force_search,
        allow_apple_web_fallback=False,
        allow_apple_web_fallback_when_has_cover=False,
        negative_cache_ttl_seconds=bulk_negative_cache_ttl_seconds,
        job_workers=job_workers,
        run_get_state=get_state,
    )


def refresh_cover_artwork_for_track_paths_request(
    *,
    get_state: StateGetter,
    cache_lock,
    config,
    logger,
    log_app_event,
    track_paths: set[str],
    force_search: bool,
    select_manual_track_cover_refresh_jobs: CoverRefreshJobSelector,
    build_cover_jobs: BuildCoverJobs,
    run_cover_jobs: CoverRefreshExecutor,
    log_cover_refresh_completion: CoverRefreshLogger,
) -> dict[str, object]:
    context = build_cover_refresh_context(
        get_state=get_state,
        config=config,
        bump_cover_generation=True,
        track_paths=track_paths,
    )
    jobs = select_manual_track_cover_refresh_jobs(
        file_cache=context.file_cache,
        track_paths=track_paths,
        build_cover_jobs=lambda current_file_cache, **kwargs: build_cover_jobs(
            current_file_cache,
            logger=logger,
            **kwargs,
        ),
        logger=logger,
    )
    if not jobs:
        logger.warning(
            "Cover refresh manual single produced no jobs requested_track_count=%s sample_paths=%s",
            len(track_paths),
            sorted(track_paths)[:10],
        )
    return execute_cover_refresh_request(
        context=context,
        cache_lock=cache_lock,
        jobs=jobs,
        run_cover_jobs=run_cover_jobs,
        log_cover_refresh_completion=log_cover_refresh_completion,
        config=config,
        logger=logger,
        log_app_event=log_app_event,
        mode="manual-single",
        force_search=force_search,
        allow_apple_web_fallback=True,
        allow_apple_web_fallback_when_has_cover=True,
        include_job_results_when_empty=True,
        empty_log_result={
            "processed": 0,
            "downloaded": 0,
            "skipped": 0,
            "failed": 0,
            "downloaded_paths": [],
            "job_results": [{"reason": "no_jobs_found"}],
        },
    )


def refresh_unsuccessful_cover_artwork_request(
    *,
    get_state: StateGetter,
    cache_lock,
    config,
    logger,
    log_app_event,
    force_search: bool,
    select_manual_bulk_cover_refresh_jobs: CoverRefreshJobSelector,
    build_cover_jobs: BuildCoverJobs,
    run_cover_jobs: CoverRefreshExecutor,
    log_cover_refresh_completion: CoverRefreshLogger,
    bulk_negative_cache_ttl_seconds: float,
    job_workers: int,
    prepared: PreparedCoverRefresh | None = None,
) -> dict[str, object]:
    if prepared is None:
        context = build_cover_refresh_context(
            get_state=get_state,
            config=config,
            bump_cover_generation=True,
        )
        jobs = select_manual_bulk_cover_refresh_jobs(
            file_cache=context.file_cache,
            build_cover_jobs=lambda current_file_cache, **kwargs: build_cover_jobs(
                current_file_cache,
                logger=logger,
                **kwargs,
            ),
            logger=logger,
            force_search=force_search,
        )
    else:
        context, jobs = prepared
    return execute_cover_refresh_request(
        context=context,
        cache_lock=cache_lock,
        jobs=jobs,
        run_cover_jobs=run_cover_jobs,
        log_cover_refresh_completion=log_cover_refresh_completion,
        config=config,
        logger=logger,
        log_app_event=log_app_event,
        mode="manual-bulk",
        prepared_get_state=get_state if prepared is not None else None,
        force_search=force_search,
        allow_apple_web_fallback=True,
        allow_apple_web_fallback_when_has_cover=False,
        negative_cache_ttl_seconds=bulk_negative_cache_ttl_seconds,
        job_workers=job_workers,
        include_job_results_when_empty=True,
    )
