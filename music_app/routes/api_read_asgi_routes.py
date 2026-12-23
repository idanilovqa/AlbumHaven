from __future__ import annotations

from music_app.services.app_logging import log_caught_off_event_loop
from music_app.services.foreground_requests import mark_request_step
from music_app.services.loop_request_scope import saved_loop_scope
from music_app.services.log_history import history_scope_for_request, normalize_log_history_query, export_log_history, LogHistoryQueryError
from music_app.services.loops import project_loop_for_client, project_loop_order_for_client

import logging
import hashlib
import json
import shlex
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePath
from urllib.parse import urlencode
from collections.abc import Iterable, Mapping

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from music_app.routes.api_edit_helpers import (
    build_problematic_album_detail_payload,
    build_problematic_albums_payload,
)
from music_app.services.app_logging import log_app_event
from music_app.services.log_history import (
    load_log_history_revision,
    load_log_history_snapshot,
)
from music_app.services.loops import load_loops
from music_app.services.gallery_projection_postgres import gallery_process_revision
from music_app.services.state import (
    format_timestamp,
    request_library_hydration_for_state,
    status_inventory_mutation_revision,
)
from music_app.services.opinion_read_seams import build_crowd_opinion_modal_payload
from music_app.services.page_resource_seams import (
    build_company_page_seam,
    build_person_page_seam,
    build_soundtrack_page_seam,
    build_work_page_seam,
)
from music_app.services.album_details import build_album_detail_payload
from music_app.services.album_ratings_postgres import PostgresAlbumRatingsService
from music_app.services.album_cover_candidate_snapshots_postgres import (
    AlbumCoverCandidateSnapshotRepository,
)
from music_app.services.album_identity_lineage_postgres import (
    AlbumIdentityLineageRepository,
)
from music_app.services.library_indexing import resolve_scan_stage_elapsed_seconds
from music_app.services.library_browse_postgres import (
    GalleryProjectionPending, PostgresLibraryBrowseRepository, SearchProjectionPending, build_transient_root_gallery_page,
    is_library_browse_postgres_available, problematic_detail_folders,
)
from music_app.services.library_watch_health import LibraryWatchHealthService
from music_app.services import deferred_missing_marks, problematic_index
from music_app.services.private_track_search import build_private_track_search_contract
from music_app.services.library_warning_dismissals import PostgresLibraryWarningDismissals, warning_token
from music_app.routes.bounded_json import read_bounded_json_object, JSONBodyTooLarge
from music_app.services.view_search import build_search_highlights, collect_search_highlight_texts
from music_app.routes.musicbrainz_enrichment_asgi import (
    _if_none_match_revisions,
    _is_current_library_owner,
    load_problematic_artist_items,
    project_album_problem_into_problematic_detail,
    project_album_problems_into_problematic_files,
    project_artist_problems_into_problematic_files,
)
from music_app.services.musicbrainz_correction_display import project_correction_display
from music_app.routes.musicbrainz_corrections_asgi import (
    project_correction_into_problematic_detail,
    project_correction_problems_into_problematic_files,
)
from music_app.services.policy_asgi import allowed_actions_for_request, reauthorize_action, require_action
from music_app.services.capability_ui import is_current_library_owner
from music_app.services.ordered_cover_presentation import project_ordered_covers_for_request
from music_app.services.playback_references import PlaybackContractError, PlaybackReferenceService
from music_app.services.duplicate_copy_review import DuplicateCopyReferenceService, project_duplicate_copy_review
from music_app.services.duplicate_copy_preview import DuplicateCopyPreviewConflict, DuplicateCopyPreviewService
from music_app.services.listen_through import (
    apply_album_preference_overlay,
    default_album_preference_overlay,
)
from music_app.services.persistence_selection import select_runtime_persistence_adapter
from music_app.services.scan_state import resolve_active_scan_browse_state
from music_app.services.view_payloads import (
    build_home_payload,
    build_view_payload,
    compact_selected_artist_wire_payload,
    project_library_watch_health,
    project_missing_album_actions,
)
from music_app.services.client_surfaces import resolve_client_surface_class
from music_app.services.track_preferences import (
    build_track_preference_overlay_lookup,
    default_track_preference_overlay,
)
from music_app.services.track_references import track_path_for_actor
from music_app.services.database_identity import load_database_identity_status
from config import PERSISTENCE_BACKEND_POSTGRES

router = APIRouter()

_ALBUM_DETAIL_QUERY_PARAMS = frozenset(
    {
        "album_id",
        "album_key",
        "client_surface",
        "client_surface_class",
        "resolve_lineage",
        # The player knows only the file it plays; the album is found by that file
        # (by its opaque reference, or by its path from pages loaded before references).
        "track",
        "track_path",
    }
)


def _repair_album_detail_cover_identity(
    config: Mapping[str, object],
    payload: dict[str, object],
) -> None:
    track_paths = {
        str(track.get("path") or "").strip()
        for track in payload.get("tracks", [])
        if isinstance(track, Mapping) and str(track.get("path") or "").strip()
    }
    if not track_paths:
        return
    try:
        resolved_album_id = AlbumCoverCandidateSnapshotRepository(
            config
        ).resolve_album_id_for_track_paths(track_paths=track_paths)
    except Exception:
        return
    if resolved_album_id is not None:
        payload["album_id"] = resolved_album_id


def _project_missing_album_actions_for_request(
    request: Request,
    payload: object,
    *,
    include_duplicate_copy_review: bool = False,
) -> object:
    allowed_actions = allowed_actions_for_request(
        request,
        ("library.inventory.manage", "library.files.move", "library.files.edit_tags", "library.rules.manage", "library.files.open_location", "library.covers.fetch", "library.covers.delete", "library.paths.read"),
    )
    action_payload = allowed_actions.as_payload()
    copy_reference_service = None
    if action_payload.get("library.inventory.manage") and action_payload.get("library.covers.delete"):
        try:
            copy_reference_service = DuplicateCopyReferenceService({
                **request.app.state.config,
                **request.app.state.auth_policy_config,
            })
        except (AttributeError, TypeError, ValueError):
            pass

    can_read_paths = bool(allowed_actions.as_payload().get("library.paths.read"))

    def visit(value: object) -> None:
        if isinstance(value, dict):
            if "track_problem_rows" in value and "album_problem_rows" in value:
                # An open Problematic Files entry names its folders to path readers only.
                value.pop("album_folders", None)
                if can_read_paths:
                    value.update(problematic_detail_folders(value))
            if value.get("entity_kind") == problematic_index.CUE_SHEET_ENTITY_KIND:
                # A CUE sheet entry names its folder, the one Open in File Explorer opens, to path readers only
                # (owner, 2026-12-11: "put path to the cue sheet, so user can open it ... for owners only"; "The path
                # should be the path to the folder, not to the file"). The stored sheet path never leaves.
                display_path = value.pop("display_path", None)
                if can_read_paths and display_path:
                    value["open_directory_paths"] = [str(PurePath(display_path).parent)]
                value["allowed_actions"] = action_payload
            album_key = value.get("key")

            def copy_reference(source, album_key=album_key):
                tracks = source.get("tracks") if isinstance(source, dict) else None
                if copy_reference_service is None or not isinstance(album_key, str) or not isinstance(tracks, list):
                    return None
                try:
                    return copy_reference_service.issue(
                        library_id=request.state.current_actor.current_library_id,
                        album_key=album_key,
                        paths=[track.get("path") for track in tracks if isinstance(track, dict)],
                    )
                except (TypeError, ValueError, UnicodeError):
                    return None

            if isinstance(value.get("duplicate_sources"), list):
                value["duplicate_source_count"] = len(value["duplicate_sources"])
                if include_duplicate_copy_review:
                    value["duplicate_copy_review"] = project_duplicate_copy_review(
                        value["duplicate_sources"],
                        include_paths=bool(action_payload.get("library.paths.read")),
                        copy_reference=copy_reference if copy_reference_service is not None else None,
                    )
                if not action_payload.get("library.paths.read"):
                    value["duplicate_sources"] = []
            # An album in several album folders (G-14): each folder as Combine lists it, signed like a copy; the
            # raw folders never leave.
            folder_sources = value.pop("folder_sources", None)
            # The albums holding the discs of one edition list every one of their folders instead, each signed
            # under its own album, the one Combine's confirm checks.
            edition_sources = value.pop("edition_folder_sources", None)
            if include_duplicate_copy_review and isinstance(edition_sources, list) and edition_sources:
                value["folder_review"] = project_duplicate_copy_review(
                    edition_sources,
                    include_paths=bool(action_payload.get("library.paths.read")),
                    copy_reference=(lambda source: copy_reference(source, album_key=source.get("album_key")))
                    if copy_reference_service is not None else None,
                    copy_integers=("disc_number",),
                )
                value["folder_review_edition"] = True
            elif include_duplicate_copy_review and isinstance(folder_sources, list):
                value["folder_review"] = project_duplicate_copy_review(
                    folder_sources,
                    include_paths=bool(action_payload.get("library.paths.read")),
                    copy_reference=copy_reference if copy_reference_service is not None else None,
                )
            if not can_read_paths:
                # An album's folders serve only Open in File Explorer, which needs path reading too.
                value.pop("open_directory_paths", None)
                for key in ("non_album_tracks", "library_non_album_tracks"):
                    for track in value.get(key) or ():
                        if isinstance(track, dict):
                            track.pop("display_path", None)
            if "suggested_edits" in value or (
                "album_id" in value and value.get("key") and "album_artist" in value
            ):
                value["allowed_actions"] = action_payload
            if value.get("inventory_status") == "missing":
                value.update(project_missing_album_actions(value, allowed_actions))
            for nested in tuple(value.values()):
                visit(nested)
        elif isinstance(value, list):
            for nested in value:
                visit(nested)

    visit(payload)
    return payload


def _project_album_payload_for_request(
    request: Request, payload: object, *, include_duplicate_copy_review: bool = False,
) -> object:
    payload = project_ordered_covers_for_request(request, payload)
    payload = _project_non_album_tracks_for_request(request, payload)
    return _project_missing_album_actions_for_request(
        request, payload, include_duplicate_copy_review=include_duplicate_copy_review,
    )


def _attach_local_cover_sources_for_request(request: Request, payload: object) -> object:
    """The open album's downloaded covers carry their provider for the badge (owner 2026-11-17)."""
    if not isinstance(payload, dict):
        return payload
    from music_app.services.local_cover_provenance import attach_local_cover_sources
    from music_app.services.policy_asgi import allowed_actions_for_request

    remote_read = allowed_actions_for_request(
        request, ("library.covers.remote.read",),
    ).as_payload().get("library.covers.remote.read") is True
    try:
        return attach_local_cover_sources(
            _app_config(request), payload,
            library_id=request.state.current_actor.current_library_id, remote_read_allowed=remote_read,
        )
    except Exception:
        # A missing badge never blocks Album Details.
        logging.getLogger(__name__).exception("Could not load the providers of the album's local covers.")
        return payload


def _project_non_album_tracks_for_request(request: Request, payload: object) -> object:
    actor = request.state.current_actor
    if is_current_library_owner(actor):
        return payload

    track_list_keys = frozenset({"non_album_tracks", "library_non_album_tracks"})
    paths: list[str] = []
    seen_paths: set[str] = set()

    def collect(value: object) -> None:
        if isinstance(value, dict):
            for key, nested in value.items():
                if key in track_list_keys and isinstance(nested, list):
                    for track in nested:
                        if isinstance(track, dict):
                            path = str(track.get("path") or "")
                            if path and path not in seen_paths:
                                seen_paths.add(path)
                                paths.append(path)
                else:
                    collect(nested)
        elif isinstance(value, list):
            for nested in value:
                collect(nested)

    collect(payload)
    references: dict[str, dict[str, object]] = {}
    track_preferences: dict[str, dict[str, object]] = {}
    default_track_preference = default_track_preference_overlay()
    if paths:
        config = {
            **request.app.state.config,
            **request.app.state.auth_policy_config,
        }
        can_manage_preferences = allowed_actions_for_request(
            request, ("library.track_preferences.manage",),
        ).as_payload().get("library.track_preferences.manage") is True
        if can_manage_preferences:
            default_track_preference["allowed_actions"] = {
                "client_surface_class": resolve_client_surface_class(None),
                "can_rate": True,
                "can_set_love_tier": True,
            }
            track_preferences = build_track_preference_overlay_lookup(
                config,
                actor_id=str(actor.account_id),
                account_id=actor.account_id,
                library_id=actor.current_library_id,
                track_refs=paths,
            )
        # One keyed read for every track: never a query or a file check per track.
        try:
            expires_at, issued = PlaybackReferenceService(config).issue_for_listing(actor, paths)
        except PlaybackContractError as error:
            raise HTTPException(error.status_code, str(error)) from None
        references = {
            path: {"media_ref": item["resumeToken"], "playback_ref": item["playbackRef"],
                   "playback_ref_expires_at": expires_at}
            for path, item in issued.items()
        }

    def project(value: object) -> object:
        if isinstance(value, list):
            nested = [project(item) for item in value]
            return nested if any(a is not b for a, b in zip(nested, value)) else value
        if not isinstance(value, dict):
            return value
        # Track lists are rebuilt below; any other branch is copied only when it changes.
        copied = {
            key: projected for key, item in value.items()
            if (isinstance(item, dict) or (isinstance(item, list) and key not in track_list_keys))
            and (projected := project(item)) is not item
        }
        changed = bool(copied)
        for key in track_list_keys:
            tracks = value.get(key)
            if not isinstance(tracks, list):
                continue
            projected_tracks = []
            for track in tracks:
                if not isinstance(track, dict):
                    projected_tracks.append(track)
                    continue
                path = str(track.get("path") or "")
                projected_track = {
                    field: nested for field, nested in track.items()
                    if field not in {"path", "display_path", "track_ref"}
                }
                projected_track["track_preference"] = track_preferences.get(
                    path,
                    default_track_preference,
                )
                projected_track.update(references.get(path, {}))
                projected_tracks.append(projected_track)
            copied[key] = projected_tracks
            changed = True
        return {**value, **copied} if changed else value

    return project(payload)


def _project_library_watch_health_for_request(
    request: Request,
) -> dict[str, object]:
    service = getattr(request.app.state, "library_watch_health_service", None)
    if not callable(getattr(service, "load_problems", None)):
        return {"state": "healthy", "problems": []}
    try:
        problems = service.load_problems()
    except Exception:
        _app_logger(request).warning(
            "Unable to load persisted library watcher health.",
            exc_info=True,
        )
        return {"state": "warning", "problems": []}
    return project_library_watch_health(
        problems,
        allowed_actions_for_request(request, ("library.refresh",)),
    )


def _attach_library_watch_health(
    request: Request,
    payload: dict[str, object],
) -> dict[str, object]:
    watcher_health = _project_library_watch_health_for_request(request)
    payload["watcher_health"] = watcher_health
    payload["operational_items"] = list(watcher_health.get("problems") or [])
    payload["operational_count"] = len(payload["operational_items"])
    return payload

_POSTGRES_SELECTED_ARTIST_PARAMS = {
    "artist",
    "q",
    "payload_tier",
    "surface",
    "gallery_scope",
    "gallery_display",
    "gallery_display_mode",
    "family_display",
    "selected_artist_family_display_mode",
    "gallery_scale_percent",
    "category",
    "omit_sidebar",
    "root_sidebar",
    "related_artist",
    "primary_filter",
    "page_mode",
    "timeline_at",
    "client_surface",
    "client_surface_class",
    "include_library_wide_non_album",
    "include_non_album",
}

_FILE_BACKED_SELECTED_ARTIST_HYDRATION_PARAMS = _POSTGRES_SELECTED_ARTIST_PARAMS | {
    "page_mode",
    "family_display",
    "selected_artist_family_display_mode",
    "timeline_at",
    "client_surface",
    "client_surface_class",
}

_ALBUM_NOTE_MUTATION_ERROR = "Album note mutations land on the dedicated /album-notes route family in later phases."
_ALBUM_NOTE_REPLY_MUTATION_ERROR = (
    "Album note reply mutations land on the dedicated /album-note-replies route family in later phases."
)
_ALBUM_OPINION_ROUTE_FAMILY = "/album-opinions"
_ALBUM_CROWD_OPINION_ERROR = (
    "Crowd Opinion detail lands on the dedicated /album-opinions "
    "route family in later phases."
)
_RESOURCE_PAGE_TRANSPORT = "cache_only_page"
_PEOPLE_ROUTE_FAMILY = "/people"
_WORKS_ROUTE_FAMILY = "/works"
_SOUNDTRACKS_ROUTE_FAMILY = "/soundtracks"
_COMPANIES_ROUTE_FAMILY = "/companies"
_PERSON_PAGE_ERROR = (
    "Person page reads land on the dedicated /people route family in later phases."
)
_WORK_PAGE_ERROR = (
    "Work page reads land on the dedicated /works route family in later phases."
)
_SOUNDTRACK_PAGE_ERROR = (
    "Soundtrack page reads land on the dedicated /soundtracks route family in later phases."
)
_COMPANY_PAGE_ERROR = (
    "Company page reads land on the dedicated /companies route family in later phases."
)


def _app_config(request: Request):
    return request.app.state.config


def _app_logger(request: Request):
    return getattr(request.app.state, "logger", logging.getLogger("music_app.asgi.read"))


def _library_state(request: Request) -> dict[str, object]:
    return request.app.state.library_state


def _load_application_database_identity_status(request: Request) -> dict[str, object]:
    with request.app.state.database_identity_status_lock:
        cached = request.app.state.database_identity_status
        expires_at = getattr(request.app.state, "database_identity_expires_at", 0.0)
        if isinstance(cached, Mapping) and time.monotonic() < expires_at:
            return dict(cached)
        auth_policy_config = getattr(request.app.state, "auth_policy_config", None)
        identity_hmac_config = (
            auth_policy_config.get("hmac")
            if isinstance(auth_policy_config, Mapping)
            else None
        )
        loaded = load_database_identity_status(
            _app_config(request),
            hmac_config=(
                identity_hmac_config
                if isinstance(identity_hmac_config, Mapping)
                else None
            ),
        )
        status = dict(loaded) if isinstance(loaded, Mapping) else {"ready": False}
        if status.get("ready") is True:
            request.app.state.database_identity_status = status
            request.app.state.database_identity_expires_at = time.monotonic() + 60.0
        return dict(status)


class _AsgiQueryArgs:
    def __init__(self, query_params):
        self._query_params = query_params

    def get(self, key: str, default=None, type=None):
        values = self._query_params.getlist(key)
        if not values:
            return default
        value = values[0]
        if type is None:
            return value
        try:
            return type(value)
        except (TypeError, ValueError):
            return default

    def getlist(self, key: str):
        return list(self._query_params.getlist(key))


def _first_query_value(request: Request, key: str) -> str | None:
    values = request.query_params.getlist(key)
    if not values:
        return None
    return values[0]


def _request_flag_value(value: object) -> bool:
    return str(value or "").strip().casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }


def library_hydration_pending_response(
    library_state: dict[str, object],
    config: dict[str, object],
    logger=None,
) -> JSONResponse | None:
    """Typed pending answer while the background owner publishes the inventory."""
    if request_library_hydration_for_state(library_state, config, logger):
        return None
    return JSONResponse(
        {"ok": False, "code": "gallery_projection_pending", "error": "The library is still loading."},
        status_code=503, headers={"Retry-After": "1", "Cache-Control": "no-store"},
    )


def _library_hydration_pending_for_asgi(request: Request) -> JSONResponse | None:
    return library_hydration_pending_response(
        _library_state(request), _app_config(request), _app_logger(request),
    )


def _postgres_browse_library_state(request: Request) -> Mapping[str, object] | None:
    library_state = _library_state(request)
    return library_state if isinstance(library_state, Mapping) else None


def _should_use_transient_scan_browse_state(
    library_state: Mapping[str, object],
    browse_state: Mapping[str, object],
) -> bool:
    return (
        bool(library_state.get("scan_in_progress"))
        and bool(browse_state.get("albums"))
        and not bool(library_state.get("albums"))
    )


def _transient_view_album_payloads(payload: Mapping[str, object]) -> list[dict[str, object]]:
    albums: list[dict[str, object]] = []
    seen_album_objects: set[int] = set()
    for field in ("artist_groups", "primary_artist_groups", "family_artist_groups"):
        for group in payload.get(field) or []:
            if not isinstance(group, Mapping):
                continue
            for album in group.get("albums") or []:
                if not isinstance(album, dict) or id(album) in seen_album_objects:
                    continue
                seen_album_objects.add(id(album))
                albums.append(album)
    return albums


def _apply_transient_scan_album_rating_overlays(
    request: Request,
    album_payloads: Iterable[object],
) -> None:
    if not str(_app_config(request).get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
        return

    albums_by_key: dict[str, list[dict[str, object]]] = {}
    for album in album_payloads:
        if not isinstance(album, dict):
            continue
        album_key = str(album.get("key") or album.get("album_ref") or "").strip()
        if album_key:
            albums_by_key.setdefault(album_key, []).append(album)
    if not albums_by_key:
        return

    rating_rows = PostgresAlbumRatingsService(_app_config(request)).load_album_ratings(
        albums_by_key
    )
    for album_key, albums in albums_by_key.items():
        rating_row = rating_rows.get(album_key)
        for album in albums:
            overlay = default_album_preference_overlay()
            if rating_row is not None:
                overlay["rating"] = rating_row.get("rating")
                overlay["provenance"] = rating_row.get("provenance")
                overlay["can_edit"] = True
            apply_album_preference_overlay(album, overlay)


def _log_view_data_request_from_asgi(
    request: Request,
    payload: dict[str, object],
    request_started_at: float,
) -> None:
    total_elapsed_ms = round((time.perf_counter() - request_started_at) * 1000, 2)
    log_app_event(
        _app_config(request),
        _app_logger(request),
        "View data request completed",
        level="info",
        elapsed_ms=total_elapsed_ms,
        query=payload.get("query", ""),
        selected_artist=payload.get("selected_artist", ""),
        album_count=payload.get("album_count", 0),
        artist_count=payload.get("artist_count", 0),
    )


def _client_surface_class_from_asgi(request: Request) -> str:
    requested_value = (
        _first_query_value(request, "client_surface")
        or _first_query_value(request, "client_surface_class")
        or request.headers.get("X-Album-Haven-Client-Surface")
        or request.headers.get("X-Album-Haven-Client-Surface-Class")
    )
    return resolve_client_surface_class(requested_value)


def _warning_dismissals(request):
    return getattr(request.app.state, "library_warning_dismissals", None) or PostgresLibraryWarningDismissals(_app_config(request))


@router.post("/account/library-warning/dismiss")
async def dismiss_library_warning(request: Request) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    try:
        body = await read_bounded_json_object(request)
        token = (body or {}).get("token")
        if not isinstance(token, str) or len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
            return JSONResponse({"error": "invalid_warning_token"}, status_code=400, headers=headers)
    except (ValueError, UnicodeDecodeError, JSONBodyTooLarge):
        return JSONResponse({"error": "invalid_warning_token"}, status_code=400, headers=headers)
    health = await run_in_threadpool(_project_library_watch_health_for_request, request)
    # A stale alert cannot acknowledge a warning that arrived while it was open.
    if token != warning_token(health):
        return JSONResponse({"error": "warning_changed"}, status_code=409, headers=headers)
    try:
        await run_in_threadpool(_warning_dismissals(request).save, request.state.current_actor.account_id, token)
    except Exception:
        return JSONResponse({"error": "dismissal_unavailable"}, status_code=503, headers=headers)
    return JSONResponse({"dismissed_token": token}, headers=headers)


@router.get("/status")
async def status(request: Request) -> JSONResponse:
    library_state = _library_state(request)
    # Status is observational: API-only clients see pending discovery, but only
    # the root response handoff or an explicit manual refresh starts the scan.
    with request.app.state.cold_scan_handoff_lock:
        payload = dict(_build_status_payload_from_state(library_state))
        handoff_status = str(library_state.get("cold_scan_handoff_status") or "idle")
        if library_state.get("cold_scan_pending") or handoff_status == "claimed":
            payload["scan_in_progress"] = True
            payload["scan_phase"] = "discovering"
            payload["scan_mode"] = "background"
    # Test harnesses wait for this with scans and relations: Problematic Files answers from
    # its index only once the one-time backfill and queued album evaluations are done.
    # Status stays observational without the library database: no index, nothing in progress.
    repository = (
        PostgresLibraryBrowseRepository(_app_config(request))
        if is_library_browse_postgres_available(_app_config(request)) else None
    )
    # In worker mode this reads the pass's job row (and may queue it): off the event loop.
    payload["problematic_index_in_progress"] = (
        await run_in_threadpool(problematic_index.in_progress, repository) if repository else False
    )
    # The one-time count of each library folder's files (migration 0362): this process's memory, or in worker
    # mode the backfill job's row (off the event loop).
    from music_app.services.folder_file_counts import backfill_progress

    payload["folder_file_counts_backfill"] = await run_in_threadpool(backfill_progress, _app_config(request))
    # The one-time retirement of empty album and artist rows (migration 0431), from this process's memory only.
    from music_app.services import empty_album_retirement_backfill

    payload["empty_album_retirement_backfill"] = empty_album_retirement_backfill.backfill_progress(
        _app_config(request))
    # An open Problematic Files list reads again when this moves (one keyed read, FTC-UTIL-PROBLEMS-014).
    try:
        payload["problematic_index_revision"] = (
            await run_in_threadpool(problematic_index.revision, repository) if repository else None
        )
    except Exception as error:
        await log_caught_off_event_loop(
            logging.getLogger(__name__).warning, "The Problematic Files index revision is unavailable", error=error)
        payload["problematic_index_revision"] = None
    # The gallery catch-up after a restore (0344) shows as the relations step, counted in albums, while no
    # scan's relations step runs: the gallery keeps refreshing to each batch as it lands.
    from music_app.services import gallery_membership_catch_up

    # A live restore leaves headers behind with nothing else to notice them: scheduled at most every 10 s, never
    # awaited, no database work here (owner, 12-04: "on the fly, even with restore case").
    if repository is not None:
        gallery_membership_catch_up.schedule_status_check(
            _app_config(request), repository._connect_to_database, library_state=library_state)
    # Where background work runs, its workers and its live jobs (design slice 1; two small indexed reads).
    from music_app.worker.status import background_status, job_progress

    try:
        payload["background"] = await run_in_threadpool(background_status, _app_config(request))
    except Exception as error:
        await log_caught_off_event_loop(
            logging.getLogger(__name__).warning, "Background work status is unavailable", error=error)
        payload["background"] = None
    # In process, this process counts the catch-up; in worker mode its job row does.
    catch_up = gallery_membership_catch_up.progress(_app_config(request)) or job_progress(
        payload["background"], gallery_membership_catch_up.CATCH_UP_JOB_KIND, "albums_done", "albums_total")
    if catch_up is not None and not payload.get("relations_in_progress"):
        done, total = catch_up
        payload.update({
            "relations_in_progress": True, "relations_source": "gallery", "relations_phase": "Updating the gallery",
            "relations_processed": done, "relations_total": total,
            "relations_percent": int(100 * done / total) if total else 0,
        })
    # A failed whole-library backfill parks until the owner's explicit retry; it is shown, never rerun on a timer.
    payload["problematic_index_parked"] = problematic_index.parked_backfill(repository) if repository else None
    # The one-time cover signature backfill (0363): the worker's own count, never a database read here.
    cover_inventory = getattr(request.app.state, "local_cover_inventory", None)
    payload["cover_signature_backfill"] = getattr(cover_inventory, "signature_backfill_progress", None)
    # The Loose Tracks page's "Preparing Loose Tracks… N%" note follows this through the existing status poll, and
    # an open page reads its list again only when the list's own revision moves (never for album-only work).
    payload.update(
        await run_in_threadpool(repository.loose_tracks_status) if repository
        else {"loose_tracks_preparation": None, "loose_tracks_revision": None}
    )
    # An open artist tree reads again only when its own revision moves (never for album-only work); one waiting on a
    # scope not yet published asks again only when a publication moves gallery_publication_revision.
    payload.update(
        await run_in_threadpool(repository.artist_tree_status) if repository
        else {"artist_tree_revision": None, "gallery_publication_revision": None}
    )
    payload["watcher_health"] = await run_in_threadpool(
        _project_library_watch_health_for_request,
        request,
    )
    health = payload["watcher_health"]
    health["warning_token"] = warning_token(health)
    health["dismissed"] = False
    actor = getattr(request.state, "current_actor", None)
    if health["warning_token"] and getattr(actor, "account_id", None) is not None:
        try:
            dismissed = await run_in_threadpool(_warning_dismissals(request).load, actor.account_id)
            health["dismissed"] = dismissed == health["warning_token"]
        except Exception:
            # A failed preference read must not hide a health warning.
            pass

    scope = await history_scope_for_request(request, required=False)
    broker = getattr(request.app.state, "library_change_broker", None)
    # Tabs whose event stream is not delivered catch up from here.
    payload["live_events_head"] = broker.head if broker is not None else None
    payload['log_history_revision'] = ''
    if scope is not None:
        try:
            payload['log_history_revision'] = await run_in_threadpool(
                load_log_history_revision, _app_config(request), scope=scope,
            )
        except Exception:
            logging.getLogger(__name__).warning('Operational history revision is unavailable')
    payload["database_identity"] = await run_in_threadpool(
        _load_application_database_identity_status,
        request,
    )
    identity = payload["database_identity"]
    if (
        not payload["scan_in_progress"]
        and not library_state.get("scan_generation")
        and not library_state.get("albums")
        and not library_state.get("file_cache")
        and identity.get("ready")
    ):
        # Deferred startup has no runtime inventory; reuse the scoped durable count.
        payload["album_total"] = identity.get("catalog_album_count", payload["album_total"])
    # The shell reads these to show loop creation and, only while MusicBrainz
    # enrichment runs, MusicBrainz sync and artist repair status.
    status_actions = ("library.loops.create",)
    if getattr(request.app.state, "musicbrainz_enrichment_api_service", None) is not None:
        status_actions += ("catalogue.enrichment.request",)
    payload["allowed_actions"] = allowed_actions_for_request(request, status_actions).as_payload()
    return JSONResponse(payload)


def _state_percent(library_state: dict[str, object], *, processed_key: str, total_key: str) -> int:
    total = int(library_state.get(total_key) or 0)
    processed = int(library_state.get(processed_key) or 0)
    if total <= 0:
        return 0
    return int((processed / total) * 100)


def _last_path_part(path: object) -> str:
    return str(path or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def _build_status_payload_from_state(library_state: dict[str, object]) -> dict[str, object]:
    from music_app.services.cover_refresh_runtime import build_cover_progress_status

    browse_state = resolve_active_scan_browse_state(library_state)
    return {
        **build_cover_progress_status(library_state),
        "scan_in_progress": bool(library_state.get("scan_in_progress")),
        "scan_generation": int(library_state.get("scan_generation") or 0),
        "scan_processed": int(library_state.get("scan_processed") or 0),
        "scan_total": int(library_state.get("scan_total") or 0),
        "scan_percent": _state_percent(
            library_state,
            processed_key="scan_processed",
            total_key="scan_total",
        ),
        # The whole path reaches only actors who may read paths (cover_reference_boundary.GATED_FIELDS).
        "scan_current_path": library_state.get("scan_current_path") or "",
        "scan_current_file": _last_path_part(library_state.get("scan_current_path")),
        "scan_elapsed_seconds": float(library_state.get("scan_elapsed_seconds") or 0.0),
        "scan_stage_elapsed_seconds": resolve_scan_stage_elapsed_seconds(library_state),
        "scan_estimated_remaining_seconds": float(library_state.get("scan_estimated_remaining_seconds") or 0.0),
        "scan_files_per_second": float(library_state.get("scan_files_per_second") or 0.0),
        "scan_album_folders_processed": int(library_state.get("scan_album_folders_processed") or 0),
        "scan_album_folders_total": int(library_state.get("scan_album_folders_total") or 0),
        "scan_phase": str(library_state.get("scan_phase") or "idle"),
        "scan_mode": str(library_state.get("scan_mode") or "idle"),
        "scan_outcome": str(library_state.get("scan_outcome") or "idle"),
        "relations_in_progress": bool(library_state.get("relations_in_progress")),
        # Save and index's reconciliation of the changed roots (owner, 2026-12-01: only changed folders).
        "roots_reconciling": bool(library_state.get("roots_reconciling")),
        # The watcher's background folder check (owner, 2026-12-09), in place of a forced full scan.
        "folder_check_in_progress": bool(library_state.get("folder_check_in_progress")),
        "folder_check_processed": int(library_state.get("folder_check_processed") or 0),
        "folder_check_total": int(library_state.get("folder_check_total") or 0),
        "relations_processed": int(library_state.get("relations_processed") or 0),
        "relations_total": int(library_state.get("relations_total") or 0),
        "relations_percent": _state_percent(
            library_state,
            processed_key="relations_processed",
            total_key="relations_total",
        ),
        "relations_phase": library_state.get("relations_phase", "Idle"),
        "relations_source": library_state.get("relations_source", "local"),
        # Migration 0358: the one-time file identity backfill's Library status line (file_identity_backfill.progress_fields).
        "file_identity_backfill_in_progress": bool(library_state.get("file_identity_backfill_in_progress")),
        "file_identity_backfill_checked": int(library_state.get("file_identity_backfill_checked") or 0),
        "file_identity_backfill_total": int(library_state.get("file_identity_backfill_total") or 0),
        "startup_warmup_complete": bool(library_state.get("startup_warmup_complete")),
        "relation_projection": {
            "ready": bool(library_state.get("relation_projection_ready")),
            "builder_version": str(library_state.get("relation_projection_builder_version") or ""),
            "startup_rebuilt": bool(library_state.get("relation_projection_startup_rebuilt")),
            "rebuild_reason": str(library_state.get("relation_projection_rebuild_reason") or ""),
            "duration_ms": float(library_state.get("relation_projection_duration_ms") or 0.0),
            # Where the last scan that found them not ready handed the relations (U6.3a): never rebuilt by it.
            "scan_handed_to": str(library_state.get("relation_scan_handed_to") or ""),
        },
        "pending_cover_refresh_after_scan": bool(library_state.get("pending_cover_refresh_after_scan")),
        # A full scan's files not found are marked missing after it reports done (deferred_missing_marks).
        "missing_marks_in_progress": deferred_missing_marks.in_progress(),
        "last_scan_display": format_timestamp(float(library_state.get("last_scan") or 0.0)),
        "last_error": library_state.get("last_error"),
        "covers_last_error": library_state.get("covers_last_error"),
        "album_total": len(browse_state.get("albums", []) or []),
        # A changed value reloads an open page's tree once per gallery publication (split-name labels).
        "gallery_process_revision": gallery_process_revision(),
        "inventory_mutation_revision": status_inventory_mutation_revision(library_state),
    }


def _build_transient_scan_view_payload(
    request: Request, browse_state: Mapping[str, object], page_params: Mapping[str, object] | None = None
) -> dict[str, object]:
    request_started_at = time.perf_counter()
    payload = build_view_payload(
        query_args=_AsgiQueryArgs(request.query_params),
        config=_app_config(request),
        logger=_app_logger(request),
        library_state=browse_state,
        client_surface_class=_client_surface_class_from_asgi(request),
    )
    if page_params is not None:
        payload = build_transient_root_gallery_page(
            payload, page_params, scan_generation=int(browse_state.get("scan_generation") or 0)
        )
    payload["view_data_source"] = "transient_scan_state"
    _apply_transient_scan_album_rating_overlays(
        request,
        _transient_view_album_payloads(payload),
    )
    _log_view_data_request_from_asgi(request, payload, request_started_at)
    return payload


def _with_search_highlights(request: Request, payload: object) -> object:
    """A Loose Tracks search response names the characters of its track titles that the search matched."""
    # The first q, as the search itself reads it (_AsgiQueryArgs).
    query = str(_AsgiQueryArgs(request.query_params).get("q") or "").strip()
    if query and isinstance(payload, dict):
        texts = build_search_highlights(query, collect_search_highlight_texts(payload))
        payload = {**payload, "search_highlights": {"query": query, "texts": texts}}
    return payload


_SEARCH_HIGHLIGHT_REQUEST_TEXTS = 1000
_SEARCH_HIGHLIGHT_REQUEST_BYTES = 256 * 1024


@router.post("/search/highlights")
async def search_highlights(request: Request) -> JSONResponse:
    """Highlights for track titles a client shows outside a search response (Album Details)."""
    try:
        body = await read_bounded_json_object(request, max_bytes=_SEARCH_HIGHLIGHT_REQUEST_BYTES)
    except JSONBodyTooLarge:
        body = None
    texts = body.get("texts") if body else None
    query = body.get("q") if body else None
    if not isinstance(query, str) or not isinstance(texts, list) or len(texts) > _SEARCH_HIGHLIGHT_REQUEST_TEXTS:
        return JSONResponse({"ok": False, "error": "Send q and at most 1000 texts."}, status_code=400)
    highlights = await run_in_threadpool(build_search_highlights, query, texts)
    return JSONResponse(
        {"ok": True, "search_highlights": {"query": query.strip(), "texts": highlights}},
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/library/loose-tracks")
def library_loose_tracks(request: Request) -> JSONResponse:
    """Loose Tracks without the gallery the full view-data response carries."""
    if not is_library_browse_postgres_available(_app_config(request)):
        return JSONResponse({"ok": False, "error": "Loose Tracks needs the Postgres library."}, status_code=409)
    phase_ms: dict[str, float] = {}
    started_at = phase_started_at = time.perf_counter()

    def phase_done(name: str) -> None:
        nonlocal phase_started_at
        now = time.perf_counter()
        phase_ms[name] = round((now - phase_started_at) * 1000, 2)
        phase_started_at = now

    payload = PostgresLibraryBrowseRepository(_app_config(request)).build_library_loose_tracks_payload(
        query_params=request.query_params,
    )
    phase_done("build")
    payload["inventory_mutation_revision"] = int(_library_state(request).get("inventory_mutation_revision") or 0)
    payload = _project_album_payload_for_request(request, payload)
    phase_done("project")
    payload = _with_search_highlights(request, payload)
    phase_done("highlights")
    response = JSONResponse(payload)
    phase_done("encode")
    # The track references, gzip and transfer that follow belong to the response middlewares.
    logging.getLogger(__name__).info("Loose Tracks response prepared %s", json.dumps({
        "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 2),
        "phase_ms": phase_ms,
        "body_bytes": len(response.body),
    }))
    return response


@router.get("/library/custom-collections")
def library_custom_collections(request: Request) -> JSONResponse:
    """Custom Collection names and counts for the navigation tree; never the tracks."""
    if not is_library_browse_postgres_available(_app_config(request)):
        return JSONResponse({"ok": False, "error": "Custom Collections need the Postgres library."}, status_code=409)
    return JSONResponse(
        PostgresLibraryBrowseRepository(_app_config(request)).build_custom_collection_catalog_payload(
            query_params=request.query_params,
        ),
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/view-data")
async def view_data(request: Request) -> JSONResponse:
    # One worker builds the page, re-checks authority, projects and encodes it.
    mark_request_step("threadpool_queued")
    return await run_in_threadpool(_view_data_response, request)


def _view_data_response(request: Request) -> JSONResponse:
    mark_request_step("handler_started")
    try:
        payload = _build_view_data_payload(request)
        if isinstance(payload, JSONResponse):
            return payload
        # A grant revoked during the read is not projected into the page.
        reauthorize_action(request, "library.browse.read")
        payload = _project_album_payload_for_request(request, payload)
        # Applied MusicBrainz data corrections (D2 S4) on the gallery cards, beside the tag values.
        project_correction_display(_app_config(request), payload)
        return JSONResponse(
            compact_selected_artist_wire_payload(payload), headers={"Cache-Control": "private, no-store"},
        )
    finally:
        mark_request_step("handler_finished")


def _build_view_data_payload(request: Request) -> dict[str, object] | JSONResponse:
    library_state = _library_state(request)
    request_inventory_mutation_revision = int(
        library_state.get("inventory_mutation_revision") or 0
    )
    browse_state = resolve_active_scan_browse_state(library_state)
    if "series" in request.query_params:
        return _series_view_response(request, request_inventory_mutation_revision)
    default_root_gallery_page = (
        not _should_use_transient_scan_browse_state(library_state, browse_state)
        and _is_postgres_root_album_browse_request(request)
        and not str(request.query_params.get("payload_tier") or "").strip()
    )
    if (
        "gallery_page_size" in request.query_params
        or "gallery_cursor" in request.query_params
        or default_root_gallery_page
    ):
        params = dict(request.query_params)
        params.pop("gallery_page_size", None)
        params.pop("gallery_cursor", None)
        if (str(request.query_params.get("q") or "").strip()
                or str(request.query_params.get("artist") or "").strip()
                or str(request.query_params.get("surface") or "albums").casefold() not in {"albums", "library"}
                or str(request.query_params.get("payload_tier") or "").casefold() not in {"", "full"}):
            return JSONResponse({"ok": False, "error": "Gallery paging requires the library root."}, status_code=400)
        # Existing route selection still validates the remaining browse parameters.
        allowed = {"surface", "payload_tier", "gallery_scope", "gallery_display", "gallery_display_mode",
                   "gallery_scale_percent", "gallery_anchor_artist", "gallery_page_direction", "category", "omit_sidebar",
                   "all_artists", "q", "artist", "include_non_album", "include_library_wide_non_album"}
        if set(params) - allowed:
            return JSONResponse({"ok": False, "error": "Invalid gallery paging parameters."}, status_code=400)
        from starlette.datastructures import QueryParams
        page_params = QueryParams([*request.query_params.multi_items(), *([] if "gallery_page_size" in request.query_params else [("gallery_page_size", "50")])])
        try:
            if _should_use_transient_scan_browse_state(library_state, browse_state):
                return _build_transient_scan_view_payload(request, browse_state, page_params)
            payload = PostgresLibraryBrowseRepository(_app_config(request)).build_root_startup_preview_payload(
                query_params=page_params, library_state=library_state)
        except GalleryProjectionPending:
            return JSONResponse(
                {"ok": False, "code": "gallery_projection_pending",
                 "error": "Gallery is being prepared."},
                status_code=503, headers={"Retry-After": "1", "Cache-Control": "no-store"},
            )
        except ValueError as error:
            restart = "restart required" in str(error)
            return JSONResponse({"ok": False, "error": str(error), "restart_required": restart},
                                status_code=409 if restart else 400)
        payload["inventory_mutation_revision"] = request_inventory_mutation_revision
        return payload

    if _should_use_transient_scan_browse_state(library_state, browse_state):
        return _build_transient_scan_view_payload(request, browse_state)

    if _is_postgres_root_artist_tree_request(request):
        # The root page's first screen carries only the tree's first rows; the whole tree follows from here. Like
        # the page, it serves a header an edit has moved the generation past: a keyed republish moves no publication
        # revision, so a tree waiting on one would never ask again (FTC-GALLERY-NAV-035, run 49860196863).
        try:
            payload = PostgresLibraryBrowseRepository(_app_config(request)).build_projected_root_sidebar_payload(
                query_params=request.query_params, allow_stale=True,
            )
        except GalleryProjectionPending as pending:
            return _root_tree_pending_response(pending)
        payload["inventory_mutation_revision"] = request_inventory_mutation_revision
        return JSONResponse(payload)
    if _is_postgres_root_sidebar_request(request):
        try:
            payload = PostgresLibraryBrowseRepository(_app_config(request)).build_root_sidebar_payload(
                query_params=request.query_params,
            )
        except GalleryProjectionPending as pending:
            return _root_tree_pending_response(pending)
        payload["inventory_mutation_revision"] = request_inventory_mutation_revision
        return payload
    if _is_postgres_selected_artist_request(request):
        repository = PostgresLibraryBrowseRepository(_app_config(request))
        payload = repository.build_selected_artist_payload(
            query_params=request.query_params,
            library_state=_postgres_browse_library_state(request),
        )
        if _request_flag_value(request.query_params.get("root_sidebar")):
            try:
                root_sidebar_payload = repository.build_projected_root_sidebar_payload(
                    query_params=request.query_params,
                )
            except GalleryProjectionPending:
                # The selected gallery never waits for the root header's rebuild: the page shows it now
                # and asks for the sidebar next, from the root sidebar route, which also serves a header an edit
                # has moved the generation past (and answers pending only for a scope not yet published).
                root_sidebar_payload = {}
                payload["root_sidebar_followup_endpoint"] = _root_sidebar_followup_endpoint(request)
            payload.update(
                {
                    field: root_sidebar_payload[field]
                    for field in (
                        "artists_sidebar",
                        "artist_count",
                        "show_all_artists_sidebar_link",
                    )
                    if field in root_sidebar_payload
                }
            )
        payload["inventory_mutation_revision"] = request_inventory_mutation_revision
        return payload
    if _is_postgres_search_loose_tracks_prefetch_request(request):
        payload = PostgresLibraryBrowseRepository(
            _app_config(request)
        ).build_library_loose_tracks_payload(query_params=request.query_params)
        payload["inventory_mutation_revision"] = request_inventory_mutation_revision
        return payload
    if _is_postgres_album_search_request(request):
        request_started_at = time.perf_counter()
        query = str(request.query_params.get("q") or "").strip()
        log_app_event(
            _app_config(request),
            _app_logger(request),
            "Postgres album search request started",
            level="info",
            query=query,
        )
        try:
            payload = PostgresLibraryBrowseRepository(_app_config(request)).build_search_payload(
                query_params=request.query_params,
                library_state=_postgres_browse_library_state(request),
            )
        except SearchProjectionPending:
            # The relation projection's owners (startup, scans, the watcher, tag saves) prepare it (6.5).
            return JSONResponse(
                {"ok": False, "code": "search_projection_pending",
                 "error": "Artist relationships are being prepared."},
                status_code=503, headers={"Retry-After": "1", "Cache-Control": "no-store"},
            )
        payload["inventory_mutation_revision"] = request_inventory_mutation_revision
        _log_view_data_request_from_asgi(request, payload, request_started_at)
        return payload
    if _is_postgres_root_album_browse_request(request):
        payload = PostgresLibraryBrowseRepository(_app_config(request)).build_root_album_browse_payload(
            query_params=request.query_params,
        )
        payload["inventory_mutation_revision"] = request_inventory_mutation_revision
        return payload
    unsupported_selected_artist_response = _unsupported_postgres_selected_artist_browse_response(request)
    if unsupported_selected_artist_response is not None:
        return unsupported_selected_artist_response
    unsupported_album_search_response = _unsupported_postgres_album_search_response(request)
    if unsupported_album_search_response is not None:
        return unsupported_album_search_response
    unsupported_root_album_browse_response = _unsupported_postgres_root_album_browse_response(request)
    if unsupported_root_album_browse_response is not None:
        return unsupported_root_album_browse_response

    if _should_hydrate_file_backed_view_data(request):
        if (pending := _library_hydration_pending_for_asgi(request)) is not None:
            return pending
    request_started_at = time.perf_counter()
    payload = build_view_payload(
        query_args=_AsgiQueryArgs(request.query_params),
        config=_app_config(request),
        logger=_app_logger(request),
        library_state=_library_state(request),
        client_surface_class=_client_surface_class_from_asgi(request),
    )
    payload["inventory_mutation_revision"] = request_inventory_mutation_revision
    _log_view_data_request_from_asgi(request, payload, request_started_at)
    return payload


_SERIES_VIEW_PARAMS = {"series", "surface", "gallery_scope", "gallery_display", "gallery_display_mode",
                       "gallery_scale_percent", "category"}


def _series_view_response(request: Request, inventory_mutation_revision: int) -> dict[str, object] | JSONResponse:
    """The Series view (MusicBrainz Delivery 2, S6): ordinary library browsing, from the
    MusicBrainz data only the Postgres library holds."""
    if set(request.query_params.keys()) - _SERIES_VIEW_PARAMS \
            or str(request.query_params.get("surface") or "albums").casefold() != "albums":
        return JSONResponse({"ok": False, "error": "Invalid series view parameters."}, status_code=400)
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    if selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
        return JSONResponse({"ok": False, "error": "Series need the PostgreSQL library."}, status_code=409)
    payload = PostgresLibraryBrowseRepository(_app_config(request)).build_series_payload(
        query_params=request.query_params)
    payload["inventory_mutation_revision"] = inventory_mutation_revision
    # Projected and encoded with every other view-data page (_view_data_response).
    return payload


@router.get("/series-tree")
def series_tree(request: Request) -> JSONResponse:
    """The Series tree alone, for the Series mode: the tree switches while the gallery keeps
    what it shows. While its projection first fills, no tree and the backfill's progress."""
    if set(request.query_params.keys()) - {"category"}:
        return JSONResponse({"ok": False, "error": "Invalid series tree parameters."}, status_code=400)
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    if selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
        return JSONResponse({"ok": False, "error": "Series need the PostgreSQL library."}, status_code=409)
    return JSONResponse(PostgresLibraryBrowseRepository(_app_config(request)).build_series_tree(
        query_params=request.query_params), headers={"Cache-Control": "no-store"})


# The root view's own parameters: they choose which root sidebar a selected page sits in.
_ROOT_SIDEBAR_VIEW_PARAMS = ("gallery_scope", "gallery_display", "gallery_display_mode", "gallery_scale_percent", "category")


def _root_tree_pending_response(pending: GalleryProjectionPending) -> JSONResponse:
    """A root artist tree whose scope is not yet published. The page asks again once /status reports a later
    gallery_publication_revision than this one (owner, 2026-12-16): no Retry-After, nothing on a timer."""
    revision = pending.publication_revision
    return JSONResponse(
        {"ok": False, "code": "gallery_projection_pending", "error": "Gallery is being prepared.",
         "publication_revision": None if revision is None else str(revision)},
        status_code=503, headers={"Cache-Control": "no-store"},
    )


def _root_sidebar_followup_endpoint(request: Request) -> str:
    """The root sidebar request for this page's root view (`_is_postgres_root_sidebar_request`)."""
    params = [("surface", "albums"), ("payload_tier", "sidebar")]
    params += [(key, value) for key, value in request.query_params.multi_items() if key in _ROOT_SIDEBAR_VIEW_PARAMS]
    return f"/view-data?{urlencode(params)}"


def _is_postgres_root_sidebar_request(request: Request) -> bool:
    return _is_postgres_root_tier_request(request, "sidebar")


def _is_postgres_root_artist_tree_request(request: Request) -> bool:
    return _is_postgres_root_tier_request(request, "artist_tree")


def _is_postgres_root_tier_request(request: Request, tier: str) -> bool:
    allowed_root_sidebar_params = {"all_artists", "gallery_offset", "payload_tier", "surface", *_ROOT_SIDEBAR_VIEW_PARAMS}
    if any(str(key) not in allowed_root_sidebar_params for key in request.query_params.keys()):
        return False
    if str(request.query_params.get("payload_tier") or "").strip().casefold() != tier:
        return False
    if str(request.query_params.get("surface") or "").strip().casefold() not in {"", "albums", "library"}:
        return False
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    return selection.effective_backend == PERSISTENCE_BACKEND_POSTGRES


def _is_postgres_selected_artist_request(request: Request) -> bool:
    if any(str(key) not in _POSTGRES_SELECTED_ARTIST_PARAMS for key in request.query_params.keys()):
        return False
    artist = str(request.query_params.get("artist") or "").strip()
    if not artist:
        return False
    payload_tier = str(request.query_params.get("payload_tier") or "").strip().casefold()
    if payload_tier not in {"", "full", "gallery_summary"}:
        return False
    if str(request.query_params.get("surface") or "").strip().casefold() not in {"", "albums"}:
        return False
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    return selection.effective_backend == PERSISTENCE_BACKEND_POSTGRES


def _is_postgres_selected_artist_browse_candidate(request: Request) -> bool:
    artist = str(request.query_params.get("artist") or "").strip()
    if not artist:
        return False
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    if selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
        return False
    browse_flow_keys = {
        "surface",
        "payload_tier",
        "q",
        "omit_sidebar",
        "root_sidebar",
        "related_artist",
        "primary_filter",
        "gallery_scope",
        "gallery_display",
        "gallery_display_mode",
        "gallery_scale_percent",
        "category",
    }
    return any(str(key) in browse_flow_keys for key in request.query_params.keys())


def _unsupported_postgres_selected_artist_browse_response(request: Request) -> JSONResponse | None:
    if not _is_postgres_selected_artist_browse_candidate(request):
        return None
    if _is_postgres_selected_artist_request(request):
        return None
    return JSONResponse(
        {
            "ok": False,
            "error": "Unsupported Postgres selected-artist browse request shape",
            "error_code": "unsupported_postgres_selected_artist_browse_request",
            "selected_artist": str(request.query_params.get("artist") or "").strip(),
        },
        status_code=400,
    )


def _is_postgres_album_search_request(request: Request) -> bool:
    allowed_search_params = {
        "q",
        "keep_artist",
        "payload_tier",
        "surface",
        "all_artists",
        "gallery_scope",
        "gallery_display",
        "gallery_display_mode",
        "gallery_scale_percent",
        "category",
        "omit_sidebar",
        # Searched Loose Tracks and Custom Collections; build_search_payload honors both.
        "include_non_album",
        "include_library_wide_non_album",
    }
    if any(str(key) not in allowed_search_params for key in request.query_params.keys()):
        return False
    query = str(request.query_params.get("q") or "").strip()
    if not query or _query_requires_file_backed_search_semantics(query):
        return False
    payload_tier = str(request.query_params.get("payload_tier") or "").strip().casefold()
    if payload_tier not in {"", "search_preview", "full"}:
        return False
    if str(request.query_params.get("surface") or "").strip().casefold() != "albums":
        return False
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    return selection.effective_backend == PERSISTENCE_BACKEND_POSTGRES


def _is_postgres_search_loose_tracks_prefetch_request(request: Request) -> bool:
    params = request.query_params
    return (
        _is_postgres_album_search_request(request)
        and not str(params.get("payload_tier") or "").strip()
        and _request_flag_value(params.get("omit_sidebar"))
        and _request_flag_value(params.get("include_non_album"))
        and _request_flag_value(params.get("include_library_wide_non_album"))
    )


def _is_postgres_album_search_candidate(request: Request) -> bool:
    query = str(request.query_params.get("q") or "").strip()
    if not query:
        return False
    if str(request.query_params.get("artist") or "").strip():
        return False
    if str(request.query_params.get("surface") or "").strip().casefold() != "albums":
        return False
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    return selection.effective_backend == PERSISTENCE_BACKEND_POSTGRES


def _unsupported_postgres_album_search_response(request: Request) -> JSONResponse | None:
    if not _is_postgres_album_search_candidate(request):
        return None
    if _is_postgres_album_search_request(request):
        return None
    return JSONResponse(
        {
            "ok": False,
            "error": "Unsupported Postgres album-search request shape",
            "error_code": "unsupported_postgres_album_search_request",
            "query": str(request.query_params.get("q") or "").strip(),
        },
        status_code=400,
    )


def _should_hydrate_file_backed_view_data(request: Request) -> bool:
    if _is_file_backed_omit_sidebar_follow_up_request(request):
        return False
    return not _is_file_backed_selected_artist_complex_request(request)


def _is_file_backed_omit_sidebar_follow_up_request(request: Request) -> bool:
    if not _request_flag_value(request.query_params.get("omit_sidebar")):
        return False
    if str(request.query_params.get("artist") or "").strip():
        return False
    if str(request.query_params.get("q") or "").strip():
        return False
    return str(request.query_params.get("surface") or "").strip().casefold() == "albums"


def _is_file_backed_selected_artist_complex_request(request: Request) -> bool:
    if str(request.query_params.get("artist") or "").strip() == "":
        return False
    if _is_postgres_selected_artist_request(request):
        return False
    if any(str(key) not in _FILE_BACKED_SELECTED_ARTIST_HYDRATION_PARAMS for key in request.query_params.keys()):
        return True
    surface = str(request.query_params.get("surface") or "").strip().casefold()
    if surface not in {"", "albums"}:
        return True
    if surface == "albums" and str(request.query_params.get("q") or "").strip():
        return True
    if any(str(request.query_params.get(key) or "").strip() for key in ("search", "related_artist", "primary_filter")):
        return True
    payload_tier = str(request.query_params.get("payload_tier") or "").strip().casefold()
    return payload_tier == "sidebar"


def _is_postgres_root_album_browse_request(request: Request) -> bool:
    allowed_root_album_browse_params = {
        "surface",
        "all_artists",
        "gallery_scope",
        "gallery_display",
        "gallery_display_mode",
        "gallery_scale_percent",
        "category",
        "omit_sidebar",
        "payload_tier",
    }
    if any(str(key) not in allowed_root_album_browse_params for key in request.query_params.keys()):
        return False
    if str(request.query_params.get("payload_tier") or "").strip().casefold() not in {"", "full"}:
        return False
    if str(request.query_params.get("surface") or "albums").strip().casefold() != "albums":
        return False
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    return selection.effective_backend == PERSISTENCE_BACKEND_POSTGRES


def _is_postgres_root_album_browse_candidate(request: Request) -> bool:
    if str(request.query_params.get("artist") or "").strip():
        return False
    if str(request.query_params.get("q") or "").strip():
        return False
    if str(request.query_params.get("surface") or "albums").strip().casefold() != "albums":
        return False
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    return selection.effective_backend == PERSISTENCE_BACKEND_POSTGRES


def _unsupported_postgres_root_album_browse_response(request: Request) -> JSONResponse | None:
    if not _is_postgres_root_album_browse_candidate(request):
        return None
    if _is_postgres_root_album_browse_request(request):
        return None
    return JSONResponse(
        {
            "ok": False,
            "error": "Unsupported Postgres root album browse request shape",
            "error_code": "unsupported_postgres_root_album_browse_request",
        },
        status_code=400,
    )


def _query_requires_file_backed_search_semantics(query: str) -> bool:
    normalized = str(query or "").strip()
    if not normalized:
        return True
    malformed_quotes = False
    try:
        tokens = shlex.split(normalized)
    except ValueError:
        malformed_quotes = True
        tokens = normalized.split()
    grammar = build_private_track_search_contract()["grammar"]
    for token in tokens:
        if malformed_quotes:
            token = token.strip("\"'\\")
        candidate = token[1:] if token.startswith("-") else token
        if malformed_quotes:
            candidate = candidate.strip("\"'\\")
        if "%" in candidate or "_" in candidate:
            return True
        if candidate.startswith("#") or candidate in grammar["shortcut_tokens"]:
            return True
        field_name, separator, _value = candidate.partition(":")
        if separator and field_name.casefold() in grammar["field_terms"]:
            return True
    return False


@router.get("/home-data")
async def home_data(request: Request) -> JSONResponse:
    # Every builder below is synchronous library work. Running it on the event
    # loop stalled every other request (search, covers, status) until it ended.
    request_started_at = time.perf_counter()
    try:
        payload = await run_in_threadpool(_build_home_data_payload, request, request_started_at)
    except GalleryProjectionPending:
        return JSONResponse(
            {"ok": False, "code": "gallery_projection_pending", "error": "Gallery is being prepared."},
            status_code=503, headers={"Retry-After": "1", "Cache-Control": "no-store"},
        )
    if isinstance(payload, JSONResponse):
        return payload
    return JSONResponse(payload)


def _build_home_data_payload(
    request: Request, request_started_at: float | None = None,
) -> dict[str, object] | JSONResponse:
    payload = _compose_home_data_payload(request)
    # The request log is a Postgres write, so it is written here, off the event loop (freeze guard BI-08).
    if request_started_at is not None and not isinstance(payload, JSONResponse):
        _log_view_data_request_from_asgi(request, payload, request_started_at)
    return payload


def _compose_home_data_payload(request: Request) -> dict[str, object] | JSONResponse:
    library_state = _library_state(request)
    # Postgres browse stays authoritative while a scan runs: the in-memory builder below grouped the
    # whole library on every Home request (about 60 s each on sandbox1 during a repair scan). Only a
    # scan without a library database keeps its transient in-memory sidebar.
    if (
        (
            _request_flag_value(request.query_params.get("source_totals"))
            or not library_state.get("scan_in_progress")
            or is_library_browse_postgres_available(_app_config(request))
        )
        and select_runtime_persistence_adapter(
            "library_browse", _app_config(request)
        ).effective_backend
        == PERSISTENCE_BACKEND_POSTGRES
    ):
        return _build_postgres_home_payload(request)
    # The legacy builder needs the in-memory library; answer pending while the
    # background owner publishes it instead of hydrating on the request.
    if (pending := _library_hydration_pending_for_asgi(request)) is not None:
        return pending
    return build_home_payload(
        query_args=_AsgiQueryArgs(request.query_params),
        config=_app_config(request),
        logger=_app_logger(request),
        library_state=resolve_active_scan_browse_state(library_state),
        client_surface_class=_home_client_surface_class(request),
    )


def _home_client_surface_class(request: Request) -> str:
    return resolve_client_surface_class(
        request.query_params.get("client_surface")
        or request.query_params.get("client_surface_class")
        or request.headers.get("X-Album-Haven-Client-Surface")
        or request.headers.get("X-Album-Haven-Client-Surface-Class")
    )


def _build_postgres_home_payload(request: Request) -> dict[str, object]:
    """Home is a shell over the bounded Postgres root, never a whole-library rebuild.

    The legacy builder computed every root artist group and every loose-track
    candidate (over two minutes at library scale) only to discard the groups.
    """
    library_state = _library_state(request)
    # Read before the payload, so a change during the request still marks it stale.
    inventory_mutation_revision = int(library_state.get("inventory_mutation_revision") or 0)
    repository = PostgresLibraryBrowseRepository(_app_config(request))
    if _request_flag_value(request.query_params.get("source_totals")):
        payload = repository.build_root_source_totals_payload()
    else:
        payload = repository.build_home_payload(
            query_params=request.query_params, library_state=_postgres_browse_library_state(request),
        )
    payload["inventory_mutation_revision"] = inventory_mutation_revision
    return payload


@router.get("/album-details")
def album_details(request: Request) -> JSONResponse:
    # One worker serves the whole request: its reads, the authority re-check and the projections.
    unsupported_params = sorted(
        str(key)
        for key in request.query_params.keys()
        if str(key) not in _ALBUM_DETAIL_QUERY_PARAMS
    )
    if unsupported_params:
        return JSONResponse(
            {
                "ok": False,
                "error": "Unsupported album-details query parameter",
                "unsupported_parameters": unsupported_params,
            },
            status_code=400,
        )
    album_key = str(request.query_params.get("album_key") or "").strip()
    album_id_text = str(request.query_params.get("album_id") or "").strip()
    resolve_lineage_first = request.query_params.get("resolve_lineage") == "1"
    try:
        album_id = int(album_id_text) if album_id_text else None
    except ValueError:
        return JSONResponse({"ok": False, "error": "Invalid album_id"}, status_code=400)
    if album_id is not None and album_id <= 0:
        return JSONResponse({"ok": False, "error": "Invalid album_id"}, status_code=400)
    track_path = str(request.query_params.get("track_path") or "").strip()
    track_reference = str(request.query_params.get("track") or "").strip()
    if track_reference and track_path:
        return JSONResponse({"ok": False, "error": "Provide either track or track_path"}, status_code=400)
    if not album_key and album_id is None and track_reference:
        track_path = track_path_for_actor(
            getattr(request.app.state, "track_reference_store", None),
            getattr(request.state, "current_actor", None),
            track_reference,
        ) or ""
        if not track_path:
            return JSONResponse(
                {"ok": False, "error": "The playing track's album isn't in the library."},
                status_code=404,
            )
    if not album_key and album_id is None and track_path:
        try:
            album_id = AlbumCoverCandidateSnapshotRepository(_app_config(request)).resolve_album_id_for_track_paths(
                track_paths={track_path},
            )
        except (RuntimeError, OSError):
            album_id = None
        if album_id is None:
            return JSONResponse(
                {"ok": False, "error": "The playing track's album isn't in the library."},
                status_code=404,
            )
    if not album_key and album_id is None:
        return JSONResponse(
            {"ok": False, "error": "Missing album_key"},
            status_code=400,
        )
    unsupported_postgres_non_album_response = _unsupported_postgres_non_album_modal_response(
        request,
        album_key,
    )
    if unsupported_postgres_non_album_response is not None:
        return unsupported_postgres_non_album_response

    client_surface_class = resolve_client_surface_class(
        request.query_params.get("client_surface")
        or request.query_params.get("client_surface_class")
        or request.headers.get("X-Album-Haven-Client-Surface")
        or request.headers.get("X-Album-Haven-Client-Surface-Class")
    )
    browse_state = resolve_active_scan_browse_state(_library_state(request))

    if _should_use_postgres_album_detail_path(request, browse_state=browse_state):
        repository = PostgresLibraryBrowseRepository(_app_config(request))
        lineage = None
        payload = None
        if resolve_lineage_first:
            try:
                lineage = AlbumIdentityLineageRepository(_app_config(request)).resolve(
                    album_id=album_id,
                    album_key=album_key or None,
                )
            except (RuntimeError, OSError):
                lineage = {"status": "unresolved", "album": None, "choices": []}
            if lineage["status"] == "split" and album_id is not None and album_key:
                surviving_album = next(
                    (
                        choice
                        for choice in lineage["choices"]
                        if choice.get("album_id") == album_id
                        and choice.get("album_key") == album_key
                    ),
                    None,
                )
                if surviving_album is not None:
                    lineage = {"status": "resolved", "album": surviving_album, "choices": []}
            if lineage["status"] == "split":
                return JSONResponse(
                    {
                        "ok": False,
                        "error": "This album was split—choose the current release",
                        "resolution_kind": "album_split",
                        "current_releases": lineage["choices"],
                    },
                    status_code=409,
                )
            current_album = lineage.get("album")
            if isinstance(current_album, Mapping):
                payload = repository.build_album_detail_payload_by_id(
                    current_album.get("album_id"),
                    client_surface_class=client_surface_class,
                )
        if payload is None and album_id is not None:
            current_payload = repository.build_album_detail_payload_by_id(
                album_id,
                client_surface_class=client_surface_class,
            )
            if current_payload is not None and (
                not album_key
                or str(current_payload.get("key") or "").strip() == album_key
            ):
                payload = current_payload
        elif payload is None:
            payload = repository.build_album_detail_payload(
                album_key,
                client_surface_class=client_surface_class,
            )
        if payload is None and album_id is not None and album_key:
            payload = repository.build_album_detail_payload(
                album_key,
                client_surface_class=client_surface_class,
            )
        if payload is None:
            # Only a notification for a previous identity asks which split release it meant;
            # a gallery open still follows a single successor but never gets the chooser.
            if lineage is None:
                try:
                    lineage = AlbumIdentityLineageRepository(_app_config(request)).resolve(
                        album_id=album_id,
                        album_key=album_key or None,
                    )
                except (RuntimeError, OSError):
                    lineage = {"status": "unresolved", "album": None, "choices": []}
            current_album = lineage.get("album")
            if isinstance(current_album, Mapping):
                payload = repository.build_album_detail_payload_by_id(
                    current_album.get("album_id"),
                    client_surface_class=client_surface_class,
                )
        if payload is None:
            return JSONResponse({"ok": False, "error": "Album not found"}, status_code=404)
        _repair_album_detail_cover_identity(_app_config(request), payload)
        if _positive_album_id(payload.get("album_id")):
            _attach_additional_artworks(request, payload)
        # A session revoked during the reads above gets no album.
        reauthorize_action(request, "library.browse.read")
        payload = _project_album_payload_for_request(request, payload, include_duplicate_copy_review=True)
        if isinstance(payload, dict) and any(
            isinstance(slot, dict) and slot.get("kind") == "local" for slot in payload.get("selected_covers") or []
        ):
            payload = _attach_local_cover_sources_for_request(request, payload)
        return _album_details_response(request, payload)

    if (pending := _library_hydration_pending_for_asgi(request)) is not None:
        return pending
    return _file_backed_album_details_response(
        request,
        album_key,
        client_surface_class=client_surface_class,
        browse_state=browse_state,
    )


def _file_backed_album_details_response(
    request: Request,
    album_key: str,
    *,
    client_surface_class: str,
    browse_state: Mapping[str, object],
) -> Response:
    payload = build_album_detail_payload(
        album_key,
        client_surface_class=client_surface_class,
        config=_app_config(request),
        library_state=browse_state,
    )
    if payload is None:
        return JSONResponse({"ok": False, "error": "Album not found"}, status_code=404)
    if browse_state.get("scan_in_progress"):
        _apply_transient_scan_album_rating_overlays(request, [payload])
    reauthorize_action(request, "library.browse.read")
    payload = _project_album_payload_for_request(request, payload, include_duplicate_copy_review=True)
    return _album_details_response(request, payload)


def _album_details_response(request: Request, payload: Mapping[str, object]) -> Response:
    # Owner 2026-12-11: the page opens the albums it opened last from memory, then asks once whether its copy is
    # current. The ETag names this exact answer, built per key from the album's own indexed rows, so another
    # album's change leaves it as it was; a page that already shows it gets a bodiless 304.
    response = JSONResponse({"ok": True, "album": payload}, headers={"Cache-Control": "private, no-store"})
    etag = f'"{hashlib.sha256(response.body).hexdigest()[:32]}"'
    if etag in _if_none_match_revisions(request):
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "private, no-store"})
    response.headers["ETag"] = etag
    return response


def _positive_album_id(value: object) -> int:
    try:
        album_id = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return album_id if album_id > 0 else 0


def _attach_additional_artworks(request: Request, payload: dict[str, object]) -> None:
    """Add the album's extra artboxes; Album Details still opens if they cannot be read."""
    from music_app.services.album_additional_artworks_postgres import AlbumAdditionalArtworkRepository

    album_id = _positive_album_id(payload.get("album_id"))
    try:
        payload["additional_artworks"] = AlbumAdditionalArtworkRepository(_app_config(request)).list_for_album(
            album_id=album_id,
        )
    except Exception:
        _app_logger(request).exception("Additional artworks could not be read for album %s", album_id)


def _should_use_postgres_album_detail_path(
    request: Request,
    *,
    browse_state: dict[str, object] | None = None,
) -> bool:
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    if selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
        return False
    if any(
        str(key) not in _ALBUM_DETAIL_QUERY_PARAMS
        for key in request.query_params.keys()
    ):
        return False
    album_key = str(request.query_params.get("album_key") or "").strip()
    album_id = str(request.query_params.get("album_id") or "").strip()
    track = str(request.query_params.get("track_path") or request.query_params.get("track") or "").strip()
    if (not album_key and not album_id and not track) or album_key.startswith("non-album::"):
        return False
    resolved_state = (
        browse_state
        if browse_state is not None
        else resolve_active_scan_browse_state(_library_state(request))
    )
    if _should_use_transient_scan_browse_state(_library_state(request), resolved_state):
        for album in list(resolved_state.get("albums") or []):
            runtime_album_key = str(
                getattr(album, "key", "")
                or (album.get("key") if isinstance(album, dict) else "")
            ).strip()
            if runtime_album_key == album_key:
                return False
    return True


def _unsupported_postgres_non_album_modal_response(
    request: Request,
    album_key: str,
) -> JSONResponse | None:
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    if selection.effective_backend != PERSISTENCE_BACKEND_POSTGRES:
        return None
    allowed_detail_params = {
        "album_key",
        "client_surface",
        "client_surface_class",
    }
    if any(str(key) not in allowed_detail_params for key in request.query_params.keys()):
        return None
    if not str(album_key or "").startswith("non-album::"):
        return None
    return JSONResponse(
        {
            "ok": False,
            "error": "Album not found",
            "error_code": "unsupported_postgres_non_album_modal_request",
            "album_key": album_key,
        },
        status_code=404,
    )


def _problematic_artist_page(
    loaded_items: list[dict[str, object]], *, limit: int | None, cursor: str,
) -> dict[str, object] | JSONResponse:
    """One page of the owner's Artist rows, in name order, behind a fingerprinted cursor."""
    sort_key = lambda item: (
        str(item.get("name") or "").lower(),
        str(item.get("album_artist") or "").lower(),
        str(item.get("year") or ""),
        str(item.get("key") or "").lower(),
    )
    artist_items = sorted(loaded_items, key=sort_key)
    fingerprint = hashlib.sha256(json.dumps(
        [(item.get("key"), item.get("problem_reasons")) for item in artist_items],
        sort_keys=True,
        default=str,
    ).encode("utf-8")).hexdigest()[:16]
    after = None
    cursor_restarted = False
    if cursor:
        try:
            cursor_payload = json.loads(cursor)
            if cursor_payload.get("fingerprint") == fingerprint:
                after = tuple(str(value) for value in cursor_payload["after"])
            else:
                cursor_restarted = True
        except (TypeError, ValueError, KeyError, json.JSONDecodeError):
            return JSONResponse({"error": "Invalid Problematic Files Artist cursor."}, status_code=422)
    remaining = [item for item in artist_items if after is None or sort_key(item) > after]
    page_limit = limit or 50
    page_items = remaining[:page_limit]
    has_more = len(remaining) > page_limit
    next_cursor = json.dumps({
        "fingerprint": fingerprint,
        "after": list(sort_key(page_items[-1])),
    }, separators=(",", ":")) if has_more and page_items else ""
    return {
        "items": page_items,
        "count": len(page_items),
        "complete": not has_more,
        "has_more": has_more,
        "next_cursor": next_cursor,
        "cursor_restarted": cursor_restarted,
    }


def _project_musicbrainz_album_problems(request: Request, payload: object, *, add_unlisted: bool) -> None:
    """The library owner's MusicBrainz album rows (S5) and correction labels, for a list the index did not serve (the
    index stores them in its items, 0393): every page labels the albums it lists; only the first unfiltered
    page and the full list add the flagged albums they do not list, so cursor pages and searches never repeat
    them."""
    if isinstance(payload, dict) and payload.get("projection_cache_status") == "indexed":
        return
    # Labels change the listed rows in place; rows it would add stay in the throwaway wrapper.
    project_album_problems_into_problematic_files(
        request, payload if add_unlisted or not isinstance(payload, dict) else {"items": payload.get("items")})
    project_correction_problems_into_problematic_files(request, payload)


@router.get("/utilities/problematic-files")
def utilities_problematic_files(
    request: Request,
    limit: int | None = Query(default=None, ge=1, le=200),
    q: str = Query(default="", max_length=200),
    artists: bool = Query(default=False),
    cursor: str = Query(default="", max_length=1000),
    reason: list[str] = Query(default=[]),
) -> JSONResponse:
    # Problem filters, as the filter menu names them: only albums with one of them.
    reasons = tuple(sorted({value.strip() for value in reason if value.strip()}))
    owner = _is_current_library_owner(getattr(request.state, "current_actor", None))
    if _is_postgres_utility_projection_request(request):
        if artists:
            artist_page = _problematic_artist_page(load_problematic_artist_items(request), limit=limit, cursor=cursor)
            if isinstance(artist_page, JSONResponse):
                return artist_page
            return JSONResponse(_attach_library_watch_health(request, artist_page))
        repository = PostgresLibraryBrowseRepository(_app_config(request))
        if limit is not None and not q.strip():
            # Each phase of a page, logged once per page (owner, 2026-12-09: "PF is still seconds"); the
            # track references, gzip and transfer that follow belong to the response middlewares.
            started_at = phase_started_at = time.perf_counter()
            phase_ms: dict[str, float] = {}

            def phase_done(name: str) -> None:
                nonlocal phase_started_at
                now = time.perf_counter()
                phase_ms[name] = round((now - phase_started_at) * 1000, 2)
                phase_started_at = now

            # The first page also carries the first page of Artist rows, so their filters arrive
            # with the album filters; the client keeps one row per key when Artist paging repeats them.
            # The library owner's MusicBrainz album labels come with the indexed items (0393).
            first_page = not (cursor or reasons)
            with ThreadPoolExecutor(max_workers=1) as pool:
                artist_items = pool.submit(load_problematic_artist_items, request) if first_page else None
                try:
                    payload = repository.build_problematic_files_page(limit=limit, cursor=cursor, reasons=reasons,
                                                                      musicbrainz_owner=owner)
                except ValueError as error:
                    return JSONResponse({"error": str(error)}, status_code=422)
                phase_done("page")
                payload = _project_album_payload_for_request(request, payload)
                _project_musicbrainz_album_problems(request, payload, add_unlisted=first_page)
                phase_done("project")
                if artist_items is not None:
                    first_artists = _problematic_artist_page(artist_items.result(), limit=limit, cursor="")
                    project_artist_problems_into_problematic_files(request, payload, first_artists["items"])
                phase_done("artists")
            response = JSONResponse(_attach_library_watch_health(request, payload),
                                    headers={"Cache-Control": "private, no-store"})
            phase_done("health_and_encode")
            logging.getLogger(__name__).info("Problematic Files page prepared %s", json.dumps({
                "limit": limit, "first_page": not cursor, "item_count": len(payload.get("items") or []),
                "elapsed_ms": round((time.perf_counter() - started_at) * 1000, 2),
                "phase_ms": {**phase_ms, **{f"page_{name}": value for name, value
                                            in getattr(repository, "last_problematic_page_phase_ms", {}).items()}},
                "body_bytes": len(response.body),
            }))
            return response
        # Artist rows have their own bounded client owner. Search combines those
        # already-loaded rows locally, keeping this request on the SQL search path.
        with ThreadPoolExecutor(max_workers=1) as pool:
            artist_items = None if q.strip() else pool.submit(load_problematic_artist_items, request)
            if q.strip():
                try:
                    payload = repository.build_problematic_files_search(
                        q,
                        limit=limit or 50,
                        cursor=cursor,
                        reasons=reasons,
                        musicbrainz_owner=owner,
                    )
                except ValueError as error:
                    return JSONResponse({"error": str(error)}, status_code=422)
            else:
                payload = repository.build_problematic_files_payload(musicbrainz_owner=owner)
            payload = _project_album_payload_for_request(request, payload)
            _project_musicbrainz_album_problems(request, payload, add_unlisted=not q.strip())
            if artist_items is not None:
                project_artist_problems_into_problematic_files(request, payload, artist_items.result())
        return JSONResponse(_attach_library_watch_health(request, payload), headers={"Cache-Control": "private, no-store"})
    if (pending := _library_hydration_pending_for_asgi(request)) is not None:
        return pending
    payload = build_problematic_albums_payload(
        config=_app_config(request),
        library_state=_library_state(request),
        logger=_app_logger(request),
    )
    payload = _project_album_payload_for_request(request, payload)
    return JSONResponse(_attach_library_watch_health(request, payload), headers={"Cache-Control": "private, no-store"})


@router.get("/utilities/problematic-files/detail")
def utilities_problematic_file_detail_query(request: Request) -> JSONResponse:
    album_key = str(request.query_params.get("album_key", "") or "")
    track_path = str(request.query_params.get("track_path", "") or "")
    if not album_key and track_path and _is_postgres_utility_projection_request(request):
        payload = PostgresLibraryBrowseRepository(
            _app_config(request)
        ).build_problematic_file_detail_payload_for_track_path(track_path)
        if payload is None:
            return JSONResponse(
                {"ok": False, "error": "Problematic album not found."},
                status_code=404,
            )
        payload = _project_album_payload_for_request(request, payload, include_duplicate_copy_review=True)
        return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})
    if not album_key:
        return JSONResponse({"ok": False, "error": "Missing album_key."}, status_code=400)
    if _is_postgres_utility_projection_request(request):
        payload = PostgresLibraryBrowseRepository(_app_config(request)).build_problematic_file_detail_payload(album_key)
        if payload is None:
            return JSONResponse(
                {"ok": False, "error": "Problematic album not found."},
                status_code=404,
            )
        payload = _project_album_payload_for_request(request, payload, include_duplicate_copy_review=True)
        project_album_problem_into_problematic_detail(request, payload)
        project_correction_into_problematic_detail(request, payload)
        return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})
    if (pending := _library_hydration_pending_for_asgi(request)) is not None:
        return pending
    payload = build_problematic_album_detail_payload(
        album_key,
        config=_app_config(request),
        library_state=_library_state(request),
        logger=_app_logger(request),
    )
    if payload is None:
        return JSONResponse(
            {"ok": False, "error": "Problematic album not found."},
            status_code=404,
        )
    payload = _project_album_payload_for_request(request, payload, include_duplicate_copy_review=True)
    return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})


@router.get("/utilities/problematic-files/duplicate-copy-preview")
async def utilities_duplicate_copy_preview(request: Request) -> JSONResponse:
    await require_action("library.inventory.manage", refresh_actor=True)(request)
    await require_action("library.covers.delete")(request)
    album_key = request.query_params.get("album_key")
    copy_ref = request.query_params.get("copy_ref")
    if (
        not isinstance(album_key, str)
        or not 1 <= len(album_key) <= 2048
        or not isinstance(copy_ref, str)
        or not 1 <= len(copy_ref) <= 128
    ):
        return JSONResponse({"ok": False, "error": "Invalid duplicate-copy preview request."}, status_code=400)
    try:
        preview = await run_in_threadpool(
            DuplicateCopyPreviewService({
                **_app_config(request),
                **request.app.state.auth_policy_config,
            }).preview,
            library_id=request.state.current_actor.current_library_id,
            album_key=album_key,
            copy_ref=copy_ref,
        )
    except DuplicateCopyPreviewConflict as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)
    return JSONResponse(
        {"ok": True, "preview": preview},
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/utilities/problematic-files/{album_key:path}")
def utilities_problematic_file_detail(request: Request, album_key: str) -> JSONResponse:
    if _is_postgres_utility_projection_request(request):
        payload = PostgresLibraryBrowseRepository(_app_config(request)).build_problematic_file_detail_payload(album_key)
        if payload is None:
            return JSONResponse(
                {"ok": False, "error": "Problematic album not found."},
                status_code=404,
            )
        payload = _project_album_payload_for_request(request, payload, include_duplicate_copy_review=True)
        project_album_problem_into_problematic_detail(request, payload)
        project_correction_into_problematic_detail(request, payload)
        return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})
    if (pending := _library_hydration_pending_for_asgi(request)) is not None:
        return pending
    payload = build_problematic_album_detail_payload(
        album_key,
        config=_app_config(request),
        library_state=_library_state(request),
        logger=_app_logger(request),
    )
    if payload is None:
        return JSONResponse(
            {"ok": False, "error": "Problematic album not found."},
            status_code=404,
        )
    payload = _project_album_payload_for_request(request, payload, include_duplicate_copy_review=True)
    return JSONResponse(payload, headers={"Cache-Control": "private, no-store"})


def _is_postgres_utility_projection_request(request: Request) -> bool:
    selection = select_runtime_persistence_adapter("library_browse", _app_config(request))
    return selection.effective_backend == PERSISTENCE_BACKEND_POSTGRES


@router.get("/utilities/loops")
async def utilities_loops(request: Request) -> JSONResponse:
    actions = allowed_actions_for_request(request, (
        "library.loops.read", "library.loops.create", "library.loops.delete", "library.loops.reorder",
    ))
    loops = await run_in_threadpool(load_loops, _app_config(request), **(await saved_loop_scope(request)))
    return JSONResponse({"ok": True, "loops": [project_loop_for_client(item) for item in loops], "allowed_actions": actions.as_payload()})


@router.get("/utilities/log-history")
async def utilities_log_history(request: Request) -> JSONResponse:
    scope = await history_scope_for_request(request)
    try:
        fields = {key: request.query_params.get(key) for key in ('from_utc', 'to_utc', 'text') if key in request.query_params}
        fields.update({key: request.query_params.getlist(key) for key in ('sources', 'event_types', 'event_ids')})
        snapshot = await run_in_threadpool(
            load_log_history_snapshot, _app_config(request), scope=scope, query=normalize_log_history_query(fields),
            cursor=request.query_params.get('cursor'), snapshot=request.query_params.get('snapshot'),
            page_size=int(request.query_params.get('page_size', '500')),
        )
    except LogHistoryQueryError as error:
        return JSONResponse(error.payload, status_code=error.status_code)
    except ValueError:
        return JSONResponse({'ok': False, 'error': 'Invalid history request'}, status_code=400)
    except Exception:
        logging.getLogger(__name__).warning('Operational history is unavailable')
        return JSONResponse({'ok': False, 'error': 'Operational history is unavailable'}, status_code=503)
    actions = allowed_actions_for_request(request, ('library.logs.read', 'library.logs.export', 'library.relations.retry'))
    return JSONResponse({'ok': True, **snapshot, 'allowed_actions': actions.as_payload()}, headers={'Cache-Control': 'no-store'})


@router.post('/utilities/log-history/export')
async def utilities_log_history_export(request: Request) -> JSONResponse:
    scope = await history_scope_for_request(request)
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise LogHistoryQueryError('Invalid history export request')
        result = await run_in_threadpool(export_log_history, _app_config(request), scope=scope,
            query=normalize_log_history_query(payload.get('query')), snapshot=payload.get('snapshot'))
    except LogHistoryQueryError as error:
        return JSONResponse(error.payload, status_code=error.status_code)
    except ValueError:
        return JSONResponse({'ok': False, 'error': 'Invalid history request'}, status_code=400)
    except Exception:
        logging.getLogger(__name__).warning('Operational history is unavailable')
        return JSONResponse({'ok': False, 'error': 'Operational history is unavailable'}, status_code=503)
    return JSONResponse({'ok': True, **result}, headers={'Cache-Control': 'no-store'})


@router.post("/album-notes")
async def album_notes_create_reserved() -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": _ALBUM_NOTE_MUTATION_ERROR},
        status_code=409,
    )


@router.patch("/album-notes/{note_ref}")
@router.delete("/album-notes/{note_ref}")
async def album_notes_mutate_reserved(note_ref: str) -> JSONResponse:
    del note_ref
    return JSONResponse(
        {"ok": False, "error": _ALBUM_NOTE_MUTATION_ERROR},
        status_code=409,
    )


@router.post("/album-note-replies")
async def album_note_replies_create_reserved() -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": _ALBUM_NOTE_REPLY_MUTATION_ERROR},
        status_code=409,
    )


@router.patch("/album-note-replies/{reply_ref}")
@router.delete("/album-note-replies/{reply_ref}")
async def album_note_replies_mutate_reserved(reply_ref: str) -> JSONResponse:
    del reply_ref
    return JSONResponse(
        {"ok": False, "error": _ALBUM_NOTE_REPLY_MUTATION_ERROR},
        status_code=409,
    )


@router.get("/album-opinions/{album_ref}/crowd")
async def album_opinions_crowd_read_reserved(album_ref: str) -> JSONResponse:
    normalized_album_ref = str(album_ref or "").strip()
    return JSONResponse(
        {
            "ok": False,
            "error": _ALBUM_CROWD_OPINION_ERROR,
            "transport": "cache_only_detail",
            "route_family": _ALBUM_OPINION_ROUTE_FAMILY,
            "response_kind": "crowd_opinion_detail",
            "crowd_opinion": build_crowd_opinion_modal_payload(normalized_album_ref),
        },
        status_code=409,
    )


@router.get("/people/{person_ref}")
async def people_read_reserved(request: Request, person_ref: str) -> JSONResponse:
    normalized_person_ref = str(person_ref or "").strip()
    return JSONResponse(
        {
            "ok": False,
            "error": _PERSON_PAGE_ERROR,
            "transport": _RESOURCE_PAGE_TRANSPORT,
            "route_family": _PEOPLE_ROUTE_FAMILY,
            "response_kind": "person_page",
            "page_kind": "person",
            "person_ref": normalized_person_ref,
            "person_page": build_person_page_seam(
                normalized_person_ref,
                page_mode=request.query_params.get("page_mode"),
                family_display_mode=request.query_params.get("family_display"),
                timeline_at=request.query_params.get("timeline_at"),
                role_focus=request.query_params.get("role_focus"),
            ),
        },
        status_code=409,
    )


@router.get("/works/{work_ref}")
async def works_read_reserved(work_ref: str) -> JSONResponse:
    normalized_work_ref = str(work_ref or "").strip()
    return JSONResponse(
        {
            "ok": False,
            "error": _WORK_PAGE_ERROR,
            "transport": _RESOURCE_PAGE_TRANSPORT,
            "route_family": _WORKS_ROUTE_FAMILY,
            "response_kind": "work_page",
            "page_kind": "work",
            "work_ref": normalized_work_ref,
            "work_page": build_work_page_seam(normalized_work_ref),
        },
        status_code=409,
    )


@router.get("/soundtracks/{soundtrack_ref}")
async def soundtracks_read_reserved(request: Request, soundtrack_ref: str) -> JSONResponse:
    normalized_soundtrack_ref = str(soundtrack_ref or "").strip()
    return JSONResponse(
        {
            "ok": False,
            "error": _SOUNDTRACK_PAGE_ERROR,
            "transport": _RESOURCE_PAGE_TRANSPORT,
            "route_family": _SOUNDTRACKS_ROUTE_FAMILY,
            "response_kind": "soundtrack_page",
            "page_kind": "soundtrack",
            "soundtrack_ref": normalized_soundtrack_ref,
            "soundtrack_page": build_soundtrack_page_seam(
                normalized_soundtrack_ref,
                page_mode=request.query_params.get("page_mode"),
            ),
        },
        status_code=409,
    )


@router.get("/companies/{company_ref}")
async def companies_read_reserved(request: Request, company_ref: str) -> JSONResponse:
    normalized_company_ref = str(company_ref or "").strip()
    return JSONResponse(
        {
            "ok": False,
            "error": _COMPANY_PAGE_ERROR,
            "transport": _RESOURCE_PAGE_TRANSPORT,
            "route_family": _COMPANIES_ROUTE_FAMILY,
            "response_kind": "company_page",
            "page_kind": "company",
            "company_ref": normalized_company_ref,
            "company_page": build_company_page_seam(
                normalized_company_ref,
                page_mode=request.query_params.get("page_mode"),
            ),
        },
        status_code=409,
    )
