from __future__ import annotations

import asyncio
from music_app.services.media_host_roots import root_request_scope, bounded_directories

from music_app.services.app_logging import log_caught_off_event_loop
from music_app.services.log_history import HistoryScope, history_scope_for_request

import inspect
import logging
import os
import time
from collections import ChainMap
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from pathlib import Path
from threading import Event
from time import perf_counter
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from config import PERSISTENCE_BACKEND_POSTGRES
from music_app.routes.api_read_asgi_routes import _build_status_payload_from_state
from music_app.routes.api_edit_helpers import (
    _apply_repairs_worker,
    _build_affected_album_dicts,
    _build_artist_alias_repairs_for_entry,
    _build_disc_marker_repairs_for_entry,
    _find_problematic_album_by_track_paths,
    _rebuild_affected_albums_in_state,
    _update_cache_entry_after_repairs,
    rebuild_relation_views,
)
from music_app.routes.api_rules_helpers import (
    albums_share_any_artist,
    resolve_manual_version_root,
)
from music_app.services.app_logging import log_app_event
from music_app.services.non_album_view_payloads import album_container_sibling_entries
from music_app.services.cache import (
    persist_structural_tag_edit_for_config,
    schedule_cache_updates_save_for_config,
    validate_structural_tag_edit_for_config,
)
from music_app.services.edit_tag_timings import collect_persistence_stages
from music_app.services.exception_overrides import (
    set_track_exception_override,
    set_track_exception_overrides,
)
from music_app.services.ignored_repairs import load_ignored_repair_keys, save_ignored_repair_keys
from music_app.services.ignored_versions import load_ignored_version_keys, save_ignored_version_keys
from music_app.services.library import _album_key, album_detail_to_dict, album_sort_key, album_to_dict
from music_app.services.library_album_index import library_album_index, replace_library_albums
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from music_app.services.missing_album_removal_postgres import (
    MissingAlbumNotFound,
    MissingAlbumReappeared,
    MissingAlbumRootUnavailable,
    PostgresMissingAlbumRemovalService,
)
from music_app.services.missing_album_rescan import MissingAlbumRescan
from music_app.services.cover_references import cover_library_id
from music_app.services.policy_asgi import allowed_actions_for_request, require_action
from music_app.services.playback_references import PlaybackContractError, PlaybackReferenceService
from music_app.services.library_roots import (
    configured_library_root_paths_snapshot,
    get_library_roots,
    library_root_cache_identity,
    load_library_root_settings,
    refuse_new_roots_outside,
    resolve_media_path_within_roots,
)
from music_app.services.library_settings import save_library_settings_and_start_refresh
from music_app.services.log_history import append_log_history
from music_app.services.manual_versions import load_manual_version_links, save_manual_version_links
from music_app.services.metadata import build_text_repairs_for_entry, normalize_exception_value
from music_app.services.stray_fold_decision import decide_committed_folds, decide_stray_folds_for_save
from music_app.services.tag_editor_folder import load_tag_editor_folder_files
from music_app.services.move_executor import AlbumMoveError, execute_album_move
from music_app.services.album_folder_combine import AlbumCombineConflict, album_combine_service
from music_app.services.move_source_postgres import load_move_source_album
from music_app.services.rating_choice import RatingChoiceRequired
from music_app.services.duplicate_copy_removal import (
    DuplicateCopyRemovalCleanupPending,
    DuplicateCopyRemovalConflict,
    DuplicateCopyRemovalRecoveryError,
    DuplicateCopyRemovalService,
)
from music_app.services.problem_exclusions import (
    create_problem_exclusions,
    revert_problem_exclusion,
)
from music_app.services.save_tasks import (
    acquire_structural_tag_edit_reservation_async,
    bind_save_task_projection,
    create_save_task,
    queue_finalize_save_task,
    queue_finalize_structural_tag_edit_save_task,
    save_task_result,
    save_task_projection_context,
    save_task_timing_recorder,
    structural_tag_edit_resource_keys,
    update_save_task,
)
from music_app.services.separate_releases import load_separate_release_keys, save_separate_release_keys
from music_app.services.musicbrainz_tag_edit_choice import CHOICES as MATCH_CHOICES
from music_app.services.tag_edit_intents_postgres import (
    PostgresTagEditIntentRepository,
    normalize_client_request_id,
)
from music_app.services.state import (
    invalidate_targeted_library_projections,
    queue_root_change_scan_for_state,
    run_runtime_state_mutation_for_state,
    schedule_relation_projection_rebuild,
    start_background_refresh_for_state,
)
from music_app.services.persistence_selection import select_runtime_persistence_adapter
from music_app.services.postgres_connections import user_save_connections
from music_app.services.version_link_albums_postgres import load_version_link_albums
from music_app.services.utility_rule_mutations import (
    create_version_exception,
    clear_version_exceptions,
    mark_manual_version_link,
    revert_rule_key,
    unmark_manual_version_link,
    validate_manual_version_link_keys,
)
from music_app.services.utility_rules import (
    build_utility_rules_payload as build_cached_utility_rules_payload,
    invalidate_utility_rules_payload_cache,
)
from music_app.services.held_tags import HeldTags
from music_app.services.edit_workflows import (
    ALBUM_IDENTITY_EDIT_FIELDS,
    HeldFilePatience,
    handle_edit_tags_request,
    handle_repair_album_request,
    put_back_media_tags,
    track_names_for_refusal,
    tracks_not_in_library_text,
)


router = APIRouter()


@router.post("/api/library/albums/{album_key:path}/confirm-removal")
async def confirm_missing_album_removal(request: Request, album_key: str) -> JSONResponse:
    await require_action("library.inventory.manage")(request)
    normalized_key = str(album_key or "").strip()
    if not normalized_key:
        return JSONResponse({"ok": False, "error": "Invalid album key"}, status_code=400)
    try:
        health_service = getattr(request.app.state, "library_watch_health_service", None)
        root_health_check = getattr(health_service, "root_allows_destructive_reconciliation", None)
        if not callable(root_health_check):
            raise MissingAlbumRootUnavailable()
        result = await run_in_threadpool(
            PostgresMissingAlbumRemovalService(
                _app_config(request), root_health_check=root_health_check,
            ).confirm_removal,
            normalized_key,
        )
    except MissingAlbumReappeared:
        return JSONResponse(
            {
                "ok": False,
                "error": "Album was found again. Refresh the library before removing it.",
                "code": "album_reappeared",
            },
            status_code=409,
        )
    except MissingAlbumRootUnavailable:
        return JSONResponse(
            {
                "ok": False,
                "error": "The album's library root is unavailable. Reconnect it before removing the album.",
                "code": "library_root_unavailable",
            },
            status_code=409,
        )
    except MissingAlbumNotFound:
        return JSONResponse(
            {"ok": False, "error": "Album not found", "code": "album_not_found"},
            status_code=404,
        )
    library_state = _library_state(request)

    def remove_from_runtime_albums():
        # By key through the album index (H25): only the removed album's entries change.
        index = library_album_index(library_state)
        if removed := index.albums_with_keys((normalized_key,)):
            replace_library_albums(library_state, removed, (), sort_key=album_sort_key)

    def update_runtime_after_removal():
        run_runtime_state_mutation_for_state(remove_from_runtime_albums)
        invalidate_targeted_library_projections(
            library_state,
            _app_config(request),
            revision=int(result["library_revision"]),
            affected_album_keys=(normalized_key,),
        )

    await run_in_threadpool(update_runtime_after_removal)
    return JSONResponse({"ok": True, **result})


@router.post("/api/library/albums/{album_key:path}/keep-missing")
async def keep_missing_album(request: Request, album_key: str) -> JSONResponse:
    """The user keeps a missing album; it is never removed automatically afterwards."""
    await require_action("library.inventory.manage")(request)
    try:
        await run_in_threadpool(PostgresMissingAlbumRemovalService(_app_config(request)).keep_missing, album_key)
    except ValueError:
        return JSONResponse({"ok": False, "error": "Invalid album key"}, status_code=400)
    except MissingAlbumNotFound:
        return JSONResponse({"ok": False, "error": "Album not found", "code": "album_not_found"}, status_code=404)
    return JSONResponse({"ok": True})


@router.post("/api/library/albums/{album_key:path}/rescan")
async def rescan_missing_album(request: Request, album_key: str) -> JSONResponse:
    """Restore a missing album found where it was or where it moved, or say why it is still missing."""
    await require_action("library.inventory.manage")(request)
    normalized_key = str(album_key or "").strip()
    reconcile = getattr(request.app.state, "reconcile_library_paths", None)
    if not normalized_key:
        return JSONResponse({"ok": False, "error": "Invalid album key"}, status_code=400)
    if not callable(reconcile):
        return JSONResponse(
            {"ok": False, "error": "Library watching is not running.", "code": "rescan_unavailable"},
            status_code=503,
        )
    config = _app_config(request)

    searches = getattr(request.app.state, "missing_album_searches", None)

    def rescan() -> dict[str, object]:
        # Reading the roots takes a lock the watcher holds during disk work, so it stays off the event loop.
        # Only lookups run here; a library walk, if needed, runs in the background (freeze guard case 59).
        return MissingAlbumRescan(
            config, reconcile=reconcile, roots=get_library_roots(config), searches=searches,
        ).rescan(normalized_key)

    try:
        result = await run_in_threadpool(rescan)
    except MissingAlbumNotFound:
        return JSONResponse({"ok": False, "error": "Album not found", "code": "album_not_found"}, status_code=404)
    return JSONResponse({"ok": True, **result})


@router.get("/api/library/albums/{album_key:path}/rescan")
async def missing_album_rescan_result(request: Request, album_key: str) -> JSONResponse:
    """The background search a Re-scan started: still searching, or its result."""
    await require_action("library.inventory.manage")(request)
    searches = getattr(request.app.state, "missing_album_searches", None)
    result = searches.result(str(album_key or "").strip()) if searches is not None else None
    if result is None:
        return JSONResponse({"ok": False, "error": "No search for this album", "code": "rescan_not_running"}, status_code=404)
    return JSONResponse({"ok": True, **result})

_EDIT_WRITE_WORKERS = 2
_STRUCTURAL_EDIT_FIELDS = set(ALBUM_IDENTITY_EDIT_FIELDS)
_RELATION_PROJECTION_EDIT_FIELDS = {"album_artist", "artist"}
_MEDIA_TAG_EDIT_FIELDS = {
    "artist",
    "album_artist",
    "album",
    "title",
    "genre",
    "year",
    "track_number",
    "disc_number",
    "total_discs",
    "disc_subtitle",
    "edition",
    "album_type",
}
_SELECTED_POSTGRES_MEDIA_WRITE_REFRESH_FIELDS = _STRUCTURAL_EDIT_FIELDS | _MEDIA_TAG_EDIT_FIELDS


JsonDict = dict[str, object]
ResponseValue = JsonDict | tuple[JsonDict, int]
TrackPathSet = set[str]


def _app_config(request: Request):
    return request.app.state.config


def _library_state(request: Request) -> dict[str, object]:
    return request.app.state.library_state


def _asgi_logger(request: Request):
    logger = getattr(request.app.state, "logger", None)
    if logger is not None:
        return logger
    return logging.getLogger("music_app.asgi.wave_a")


def _start_background_refresh_for_asgi_request(request: Request):
    library_state = _library_state(request)

    def start_asgi_background_refresh(force: bool = False, *, scan_mode: str = "background") -> bool | None:
        return start_background_refresh_for_state(
            library_state,
            _app_config(request),
            _asgi_logger(request),
            force=force,
            scan_mode=scan_mode,
        )

    return start_asgi_background_refresh


async def _json_payload(request: Request) -> JsonDict | None:
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    return payload if isinstance(payload, dict) else None


def _invalid_payload_response(error: str = "Invalid payload", status_code: int = 400) -> tuple[JsonDict, int]:
    return {"ok": False, "error": error}, status_code


def _invalid_album_payload_response() -> tuple[JsonDict, int]:
    return _invalid_payload_response("Invalid album payload")


def _task_not_found_response(task_name: str) -> tuple[JsonDict, int]:
    return _invalid_payload_response(f"{task_name} not found", 404)


def _album_track_paths(album: Mapping[str, object] | None) -> set[str]:
    tracks = album.get("tracks", []) if isinstance(album, Mapping) else []
    return {
        str(track.get("path") or "")
        for track in tracks
        if isinstance(track, Mapping) and str(track.get("path") or "")
    }


def _resolve_collection_tag_edit_refs(
    request: Request,
    album: dict[str, object],
    updates: dict[str, object],
) -> tuple[dict[str, object], dict[str, object]]:
    tracks = album.get("tracks")
    if not isinstance(tracks, list):
        return album, updates
    refs = list(dict.fromkeys(
        str(track.get("media_ref") or "")
        for track in tracks
        if isinstance(track, Mapping) and str(track.get("media_ref") or "")
    ))
    if not refs:
        return album, updates
    if any(
        not isinstance(track, Mapping)
        or not str(track.get("media_ref") or "")
        or (
            str(track.get("path") or "")
            and str(track.get("path")) != str(track.get("media_ref"))
        )
        for track in tracks
    ):
        raise PlaybackContractError(403)
    if not {str(identity) for identity in updates}.issubset(refs):
        raise PlaybackContractError(403)
    service = PlaybackReferenceService({
        **request.app.state.config,
        **request.app.state.auth_policy_config,
    })
    resolved = {}
    for start in range(0, len(refs), 100):
        resolved.update(service.resolve_resume_library_paths(
            request.state.current_actor,
            refs[start:start + 100],
        ))
    if set(resolved) != set(refs):
        raise PlaybackContractError(403)
    projected_tracks = []
    for track in tracks:
        if not isinstance(track, Mapping):
            projected_tracks.append(track)
            continue
        ref = str(track.get("media_ref") or "")
        projected_track = {
            key: value for key, value in track.items()
            if key not in {"media_ref", "playback_ref", "playback_ref_expires_at"}
        }
        if ref:
            projected_track["path"] = resolved[ref]
        projected_tracks.append(projected_track)
    resolved_updates = {
        resolved.get(str(identity), str(identity)): edits
        for identity, edits in updates.items()
    }
    return {**album, "tracks": projected_tracks}, resolved_updates


def _project_collection_tag_edit_result(
    result: object,
    path_refs: Mapping[str, str],
) -> object:
    status_code = None
    payload = result
    if isinstance(result, tuple):
        payload, status_code = result
    if not isinstance(payload, Mapping):
        return result

    def replace_paths(value: object) -> object:
        if isinstance(value, str):
            for raw_path, media_ref in path_refs.items():
                value = value.replace(raw_path, media_ref)
            return value
        if isinstance(value, list):
            return [replace_paths(item) for item in value]
        if isinstance(value, Mapping):
            return {
                path_refs.get(str(key), key): replace_paths(item)
                for key, item in value.items()
            }
        return value

    projected = dict(replace_paths(payload))
    for key in ("updated_album", "updated_albums", "updated_problematic_album"):
        projected.pop(key, None)
    return (projected, status_code) if status_code is not None else projected


def _save_task_result_for_request(request: Request, task_id: str) -> JsonDict:
    payload = save_task_result(task_id)
    context = save_task_projection_context(task_id)
    if context is None:
        return payload
    actor = request.state.current_actor
    if (
        actor.account_id != context.get("account_id")
        or actor.current_library_id != context.get("library_id")
    ):
        raise PlaybackContractError(403)
    return _project_collection_tag_edit_result(
        payload,
        dict(context.get("path_refs") or {}),
    )


def _require_album_payload(payload: Mapping[str, object] | None) -> tuple[JsonDict | None, tuple[JsonDict, int] | None]:
    album = payload.get("album") if isinstance(payload, Mapping) else None
    if not isinstance(album, dict):
        return None, _invalid_album_payload_response()
    return album, None


def _require_album_track_paths(
    album: Mapping[str, object] | None,
    *,
    error_message: str = "Album does not contain any tracks",
) -> tuple[set[str] | None, tuple[JsonDict, int] | None]:
    track_paths = _album_track_paths(album)
    if not track_paths:
        return None, _invalid_payload_response(error_message)
    return track_paths, None


def _normalized_track_path_key(value: object) -> str:
    text = str(value or "").strip()
    return str(Path(text).resolve(strict=False)).casefold() if text else ""


def _authoritative_tag_editor_track_paths(
    request: Request,
    album: Mapping[str, object],
    source_path: str,
) -> set[str]:
    album_key = str(album.get("key") or album.get("album_key") or "").strip()
    if not album_key:
        raise ValueError("The selected album has no authoritative identity.")
    # Persistence is Postgres-only: the album by key, never a walk of the in-memory library (audit L20).
    authoritative_album = PostgresLibraryBrowseRepository(_app_config(request)).build_album_detail_payload(album_key)
    if not isinstance(authoritative_album, Mapping):
        raise ValueError("The selected album is not in the authoritative inventory.")

    authoritative_paths = _album_track_paths(authoritative_album)
    source_key = _normalized_track_path_key(source_path)
    authoritative_keys = {
        _normalized_track_path_key(path) for path in authoritative_paths
    }
    if not source_key or source_key not in authoritative_keys:
        raise ValueError("The selected source file is not in the authoritative album.")
    return authoritative_paths


def _file_names(paths: list[str]) -> list[str]:
    """What a message may show of local files: their names, never their paths."""
    return [Path(path).name for path in paths]


def _edit_tags_files_outside_album(
    album: Mapping[str, object],
    edited_paths: set[str],
    current_albums: list[Mapping[str, object]],
) -> list[str]:
    """Edited files (sorted paths) that are now in another album than the one the editor was
    opened for: an album shown from details loaded before a move or split still lists them.

    ``current_albums`` are grouped the way the gallery groups them, so an album made of
    several stored rows keeps all its files. The opened album is found by its key, then by
    its id (an optimistic album can carry its source's id under its own key). An album that
    no longer exists, or a file outside every album, is left to the save's own checks."""
    album_key = str(album.get("key") or album.get("album_key") or "").strip()
    album_id = str(album.get("album_id") or album.get("id") or "").strip()
    if not edited_paths or not (album_key or album_id):
        return []
    # Every album that answers to the key (or, without one, the id) counts as the opened one.
    opened = [candidate for candidate in current_albums
              if album_key and str(candidate.get("key") or "") == album_key] or [
        candidate for candidate in current_albums
        if album_id and str(candidate.get("album_id") or "") == album_id]
    if not opened:
        return []
    in_opened = set().union(*(_album_track_paths(candidate) for candidate in opened))
    elsewhere = set().union(*(_album_track_paths(candidate) for candidate in current_albums
                              if not any(candidate is match for match in opened)))
    return sorted(path for path in edited_paths if path not in in_opened and path in elsewhere)


def _json_response(value: ResponseValue) -> JSONResponse:
    if isinstance(value, tuple):
        payload, status_code = value
        return JSONResponse(payload, status_code=status_code)
    return JSONResponse(value)


def _current_rules_payload(request: Request | None = None, mutation_seam_id: str | None = None) -> JsonDict:
    if request is not None and _is_postgres_utility_rules_request(request, mutation_seam_id):
        return PostgresLibraryBrowseRepository(_app_config(request)).build_utility_rules_payload()
    explicit_dependencies = (
        {
            "library_state": _library_state(request),
            "config": _app_config(request),
            "logger": _asgi_logger(request),
        }
        if request is not None
        else {}
    )
    return build_cached_utility_rules_payload(
        load_ignored_version_keys=load_ignored_version_keys,
        load_ignored_repair_keys=load_ignored_repair_keys,
        album_to_dict=album_to_dict,
        **explicit_dependencies,
    )


def _find_albums_by_track_paths(
    track_paths: TrackPathSet,
    *,
    library_state: dict[str, object],
) -> list[JsonDict]:
    return [album_to_dict(album) for album in library_album_index(library_state).albums_with_any_track(track_paths)]


def _default_albums_by_track_paths_finder(get_state_provider):
    def find_albums(track_paths: TrackPathSet) -> list[JsonDict]:
        return _find_albums_by_track_paths(track_paths, library_state=get_state_provider())

    return find_albums


def _bridge_queue_finalize_save_task(**kwargs: Any) -> None:
    append_history = kwargs.pop('append_log_history', append_log_history)
    log_event = kwargs.pop('log_app_event', log_app_event)
    find_albums_by_track_paths = kwargs.pop("find_albums_by_track_paths", None)
    find_problematic_album_by_track_paths = kwargs.pop("find_problematic_album_by_track_paths", None)
    structural_edit_fields = kwargs.pop("structural_edit_fields", set(_STRUCTURAL_EDIT_FIELDS))
    kwargs["relation_projection_edit_fields"] = set(_RELATION_PROJECTION_EDIT_FIELDS)
    get_state_provider = kwargs.pop("get_state", None)
    if get_state_provider is None:
        raise ValueError("get_state is required")

    config = kwargs.get("config")
    logger = kwargs.get("logger")
    intent = _TagEditIntentFinalizer.from_save_options(config, kwargs)
    before_persistence_commit = intent.before_commit
    scoped_postgres_exception_only = bool(
        kwargs.get("scoped_postgres_exception_only")
    )
    changed_paths = set(kwargs.get("changed_paths") or ())
    scoped_exception_values = {
        normalize_exception_value(entry.get("exception_type"))
        for path, entry in dict(kwargs.get("updated_file_cache") or {}).items()
        if path in changed_paths and isinstance(entry, Mapping)
    }
    clears_scoped_exception = (
        scoped_postgres_exception_only
        and scoped_exception_values == {""}
    )

    def persist_scoped_exception_membership() -> object:
        if not isinstance(config, Mapping):
            raise RuntimeError(
                "Scoped PostgreSQL exception persistence requires app configuration."
            )
        return persist_structural_tag_edit_for_config(
            config,
            changed_paths=set(kwargs.get("changed_paths") or ()),
            previous_file_entries=dict(
                kwargs.get("previous_file_cache") or {}
            ),
            updated_file_entries=dict(
                kwargs.get("updated_file_cache") or {}
            ),
            changed_field_names=set(
                kwargs.get("changed_field_names") or ()
            ),
            before_commit=before_persistence_commit,
            rebuild_relation_projection=False,
            blank_album_evidence=lambda paths: album_container_sibling_entries(get_state_provider(), paths),
        )

    complete_scoped_persistence = None
    if clears_scoped_exception:
        complete_scoped_persistence = persist_scoped_exception_membership
    else:
        complete_scoped_persistence = intent.complete
    if find_albums_by_track_paths is None:
        find_albums_by_track_paths = _default_albums_by_track_paths_finder(get_state_provider)
    if find_problematic_album_by_track_paths is None:
        try:
            signature = inspect.signature(_find_problematic_album_by_track_paths)
        except (TypeError, ValueError):
            accepts_explicit_dependencies = True
        else:
            accepts_explicit_dependencies = "config" in signature.parameters or any(
                parameter.kind == inspect.Parameter.VAR_KEYWORD
                for parameter in signature.parameters.values()
            )
        if accepts_explicit_dependencies:
            find_problematic_album_by_track_paths = lambda track_paths: _find_problematic_album_by_track_paths(
                track_paths,
                config=config,
                library_state=get_state_provider(),
                logger=logger,
            )
        else:
            find_problematic_album_by_track_paths = lambda track_paths: _find_problematic_album_by_track_paths(track_paths)
    queue_finalize_save_task(
        get_state=get_state_provider,
        run_state_mutation=run_runtime_state_mutation_for_state,
        rebuild_affected_albums_in_state=lambda st, previous_file_cache, updated_file_cache, changed_paths, separate_release_keys: _rebuild_affected_albums_in_state(
            st,
            previous_file_cache,
            updated_file_cache,
            changed_paths,
            separate_release_keys,
        ),
        build_relation_views=lambda albums, config: rebuild_relation_views(albums, config),
        schedule_cache_updates_save=lambda payload, baseline, **save_options: schedule_cache_updates_save_for_config(
            config,
            payload,
            baseline_file_cache=baseline,
            **save_options,
        ),
        append_log_history=append_history,
        log_app_event=log_event,
        find_albums_by_track_paths=find_albums_by_track_paths,
        find_problematic_album_by_track_paths=find_problematic_album_by_track_paths,
        structural_edit_fields=set(structural_edit_fields),
        before_persistence_commit=before_persistence_commit,
        complete_scoped_persistence=complete_scoped_persistence,
        record_scoped_persistence_failure=intent.record_failure,
        catch_up_verified_save=intent.catch_up,
        **kwargs,
    )


def _tag_edit_match_choice(request: Request, choice: object):
    """Rows 7–8: the answer to "This edit no longer matches MusicBrainz", with who gave it. Continue & Unlink
    removes a match, so it takes the right to review matches; an answer the page could not have sent is refused."""
    if choice in (None, ""):
        return None, None
    if choice not in MATCH_CHOICES:
        return None, ({"ok": False, "error": "Invalid MusicBrainz choice."}, 400)
    if choice == "unlink" and not allowed_actions_for_request(
            request, ("library.metadata_matches.review",)).allows("library.metadata_matches.review"):
        return None, ({"ok": False, "error": "You can't remove this album's MusicBrainz match."}, 403)
    return (choice, request.state.current_actor.account_id), None


class _TagEditIntentFinalizer:
    """Finishes a save's durable tag edit intent, for every finalize path. EDIT-TAGS-PARTIAL-SAVE (owner,
    2026-12-08): each finishing statement also drops the files a partial save did not save, so the record
    never lists them even when the save's own narrowing write failed. Without an intent the commit and failure
    steps do nothing, and there is no step that completes it on its own."""

    def __init__(self, config, intent_id: str, exception_updates: dict, unsaved_paths: list[str],
                 rating_choice: object = None, album_ratings: Mapping[str, object] | None = None) -> None:
        self._config = config
        self._rating_choice = rating_choice
        self._intent_id = intent_id
        self._exception_updates = exception_updates
        self._narrowing = {"unsaved_paths": unsaved_paths} if unsaved_paths else {}
        self._repository = PostgresTagEditIntentRepository(config) if intent_id else None
        # The typed Album Rating, written once: last in the save's transaction, or when a save that commits no
        # transaction of its own completes.
        self._album_ratings = dict((album_ratings or {}).get("ratings") or {})
        self._album_rating_writer = None
        if self._album_ratings:
            from music_app.services.edit_tags_album_rating import AlbumRatingWriter

            self._album_rating_writer = AlbumRatingWriter(config, int(album_ratings["account_id"]))
        self.complete = self._complete if self._repository is not None or self._album_ratings else None
        self.catch_up = _verified_save_catch_up(config, intent_id)
        # Marked for a future tag write: a rating choice stays in the app, the files' rating tags as they are.
        self.before_commit = self._before_commit
        if rating_choice:
            from music_app.services.scan_cache_persistence import SaveTransactionHook

            self._rating_written: list = []
            self.before_commit = SaveTransactionHook(self._hold_rating_choice, self._before_commit)

    @classmethod
    def from_save_options(cls, config, options: dict) -> "_TagEditIntentFinalizer":
        intent_id = str(options.pop("tag_edit_intent_id", "") or "").strip()
        return cls(
            config,
            intent_id if isinstance(config, Mapping) else "",
            dict(options.pop("exception_updates", {}) or {}),
            list(options.pop("tag_edit_unsaved_paths", ()) or ()),
            options.pop("rating_choice", None),
            options.pop("album_ratings", None),
        )

    def _hold_rating_choice(self, connection) -> None:
        from music_app.services.edit_tags_rating_choice import hold_in_transaction

        self._rating_written = hold_in_transaction(connection, self._rating_choice)

    def _before_commit(self, connection) -> object:
        if self._rating_choice:
            from music_app.services.edit_tags_rating_choice import confirm_in_transaction

            confirm_in_transaction(connection, self._rating_choice, self._rating_written)
        self._write_album_ratings(connection)
        if self._repository is None:
            return None
        return self._repository.complete_in_transaction(
            connection, self._intent_id, exception_updates=self._exception_updates, **self._narrowing,
        )

    def _write_album_ratings(self, connection) -> None:
        if self._album_ratings:
            ratings, self._album_ratings = self._album_ratings, {}
            self._album_rating_writer.write(ratings, connection=connection)

    def _complete(self) -> None:
        self._write_album_ratings(None)
        if self._repository is not None:
            self._repository.complete(self._intent_id, exception_updates=self._exception_updates, **self._narrowing)

    def record_failure(self, compensation_succeeded: bool, error: object) -> None:
        if self._repository is None:
            return
        if compensation_succeeded:
            self._repository.mark_terminal(
                self._intent_id, status="rolled_back", last_error=str(error), **self._narrowing,
            )
        else:
            self._repository.mark_recovery_failed(self._intent_id, error, **self._narrowing)


def _keep_validated_destinations(handler_options: dict[str, object]) -> Callable[[Iterable[str]], object]:
    """The destination albums this save's validation works out, for its rating question right after: read by the
    edited paths, None unless the validation covered exactly those."""
    validate, kept = handler_options.get("prevalidate_structural_tag_edit"), {}
    if validate is not None:
        def prevalidate(**options):
            kept.update(paths=set(options["changed_paths"]), destinations=validate(**options))

        handler_options["prevalidate_structural_tag_edit"] = prevalidate
    return lambda paths: kept.get("destinations") if kept.get("paths") == set(paths) else None


def _edit_tags_rating_check(config, auth_policy_config, account_id: int, choice: object, logger,
                            validated_destinations: Callable[[Iterable[str]], object] = lambda _paths: None):
    """The rating question of a save that joins albums: read once, by the edited files, right before the save
    writes anything (edit_tags_rating_choice). Only a field that can move a track to another album asks it. A
    question that cannot be read never fails the save, as a failed fold read does not: the join then carries
    ratings as it always has. With the destinations the save's validation worked out, one statement tells whether
    two different ratings can meet; only then is the whole question worked out."""
    def check(updates):
        from music_app.services import stray_fold_decision
        from music_app.services.edit_tags_rating_choice import EditTagsRatingChoice, save_may_ask
        from music_app.services.library_roots import get_library_roots
        from music_app.services.rating_choice import RatingChoiceRequired
        from music_app.services.scan_cache_persistence import _TARGETED_INVENTORY_EDIT_FIELDS

        from music_app.services.edit_tags_album_rating import parse_album_rating

        moving_fields = stray_fold_decision._DECIDING_FIELDS - _TARGETED_INVENTORY_EDIT_FIELDS
        # A save that moves no track to another album joins nothing: it reads nothing.
        if not any(moving_fields & set(values) for values in updates.values() if isinstance(values, Mapping)):
            return None
        # A typed Album Rating is the choice; it is no file tag, so it moves no track.
        typed = {str(path): parse_album_rating(values["album_rating"]) for path, values in updates.items()
                 if isinstance(values, Mapping) and "album_rating" in values}
        updates = {str(path): {field: value for field, value in values.items() if field != "album_rating"}
                   for path, values in updates.items() if isinstance(values, Mapping)}
        try:
            if not save_may_ask(config, account_id=account_id, paths=set(updates),
                                destinations=validated_destinations(updates)):
                return None
            entries = stray_fold_decision.save_entries(config, updates)
            if entries is None or not entries[2] & moving_fields:
                return None
            previous, updated, changed_fields = entries
            return EditTagsRatingChoice({**config, **auth_policy_config}, roots=get_library_roots(config)).check(
                account_id=account_id, previous_entries=previous, updated_entries=updated,
                changed_fields=changed_fields, choice=choice, typed_ratings=typed)
        except RatingChoiceRequired:
            raise
        except Exception as exc:
            # The error class only: formatting a traceback reads every frame's source file.
            logger.warning("The rating question of a save could not be read (%s); its join carries ratings as before.",
                           type(exc).__name__)
            return None

    return check


def _verified_save_catch_up(config, tag_edit_intent_id: str):
    """Owner's rule (2026-11-23): a save with written, verified files has succeeded. A DB-step failure after
    that queues the library's catch-up with only this save's files; nothing is restored. None without a
    stored intent (nothing to catch up from)."""
    if not tag_edit_intent_id:
        return None
    from music_app.services.tag_edit_catch_up import queue_tag_edit_catch_up

    return lambda *, on_settled: queue_tag_edit_catch_up(config, tag_edit_intent_id, on_settled=on_settled)


def _settle_unfinished_failed_intent(config, intent_id: str, result_payload: object) -> None:
    """A save that failed after journaling its intent and before a save task owns it (a media write that
    failed or did not verify, a failed exception override) is resolved now from its real files, never left
    "prepared" until a restart (2026-12-06, sandbox1). The handler has released the intent, so the catch-up
    claims it."""
    if (
        intent_id
        and isinstance(result_payload, Mapping)
        and result_payload.get("ok") is False
        and not str(result_payload.get("save_task_id") or "").strip()
    ):
        from music_app.services.tag_edit_catch_up import queue_tag_edit_catch_up

        queue_tag_edit_catch_up(config, intent_id)


@router.get("/library-settings")
async def library_settings_read(request: Request) -> JSONResponse:
    from music_app.services.policy_asgi import allowed_actions_for_request
    scope = await root_request_scope(request)
    return JSONResponse(
        {
            "ok": True,
            "allowed_actions": allowed_actions_for_request(request, ("library.settings.manage", "library.filesystem.browse", "library.paths.read", "library.files.edit_tags")).as_payload(),
            "settings": await run_in_threadpool(load_library_root_settings, _app_config(request), **scope),
            "held_roots": await run_in_threadpool(_held_library_roots, _app_config(request)),
        }
    )


def _held_library_roots(config) -> list[dict[str, str]]:
    """Roots held because they overlap another root by folder identity (migration 0360): ids only, the
    settings carry their paths. One query, no filesystem call."""
    from music_app.services.library_root_overlaps import load_root_overlaps

    try:
        held = load_root_overlaps(config)
    except Exception:
        logging.getLogger(__name__).warning("Overlapping library roots could not be read.", exc_info=True)
        return []
    return [
        {"root_id": overlap["root_id"], "overlaps_root_id": overlap["overlaps_root_id"]}
        for overlap in held.values()
    ]


@router.get("/library-settings/browse")
async def library_settings_browse(request: Request, path: str = "") -> JSONResponse:
    from music_app.services.policy_asgi import can_browse_server_folders
    await root_request_scope(request)
    config = _app_config(request)
    if not can_browse_server_folders(request):
        from fastapi import HTTPException
        raise HTTPException(403, "Directory browsing is unavailable")
    return JSONResponse({"ok": True, **await run_in_threadpool(bounded_directories, config, path)})


@router.post("/library-settings")
async def library_settings_write(request: Request) -> JSONResponse:
    scope = await root_request_scope(request)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())

    settings_payload = payload.get("settings", payload)
    if not isinstance(settings_payload, dict):
        return _json_response(
            ({"ok": False, "error": "Library settings payload must be an object."}, 400)
        )
    if settings_payload.get("metadata_corrections") == "write_tags":
        # Turning on "Write in tags" lets the app edit tags on the user's behalf.
        from music_app.services.policy_asgi import allowed_actions_for_request

        current = await run_in_threadpool(load_library_root_settings, _app_config(request), **scope)
        may_edit_tags = allowed_actions_for_request(request, ("library.files.edit_tags",)).as_payload().get("library.files.edit_tags") is True
        if current.get("metadata_corrections") != "write_tags" and not may_edit_tags:
            return _json_response(({"ok": False, "error": "Writing corrections in tags needs permission to edit tags."}, 403))

    try:
        if bases := _app_config(request).get("ALBUM_HAVEN_LIBRARY_BROWSE_BASES"):
            saved = await run_in_threadpool(load_library_root_settings, _app_config(request), **scope)
            await run_in_threadpool(refuse_new_roots_outside, bases, saved, settings_payload)
        replace_live_watch_roots = getattr(
            request.app.state,
            "replace_library_watch_roots",
            None,
        )
        write_lock = getattr(request.app.state, "library_settings_write_lock", None)
        if write_lock is None:
            write_lock = asyncio.Lock()
            request.app.state.library_settings_write_lock = write_lock
        async with write_lock:
            result = await run_in_threadpool(
                save_library_settings_and_start_refresh,
                _app_config(request),
                settings_payload,
                **scope,
                library_state=_library_state(request),
                start_background_refresh=_start_background_refresh_for_asgi_request(request),
                queue_root_change_scan=lambda identity: queue_root_change_scan_for_state(
                    _library_state(request), _app_config(request), _asgi_logger(request), identity,
                ),
                reconcile_root_changes=getattr(request.app.state, "reconcile_library_root_changes", None),
                build_status_payload=lambda: _build_status_payload_from_state(_library_state(request)),
                replace_watch_roots=(
                    replace_live_watch_roots
                    if callable(replace_live_watch_roots)
                    else (lambda _roots: None)
                ),
            )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))

    return JSONResponse({"ok": True, **result})


@router.get("/utilities/rules")
def utility_rules(request: Request) -> JSONResponse:
    if _is_postgres_utility_rules_request(request):
        return JSONResponse(_current_rules_payload(request))
    return JSONResponse(_current_rules_payload(request))


def _is_postgres_utility_rules_request(request: Request, mutation_seam_id: str | None = None) -> bool:
    config = _app_config(request)
    browse_selection = select_runtime_persistence_adapter("library_browse", config)
    if browse_selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
        return False
    if mutation_seam_id is None:
        return True
    mutation_selection = select_runtime_persistence_adapter(mutation_seam_id, config)
    return mutation_selection.effective_backend == PERSISTENCE_BACKEND_POSTGRES


def _is_selected_postgres_library_browse_request(request: Request) -> bool:
    config = _app_config(request)
    browse_selection = select_runtime_persistence_adapter("library_browse", config)
    return browse_selection.effective_backend == PERSISTENCE_BACKEND_POSTGRES


def _repair_album_rule_state_keys(payload: Mapping[str, object]) -> tuple[set[str], set[str]]:
    ignored_values = payload.get("ignored_rows")
    if not isinstance(ignored_values, list):
        ignored_values = payload.get("ignored_row_keys")
    if not isinstance(ignored_values, list):
        ignored_values = []
    separate_values = payload.get("separate_release_keys")
    if not isinstance(separate_values, list):
        separate_values = []
    return (
        {str(value).strip() for value in ignored_values if str(value).strip()},
        {str(value).strip() for value in separate_values if str(value).strip()},
    )


def _normalize_asgi_repair_album_payload(payload: JsonDict) -> JsonDict:
    if isinstance(payload.get("ignored_rows"), list):
        return payload
    if not isinstance(payload.get("ignored_row_keys"), list):
        return payload
    normalized = dict(payload)
    normalized["ignored_rows"] = list(payload["ignored_row_keys"])
    return normalized


def _is_postgres_repair_album_embedded_response_request(
    request: Request,
    payload: Mapping[str, object],
) -> bool:
    selected_rows = payload.get("selected_rows", [])  # none named is none selected (design slice 3: no mirror read)
    if not isinstance(selected_rows, list):
        return False
    selected_row_keys = {str(value).strip() for value in selected_rows if str(value).strip()}
    if selected_row_keys:
        return False

    ignored_row_keys, separate_release_keys = _repair_album_rule_state_keys(payload)
    if not ignored_row_keys and not separate_release_keys:
        return False
    if not _is_postgres_utility_rules_request(request):
        return False

    config = _app_config(request)
    if ignored_row_keys:
        ignored_selection = select_runtime_persistence_adapter("ignored_repairs", config)
        if ignored_selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
            return False
    if separate_release_keys:
        separate_selection = select_runtime_persistence_adapter("separate_releases", config)
        if separate_selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
            return False
    return True


def _has_repair_album_media_write_rows(payload: Mapping[str, object]) -> bool:
    selected_rows = payload.get("selected_rows")
    if not isinstance(selected_rows, list):
        return False
    return any(str(value).strip() for value in selected_rows)


def _has_edit_tags_media_write_fields(payload: Mapping[str, object]) -> bool:
    updates = payload.get("updates")
    if not isinstance(updates, Mapping):
        return False
    for raw_edits in updates.values():
        if not isinstance(raw_edits, Mapping):
            continue
        if any(str(field or "") in _MEDIA_TAG_EDIT_FIELDS for field in raw_edits):
            return True
    return False


def _edit_tags_reservation_resource_keys(
    album: Mapping[str, object],
    updates: Mapping[str, object],
) -> set[str]:
    media_write_paths = {
        str(raw_path)
        for raw_path, raw_edits in updates.items()
        if str(raw_path)
        and isinstance(raw_edits, Mapping)
        and any(
            str(field or "") in _MEDIA_TAG_EDIT_FIELDS
            for field in raw_edits
        )
    }
    if not media_write_paths:
        return set()

    current_album_artist = str(album.get("album_artist") or "")
    current_album_title = str(
        album.get("name") or album.get("album") or ""
    )
    current_edition = str(album.get("edition") or "") or None
    current_year = album.get("year")
    source_album_key = str(album.get("key") or "").strip() or _album_key(
        current_album_artist,
        current_album_title,
        current_edition,
        current_year,
    )
    identity_fields = {"album", "album_artist", "year", "edition"}
    destination_album_keys: set[str] = set()
    for raw_edits in updates.values():
        if not isinstance(raw_edits, Mapping):
            continue
        if not identity_fields.intersection(
            str(field or "") for field in raw_edits
        ):
            continue
        destination_album_keys.add(
            _album_key(
                str(
                    raw_edits.get("album_artist") or ""
                    if "album_artist" in raw_edits
                    else current_album_artist
                ),
                str(
                    raw_edits.get("album") or ""
                    if "album" in raw_edits
                    else current_album_title
                ),
                (
                    str(raw_edits.get("edition") or "") or None
                    if "edition" in raw_edits
                    else current_edition
                ),
                (
                    raw_edits.get("year")
                    if "year" in raw_edits
                    else current_year
                ),
            )
        )
    return structural_tag_edit_resource_keys(
        source_album_key,
        media_write_paths,
        destination_album_keys,
    )


def _is_selected_postgres_targeted_structural_edit_request(
    request: Request,
    payload: Mapping[str, object],
) -> bool:
    if not _is_selected_postgres_library_browse_request(request):
        return False
    updates = payload.get("updates")
    if not isinstance(updates, Mapping) or not updates:
        return False
    field_sets: set[frozenset[str]] = set()
    for raw_edits in updates.values():
        if not isinstance(raw_edits, Mapping):
            return False
        field_sets.add(frozenset(str(field or "") for field in raw_edits))
    return any(fields & _MEDIA_TAG_EDIT_FIELDS for fields in field_sets) and all(
        bool(fields) and fields <= (_MEDIA_TAG_EDIT_FIELDS | {"exception_type", "custom_collection_name", "album_rating"})
        for fields in field_sets
    )


def _empty_affected_album_dicts(
    _previous_file_cache,
    _updated_file_cache,
    _requested_track_paths,
    _changed_paths,
    _separate_release_keys,
) -> list[JsonDict]:
    return []


def _empty_albums_by_track_paths(_track_paths: TrackPathSet) -> list[JsonDict]:
    return []


def _empty_problematic_album_by_track_paths(_track_paths: TrackPathSet) -> JsonDict | None:
    return None


def _asgi_albums_by_track_paths_finder(request: Request):
    config = _app_config(request)
    library_state = _library_state(request)

    def find_albums(track_paths: TrackPathSet) -> list[JsonDict]:
        return [
            album_detail_to_dict(album, config=config)
            for album in library_album_index(library_state).albums_with_any_track(track_paths)
        ]

    return find_albums


def _asgi_problematic_album_by_track_paths_finder(request: Request):
    config = _app_config(request)
    library_state = _library_state(request)
    logger = _asgi_logger(request)

    def find_problematic_album(track_paths: TrackPathSet) -> JsonDict | None:
        return _find_problematic_album_by_track_paths(
            track_paths, config=config, library_state=library_state, logger=logger,
        )

    return find_problematic_album


def _asgi_cache_entry_updater(request: Request):
    updater_signature = inspect.signature(_update_cache_entry_after_repairs)
    supports_logger = "logger" in updater_signature.parameters or any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in updater_signature.parameters.values()
    )

    def update_cache_entry(path, entry, repairs):
        if supports_logger:
            return _update_cache_entry_after_repairs(
                path,
                entry,
                repairs,
                logger=_asgi_logger(request),
            )
        return _update_cache_entry_after_repairs(path, entry, repairs)

    return update_cache_entry


def _selected_postgres_media_write_response(value: ResponseValue) -> ResponseValue:
    if isinstance(value, tuple):
        return value
    if not value.get("save_task_id"):
        return value
    response = dict(value)
    response["updated_album"] = None
    response["updated_albums"] = []
    response["updated_problematic_album"] = None
    response["requires_view_refresh"] = True
    return response


async def _with_problematic_files_origin_album(
    request: Request,
    payload: Mapping[str, object],
    value: ResponseValue,
) -> ResponseValue:
    """A completed save started in Problematic Files answers with that album's own entry (``None``
    once it has no problem left), read by its files, so the list changes at the acknowledgement
    instead of after a read of the whole list."""
    updates = payload.get("updates")
    if (
        isinstance(value, tuple)
        or payload.get("problematic_files_origin") is not True
        or value.get("save_task_status") != "completed"
        or not isinstance(updates, Mapping)
        or not updates
    ):
        return value
    response = dict(value)
    edited_paths = {str(path) for path in updates}
    # The Problematic Files album is the one its unedited files still make up; only when the save
    # edited all of them does the entry follow the edited files (FTC-NON-ALBUM-014: a track whose
    # Album was cleared leaves, and the album keeps its sibling).
    origin_album = payload.get("album")
    origin_track_paths = origin_album.get("track_paths") if isinstance(origin_album, Mapping) else None
    origin_paths = {
        path for path in (origin_track_paths if isinstance(origin_track_paths, list) else [])
        if isinstance(path, str) and path.strip()
    }
    try:
        response["updated_problematic_album"] = await run_in_threadpool(
            PostgresLibraryBrowseRepository(_app_config(request)).build_problematic_album_payload_by_track_paths,
            (origin_paths - edited_paths) or edited_paths,
        )
    except Exception as error:
        # The save stands; without its entry the client keeps the list until it reconciles.
        await log_caught_off_event_loop(
            _asgi_logger(request).warning, "Problematic Files entry of a saved album could not be read.", error=error)
        response.pop("updated_problematic_album", None)
    return response


def _with_response_step_timings(
    value: ResponseValue, steps_ms: Mapping[str, float], *, total_ms: float, logger, fold_steps_ms: Mapping[str, float],
) -> ResponseValue:
    """A completed save's steps after its save task, which has logged its own line by then: in the answer beside the
    task's phases, and in one line with the whole request's time, so no server work hides between the two. The
    line also has the fold read's own steps; what they leave of its phase is the wait for a worker thread."""
    if isinstance(value, tuple) or value.get("save_task_status") != "completed":
        return value
    recorder = save_task_timing_recorder(str(value.get("save_task_id") or ""))
    if recorder is None:
        return value
    for phase, elapsed_ms in steps_ms.items():
        recorder.record(phase, elapsed_ms)
    phases, fold_steps = ({name: round(elapsed_ms, 2) for name, elapsed_ms in steps.items()}
                          for steps in (steps_ms, fold_steps_ms))
    logger.info("Edit Tags save response timings request_ms=%.2f phases=%s committed_folds=%s",
                total_ms, phases, fold_steps)
    return {**value, "phase_timings_ms": recorder.snapshot()["phase_timings_ms"]}


async def _with_committed_folds(
    request: Request,
    payload: Mapping[str, object],
    value: ResponseValue,
    steps_ms: dict[str, float],
) -> ResponseValue:
    """A completed save answers with the folds of its committed albums, read by its files, so a page
    whose fold decision failed or was outdated folds the copy at once (owner, 2026-11-29, "Fold
    immediately"). Read-only; never fails the save. ``steps_ms`` takes the read's own steps."""
    updates = payload.get("updates")
    if (
        isinstance(value, tuple)
        or value.get("save_task_status") != "completed"
        or not isinstance(updates, Mapping)
        or not updates
    ):
        return value
    try:
        with collect_persistence_stages() as stages:
            try:
                folds = await run_in_threadpool(decide_committed_folds, _app_config(request), updates)
            finally:
                steps_ms.update(stages)
    except Exception as error:
        await log_caught_off_event_loop(
            _asgi_logger(request).warning, "The folds of a saved album could not be read.", error=error)
        return value
    if not folds.get("ok") or not folds.get("albums"):
        return value
    return {**value, "folds": {"albums": folds["albums"]}}


class _EditTagsReservation:
    """Transfer both owners through the existing finalizer release boundary."""

    def __init__(self, intent_lease, structural_reservation):
        self._intent_lease = intent_lease
        self._structural_reservation = structural_reservation
        self.resource_keys = frozenset(
            getattr(structural_reservation, "resource_keys", ()) or ()
        )
        # The checks of the files to write (design 2026-12-08, section 4) belong to the structural reservation.
        for check in ("stored_identity", "songs_checked", "read_again", "verified_media_write"):
            setattr(self, check, getattr(structural_reservation, check, None))
        self._released = False

    def release(self):
        if self._released:
            return
        self._released = True
        try:
            self._intent_lease.release()
        finally:
            if self._structural_reservation is not None:
                self._structural_reservation.release()


async def _run_edit_tags_handler_with_reservation(
    handler_options: Mapping[str, object],
    structural_tag_edit_reservation: object | None,
):
    handler_started = Event()
    try:
        reserved_handler_options = {
            **handler_options,
            "structural_tag_edit_reservation": (
                structural_tag_edit_reservation
            ),
        }

        def run_handler():
            handler_started.set()
            return handle_edit_tags_request(**reserved_handler_options)

        return await run_in_threadpool(run_handler)
    except BaseException:
        if not handler_started.is_set():
            release = getattr(
                structural_tag_edit_reservation,
                "release",
                None,
            )
            if callable(release):
                release()
        raise


def _selected_postgres_media_write_queue_finalize_save_task(**kwargs: Any) -> None:
    _bridge_queue_finalize_save_task(
        find_albums_by_track_paths=_empty_albums_by_track_paths,
        find_problematic_album_by_track_paths=_empty_problematic_album_by_track_paths,
        structural_edit_fields=set(_SELECTED_POSTGRES_MEDIA_WRITE_REFRESH_FIELDS),
        **kwargs,
    )


def _asgi_bridge_queue_finalize_save_task_builder(
    request: Request,
    *,
    wait_for_completion: bool = False,
    history_scope=None,
):
    history_scope = history_scope or getattr(request.state, 'history_scope', None)
    def queue_finalize_with_asgi_state(**kwargs: Any) -> None:
        kwargs.pop("held_tags", None)  # for a finalizer that puts files back; this one never does
        _bridge_queue_finalize_save_task(
            get_state=lambda: _library_state(request),
            wait_for_completion=wait_for_completion,
            append_log_history=lambda config, entry: append_log_history(config, entry, scope=history_scope),
            log_app_event=lambda config, logger, message, **extra: log_app_event(config, logger, message, history_scope=history_scope, **extra),
            **kwargs,
        )

    return queue_finalize_with_asgi_state


def _asgi_selected_postgres_media_write_queue_finalize_save_task_builder(request: Request, *, history_scope=None):
    history_scope = history_scope or getattr(request.state, 'history_scope', None)
    def compensate_media_write(
        *,
        held_tags: Mapping[str, HeldTags],
        verified_media_write,
        changed_paths: set[str],
        previous_file_entries: dict[str, dict[str, object]],
        updated_file_entries: dict[str, dict[str, object]] | None = None,
        changed_field_names: set[str],
    ) -> None:
        failures: list[str] = []
        restore_patience = HeldFilePatience()
        exception_rollbacks: dict[str, str] = {}
        for path in sorted(changed_paths):
            previous_entry = previous_file_entries.get(path)
            if not isinstance(previous_entry, Mapping):
                failures.append(f"{path}: previous metadata is unavailable")
                continue
            updated_entry = (updated_file_entries or {}).get(path)
            path_field_names = {
                field
                for field in changed_field_names
                if not isinstance(updated_entry, Mapping)
                or previous_entry.get(field, "")
                != updated_entry.get(field, "")
            }
            if "exception_type" in path_field_names:
                exception_rollbacks[path] = normalize_exception_value(
                    previous_entry.get("exception_type")
                )
            if path not in held_tags:
                if path_field_names & _MEDIA_TAG_EDIT_FIELDS:
                    failures.append(f"{path}: the file's own tags were not read")
                continue
            try:
                put_back_media_tags(
                    path, held_tags[path], patience=restore_patience, verified_media_write=verified_media_write,
                )
            except Exception as exc:
                failures.append(f"{path}: {exc}")
        if exception_rollbacks:
            try:
                set_track_exception_overrides(
                    _app_config(request),
                    exception_rollbacks,
                )
            except Exception as exc:
                failures.append(f"exception overrides: {exc}")
        if failures:
            raise RuntimeError(
                "Tag edit database commit failed and media compensation also "
                f"failed: {'; '.join(failures)}"
            )

    def queue_selected_postgres_media_write(**kwargs: Any) -> None:
        _selected_postgres_media_write_queue_finalize_save_task(
            get_state=lambda: _library_state(request),
            wait_for_completion=True,
            compensate_save_task=partial(
                compensate_media_write,
                held_tags=kwargs.pop("held_tags", {}),
                verified_media_write=getattr(
                    kwargs.get("structural_tag_edit_reservation"), "verified_media_write", None,
                ),
            ),
            append_log_history=lambda config, entry: append_log_history(config, entry, scope=history_scope),
            log_app_event=lambda config, logger, message, **extra: log_app_event(config, logger, message, history_scope=history_scope, **extra),
            **kwargs,
        )

    return queue_selected_postgres_media_write


def _asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder(
    request: Request,
    *, history_scope=None,
):
    history_scope = history_scope or getattr(request.state, 'history_scope', None)
    def queue_selected_postgres_structural_tag_edit(**kwargs: Any) -> None:
        config = kwargs["config"]
        intent = _TagEditIntentFinalizer.from_save_options(config, kwargs)
        queue_finalize_structural_tag_edit_save_task(
            wait_for_completion=True,
            get_state=lambda: _library_state(request),
            run_state_mutation=run_runtime_state_mutation_for_state,
            rebuild_affected_albums_in_state=lambda st, previous_file_cache, updated_file_cache, changed_paths, separate_release_keys: _rebuild_affected_albums_in_state(
                st,
                previous_file_cache,
                updated_file_cache,
                changed_paths,
                separate_release_keys,
            ),
            persist_structural_tag_edit=lambda **options: persist_structural_tag_edit_for_config(
                config,
                rebuild_relation_projection=bool(
                    set(options.get("changed_field_names") or ())
                    & _RELATION_PROJECTION_EDIT_FIELDS
                ),
                **options,
            ),
            before_persistence_commit=intent.before_commit,
            record_scoped_persistence_failure=intent.record_failure,
            catch_up_verified_save=intent.catch_up,
            append_log_history=lambda app_config, entry: append_log_history(
                app_config,
                entry,
                scope=history_scope,
            ),
            log_app_event=lambda app_config, logger, message, **extra: log_app_event(
                app_config,
                logger,
                message,
                history_scope=history_scope,
                **extra,
            ),
            find_albums_by_track_paths=_postgres_album_finder_for_track_paths(request),
            find_problematic_album_by_track_paths=_empty_problematic_album_by_track_paths,
            structural_edit_fields=set(_SELECTED_POSTGRES_MEDIA_WRITE_REFRESH_FIELDS),
            relation_projection_edit_fields=set(_RELATION_PROJECTION_EDIT_FIELDS),
            schedule_relation_projection_rebuild=lambda reason: (
                schedule_relation_projection_rebuild(
                    config,
                    reason=reason,
                    logger=_asgi_logger(request),
                )
            ),
            **kwargs,
        )

    return queue_selected_postgres_structural_tag_edit


def _repair_album_embedded_response_matchers(request: Request, payload: Mapping[str, object]):
    if not _is_postgres_repair_album_embedded_response_request(request, payload):
        return _asgi_problematic_album_by_track_paths_finder(request), _asgi_albums_by_track_paths_finder(request)
    return _postgres_track_path_album_finders(request)


def _postgres_track_path_album_finders(request: Request):
    """The problematic album and the albums holding given track paths, read by those paths from Postgres."""
    repository: PostgresLibraryBrowseRepository | None = None

    def repo() -> PostgresLibraryBrowseRepository:
        nonlocal repository
        if repository is None:
            repository = PostgresLibraryBrowseRepository(_app_config(request))
        return repository

    def find_problematic_album(track_paths: TrackPathSet) -> JsonDict | None:
        return repo().build_problematic_album_payload_by_track_paths(track_paths)

    def find_albums(track_paths: TrackPathSet) -> list[JsonDict]:
        return repo().build_album_payloads_by_track_paths(track_paths)

    return find_problematic_album, find_albums


def _is_postgres_edit_tags_exception_only_response_request(
    request: Request,
    payload: Mapping[str, object],
) -> bool:
    updates = payload.get("updates")
    if not isinstance(updates, Mapping) or not updates:
        return False
    for raw_edits in updates.values():
        if not isinstance(raw_edits, Mapping):
            return False
        field_names = {str(field or "") for field in raw_edits}
        if not field_names or not field_names <= {
            "exception_type",
            "custom_collection_name",
        }:
            return False

    config = _app_config(request)
    exception_selection = select_runtime_persistence_adapter("exception_overrides", config)
    if exception_selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
        return False
    browse_selection = select_runtime_persistence_adapter("library_browse", config)
    return browse_selection.effective_backend == PERSISTENCE_BACKEND_POSTGRES


class EditTagsTracksNotInLibrary(ValueError):
    """Requested tracks the library no longer holds, named for the user, never by path."""

    def __init__(self, names: list[str]):
        # Owner (2026-11-23): "Name the songs". The failed-save alert shows this text.
        super().__init__(tracks_not_in_library_text(names))


def _edit_tags_track_names(payload: Mapping[str, object], paths: set[str]) -> list[str]:
    """Each path's track title from the request's album, or the album's name: never the path."""
    album = payload.get("album") if isinstance(payload.get("album"), Mapping) else {}
    return track_names_for_refusal(album, paths)


# Longer than the watcher's 0.5 s debounce, so a pass re-adding a file has started publishing.
_WATCHER_SETTLE_SECONDS = 1.0
# Read at call time, so a test replaces it.
_marked_missing_sleep: Callable[[float], None] = time.sleep


def _edit_tags_entries_for_marked_missing(
    repository: PostgresLibraryBrowseRepository,
    paths: set[str],
    *,
    wait_seconds: float,
    writes_media: bool,
) -> dict[str, dict[str, object]]:
    """Selected files a scan or watcher marked missing after the editor opened (2026-12-08, FTC-TAGS-044 race).

    Only the request's own paths are read. When the save writes media, a file still gone keeps its last-known
    entry, so the save reaches the writer and fails as the file truly is (a missing file is counted and named),
    the same whichever side of the watcher's pass the save lands on. An edit with no media write has no writer
    to fail it, so a gone file stays unresolved (a missing path is a batch error).

    A file back on disk is being re-added by a watcher pass: the save lets that pass start, waits once for its
    publication and reads once more, so a pass that drops and re-adds a file does not refuse the save. Paths the
    library never held, or that are not back by then, keep the "no longer in the library" refusal. The reads are
    fixed in number (no polling): the missing rows, then at most one re-read."""
    last_known = repository.build_track_file_entries_by_paths(paths, missing=True)
    gone = {path for path in last_known if not os.path.isfile(path)}
    entries = {path: last_known[path] for path in gone} if writes_media else {}
    returning = set(last_known) - gone
    if returning:
        _marked_missing_sleep(min(_WATCHER_SETTLE_SECONDS, max(0.0, wait_seconds)))
        repository.wait_for_inventory_publication(timeout_seconds=wait_seconds)
        found = repository.build_track_file_entries_by_paths(returning)
        entries.update((path, found[path]) for path in returning & set(found))
    return entries


def _postgres_exception_only_edit_state(
    request: Request,
    payload: Mapping[str, object],
    moved_out: list[str] | None = None,
) -> dict[str, object]:
    """``moved_out``, when given, receives the edited files that are now in another album
    than the one the editor was opened for (the save skips them)."""
    requested_paths = {
        str(path or "").strip()
        for path in (payload.get("updates") or {})
        if str(path or "").strip()
    }
    library_state = _library_state(request)
    repository = PostgresLibraryBrowseRepository(_app_config(request))
    inventory_paths = set(requested_paths)
    if _has_edit_tags_media_write_fields(payload):
        opened = payload.get("album") if isinstance(payload.get("album"), Mapping) else {}
        checks_membership = moved_out is not None and not payload.get("problematic_files_origin")
        # The opened album's own tracks come along, so a stale album is found even when only
        # a moved file is edited; for a current album they are the same rows.
        current_albums = repository.build_album_payloads_by_track_paths(
            requested_paths | (_album_track_paths(opened) if checks_membership else set()))
        if checks_membership:
            moved_out.extend(_edit_tags_files_outside_album(opened, requested_paths, current_albums))
        # Blank Album inference needs sibling evidence from the selected albums.
        for album in current_albums:
            inventory_paths.update(
                str(track.get("path") or "").strip()
                for track in album.get("tracks", [])
                if str(track.get("path") or "").strip()
            )
    selected_file_entries = repository.build_track_file_entries_by_paths(
        inventory_paths
    )
    if requested_paths - set(selected_file_entries):
        # A scan's or watcher's publication may be adding them right now (6.5, row B4): wait for its
        # commit once, then look again.
        from music_app.services.scan_cache_persistence import edit_save_lock_wait_seconds

        repository.wait_for_inventory_publication(
            timeout_seconds=edit_save_lock_wait_seconds(_app_config(request)))
        missed = inventory_paths - set(selected_file_entries)
        selected_file_entries.update(repository.build_track_file_entries_by_paths(missed))
    unresolved_paths = requested_paths - set(selected_file_entries)
    if unresolved_paths:
        from music_app.services.scan_cache_persistence import edit_save_lock_wait_seconds

        selected_file_entries.update(_edit_tags_entries_for_marked_missing(
            repository, unresolved_paths,
            wait_seconds=edit_save_lock_wait_seconds(_app_config(request)),
            writes_media=_has_edit_tags_media_write_fields(payload),
        ))
        unresolved_paths = requested_paths - set(selected_file_entries)
    if unresolved_paths:
        raise EditTagsTracksNotInLibrary(_edit_tags_track_names(payload, unresolved_paths))
    # The selected inventory overlays the runtime cache, which is never copied.
    return {
        **library_state,
        "file_cache": ChainMap(
            {path: dict(entry) for path, entry in selected_file_entries.items()},
            library_state.get("file_cache") or {},
        ),
    }


def _postgres_repair_album_state(request: Request, track_paths: Iterable[str]) -> dict[str, object]:
    """What a selected-row repair reads, by key: the album's file entries and their album artists' aliases,
    over the runtime state (whose own mirror a worker-run scan never fills)."""
    library_state = _library_state(request)
    repository = PostgresLibraryBrowseRepository(_app_config(request))
    # As the tags hold them: Problematic Files offers a repair of what the files say, not of what the library shows.
    entries = repository.build_track_file_entries_by_paths(set(track_paths), as_scanned=True)
    aliases = repository.alias_to_canonical_for_names({
        str(entry.get("album_artist") or "").strip()
        for entry in entries.values() if isinstance(entry, dict) and str(entry.get("album_artist") or "").strip()
    })
    return {
        **library_state,
        "file_cache": ChainMap({path: dict(entry) for path, entry in entries.items()},
                               library_state.get("file_cache") or {}),
        "relation_views": {**(library_state.get("relation_views") or {}), "alias_to_canonical": aliases},
    }


def _postgres_album_finder_for_track_paths(request: Request):
    repository: PostgresLibraryBrowseRepository | None = None

    def repo() -> PostgresLibraryBrowseRepository:
        nonlocal repository
        if repository is None:
            repository = PostgresLibraryBrowseRepository(_app_config(request))
        return repository

    def find_albums(track_paths: TrackPathSet) -> list[JsonDict]:
        return repo().build_album_payloads_by_track_paths(track_paths)

    return find_albums


def _library_affected_album_dicts_builder(request: Request):
    library_state = _library_state(request)
    return lambda *cache_args: _build_affected_album_dicts(*cache_args, library_state=library_state)


def _edit_tags_affected_album_dicts_builder(
    request: Request,
    payload: Mapping[str, object],
):
    if not _is_postgres_edit_tags_exception_only_response_request(request, payload):
        return _library_affected_album_dicts_builder(request)

    find_albums = _postgres_album_finder_for_track_paths(request)

    def build_affected_album_dicts(
        _previous_file_cache,
        _updated_file_cache,
        requested_track_paths,
        _changed_paths,
        _separate_release_keys,
    ):
        return find_albums(set(requested_track_paths))

    return build_affected_album_dicts


def _repair_album_affected_album_dicts_builder(request: Request, payload: Mapping[str, object]):
    if (
        _is_selected_postgres_library_browse_request(request)
        and _has_repair_album_media_write_rows(payload)
    ):
        return _empty_affected_album_dicts
    return _library_affected_album_dicts_builder(request)


def _edit_tags_queue_finalize_save_task_builder(
    request: Request,
    payload: Mapping[str, object],
):
    if _is_selected_postgres_targeted_structural_edit_request(request, payload):
        return _asgi_selected_postgres_structural_tag_edit_queue_finalize_save_task_builder(
            request
        )
    if _is_selected_postgres_library_browse_request(request) and _has_edit_tags_media_write_fields(payload):
        return _asgi_selected_postgres_media_write_queue_finalize_save_task_builder(request)

    if not _is_postgres_edit_tags_exception_only_response_request(request, payload):
        return _asgi_bridge_queue_finalize_save_task_builder(
            request,
            wait_for_completion=True,
        )

    find_albums = _postgres_album_finder_for_track_paths(request)
    skip_problematic_album_refresh = payload.get("problematic_files_origin") is not True

    def queue_finalize_with_postgres_album_finder(**kwargs: Any) -> None:
        _bridge_queue_finalize_save_task(
            get_state=lambda: _library_state(request),
            find_albums_by_track_paths=find_albums,
            **(
                {
                    "find_problematic_album_by_track_paths": (
                        _empty_problematic_album_by_track_paths
                    )
                }
                if skip_problematic_album_refresh
                else {}
            ),
            scoped_postgres_exception_only=True,
            wait_for_completion=True,
            **kwargs,
        )

    return queue_finalize_with_postgres_album_finder


def _with_problem_suggestion_outcomes(result: ResponseValue, proposal_ids: list[str]) -> ResponseValue:
    """Project the existing batch result only after authoritative finalization."""
    original = result[0] if isinstance(result, tuple) else result
    response = dict(original)
    if response.get("ok") and response.get("save_task_status") == "completed":
        outcome = "committed"
    elif response.get("proposal_status") == "stale":
        outcome = "stale"
    elif response.get("edit_outcome") in {"failed_rolled_back", "recovery_pending"}:
        outcome = response["edit_outcome"]
    elif (response.get("save_task_id") or response.get("save_task_status")) and response.get("save_task_status") != "completed":
        outcome = "recovery_pending"
    else:
        outcome = "rejected"
    response["proposal_outcomes"] = [{"id": identifier, "status": outcome}
                                     for identifier in dict.fromkeys(value for value in proposal_ids if isinstance(value, str))]
    return (response, result[1]) if isinstance(result, tuple) else response


def _authoritative_edit_tags_response(
    result: ResponseValue,
    *,
    total_ms: float,
) -> ResponseValue:
    response_started = perf_counter()
    if isinstance(result, tuple) or not result.get("ok"):
        return result
    task_id = str(result.get("save_task_id") or "").strip()
    if not task_id:
        return result
    response = dict(result)
    response_timings = dict(response.get("timings") or {})
    response_timings["total_ms"] = round(total_ms, 3)
    response["timings"] = response_timings
    task = save_task_result(task_id)
    status = str(task.get("status") or "missing")
    if status == "finishing":
        # Saved, finishing (6.5, row B2): the files are written and the intent is stored; the save completes
        # in the background when the inventory lock frees. The client keeps the edit and watches the task,
        # as for any save task that hasn't completed yet.
        return {**response, "save_task_status": status}, 202
    if status != "completed":
        error = str(task.get("error") or "").strip()
        if not error:
            error = (
                "Tag edits were written but authoritative persistence did not "
                f"complete (save task status: {status})."
            )
        failure_response = {
            "ok": False,
            "error": error,
            "save_task_id": task_id,
            "save_task_status": status,
            "timings": response_timings,
        }
        task_log_entry = task.get("log_entry")
        if isinstance(task_log_entry, Mapping):
            failure_response["log_entry"] = dict(task_log_entry)
        for key in ("failure_stage", "edit_outcome"):
            if key in task:
                failure_response[key] = task[key]
        return failure_response, 500

    for key in (
        "updated_albums",
        "updated_problematic_album",
        "requires_view_refresh",
        "warnings",
        "reconciliation_pending",
        "destination_album_id",
        "destination_album_key",
        "destination_artist",
        "inventory_mutation_revision",
        "orphaned_source_artists",
        "retired_album_keys",
        "operation_id",
        "phase_timings_ms",
        "pool_lease_timings_ms",
        "pool_lease_counts",
    ):
        if key in task:
            response[key] = task[key]
    if "committed_values" not in response and "committed_values" in task:
        response["committed_values"] = task["committed_values"]
    task_timings = dict(task.get("timings") or {})
    response_timings.update(task_timings)
    response_timings["total_ms"] = round(total_ms, 3)
    response["timings"] = response_timings
    response["save_task_status"] = "completed"
    timing_recorder = save_task_timing_recorder(task_id)
    if timing_recorder is not None:
        timing_recorder.record(
            "response_construction",
            (perf_counter() - response_started) * 1000.0,
        )
        timing_snapshot = timing_recorder.snapshot()
        update_save_task(task_id, **timing_snapshot)
        response.update(timing_snapshot)
    return response


@router.post("/utilities/rules/version-exceptions/revert")
async def revert_version_exception(request: Request) -> JSONResponse:
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    return await run_in_threadpool(_revert_version_exception_response, request, payload)


def _revert_version_exception_response(request: Request, payload: JsonDict) -> JSONResponse:
    config = _app_config(request)
    _ignored, mutation_error = revert_rule_key(
        config,
        payload.get("album_key"),
        missing_error="Missing album key",
        load_keys=load_ignored_version_keys,
        save_keys=save_ignored_version_keys,
    )
    if mutation_error:
        return _json_response(({"ok": False, "error": mutation_error}, 400))
    invalidate_utility_rules_payload_cache(_library_state(request))
    return JSONResponse(_current_rules_payload(request, "ignored_versions"))


@router.post("/utilities/rules/problem-ignores/revert")
async def revert_problem_ignore(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    return await run_in_threadpool(_revert_problem_ignore_response, request, payload, history_scope)


def _revert_problem_ignore_response(request: Request, payload: JsonDict, history_scope: HistoryScope | None) -> JSONResponse:
    config = _app_config(request)
    try:
        row_key, write_status = revert_problem_exclusion(config, payload.get("row_key"))
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    log_app_event(
        config,
        _asgi_logger(request),
        "Problem exclusion reverted",
        level="info",
        history=True,
        row_key=row_key,
     history_scope=history_scope)
    return JSONResponse({"ok": True, "reverted_row_key": row_key, "status": write_status})


@router.post("/utilities/rules/problem-ignores")
async def create_problem_ignores(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    return await run_in_threadpool(_create_problem_ignores_response, request, payload, history_scope)


def _create_problem_ignores_response(request: Request, payload: JsonDict, history_scope: HistoryScope | None) -> JSONResponse:
    config = _app_config(request)
    repository = PostgresLibraryBrowseRepository(config)
    try:
        result = create_problem_exclusions(
            config,
            payload,
            resolve_items=repository.resolve_problem_exclusion_items,
        )
    except ValueError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, 400))
    log_app_event(
        config,
        _asgi_logger(request),
        "Problem exclusion created",
        level="info",
        history=True,
        row_keys=[str(item.get("row_key") or "") for item in result.applied_items],
        migrated_legacy_row_keys=list(result.removed_legacy_row_keys),
     history_scope=history_scope)
    return JSONResponse({
        "ok": True,
        "applied_items": result.applied_items,
        "removed_legacy_row_keys": result.removed_legacy_row_keys,
        "status": result.status,
    })


@router.post("/versions/ignore")
async def ignore_album_version(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    return await run_in_threadpool(_ignore_album_version_response, request, payload, history_scope)


def _ignore_album_version_response(request: Request, payload: JsonDict, history_scope: HistoryScope | None) -> JSONResponse:
    config = _app_config(request)
    ignored, mutation_error = create_version_exception(
        config,
        payload.get("album_key"),
        load_keys=load_ignored_version_keys,
        save_keys=save_ignored_version_keys,
    )
    if mutation_error:
        return _json_response(({"ok": False, "error": mutation_error}, 400))
    invalidate_utility_rules_payload_cache(_library_state(request))
    album_key = str(payload.get("album_key") or "").strip()
    log_app_event(
        config,
        _asgi_logger(request),
        "Version exception created",
        level="info",
        album_key=album_key,
     history_scope=history_scope)
    return JSONResponse({"ok": True, "ignored_version_keys": sorted(ignored)})


@router.post("/versions/mark")
async def mark_album_version(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())

    return await run_in_threadpool(_mark_album_version_response, request, payload, history_scope)


def _mark_album_version_response(request: Request, payload: JsonDict, history_scope: HistoryScope | None) -> JSONResponse:
    config = _app_config(request)
    library_state = _library_state(request)
    logger = _asgi_logger(request)
    album_key, parent_album_key, mutation_error = validate_manual_version_link_keys(
        payload.get("album_key"),
        payload.get("parent_album_key"),
    )
    if mutation_error:
        return _json_response(({"ok": False, "error": mutation_error}, 400))

    # By key from Postgres: the two albums and their artists' aliases, never the in-memory library (H7).
    albums, alias_to_canonical = load_version_link_albums(config, (album_key, parent_album_key))
    album, parent_album = albums.get(album_key), albums.get(parent_album_key)
    if album is None or parent_album is None:
        return _json_response(({"ok": False, "error": "Album could not be found"}, 404))

    if not albums_share_any_artist(album, parent_album, alias_to_canonical):
        return _json_response(({"ok": False, "error": "Versions must share at least one artist"}, 400))

    existing_manual_version_links = load_manual_version_links(config)
    candidate_root = resolve_manual_version_root(parent_album_key, existing_manual_version_links)
    if candidate_root == album_key:
        return _json_response(({"ok": False, "error": "That version link would create a cycle"}, 400))

    manual_version_links, mutation_error = mark_manual_version_link(
        config,
        album_key,
        parent_album_key,
        load_links=load_manual_version_links,
        save_links=save_manual_version_links,
    )
    if mutation_error:
        return _json_response(({"ok": False, "error": mutation_error}, 400))
    ignored_version_keys = clear_version_exceptions(
        config,
        [album_key, parent_album_key],
        load_keys=load_ignored_version_keys,
        save_keys=save_ignored_version_keys,
    )
    invalidate_utility_rules_payload_cache(library_state)
    log_app_event(
        config,
        logger,
        "Manual version link created",
        level="info",
        album_key=album_key,
        parent_album_key=parent_album_key,
     history_scope=history_scope)
    return JSONResponse({
        "ok": True,
        "manual_version_links": manual_version_links,
        "ignored_version_keys": sorted(ignored_version_keys),
    })


@router.post("/versions/unmark")
async def unmark_album_version(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    return await run_in_threadpool(_unmark_album_version_response, request, payload, history_scope)


def _unmark_album_version_response(request: Request, payload: JsonDict, history_scope: HistoryScope | None) -> JSONResponse:
    config = _app_config(request)
    logger = _asgi_logger(request)
    album_key = str(payload.get("album_key") or "").strip()
    manual_version_links, mutation_error = unmark_manual_version_link(
        config,
        payload.get("album_key"),
        load_links=load_manual_version_links,
        save_links=save_manual_version_links,
    )
    if mutation_error:
        status_code = 400 if mutation_error == "Missing album key" else 404
        return _json_response(({"ok": False, "error": mutation_error}, status_code))
    log_app_event(
        config,
        logger,
        "Manual version link removed",
        level="info",
        album_key=album_key,
     history_scope=history_scope)
    return JSONResponse({"ok": True, "manual_version_links": manual_version_links})


@router.post("/utilities/move-album")
async def utilities_move_album(request: Request) -> JSONResponse:
    payload = await _json_payload(request)
    if payload is None:
        return _json_response(_invalid_payload_response())
    if not payload.get("confirmed"):
        return _json_response(_invalid_payload_response("Move was not confirmed"))

    return await run_in_threadpool(_utilities_move_album_response, request, payload)


def _utilities_move_album_response(request: Request, payload: JsonDict) -> JSONResponse:
    action = str(payload.get("action") or "").strip()
    if not action:
        return _json_response(_invalid_payload_response("No move action was provided"))

    album_key = str(payload.get("album_key") or "").strip()
    requested_track_paths = None
    if not album_key:
        album, album_error = _require_album_payload(payload)
        if album_error is not None:
            return _json_response(album_error)
        requested_track_paths, track_error = _require_album_track_paths(album)
        if track_error is not None:
            return _json_response(track_error)

    # The moved album as Postgres holds it after the publication, read by its new track paths.
    find_problematic_album, find_albums = _postgres_track_path_album_finders(request)
    try:
        return _json_response(
            execute_album_move(
                action=action,
                album_key=album_key or None,
                requested_track_paths=requested_track_paths,
                config=_app_config(request),
                logger=_asgi_logger(request),
                get_state=lambda: _library_state(request),
                rebuild_affected_albums_in_state=_rebuild_affected_albums_in_state,
                find_albums_by_track_paths=find_albums,
                find_problematic_album_by_track_paths=find_problematic_album,
                load_source_album=lambda _st, key, paths, separate_release_keys: load_move_source_album(
                    _app_config(request), album_key=key, requested_track_paths=paths,
                    separate_release_keys=separate_release_keys,
                ),
            )
        )
    except AlbumMoveError as exc:
        return _json_response(({"ok": False, "error": str(exc)}, exc.status_code))


@router.post("/utilities/problematic-files/duplicate-copy-remove")
async def utilities_remove_duplicate_copy(request: Request) -> JSONResponse:
    await require_action("library.inventory.manage", refresh_actor=True)(request)
    await require_action("library.covers.delete")(request)
    payload = await _json_payload(request)
    if payload is None or payload.get("confirmed") is not True:
        return _json_response(_invalid_payload_response("Removal was not confirmed"))
    values = {
        name: payload.get(name)
        for name in ("album_key", "copy_ref", "confirmation_ref")
    }
    if (
        not isinstance(values["album_key"], str)
        or not 1 <= len(values["album_key"]) <= 2048
        or not isinstance(values["copy_ref"], str)
        or not 1 <= len(values["copy_ref"]) <= 128
        or not isinstance(values["confirmation_ref"], str)
        or not 1 <= len(values["confirmation_ref"]) <= 128
        or not isinstance(payload.get("copy_extra_files", False), bool)
    ):
        return _json_response(_invalid_payload_response("Invalid duplicate-copy removal request"))
    # Yes to "Copy the extra file to the remaining folder?": the copy's own songs move to the kept copy.
    values["copy_extra_files"] = payload.get("copy_extra_files", False)
    # The rating to keep when the copies' ratings differ ({copy_ref, ratings_ref}); checked by the removal.
    values["rating_choice"] = payload.get("rating_choice")
    values["account_id"] = request.state.current_actor.account_id
    try:
        removal = DuplicateCopyRemovalService({
            **_app_config(request),
            **request.app.state.auth_policy_config,
        })
        result = await run_in_threadpool(
            removal.remove,
            library_id=request.state.current_actor.current_library_id,
            **values,
        )
    except DuplicateCopyRemovalConflict as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except RatingChoiceRequired as exc:
        # The copies' ratings differ: the client asks which to keep and sends the choice with the same request.
        return JSONResponse({"ok": False, **exc.payload}, status_code=409, headers={"Cache-Control": "private, no-store"})
    except DuplicateCopyRemovalCleanupPending as exc:
        return JSONResponse(
            {"ok": True, "cleanup_pending": True, "message": str(exc)},
            status_code=202,
            headers={"Cache-Control": "private, no-store"},
        )
    except DuplicateCopyRemovalRecoveryError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    await run_in_threadpool(
        log_app_event,
        _app_config(request),
        _asgi_logger(request),
        "Duplicate album copy removed",
        level="info",
        album_key=values["album_key"],
        retired_file_count=int(result.get("retired_file_count") or 0),
        phase_ms=getattr(removal, "last_phase_ms", None),
    )
    return JSONResponse(
        {"ok": True, "result": result},
        headers={"Cache-Control": "private, no-store"},
    )


@router.post("/utilities/problematic-files/album-combine")
async def utilities_combine_album_folders(request: Request) -> JSONResponse:
    """Combine: the album's other folders' music files move into the kept folder. With ``edition``, the albums
    of the edition the album holds part of become one album: ``confirmed`` false previews the plan, true moves
    the files and saves every album's new tags with Edit Tags."""
    # Combine moves files: the owner's Move permission, never on a phone or TV, plus Edit Tags for the renames.
    await require_action("library.files.move", refresh_actor=True)(request)
    await require_action("library.files.edit_tags")(request)
    payload = await _json_payload(request)
    edition = isinstance(payload, dict) and payload.get("edition") is True
    if payload is None or (payload.get("confirmed") is not True and not edition):
        return _json_response(_invalid_payload_response("Combine was not confirmed"))
    album_key, keep_ref = payload.get("album_key"), payload.get("keep_ref")
    if (not isinstance(album_key, str) or not 1 <= len(album_key) <= 2048
            or not isinstance(keep_ref, str) or not 1 <= len(keep_ref) <= 128):
        return _json_response(_invalid_payload_response("Invalid combine request"))
    config = _app_config(request)
    library_id = request.state.current_actor.current_library_id
    history_scope = await history_scope_for_request(request, required=False)
    if edition:
        return await _combine_edition_response(request, config, library_id, album_key, keep_ref,
                                               preview=payload.get("confirmed") is not True,
                                               history_scope=history_scope,
                                               rating_choice=payload.get("rating_choice"))
    try:
        # Built in the worker thread too: it reads the library roots.
        result = await run_in_threadpool(
            lambda: album_combine_service(config, request.app.state.auth_policy_config, history_scope).combine(
                library_id=library_id, album_key=album_key, keep_ref=keep_ref,
                account_id=request.state.current_actor.account_id, rating_choice=payload.get("rating_choice")),
        )
    except AlbumCombineConflict as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except RatingChoiceRequired as exc:
        return JSONResponse({"ok": False, **exc.payload}, status_code=409, headers={"Cache-Control": "private, no-store"})
    await run_in_threadpool(
        log_app_event, config, _asgi_logger(request), "Album folders combined", level="info",
        album_key=album_key, moved_file_count=int(result.get("moved") or 0),
    )
    return JSONResponse({"ok": True, "moved": result["moved"], "kept_folder_count": len(result["kept_folders"])},
                        headers={"Cache-Control": "private, no-store"})


_TAGS_STILL_WRITING = "Another Combine is still writing its tags. Try again when it is done."


async def _combine_edition_response(request: Request, config, library_id: int, album_key: str, keep_ref: str, *,
                                    preview: bool, history_scope: HistoryScope | None,
                                    rating_choice: object = None) -> JSONResponse:
    """The edition's Combine: the preview, or the moves, then the Edits Queue writer's task saving each album's
    tags with Edit Tags, one after another; the client follows that job. When a save fails the files stay moved,
    the edition's label stays on, and Combine again writes the tags that are left."""
    from music_app.routes.musicbrainz_corrections_writer_asgi import corrections_writer

    headers = {"Cache-Control": "private, no-store"}
    writer = corrections_writer(request.app)
    if not preview and writer is None:
        return JSONResponse({"ok": False, "error": "Combining albums is not available on this server."},
                            status_code=409)
    if not preview and writer.tag_job_running():
        return JSONResponse({"ok": False, "error": _TAGS_STILL_WRITING}, status_code=409)
    try:
        result = await run_in_threadpool(
            lambda: album_combine_service(config, request.app.state.auth_policy_config, history_scope).combine_edition(
                library_id=library_id, album_key=album_key, keep_ref=keep_ref, preview=preview,
                account_id=request.state.current_actor.account_id, rating_choice=rating_choice),
        )
    except AlbumCombineConflict as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    except RatingChoiceRequired as exc:
        # The albums' ratings differ: the client asks which to keep and sends the choice with the same request.
        return JSONResponse({"ok": False, **exc.payload}, status_code=409, headers=headers)
    if preview:
        return JSONResponse({"ok": True, "preview": result}, headers=headers)
    job = writer.start_tag_job(actor_account_id=request.state.current_actor.account_id, library_id=library_id,
                               albums=result["tag_updates"])
    if job is None:
        return JSONResponse({"ok": False, "moved": result["moved"], "error": (
            "The files were moved, but their tags were not written. Combine again to write them.")}, status_code=409)
    await run_in_threadpool(
        log_app_event, config, _asgi_logger(request), "Edition albums combined", level="info",
        album_key=album_key, moved_file_count=int(result.get("moved") or 0),
    )
    return JSONResponse({"ok": True, "moved": result["moved"], "kept_folder_count": len(result["kept_folders"]),
                         "tags_job": job["id"]}, headers=headers)


@router.get("/utilities/album-combine-tags/{job_id}")
async def utilities_combine_tags_job(request: Request, job_id: str) -> JSONResponse:
    """An edition Combine's tag saves as its client follows them: running, saved, and the reason it stopped."""
    await require_action("library.files.move")(request)
    await require_action("library.files.edit_tags")(request)
    from music_app.routes.musicbrainz_corrections_writer_asgi import corrections_writer

    writer = corrections_writer(request.app)
    job = writer.tag_job(str(job_id or "").strip()) if writer is not None else None
    if job is None:
        return JSONResponse({"ok": False, "error": "This Combine is no longer known. Refresh Problematic Files."},
                            status_code=404)
    return JSONResponse({"ok": True, **job}, headers={"Cache-Control": "private, no-store"})


@router.get("/utilities/save-task/{task_id}")
async def utilities_save_task(request: Request, task_id: str) -> JSONResponse:
    try:
        payload = _save_task_result_for_request(
            request,
            str(task_id or "").strip(),
        )
    except PlaybackContractError as error:
        return _json_response(({"ok": False, "error": str(error)}, error.status_code))
    if not payload:
        return _json_response(_task_not_found_response("Save task"))
    return JSONResponse({"ok": True, **payload})


@router.post("/utilities/repair-album")
async def utilities_repair_album(request: Request) -> JSONResponse:
    history_scope = await history_scope_for_request(request, required=False)
    payload = await _json_payload(request)
    if payload is None or not payload.get("confirmed"):
        return _json_response(({"ok": False, "error": "Repair was not confirmed"}, 400))
    payload = _normalize_asgi_repair_album_payload(payload)
    reservation = None
    if _is_selected_postgres_library_browse_request(request) and _has_repair_album_media_write_rows(payload):
        # What is repaired is read once the album is held: another save's result, never the state before it.
        album = payload.get("album") if isinstance(payload.get("album"), dict) else {}
        paths, _track_error = _require_album_track_paths(album)
        if paths:
            reservation = await acquire_structural_tag_edit_reservation_async(
                structural_tag_edit_resource_keys(album.get("key") or album.get("album_ref"), paths), caller="tag_edit",
            )
    return await run_in_threadpool(_repair_album_response, request, payload, history_scope, reservation)


def _repair_album_response(
    request: Request, payload: JsonDict, history_scope: HistoryScope | None, reservation: object | None = None,
) -> JSONResponse:
    result = None
    try:
        result = _repair_album(request, payload, history_scope, reservation)
        return _json_response(result)
    finally:
        # A repair that wrote files hands the reservation to its save task, which releases it.
        answer = result[0] if isinstance(result, tuple) else result
        if reservation is not None and not (isinstance(answer, Mapping) and answer.get("save_task_id")):
            reservation.release()


def _repair_album(
    request: Request, payload: JsonDict, history_scope: HistoryScope | None, reservation: object | None,
) -> ResponseValue:
    album, album_error = _require_album_payload(payload)
    if album_error is not None:
        return album_error
    requested_track_paths, track_error = _require_album_track_paths(album)
    if track_error is not None:
        return track_error
    find_problematic_album, find_albums = _repair_album_embedded_response_matchers(request, payload)
    queue_finalize_save_task = _asgi_bridge_queue_finalize_save_task_builder(request)
    get_state = lambda: _library_state(request)
    if _is_selected_postgres_library_browse_request(request) and _has_repair_album_media_write_rows(payload):
        queue_finalize_save_task = _asgi_selected_postgres_media_write_queue_finalize_save_task_builder(request)
        selected_state = _postgres_repair_album_state(request, requested_track_paths)
        get_state = lambda: selected_state
    result = handle_repair_album_request(
        payload=payload,
        album=album,
        requested_track_paths=requested_track_paths,
        config=_app_config(request),
        logger=_asgi_logger(request),
        get_state=get_state,
        create_save_task=create_save_task,
        queue_finalize_save_task=queue_finalize_save_task,
        build_text_repairs_for_entry=build_text_repairs_for_entry,
        build_artist_alias_repairs_for_entry=_build_artist_alias_repairs_for_entry,
        build_disc_marker_repairs_for_entry=_build_disc_marker_repairs_for_entry,
        apply_repairs_worker=_apply_repairs_worker,
        update_cache_entry_after_repairs=_asgi_cache_entry_updater(request),
        build_affected_album_dicts=_repair_album_affected_album_dicts_builder(request, payload),
        find_problematic_album_by_track_paths=find_problematic_album,
        find_albums_by_track_paths=find_albums,
        rebuild_affected_albums_in_state=_rebuild_affected_albums_in_state,
        load_ignored_repair_keys=load_ignored_repair_keys,
        save_ignored_repair_keys=save_ignored_repair_keys,
        load_separate_release_keys=load_separate_release_keys,
        save_separate_release_keys=save_separate_release_keys,
        append_log_history=lambda config, entry: append_log_history(config, entry, scope=history_scope),
        log_app_event=lambda config, logger, message, **extra: log_app_event(config, logger, message, history_scope=history_scope, **extra),
        structural_edit_fields=set(_STRUCTURAL_EDIT_FIELDS),
        edit_write_workers=_EDIT_WRITE_WORKERS,
        structural_tag_edit_reservation=reservation,
    )
    if _is_selected_postgres_library_browse_request(request) and _has_repair_album_media_write_rows(payload):
        if "separate_release_keys" in selected_state:  # the handler's one write to the state it was given
            _library_state(request)["separate_release_keys"] = selected_state["separate_release_keys"]
        result = _selected_postgres_media_write_response(result)
    return result


@router.post("/utilities/tag-editor/folder-files")
async def tag_editor_folder_files(request: Request) -> JSONResponse:
    actions = allowed_actions_for_request(
        request,
        ("library.files.edit_tags", "library.paths.read"),
    ).as_payload()
    if not all(actions.get(action) for action in ("library.files.edit_tags", "library.paths.read")):
        return JSONResponse({"ok": False, "error": "Not authorized"}, status_code=403)

    payload = await _json_payload(request)
    album, album_error = _require_album_payload(payload)
    if album_error:
        return _json_response(album_error)
    track_paths, track_error = _require_album_track_paths(album)
    if track_error:
        return _json_response(track_error)
    source_path = str(payload.get("source_path") or "").strip() if payload else ""
    if not source_path or source_path not in track_paths:
        return JSONResponse({"ok": False, "error": "Invalid source file"}, status_code=400)

    try:
        authoritative_track_paths = await run_in_threadpool(
            _authoritative_tag_editor_track_paths,
            request,
            album,
            source_path,
        )
        result = await run_in_threadpool(
            load_tag_editor_folder_files,
            _app_config(request),
            source_path,
            indexed_paths=authoritative_track_paths,
            paths_only=bool(payload.get("paths_only")),
        )
        store = getattr(request.app.state, "track_reference_store", None)
        library_id = cover_library_id(getattr(request.state, "current_actor", None))
        if store is not None and library_id is not None:
            # Files beside the source may not be scanned yet; the response names them all, as
            # tracks or (`paths_only`, the "Load all tracks" check) as paths.
            found = [str(track.get("path") or "") for track in result["tracks"]] if "tracks" in result else result["paths"]
            await run_in_threadpool(store.name_found_files, library_id, found)
    except (FileNotFoundError, OSError, ValueError):
        return JSONResponse({"ok": False, "error": "Unable to load source folder"}, status_code=400)
    return JSONResponse({"ok": True, **result}, headers={"Cache-Control": "no-store"})


@router.post("/utilities/tag-editor/fold-decision")
async def tag_editor_fold_decision(request: Request) -> JSONResponse:
    """Which cards these exact updates fold or unfold (owner, 2026-11-22: cards change at the Save click).

    Asked when the confirmation opens. Read-only; a refusal never holds or fails the save.
    """
    payload = await _json_payload(request)
    updates = (payload or {}).get("updates")
    if not isinstance(updates, dict) or not updates or not all(
        str(path).strip() and isinstance(values, dict) for path, values in updates.items()
    ):
        return _json_response(({"ok": False, "error": "No tag edits were provided"}, 400))
    if not _is_selected_postgres_library_browse_request(request):
        return _json_response(({"ok": False, "code": "unavailable"}, 409))
    try:
        decision = await run_in_threadpool(decide_stray_folds_for_save, _app_config(request), updates)
    except Exception as error:
        await log_caught_off_event_loop(_asgi_logger(request).exception, "The stray fold decision failed.", error=error)
        return _json_response(({"ok": False, "code": "failed"}, 503))
    if not decision["ok"]:
        _asgi_logger(request).warning(
            "The stray fold decision was refused: %s%s.", decision.get("code"),
            " after one re-ask" if decision.get("reasked") else "",
        )
    return JSONResponse(
        decision, status_code=200 if decision["ok"] else 409, headers={"Cache-Control": "no-store"},
    )


_MAX_SAVE_STATUS_IDS = 500
# A page's clock may run ahead of the server's: a file written this long before the page saved still counts as newer.
_RESEND_CLOCK_MARGIN_SECONDS = 60.0


def _resend_is_superseded(config: dict[str, object], updates: Mapping[str, object], saved_at_ms: object) -> bool:
    """True when a file this resent save edits was written after the page made the save.

    The server never received the save, so another save (or another tagger) may have changed
    the same files since; sending the older values now would overwrite that newer change."""
    if isinstance(saved_at_ms, bool) or not isinstance(saved_at_ms, (int, float)) or saved_at_ms <= 0:
        return True  # A resend that cannot say when it was made could be older than anything.
    newer_than = saved_at_ms / 1000.0 - _RESEND_CLOCK_MARGIN_SECONDS
    roots = configured_library_root_paths_snapshot(config)
    for raw_path in updates:
        path = resolve_media_path_within_roots(str(raw_path), roots)
        try:
            if path is not None and path.stat().st_mtime >= newer_than:
                return True
        except OSError:
            continue  # A missing file is the save pipeline's error to report.
    return False



@router.post("/utilities/edit-tags/requests/status")
async def utilities_edit_tags_request_statuses(request: Request) -> JSONResponse:
    """What happened to each save a page is still waiting on, in one request and one read (6.5, 11-22).

    Answers are keyed by the id as sent; ids that are not save ids come back in ``invalid``."""
    ids = (await _json_payload(request) or {}).get("ids")
    if not isinstance(ids, list) or len(ids) > _MAX_SAVE_STATUS_IDS:
        return JSONResponse({"ok": False, "error": "Send a list of at most 500 save ids."}, status_code=400)
    sent = {str(raw): normalize_client_request_id(raw) for raw in ids}
    statuses = await run_in_threadpool(
        PostgresTagEditIntentRepository(_app_config(request)).request_statuses, [n for n in sent.values() if n],
    )
    return JSONResponse({
        "ok": True,
        "requests": {
            raw: {"found": statuses.get(normalized) is not None, "status": statuses.get(normalized)}
            for raw, normalized in sent.items() if normalized
        },
        "invalid": [raw for raw, normalized in sent.items() if not normalized],
    })


@router.post("/utilities/edit-tags")
async def utilities_edit_tags(request: Request) -> JSONResponse:
    # The whole save request leases from the save workload (row B3), its History scope read included.
    with user_save_connections():
        request_started = perf_counter()
        history_scope = await history_scope_for_request(request, required=False)
        scope_read = perf_counter()
        payload = await _json_payload(request)
        request_phases_ms = {
            "history_scope": (scope_read - request_started) * 1000.0,
            "payload_read": (perf_counter() - scope_read) * 1000.0,
        }
        return _json_response(await run_edit_tags_payload(
            request, payload, history_scope=history_scope, started=request_started,
            request_phases_ms=request_phases_ms,
        ))


async def run_edit_tags_payload(
    request: Request, payload, *, history_scope, started: float | None = None,
    text_correction_writes: Mapping[str, Mapping[str, object]] | None = None,
    request_phases_ms: Mapping[str, float] | None = None, all_or_nothing: bool = False,
    approved_over: Mapping[str, Mapping[str, object]] | None = None,
) -> ResponseValue:
    """The whole Edit Tags pipeline for one payload: reservation, intent,
    media write, save task, History. The route and Library Data Corrections
    (with a request bound only to the app) both run it. ``text_correction_writes``
    is never taken from the payload: the intent carries it to the commit that
    completes the save, recovery included. ``all_or_nothing``, the caller's too: a file that has left the album or
    cannot be written leaves every file as it was. ``approved_over``, the caller's too: the tags each file held when
    its changes were approved; one that holds others by now refuses the save (code "tags_changed").

    Its connections come from the save workload, so a request pool held by
    publications or reads never makes the save wait (6.5, row B3)."""
    with user_save_connections():
        return await _run_edit_tags_payload(
            request, payload, history_scope=history_scope, started=started,
            text_correction_writes=text_correction_writes, request_phases_ms=request_phases_ms,
            all_or_nothing=all_or_nothing, approved_over=approved_over,
        )


async def _run_edit_tags_payload(
    request: Request, payload, *, history_scope, started: float | None = None,
    text_correction_writes: Mapping[str, Mapping[str, object]] | None = None,
    request_phases_ms: Mapping[str, float] | None = None, all_or_nothing: bool = False,
    approved_over: Mapping[str, Mapping[str, object]] | None = None,
) -> ResponseValue:
    preparation_started = perf_counter()
    request_started = preparation_started if started is None else started
    if history_scope is not None:
        # Save-task finalizers record History from the request's scope.
        request.state.history_scope = history_scope
    if payload is None or not payload.get("confirmed"):
        return {"ok": False, "error": "Tag edit was not confirmed"}, 400

    album, album_error = _require_album_payload(payload)
    updates = payload.get("updates")
    if album_error is not None:
        return album_error
    if not isinstance(updates, dict) or not updates:
        return ({"ok": False, "error": "No tag edits were provided"}, 400)
    match_choice, choice_error = _tag_edit_match_choice(request, payload.get("musicbrainz_choice"))
    if choice_error is not None:
        return choice_error
    # Owner (2026-11-17): a save the page got no answer for is kept and sent again with the same id;
    # the server never applies it twice, so a save it already received is refused before any work.
    client_request_id = normalize_client_request_id(payload.get("client_request_id"))
    intent_repository = PostgresTagEditIntentRepository(_app_config(request))
    if client_request_id:
        received_status = await run_in_threadpool(intent_repository.request_status, client_request_id)
        if received_status is not None:
            return ({"ok": False, "code": "duplicate_request", "intent_status": received_status,
                     "error": "This save was already received."}, 409)

    submitted_tracks = list(album.get("tracks") or [])
    try:
        album, updates = await run_in_threadpool(
            _resolve_collection_tag_edit_refs,
            request,
            album,
            updates,
        )
    except PlaybackContractError as error:
        return {"ok": False, "error": str(error)}, error.status_code
    path_refs = {
        str(resolved_track.get("path")): str(submitted_track.get("media_ref"))
        for submitted_track, resolved_track in zip(
            submitted_tracks,
            list(album.get("tracks") or []),
        )
        if isinstance(submitted_track, Mapping)
        and isinstance(resolved_track, Mapping)
        and submitted_track.get("media_ref")
        and resolved_track.get("path")
    }

    # A save the page sends again (it never got an answer) never overwrites a newer change to its files.
    if payload.get("resend") is True and await run_in_threadpool(
        _resend_is_superseded, _app_config(request), updates, payload.get("client_saved_at"),
    ):
        return ({"ok": False, "code": "superseded",
                 "error": "These files changed after this edit was made, so it was not saved over them."}, 409)

    album_track_path_set, _track_error = _require_album_track_paths(album)
    requested_track_paths = (album_track_path_set or set()) | {str(path) for path in updates.keys() if str(path)}
    postgres_targeted_structural_edit = (
        _is_selected_postgres_targeted_structural_edit_request(
            request,
            payload,
        )
    )
    reservation_resource_keys = await run_in_threadpool(
        _edit_tags_reservation_resource_keys,
        album,
        updates,
    )
    config = _app_config(request)
    logger = _asgi_logger(request)
    library_state = _library_state(request)
    get_state = lambda: library_state
    postgres_exception_only = _is_postgres_edit_tags_exception_only_response_request(
        request,
        payload,
    )
    needs_postgres_edit_state = postgres_exception_only or (
        _is_selected_postgres_library_browse_request(request)
        and _has_edit_tags_media_write_fields(payload)
    )
    if needs_postgres_edit_state or "proposal_ids" in payload:
        # Request-scoped overlays replace this copy's file cache, never the live one.
        get_state = lambda: dict(library_state)
    # The tags this save compares against are read only once it holds its albums: read before a
    # save of the same tracks finished, they would call a real change "already saved" and skip it.
    reservation_started = perf_counter()
    request_phases_ms = {
        **(request_phases_ms or {}),
        "request_preparation": (reservation_started - preparation_started) * 1000.0,
    }
    structural_tag_edit_reservation = (
        await acquire_structural_tag_edit_reservation_async(
            reservation_resource_keys, caller="tag_edit",
        )
        if reservation_resource_keys
        else None
    )
    reservation_wait_ms = (perf_counter() - reservation_started) * 1000.0
    reservation_kept = False
    moved_paths: list[str] = []
    try:
        if needs_postgres_edit_state and "proposal_ids" not in payload:
            edit_state_started = perf_counter()
            try:
                postgres_edit_state = await run_in_threadpool(
                    _postgres_exception_only_edit_state, request, payload, moved_paths
                )
            except EditTagsTracksNotInLibrary as exc:
                return ({"ok": False, "code": "tracks_not_in_library", "error": str(exc)}, 409)
            except ValueError as exc:
                return ({"ok": False, "error": str(exc)}, 400)
            get_state = lambda: postgres_edit_state
            request_phases_ms["edit_state_read"] = (perf_counter() - edit_state_started) * 1000.0
        # Files that left the album since it was opened are skipped and left
        # untouched; the rest of the save goes ahead.
        moved_file_names = _file_names(moved_paths)
        if moved_paths:
            skipped = set(moved_paths)
            updates = {path: edits for path, edits in updates.items() if str(path or "").strip() not in skipped}
            if not updates or all_or_nothing:
                return ({
                    "ok": False, "error_code": "tag_edit_files_moved", "moved_files": moved_file_names,
                    # The approved wording.
                    "error": ("These files are no longer in this album, so nothing was changed: "
                              + ", ".join(moved_file_names) + ". Reopen the album to edit them."),
                }, 409)
            album = {**album, "tracks": [track for track in album.get("tracks", [])
                                         if str((track or {}).get("path") or "").strip() not in skipped]}
            requested_track_paths -= skipped
            payload = {**payload, "album": album, "updates": updates}
        reservation_kept = True
    finally:
        if not reservation_kept and structural_tag_edit_reservation is not None:
            structural_tag_edit_reservation.release()
    build_affected_album_dicts = _edit_tags_affected_album_dicts_builder(request, payload)
    if _is_selected_postgres_library_browse_request(request) and _has_edit_tags_media_write_fields(payload):
        build_affected_album_dicts = _empty_affected_album_dicts
    intent_lease = intent_repository.intent_lease(client_request_id)
    handler_options = {
        "album": album,
        "updates": updates,
        "requested_track_paths": requested_track_paths,
        "config": config,
        "logger": logger,
        "get_state": get_state,
        "create_save_task": create_save_task,
        "queue_finalize_save_task": _edit_tags_queue_finalize_save_task_builder(
            request,
            payload,
        ),
        "apply_repairs_worker": _apply_repairs_worker,
        "update_cache_entry_after_repairs": _asgi_cache_entry_updater(request),
        "build_affected_album_dicts": build_affected_album_dicts,
        "load_separate_release_keys": load_separate_release_keys,
        "normalize_exception_value": normalize_exception_value,
        "append_log_history": lambda config, entry: append_log_history(config, entry, scope=history_scope),
        "log_app_event": lambda config, logger, message, **extra: log_app_event(config, logger, message, history_scope=history_scope, **extra),
        "structural_edit_fields": set(_STRUCTURAL_EDIT_FIELDS),
        "edit_write_workers": _EDIT_WRITE_WORKERS,
        "all_or_nothing": all_or_nothing,
        "approved_over": approved_over,
        "save_track_exception_override": set_track_exception_override,
        "save_track_exception_overrides": (
            set_track_exception_overrides
            if postgres_exception_only
            else None
        ),
        "prevalidate_structural_tag_edit": (
            lambda **options: validate_structural_tag_edit_for_config(
                config,
                allow_targeted_identity=(postgres_targeted_structural_edit or postgres_exception_only),
                **options,
            )
        )
        if postgres_targeted_structural_edit or postgres_exception_only or any(
            isinstance(edits, Mapping)
            and set(edits) & (_STRUCTURAL_EDIT_FIELDS | {"artist"})
            for edits in updates.values()
        )
        else None,
        "prepare_tag_edit_intent": (
            lambda *, changes: intent_lease.prepare_intent(
                library_root_identity=library_root_cache_identity(config),
                **({"match_choice": match_choice} if match_choice else {}),
                changes=[
                    {**change, "text_correction_write": text_correction_writes[change["path"]]}
                    if text_correction_writes and change["path"] in text_correction_writes
                    else change
                    for change in changes
                ],
            )
        ),
        "narrow_tag_edit_intent": (
            lambda intent_id, unsaved_paths: PostgresTagEditIntentRepository(config).narrow_changes(
                intent_id, unsaved_paths=unsaved_paths,
            )
        ),
        "settle_failed_tag_edit_intent": (
            lambda intent_id, left_alone: PostgresTagEditIntentRepository(config).settle_failed_save(
                intent_id, left_alone=left_alone,
            )
        ),
        "mark_tag_edit_files_verified": (
            lambda intent_id: PostgresTagEditIntentRepository(config).mark_files_verified(intent_id)
        ),
    }
    if "proposal_ids" in payload:
        from pathlib import Path
        from music_app.services.metadata import entry_with_original_tag_text, read_editable_tag_values
        from music_app.services.problem_suggestions import validate_problem_suggestions, _FIELDS

        def validate_proposals(st, submitted_updates):
            paths = {str(path) for path in submitted_updates}
            if _is_selected_postgres_library_browse_request(request):
                repository = PostgresLibraryBrowseRepository(config)
                entries = repository.build_problem_suggestion_entries_by_paths(paths)
                # By key: only the artists these files name (owner, 12-04).
                aliases = repository.alias_to_canonical_for_names({
                    str(value).strip()
                    for entry in entries.values() if isinstance(entry, dict)
                    for shown in (entry, entry_with_original_tag_text(entry))
                    for value in (shown.get("artist"), shown.get("album_artist"))
                    if str(value or "").strip()
                })
            else:
                entries = {path: st.get("file_cache", {}).get(path) for path in paths}
                aliases = (st.get("relation_views") or {}).get("alias_to_canonical", {})

            def read_physical(path):
                source = Path(path)
                before = source.stat()
                tags = read_editable_tag_values(source, set(_FIELDS))
                after = source.stat()
                if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                    raise ValueError("Source changed while reading")
                return {**tags, "mtime": after.st_mtime, "size": after.st_size}

            verified = validate_problem_suggestions(payload.get("proposal_ids"), entries,
                alias_to_canonical=aliases, read_metadata=read_physical)
            if set(verified) != paths:
                raise ValueError("Suggestion targets changed")
            # The submitted fields determine reservation resources; they must exactly
            # describe the recomputed batch, never add an unreserved structural edit.
            normalized = lambda values: {path: {field: str(value) for field, value in fields.items()} for path, fields in values.items()}
            if normalized(verified) != normalized(submitted_updates):
                raise ValueError("Suggestion updates changed")
            album_key = str(album.get("key") or album.get("album_ref") or "")
            if _is_selected_postgres_library_browse_request(request):
                detail = repository.build_problematic_file_detail_payload(album_key)
            else:
                from music_app.services.repair_previews import build_problematic_album_detail_payload
                detail = build_problematic_album_detail_payload(album_key, config=config, library_state=st, logger=logger)
            eligible_ids = {row["id"] for row in (detail or {}).get("suggested_edits", [])}
            if not set(payload["proposal_ids"]).issubset(eligible_ids):
                raise ValueError("Suggestions are no longer eligible")
            # Reject stale or out-of-scope proposals before hydrating edit inventory.
            # The handler invokes this validation while holding the edit reservation.
            if needs_postgres_edit_state:
                st.update(_postgres_exception_only_edit_state(request, payload))
            previous_entries = st.get("file_cache") or {}
            # The edit writes what differs from the tags, not from the display
            # correction, so a written correction is never skipped as unchanged.
            st["file_cache"] = ChainMap({
                path: {**(previous_entries.get(path) or {}), **entry_with_original_tag_text(entry)}
                for path, entry in entries.items()
            }, previous_entries)
            return verified

        handler_options["validate_proposals"] = validate_proposals
    account_id = getattr(getattr(request.state, "current_actor", None), "account_id", None)
    if account_id is not None:
        from music_app.services.edit_tags_album_rating import AlbumRatingWriter

        # Whoever may edit tags rates albums for their own account only.
        handler_options["album_rating_writer"] = AlbumRatingWriter(
            {**config, **request.app.state.auth_policy_config}, int(account_id))
    # Only the Postgres library holds ratings and the albums a save joins.
    if account_id is not None and _is_selected_postgres_library_browse_request(request):
        handler_options["check_rating_choice"] = _edit_tags_rating_check(
            config, request.app.state.auth_policy_config, int(account_id), payload.get("rating_choice"), logger,
            _keep_validated_destinations(handler_options))
    handler_options["reservation_wait_ms"] = reservation_wait_ms
    handler_options["request_phases_ms"] = request_phases_ms
    result = await _run_edit_tags_handler_with_reservation(
        handler_options,
        _EditTagsReservation(intent_lease, structural_tag_edit_reservation),
    )
    result_payload = result[0] if isinstance(result, tuple) else result
    _settle_unfinished_failed_intent(config, intent_lease.prepared_intent_id, result_payload)
    save_task_id = (
        str(result_payload.get("save_task_id") or "").strip()
        if isinstance(result_payload, Mapping)
        else ""
    )
    if path_refs and save_task_id:
        bind_save_task_projection(
            save_task_id,
            account_id=request.state.current_actor.account_id,
            library_id=request.state.current_actor.current_library_id,
            path_refs=path_refs,
        )
    result = _authoritative_edit_tags_response(
        result,
        total_ms=(perf_counter() - request_started) * 1000.0,
    )
    response_steps_ms: dict[str, float] = {}
    fold_steps_ms: dict[str, float] = {}
    if _is_selected_postgres_library_browse_request(request) and _has_edit_tags_media_write_fields(payload):
        step_started = perf_counter()
        result = await _with_problematic_files_origin_album(
            request, payload, _selected_postgres_media_write_response(result),
        )
        response_steps_ms["problematic_origin_album"] = (perf_counter() - step_started) * 1000.0
    if _is_selected_postgres_library_browse_request(request):
        step_started = perf_counter()
        result = await _with_committed_folds(request, payload, result, fold_steps_ms)
        response_steps_ms["committed_folds"] = (perf_counter() - step_started) * 1000.0
    result = _with_response_step_timings(
        result, response_steps_ms, total_ms=(perf_counter() - request_started) * 1000.0, logger=logger,
        fold_steps_ms=fold_steps_ms)
    if isinstance(payload.get("proposal_ids"), list):
        result = _with_problem_suggestion_outcomes(result, payload["proposal_ids"])
    if moved_file_names and isinstance(result, dict):
        result = {**result, "moved_files": moved_file_names}
    if path_refs:
        result = _project_collection_tag_edit_result(result, path_refs)
    return result
