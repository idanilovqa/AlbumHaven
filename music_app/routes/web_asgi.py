from __future__ import annotations

from music_app.services.loop_request_scope import saved_loop_scope
from music_app.services.loops import get_loop

import asyncio
import contextvars
import hashlib
import logging
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import QueryParams

from music_app.routes.appearance_asgi import load_appearance_context
from music_app.services.artist_labels import attach_artist_labels
from music_app.services.foreground_requests import mark_request_step
from music_app.services.client_layout_preferences import (
    request_client_profile, saved_family_all_albums, saved_gallery_categories,
)
from music_app.services.album_types_postgres import project_album_types
from music_app.services.app_logging import log_app_message
from music_app.services.auth_session_csrf import issue_session_csrf
from music_app.services.covers import (
    display_cover_variant_cache_roots,
    find_existing_cover_display_variant,
    normalize_cover_variant_priority,
    normalize_cover_variant_revision,
    normalize_cover_variant_size,
    resolve_cover_display_variant,
)
from music_app.services.cover_refresh_runtime import is_cover_refresh_busy, is_cover_refresh_cancelable
from music_app.services.gallery_display import (
    DEFAULT_GALLERY_DISPLAY_MODE,
    DEFAULT_GALLERY_SCALE_PERCENT,
    normalize_gallery_display_mode,
    normalize_gallery_scale_percent,
)
from music_app.services.gallery_scope import normalize_gallery_scope, normalize_visible_categories
from music_app.services.library_browse_postgres import GalleryProjectionPending, PostgresLibraryBrowseRepository
from music_app.services.gallery_projection_postgres import gallery_process_revision
from music_app.services.state import status_inventory_mutation_revision
from music_app.services.library_roots import (
    configured_library_root_paths_snapshot,
    resolve_album_open_directories,
    resolve_configured_media_path,
)
from music_app.services.loops import resolve_loop_media_path, resolve_loop_preview_path
from music_app.services.playlist_read_seams import build_view_surface_payload, resolve_active_view_surface
from music_app.services.policy_asgi import allowed_actions_for_request
from music_app.services.capability_artwork import render_browse_artwork
from music_app.services.cover_references import CANDIDATE as CANDIDATE_COVER, cover_library_id, legacy_cover_path_is_named
from music_app.services.runtime_shutdown import create_daemon_executor
from music_app.services.runtime_asset_versions import runtime_asset_version_cache
from music_app.services.app_copy import (
    RETIRED_WORKER,
    app_copy_account,
    app_copy_enabled,
    app_copy_expires,
    app_copy_requested,
    fits_app_copy,
    mark_app_copy,
)
from music_app.services.shell_layout_seams import build_shell_layout_payload
from music_app.services.startup_bootstrap import (
    COVER_CACHE_PROCESS_TOKEN,
    build_initial_view_preview,
    build_startup_preview_contract,
    library_browse_postgres_is_effective,
    normalize_selected_artist_family_display_mode,
    resolve_effective_selected_artist,
)
from music_app.services.system_open import open_in_system_file_explorer
from music_app.services import state as state_service
from music_app.services.view_payloads import apply_news_surface
from version import RELEASE_VERSION

_IMMUTABLE_COVER_MAX_AGE = 31536000
_COVER_RESPONSE_EXECUTOR = create_daemon_executor(
    max_workers=8,
    thread_name_prefix="albumhaven-cover-response",
)

logger = logging.getLogger(__name__)
router = APIRouter()


def _app_config(request: Request):
    return request.app.state.config


def _app_logger(request: Request):
    return getattr(request.app.state, "logger", logger)


def _library_state(request: Request) -> dict[str, object]:
    return request.app.state.library_state


_COLD_SCAN_CLAIM_LEASE_SECONDS = 5.0


def _claim_pending_cold_scan(request: Request) -> int | None:
    library_state = _library_state(request)
    lock = request.app.state.cold_scan_handoff_lock
    with lock:
        status = str(library_state.get("cold_scan_handoff_status") or "idle")
        claimed_at = float(library_state.get("cold_scan_claimed_at") or 0.0)
        stale_claim = status == "claimed" and not library_state.get("scan_in_progress") and (
            time.monotonic() - claimed_at >= _COLD_SCAN_CLAIM_LEASE_SECONDS
        )
        if not library_state.get("cold_scan_pending") and not stale_claim:
            return None
        token = int(library_state.get("cold_scan_claim_token") or 0) + 1
        library_state["cold_scan_pending"] = False
        library_state["cold_scan_handoff_status"] = "claimed"
        library_state["cold_scan_handoff_error"] = ""
        library_state["cold_scan_claim_token"] = token
        library_state["cold_scan_claimed_at"] = time.monotonic()
        return token


def _cold_scan_handoff_is_active(request: Request) -> bool:
    library_state = _library_state(request)
    lock = request.app.state.cold_scan_handoff_lock
    with lock:
        status = str(library_state.get("cold_scan_handoff_status") or "idle")
        return status == "claimed" or (status == "started" and bool(library_state.get("scan_in_progress")))


def _requeue_cold_scan_claim(request: Request, token: int, error: str = "") -> None:
    library_state = _library_state(request)
    lock = request.app.state.cold_scan_handoff_lock
    with lock:
        if int(library_state.get("cold_scan_claim_token") or 0) != token:
            return
        library_state["cold_scan_pending"] = True
        library_state["cold_scan_handoff_status"] = "pending"
        library_state["cold_scan_handoff_error"] = error
        library_state["cold_scan_claimed_at"] = 0.0


def _start_claimed_cold_scan(request: Request, token: int) -> None:
    library_state = _library_state(request)
    lock = request.app.state.cold_scan_handoff_lock
    error = ""
    failure: Exception | None = None
    with lock:
        if int(library_state.get("cold_scan_claim_token") or 0) != token:
            return
        try:
            # The normal start seam mutates scan state and submits directly to
            # its executor; it does not acquire the cold-handoff lock.
            state_service.start_background_refresh_for_state(
                library_state,
                _app_config(request),
                _app_logger(request),
                force=False,
                scan_mode="background",
            )
        except Exception as exc:
            failure = exc
            error = f"Cold-start scan handoff failed: {exc}"
            library_state["scan_in_progress"] = False
            library_state["scan_phase"] = "idle"
            library_state["scan_mode"] = "idle"
            library_state["cold_scan_pending"] = True
            library_state["cold_scan_handoff_status"] = "failed"
            library_state["cold_scan_handoff_error"] = error
            library_state["cold_scan_claimed_at"] = 0.0
            library_state["last_error"] = error
        else:
            library_state["cold_scan_handoff_status"] = "started"
    if error:
        _app_logger(request).exception("Cold-start scan handoff failed", exc_info=failure)


_FLASK_NOT_FOUND_BODY = (
    "<!doctype html>\n"
    "<html lang=en>\n"
    "<title>404 Not Found</title>\n"
    "<h1>Not Found</h1>\n"
    "<p>The requested URL was not found on the server. If you entered the URL manually "
    "please check your spelling and try again.</p>\n"
)


def _not_found() -> HTMLResponse:
    return HTMLResponse(_FLASK_NOT_FOUND_BODY, status_code=404)


def _template_url_for(request: Request, name: str, **path_params: object) -> str:
    if name == "static" and "filename" in path_params:
        return "/static/" + quote(str(path_params["filename"]).lstrip("/"), safe="/")
    return str(request.url_for(name, **path_params))


def _runtime_asset_version() -> str:
    """The current asset digest: hashed at start-up, then only the files that changed."""
    # abspath, not resolve: no file-system call on the request path.
    return runtime_asset_version_cache.get(Path(os.path.abspath(__file__)).parent.parent / "static")


def _template_response(request: Request, context: dict[str, object]) -> Response:
    started_at = time.perf_counter()
    cpu_started_at = time.thread_time()
    submitted_at = getattr(request.state, "index_template_submitted_at", started_at)
    actor = getattr(request.state, "current_actor", None)
    runtime_asset_version = _runtime_asset_version()
    request.app.state.runtime_asset_version = runtime_asset_version
    hash_finished_at = time.perf_counter()
    template_context = {
        "request": request,
        "url_for": lambda name, **path_params: _template_url_for(request, name, **path_params),
        "runtime_asset_version": runtime_asset_version,
        "account_menu_allowed_actions": allowed_actions_for_request(
            request,
            ("accounts.read", "system.preview_storage.read"),
        ),
        "current_account_name": (actor.username_display or actor.display_name or "") if actor and actor.is_authenticated else "",
        "pending_edit_scope": _pending_edit_scope(actor),
        "account_menu_csrf_token": issue_session_csrf(
            request.cookies.get("__Host-album_haven_session"),
            request.app.state.auth_policy_config,
        ),
        **context,
        "playback_allowed_actions": allowed_actions_for_request(request, ("library.loops.create",)),
        "utility_allowed_actions": allowed_actions_for_request(request, (
            "library.rules.read", "library.loops.read", "library.logs.read", "library.problems.read", "integration.settings.read", "library.settings.read",
            "library.metadata_matches.review",
        )),
    }
    context_finished_at = time.perf_counter()
    response = request.app.state.templates.TemplateResponse(request, "index.html", template_context)
    finished_at = time.perf_counter()
    request.state.index_template_timing = {
        "template_worker_wait_ms": round(max(0.0, started_at - submitted_at) * 1000, 2),
        "template_work_elapsed_ms": round((finished_at - started_at) * 1000, 2),
        "template_thread_cpu_ms": round((time.thread_time() - cpu_started_at) * 1000, 2),
        "template_asset_hash_ms": round((hash_finished_at - started_at) * 1000, 2),
        "template_context_ms": round((context_finished_at - hash_finished_at) * 1000, 2),
        "template_render_ms": round((finished_at - context_finished_at) * 1000, 2),
        "template_response_bytes": len(getattr(response, "body", b"")),
    }
    return response


def _request_targets_home_root_surface(query_args: Any, query_raw: str, selected_artist: str) -> bool:
    if str(query_args.get("surface") or "").strip():
        return False
    return _request_targets_root_albums_surface(query_args, query_raw, selected_artist)


def _request_targets_root_albums_surface(query_args: Any, query_raw: str, selected_artist: str) -> bool:
    if query_raw or selected_artist or str(query_args.get("playlist_id") or "").strip():
        return False
    if list(query_args.getlist("related_artist") or []):
        return False
    if str(query_args.get("primary_filter", "")).strip().casefold() in {"1", "true", "yes", "on"}:
        return False
    if normalize_gallery_scope(query_args.get("gallery_scope")) != "all":
        return False
    if normalize_gallery_display_mode(query_args.get("gallery_display")) != DEFAULT_GALLERY_DISPLAY_MODE:
        return False
    if normalize_gallery_scale_percent(query_args.get("gallery_scale_percent")) != DEFAULT_GALLERY_SCALE_PERCENT:
        return False
    requested_categories = [
        value for value in query_args.getlist("category") if str(value or "").strip()
    ]
    if requested_categories and set(normalize_visible_categories(requested_categories, "all")) != set(
        normalize_visible_categories([], "all")
    ):
        return False
    if str(query_args.get("family_display") or "").strip():
        return False
    surface = resolve_active_view_surface(query_args.get("surface"))
    return surface in {"home", "albums"}


def _build_empty_initial_view(
    *,
    config: dict[str, object],
    query_raw: str,
    selected_artist: str,
    active_surface: str = "albums",
    requested_playlist_id: str = "",
    related_filter_artists: list[str] | None = None,
    primary_filter_active: bool = False,
    selected_artist_family_display_mode: str = "grouped",
    gallery_scope: str = "all",
    gallery_display_mode: str = DEFAULT_GALLERY_DISPLAY_MODE,
    gallery_scale_percent: int = DEFAULT_GALLERY_SCALE_PERCENT,
    visible_library_categories: list[str] | None = None,
) -> dict[str, object]:
    payload = {
        "surface": build_view_surface_payload(active_surface),
        "shell_layout": build_shell_layout_payload(
            active_surface=active_surface,
            selected_artist=selected_artist,
            has_playlist_detail=bool(str(requested_playlist_id or "").strip()),
        ),
        "artist_groups": [],
        "primary_artist_groups": [],
        "family_artist_groups": [],
        "artists_sidebar": [],
        "related_artists": [],
        "album_count": 0,
        "artist_count": 0,
        "query": query_raw,
        "selected_artist": selected_artist,
        "all_artists_active": False,
        "show_all_artists_sidebar_link": True,
        "related_filter_artists": list(related_filter_artists or []),
        "primary_filter_active": bool(primary_filter_active),
        "gallery_scope": gallery_scope,
        "gallery_display_mode": normalize_gallery_display_mode(gallery_display_mode),
        "gallery_scale_percent": normalize_gallery_scale_percent(gallery_scale_percent),
        "visible_library_categories": list(visible_library_categories or ["main_library", "hoard", "new_arrivals"]),
        "app_name": config.get("APP_NAME", "Album Haven"),
        "app_version": config.get("APP_VERSION", RELEASE_VERSION),
        "ignored_version_keys": [],
        "manual_version_links": {},
        "non_album_tracks": [],
        "non_album_exception_values": [],
        "initial_view_partial": False,
    }
    if selected_artist:
        payload["selected_artist_family_display_mode"] = normalize_selected_artist_family_display_mode(
            selected_artist_family_display_mode
        )
    return payload


def _build_startup_hydration_endpoint(
    query_raw: str,
    selected_artist: str,
    related_filter_artists: list[str],
    primary_filter_active: bool,
    selected_artist_family_display_mode: str,
    gallery_scope: str,
    gallery_display_mode: str,
    gallery_scale_percent: int,
    visible_library_categories: list[str],
    *,
    active_surface: str = "albums",
    payload_tier: str = "",
    omit_sidebar: bool = False,
    root_sidebar: bool = False,
    all_artists_active: bool = False,
) -> str:
    normalized_surface = resolve_active_view_surface(active_surface)
    if normalized_surface == "home":
        return "/home-data"
    params: list[tuple[str, str]] = [("surface", normalized_surface)]
    normalized_payload_tier = str(payload_tier or "").strip().casefold()
    if normalized_payload_tier:
        params.append(("payload_tier", normalized_payload_tier))
    if omit_sidebar:
        params.append(("omit_sidebar", "1"))
    if root_sidebar:
        params.append(("root_sidebar", "1"))
    if (
        normalized_surface == "albums"
        and normalized_payload_tier != "sidebar"
        and not query_raw
        and not selected_artist
        and not related_filter_artists
        and not primary_filter_active
    ):
        params.append(("gallery_page_size", "50"))
    if query_raw:
        params.append(("q", query_raw))
    if selected_artist:
        params.append(("artist", selected_artist))
    if query_raw and all_artists_active:
        params.append(("all_artists", "1"))
    normalized_family_display_mode = normalize_selected_artist_family_display_mode(
        selected_artist_family_display_mode
    )
    if selected_artist and normalized_family_display_mode != "grouped":
        params.append(("family_display", normalized_family_display_mode))
    normalized_scope = normalize_gallery_scope(gallery_scope)
    normalized_categories = normalize_visible_categories(visible_library_categories, normalized_scope)
    default_categories = normalize_visible_categories([], "all")
    if normalized_scope != "all":
        params.append(("gallery_scope", normalized_scope))
    normalized_display_mode = normalize_gallery_display_mode(gallery_display_mode)
    if normalized_display_mode != DEFAULT_GALLERY_DISPLAY_MODE:
        params.append(("gallery_display", normalized_display_mode))
    normalized_scale_percent = normalize_gallery_scale_percent(gallery_scale_percent)
    if normalized_scale_percent != DEFAULT_GALLERY_SCALE_PERCENT:
        params.append(("gallery_scale_percent", str(normalized_scale_percent)))
    if normalized_scope != "all" or normalized_categories != default_categories:
        for category in normalized_categories:
            category_text = str(category or "").strip()
            if category_text:
                params.append(("category", category_text))
    for artist in related_filter_artists:
        artist_text = str(artist or "").strip()
        if artist_text:
            params.append(("related_artist", artist_text))
    if primary_filter_active:
        params.append(("primary_filter", "1"))
    endpoint = "/view-data"
    if not params:
        return endpoint
    return f"{endpoint}?{urlencode(params, doseq=True)}"


def _build_startup_hydration_contract(
    query_raw: str,
    selected_artist: str,
    related_filter_artists: list[str],
    primary_filter_active: bool,
    selected_artist_family_display_mode: str,
    gallery_scope: str,
    gallery_display_mode: str,
    gallery_scale_percent: int,
    visible_library_categories: list[str],
    preview_mode: str,
    *,
    active_surface: str,
    initial_view_partial: bool,
    embedded_view_patch: dict[str, object] | None = None,
    allow_sidebar_followup_fetch: bool = True,
    all_artists_active: bool = False,
) -> dict[str, object]:
    hydration_required = bool(initial_view_partial) or preview_mode == "empty_shell"
    normalized_surface = resolve_active_view_surface(active_surface)
    normalized_embedded_patch = (
        dict(embedded_view_patch)
        if isinstance(embedded_view_patch, dict)
        else None
    )
    if normalized_surface == "home":
        return {
            "required": hydration_required,
            "trigger": "after_runtime_boot" if hydration_required else "none",
            "endpoint": _build_startup_hydration_endpoint(
                query_raw,
                selected_artist,
                related_filter_artists,
                primary_filter_active,
                selected_artist_family_display_mode,
                gallery_scope,
                gallery_display_mode,
                gallery_scale_percent,
                visible_library_categories,
                active_surface=normalized_surface,
                all_artists_active=all_artists_active,
            ),
            "followupEndpoint": "",
            "embeddedViewPatch": None,
            "tier": "full",
            "reason": (
                "home_root_requires_runtime_hydration"
                if hydration_required
                else "preview_is_sufficient_for_boot"
            ),
        }
    if (
        normalized_surface == "albums"
        and normalized_embedded_patch is not None
        and list(normalized_embedded_patch.get("artists_sidebar") or [])
        and (preview_mode == "empty_shell" or initial_view_partial)
    ):
        followup_endpoint = (
            _build_startup_hydration_endpoint(
                query_raw,
                selected_artist,
                related_filter_artists,
                primary_filter_active,
                selected_artist_family_display_mode,
                gallery_scope,
                gallery_display_mode,
                gallery_scale_percent,
                visible_library_categories,
                active_surface=normalized_surface,
                all_artists_active=all_artists_active,
                omit_sidebar=True,
            )
            if allow_sidebar_followup_fetch
            else ""
        )
        return {
            "required": True,
            "trigger": "after_runtime_boot",
            "endpoint": _build_startup_hydration_endpoint(
                query_raw,
                selected_artist,
                related_filter_artists,
                primary_filter_active,
                selected_artist_family_display_mode,
                gallery_scope,
                gallery_display_mode,
                gallery_scale_percent,
                visible_library_categories,
                active_surface=normalized_surface,
                all_artists_active=all_artists_active,
                payload_tier="sidebar",
            ),
            "followupEndpoint": followup_endpoint,
            "embeddedViewPatch": normalized_embedded_patch,
            "tier": "sidebar",
            "reason": (
                "embedded_sidebar_requires_full_view_fetch"
                if allow_sidebar_followup_fetch
                else "embedded_sidebar_is_startup_complete"
            ),
        }
    if (
        normalized_surface == "albums"
        and preview_mode == "empty_shell"
        and not query_raw
        and not selected_artist
        and not related_filter_artists
        and not primary_filter_active
    ):
        return {
            "required": hydration_required,
            "trigger": "after_runtime_boot" if hydration_required else "none",
            "endpoint": _build_startup_hydration_endpoint(
                query_raw,
                selected_artist,
                related_filter_artists,
                primary_filter_active,
                selected_artist_family_display_mode,
                gallery_scope,
                gallery_display_mode,
                gallery_scale_percent,
                visible_library_categories,
                active_surface=normalized_surface,
                omit_sidebar=True,
                all_artists_active=all_artists_active,
            ),
            "followupEndpoint": _build_startup_hydration_endpoint(
                query_raw,
                selected_artist,
                related_filter_artists,
                primary_filter_active,
                selected_artist_family_display_mode,
                gallery_scope,
                gallery_display_mode,
                gallery_scale_percent,
                visible_library_categories,
                active_surface=normalized_surface,
                payload_tier="sidebar",
                all_artists_active=all_artists_active,
            ),
            "embeddedViewPatch": None,
            "tier": "full",
            "reason": "empty_shell_prioritizes_gallery_before_sidebar",
        }

    if preview_mode == "empty_shell":
        reason = "empty_shell_requires_view_fetch"
    elif initial_view_partial:
        reason = "preview_requires_full_view_fetch"
    else:
        reason = "preview_is_sufficient_for_boot"
    return {
        "required": hydration_required,
        "trigger": "after_runtime_boot" if hydration_required else "none",
        "endpoint": _build_startup_hydration_endpoint(
            query_raw,
            selected_artist,
            related_filter_artists,
            primary_filter_active,
            selected_artist_family_display_mode,
            gallery_scope,
            gallery_display_mode,
            gallery_scale_percent,
            visible_library_categories,
            active_surface=normalized_surface,
            root_sidebar=bool(
                normalized_surface == "albums"
                and selected_artist
                and not query_raw
            ),
            all_artists_active=all_artists_active,
        ),
        "followupEndpoint": "",
        "embeddedViewPatch": None,
        "tier": "full",
        "reason": reason,
    }


def _build_startup_preview_view(
    initial_view: dict[str, object],
    embedded_view_patch: dict[str, object] | None,
) -> dict[str, object]:
    if not isinstance(embedded_view_patch, dict):
        return initial_view
    sidebar = list(embedded_view_patch.get("artists_sidebar") or [])
    if not sidebar:
        return initial_view
    startup_preview_view = dict(initial_view)
    startup_preview_view["artists_sidebar"] = sidebar
    startup_preview_view["artists_sidebar_start"] = embedded_view_patch.get("artists_sidebar_start")
    startup_preview_view["artist_count"] = int(
        embedded_view_patch.get("artist_count") or initial_view.get("artist_count") or len(sidebar)
    )
    startup_preview_view["album_count"] = int(
        embedded_view_patch.get("album_count") or initial_view.get("album_count") or 0
    )
    startup_preview_view["payload_tier"] = str(
        embedded_view_patch.get("payload_tier") or initial_view.get("payload_tier") or ""
    ).strip()
    return startup_preview_view


def _pending_root_view(config: dict[str, object], query_args: Any, *, active_surface: str = "albums") -> dict[str, object]:
    """The root's empty view while its gallery is not published yet (gallery_projection_pending)."""
    gallery_scope = str(query_args.get("gallery_scope") or "all").strip() or "all"
    view = _build_empty_initial_view(
        config=config,
        query_raw="",
        selected_artist="",
        active_surface=active_surface,
        gallery_scope=gallery_scope,
        gallery_display_mode=str(query_args.get("gallery_display") or DEFAULT_GALLERY_DISPLAY_MODE).strip()
        or DEFAULT_GALLERY_DISPLAY_MODE,
        gallery_scale_percent=normalize_gallery_scale_percent(query_args.get("gallery_scale_percent")),
        visible_library_categories=[
            str(value).strip() for value in query_args.getlist("category") if str(value).strip()
        ],
    )
    view["gallery_projection_pending"] = True
    return view


def _build_postgres_root_startup_view(
    *,
    config: dict[str, object],
    query_args: Any,
    library_state: dict[str, object],
) -> tuple[dict[str, object], dict[str, object] | None, float]:
    payload_started_at = time.perf_counter()
    repository = PostgresLibraryBrowseRepository(config)
    preview_query_params = QueryParams([
        (key, value) for key, value in QueryParams(query_args).multi_items()
        if key not in {"gallery_cursor", "gallery_page_size"}
    ])
    # Home pages through the published gallery too: unpaged, it counted the whole library (audit 2026-12-09 H4).
    startup_query_params = QueryParams([*preview_query_params.multi_items(), ("gallery_page_size", "8")])
    try:
        payload = repository.build_root_startup_preview_payload(
            query_params=startup_query_params,
            library_state=library_state,
        )
    except GalleryProjectionPending:
        # Before the owners first publish the gallery, the albums page shows the first artists, read through their
        # index (FTC-GALLERY-STARTUP-008P); with none, the pending shell. Either asks /view-data, which answers
        # pending until the gallery is published; neither reads the whole library (audit 2026-12-09 H4, H6).
        home = str(query_args.get("surface") or "").strip().casefold() == "home"
        payload = None if home else repository.build_first_start_preview_payload(query_params=preview_query_params)
        if payload is None:
            view = _pending_root_view(config, query_args)
            if not home:
                # No artist has a visible album: the library is empty, not waiting on its gallery, so the root's
                # cold-scan handoff starts its first scan.
                view.pop("gallery_projection_pending")
            return view, None, round((time.perf_counter() - payload_started_at) * 1000, 2)
    initial_view = build_initial_view_preview(payload)
    project_album_types(config, initial_view)
    preview_sidebar = [
        dict(item)
        for item in list(initial_view.get("artists_sidebar") or [])
        if isinstance(item, dict) and str(item.get("artist") or "").strip()
    ]
    embedded_view_patch = None
    if preview_sidebar:
        embedded_view_patch = {
            "artists_sidebar": preview_sidebar,
            "artists_sidebar_start": initial_view.get("artists_sidebar_start"),
            "artist_count": int(payload.get("artist_count") or len(preview_sidebar)),
            "album_count": int(payload.get("album_count") or 0),
            "payload_tier": "sidebar",
        }
    payload_elapsed_ms = round((time.perf_counter() - payload_started_at) * 1000, 2)
    return initial_view, embedded_view_patch, payload_elapsed_ms


def _build_postgres_selected_artist_startup_view(
    *,
    config: dict[str, object],
    query_args: Any,
    library_state: dict[str, object],
) -> tuple[dict[str, object] | None, float]:
    selected_artist = str(query_args.get("artist") or "").strip()
    if not selected_artist:
        return None, 0.0
    payload_started_at = time.perf_counter()
    repository = PostgresLibraryBrowseRepository(config)
    selected_query_args = QueryParams(query_args)
    selected_query_items = list(selected_query_args.multi_items())
    if not selected_query_args.get("payload_tier"):
        selected_query_items.append(("payload_tier", "gallery_summary"))
    if not selected_query_args.get("q") and not selected_query_args.get("root_sidebar"):
        selected_query_items.append(("root_sidebar", "1"))
    selected_query_args = QueryParams(selected_query_items)
    payload = repository.build_selected_artist_payload(
        query_params=selected_query_args,
        library_state=library_state,
    )
    if not str(query_args.get("q") or "").strip():
        try:
            root_sidebar_payload = repository.build_projected_root_sidebar_payload(
                query_params=selected_query_args,
            )
        except GalleryProjectionPending:
            root_sidebar_payload = {}
        payload.update({
            field: root_sidebar_payload[field]
            for field in (
                "artists_sidebar",
                "artists_sidebar_start",
                "artist_count",
                "show_all_artists_sidebar_link",
            )
            if field in root_sidebar_payload
        })
        payload["initial_view_partial"] = True
        if not list(payload.get("artists_sidebar") or []):
            selected_artist = str(
                payload.get("selected_artist") or query_args.get("artist") or ""
            ).strip()
            selected_groups = [
                group
                for group in list(payload.get("primary_artist_groups") or [])
                if str(group.get("artist") or "").strip().casefold()
                == selected_artist.casefold()
            ]
            if selected_artist:
                payload["artists_sidebar"] = [{
                    "artist": selected_artist,
                    "artist_display": str(
                        (selected_groups[0] if selected_groups else {}).get("artist_display")
                        or selected_artist
                    ),
                    "count": sum(
                        len(list(group.get("albums") or []))
                        for group in selected_groups
                    ),
                }]
    initial_view = build_initial_view_preview(payload)
    project_album_types(config, initial_view)
    payload_elapsed_ms = round((time.perf_counter() - payload_started_at) * 1000, 2)
    return initial_view, payload_elapsed_ms


def _pending_edit_scope(actor) -> str:
    """An opaque key for the signed-in account and its current library. The page's pending tag edits are
    kept per scope, so another account on the same browser never sees or resends them (T3)."""
    import hashlib

    if not actor or not getattr(actor, "is_authenticated", False) or getattr(actor, "account_id", None) is None:
        return ""
    material = f"album-haven-edit-scope:{actor.account_id}:{getattr(actor, 'current_library_id', '') or ''}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:20]


def _build_bootstrap_payload(
    *,
    query_args: Any,
    config: dict[str, object],
    logger: object,
    library_state: dict[str, object],
    query_raw: str,
    selected_artist: str,
    refreshed: bool,
    request_started_epoch_ms: int,
    defer_selected_artist_startup: bool = False,
) -> tuple[dict[str, object], float, dict[str, object]]:
    payload_elapsed_ms = 0.0
    # Read before the view so a mutation committed while it builds is still seen as newer; the
    # revision /status reports, so one whose gallery is not yet published still counts as newer.
    gallery_revision = gallery_process_revision()
    inventory_mutation_revision = status_inventory_mutation_revision(library_state)
    library_browse_uses_postgres = library_browse_postgres_is_effective(config)
    requested_root_albums_surface = _request_targets_root_albums_surface(query_args, query_raw, selected_artist)
    requested_home_root_surface = _request_targets_home_root_surface(query_args, query_raw, selected_artist)
    active_surface = (
        "albums"
        if requested_home_root_surface
        else resolve_active_view_surface(query_args.get("surface"))
    )
    preview_mode = "empty_shell"
    embedded_view_patch = None
    if library_browse_uses_postgres:
        if requested_root_albums_surface:
            (
                initial_view,
                embedded_view_patch,
                payload_elapsed_ms,
            ) = _build_postgres_root_startup_view(
                config=config,
                query_args=query_args,
                library_state=library_state,
            )
            if (initial_view.get("gallery_projection_pending")
                    or (library_state.get("cold_scan_pending") and int(initial_view.get("album_count") or 0) == 0)):
                preview_mode = "empty_shell"
            else:
                preview_mode = "fresh_preview" if bool(initial_view.get("initial_view_partial")) else "full_view"
        else:
            if selected_artist and not defer_selected_artist_startup:
                initial_view, payload_elapsed_ms = _build_postgres_selected_artist_startup_view(
                    config=config,
                    query_args=query_args,
                    library_state=library_state,
                )
                if initial_view is None:
                    initial_view = _build_empty_initial_view(
                        config=config,
                        query_raw=query_raw,
                        selected_artist=selected_artist,
                        active_surface=active_surface,
                        requested_playlist_id=query_args.get("playlist_id", "").strip(),
                        related_filter_artists=list(query_args.getlist("related_artist") or []),
                        primary_filter_active=str(query_args.get("primary_filter", "")).strip().casefold()
                        in {"1", "true", "yes", "on"},
                        selected_artist_family_display_mode=query_args.get("family_display"),
                        gallery_scope=str(query_args.get("gallery_scope") or "all").strip() or "all",
                        gallery_display_mode=str(query_args.get("gallery_display") or DEFAULT_GALLERY_DISPLAY_MODE).strip()
                        or DEFAULT_GALLERY_DISPLAY_MODE,
                        gallery_scale_percent=normalize_gallery_scale_percent(query_args.get("gallery_scale_percent")),
                        visible_library_categories=[
                            str(value).strip()
                            for value in query_args.getlist("category")
                            if str(value).strip()
                        ],
                    )
                    preview_mode = "empty_shell"
                else:
                    preview_mode = "fresh_preview" if bool(initial_view.get("initial_view_partial")) else "full_view"
            else:
                initial_view = _build_empty_initial_view(
                    config=config,
                    query_raw=query_raw,
                    selected_artist=selected_artist,
                    active_surface=active_surface,
                    requested_playlist_id=query_args.get("playlist_id", "").strip(),
                    related_filter_artists=list(query_args.getlist("related_artist") or []),
                    primary_filter_active=str(query_args.get("primary_filter", "")).strip().casefold()
                    in {"1", "true", "yes", "on"},
                    selected_artist_family_display_mode=query_args.get("family_display"),
                    gallery_scope=str(query_args.get("gallery_scope") or "all").strip() or "all",
                    gallery_display_mode=str(query_args.get("gallery_display") or DEFAULT_GALLERY_DISPLAY_MODE).strip()
                    or DEFAULT_GALLERY_DISPLAY_MODE,
                    gallery_scale_percent=normalize_gallery_scale_percent(query_args.get("gallery_scale_percent")),
                    visible_library_categories=[
                        str(value).strip()
                        for value in query_args.getlist("category")
                        if str(value).strip()
                    ],
                )
                preview_mode = "empty_shell"
    else:
        raise ValueError("Postgres is required for the library browse startup payload.")

    render_gallery_markup = preview_mode != "empty_shell" and (not query_raw or bool(selected_artist))
    startup_preview = build_startup_preview_contract(
        _build_startup_preview_view(initial_view, embedded_view_patch),
        preview_mode,
        render_gallery_markup=render_gallery_markup,
    )
    payload_ready_epoch_ms = int(time.time() * 1000)
    initial_view_partial = bool(initial_view.get("initial_view_partial"))
    startup_hydration = _build_startup_hydration_contract(
        query_raw,
        selected_artist,
        list(initial_view.get("related_filter_artists") or []),
        bool(initial_view.get("primary_filter_active")),
        str(initial_view.get("selected_artist_family_display_mode") or "grouped"),
        str(initial_view.get("gallery_scope") or "all"),
        str(initial_view.get("gallery_display_mode") or DEFAULT_GALLERY_DISPLAY_MODE),
        int(initial_view.get("gallery_scale_percent") or DEFAULT_GALLERY_SCALE_PERCENT),
        [
            str(value or "").strip()
            for value in list(initial_view.get("visible_library_categories") or [])
            if str(value or "").strip()
        ],
        preview_mode,
        active_surface=active_surface,
        initial_view_partial=initial_view_partial,
        embedded_view_patch=embedded_view_patch,
        allow_sidebar_followup_fetch=True,
        all_artists_active=str(query_args.get("all_artists", "")).strip().casefold()
        in {"1", "true", "yes", "on"},
    )
    attach_artist_labels(config, initial_view)
    bootstrap_payload = {
        "initial_view": initial_view,
        "bootstrap": {
            "coverCacheToken": COVER_CACHE_PROCESS_TOKEN,
            "refreshed": refreshed,
            "lastScanDisplay": state_service.format_timestamp(float(library_state.get("last_scan") or 0.0)),
            "scanInProgress": bool(library_state.get("scan_in_progress")),
            "scanPhase": str(library_state.get("scan_phase") or "idle"),
            "scanMode": str(library_state.get("scan_mode") or "idle"),
            "relationsInProgress": bool(library_state.get("relations_in_progress")),
            "relationProjection": {
                "ready": bool(library_state.get("relation_projection_ready")),
                "builderVersion": str(library_state.get("relation_projection_builder_version") or ""),
                "startupRebuilt": bool(library_state.get("relation_projection_startup_rebuilt")),
                "rebuildReason": str(library_state.get("relation_projection_rebuild_reason") or ""),
                "durationMs": float(library_state.get("relation_projection_duration_ms") or 0.0),
            },
            "coversInProgress": is_cover_refresh_busy(library_state),
            "coversCancelable": is_cover_refresh_cancelable(library_state),
            "inventoryMutationRevision": inventory_mutation_revision,
            "galleryProcessRevision": gallery_revision,
            "partialView": initial_view_partial,
            "startupPreview": {
                "mode": preview_mode,
                "isPartial": initial_view_partial,
                "renderStrategy": "server_markup",
                "renderedGalleryMarkup": render_gallery_markup,
            },
            "startupTiming": {
                "serverRequestStartedAtEpochMs": int(request_started_epoch_ms),
                "bootstrapPayloadReadyAtEpochMs": payload_ready_epoch_ms,
                "payloadBuildMs": payload_elapsed_ms,
                "relationProjection": {
                    "ready": bool(library_state.get("relation_projection_ready")),
                    "builderVersion": str(library_state.get("relation_projection_builder_version") or ""),
                    "startupRebuilt": bool(library_state.get("relation_projection_startup_rebuilt")),
                    "rebuildReason": str(library_state.get("relation_projection_rebuild_reason") or ""),
                    "durationMs": float(library_state.get("relation_projection_duration_ms") or 0.0),
                },
            },
            "startupPayloadTiers": {
                "firstPaint": {
                    "kind": "shell_plus_preview",
                    "targetFirstPaintMs": 500,
                    "previewMode": preview_mode,
                    "includesGalleryMarkup": render_gallery_markup,
                },
                "hydration": {
                    **startup_hydration,
                    "embeddedViewPatch": None,
                },
            },
            "startupHydration": startup_hydration,
        },
    }
    return bootstrap_payload, payload_elapsed_ms, startup_preview


async def _json_payload(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _etag_matches(if_none_match: str, etag: str) -> bool:
    for candidate in if_none_match.split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if candidate == etag:
            return True
    return False


def _not_modified_since_matches(if_modified_since: str, mtime: float) -> bool:
    try:
        parsed = parsedate_to_datetime(if_modified_since)
    except (TypeError, ValueError):
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp() >= int(mtime)


def _not_modified_response(response: FileResponse) -> Response:
    headers = {
        "ETag": response.headers.get("etag", ""),
        "Cache-Control": response.headers.get("cache-control", ""),
        "Last-Modified": response.headers.get("last-modified", ""),
        "Content-Disposition": response.headers.get("content-disposition", ""),
    }
    return Response(
        status_code=304,
        headers={key: value for key, value in headers.items() if value},
    )


def _conditional_file_response(
    request: Request,
    path: Path,
    *,
    max_age: int | None = None,
    stat_result=None,
    content: bytes | None = None,
) -> Response:
    resolved_stat = stat_result or path.stat()
    file_response = FileResponse(
        path,
        stat_result=resolved_stat,
        # A cover may be stored, its headers with it: those never carry the library's file name.
        filename=path.name if max_age is None else f"cover{path.suffix.lower()}",
        content_disposition_type="inline",
    )
    if max_age is not None:
        # Covers (the only max_age responses) are private artwork: no shared cache may keep them.
        file_response.headers["Cache-Control"] = f"private, max-age={max_age}" + (
            ", immutable" if max_age >= _IMMUTABLE_COVER_MAX_AGE else ""
        )
    else:
        # Audio: its file name, and for a track its address, name the library.
        file_response.headers["Cache-Control"] = "private, no-store"

    if_none_match = request.headers.get("if-none-match")
    etag = file_response.headers.get("etag")
    if if_none_match and etag:
        if _etag_matches(if_none_match, etag):
            return _not_modified_response(file_response)
        return file_response if content is None else Response(
            content=content,
            media_type=file_response.media_type,
            headers=dict(file_response.headers),
        )

    if_modified_since = request.headers.get("if-modified-since")
    if if_modified_since and _not_modified_since_matches(if_modified_since, resolved_stat.st_mtime):
        return _not_modified_response(file_response)
    return file_response if content is None else Response(
        content=content,
        media_type=file_response.media_type,
        headers=dict(file_response.headers),
    )


@router.get("/favicon.ico")
async def favicon() -> Response:
    return Response(status_code=204, headers={"Cache-Control": "public, max-age=86400"})


def _live_events_head(request: Request) -> int | None:
    """Read before the view is built, so a change committed meanwhile is still replayed."""
    broker = getattr(request.app.state, "library_change_broker", None)
    return broker.head if broker is not None else None
def _with_saved_gallery_sources(query_args: Any, layout_context: dict[str, object], user_agent: object) -> Any:
    """A gallery address naming no source opens with the Sources selection the account saved."""
    if (
        resolve_active_view_surface(query_args.get("surface")) != "albums"
        or any(str(value or "").strip() for value in query_args.getlist("category"))
        or normalize_gallery_scope(query_args.get("gallery_scope")) != "all"
    ):
        return query_args
    profile = request_client_profile(user_agent, layout_context.get("client_surface_class"))
    categories = saved_gallery_categories(layout_context, profile)
    if not categories:
        return query_args
    return QueryParams([*query_args.multi_items(), *(("category", category) for category in categories)])


def _with_saved_family_albums(query_args: Any, layout_context: dict[str, object], user_agent: object) -> Any:
    """An artist's address opens with the "All albums" choice the account saved for the artist's family."""
    if not str(query_args.get("artist") or "").strip() or "family_albums" in query_args:
        return query_args
    profile = request_client_profile(user_agent, layout_context.get("client_surface_class"))
    if not saved_family_all_albums(layout_context, profile):
        return query_args
    return QueryParams([*query_args.multi_items(), ("family_albums", "all")])


@router.get("/", response_class=HTMLResponse)
async def index(request: Request) -> Response:
    if (
        request.url.path == "/"
        and str(request.query_params.get("surface") or "").strip().casefold() == "albums"
    ):
        canonical_query = urlencode([
            (key, value)
            for key, value in request.query_params.multi_items()
            if key != "surface"
        ])
        return RedirectResponse(
            f"/albums{f'?{canonical_query}' if canonical_query else ''}",
            status_code=307,
        )
    request_started_at = time.perf_counter()
    request_started_epoch_ms = int(time.time() * 1000)
    query_args = (
        QueryParams([("surface", "albums"), *request.query_params.multi_items()])
        if request.url.path == "/albums"
        else request.query_params
    )
    appearance_started_at = time.perf_counter()
    appearance_context = await load_appearance_context(request)
    appearance_elapsed_ms = round((time.perf_counter() - appearance_started_at) * 1000, 2)
    query_args = _with_saved_gallery_sources(
        query_args, appearance_context["client_layout_preferences"], request.headers.get("user-agent"),
    )
    query_args = _with_saved_family_albums(
        query_args, appearance_context["client_layout_preferences"], request.headers.get("user-agent"),
    )
    config = _app_config(request)
    route_logger = _app_logger(request)
    library_state = _library_state(request)
    query_raw = query_args.get("q", "").strip()
    selected_artist = query_args.get("artist", "").strip()
    refreshed = query_args.get("refreshed") == "1"
    live_events_head = _live_events_head(request)
    bootstrap_payload, payload_elapsed_ms, startup_preview = await run_in_threadpool(
        _build_bootstrap_payload,
        query_args=query_args,
        config=config,
        logger=route_logger,
        library_state=library_state,
        query_raw=query_raw,
        selected_artist=selected_artist,
        refreshed=refreshed,
        request_started_epoch_ms=request_started_epoch_ms,
        defer_selected_artist_startup=True,
    )
    bootstrap_payload["bootstrap"]["liveEventsHead"] = live_events_head
    bootstrap_elapsed_ms = round((time.perf_counter() - request_started_at) * 1000, 2)
    initial_view = bootstrap_payload.get("initial_view") or {}
    if (
        _request_targets_root_albums_surface(query_args, query_raw, selected_artist)
        and int(initial_view.get("album_count") or 0) == 0
        and not initial_view.get("gallery_projection_pending")
        and not library_state.get("last_error")
        and not library_state.get("scan_in_progress")
    ):
        with request.app.state.cold_scan_handoff_lock:
            if str(library_state.get("cold_scan_handoff_status") or "idle") == "idle":
                library_state["cold_scan_pending"] = True
                library_state["cold_scan_handoff_status"] = "pending"
                library_state["cold_scan_handoff_error"] = ""
    cold_scan_waiting = bool(library_state.get("cold_scan_pending")) or str(
        library_state.get("cold_scan_handoff_status") or "idle"
    ) == "claimed"
    initial_view_partial = bool(bootstrap_payload["bootstrap"]["partialView"])
    startup_preview_mode = str(
        bootstrap_payload["bootstrap"].get("startupPreview", {}).get("mode") or "empty_shell"
    )
    started_background_refresh = False
    if cold_scan_waiting or _cold_scan_handoff_is_active(request):
        bootstrap_payload["bootstrap"]["scanInProgress"] = True
        bootstrap_payload["bootstrap"]["scanPhase"] = "discovering"
        bootstrap_payload["bootstrap"]["scanMode"] = "background"
    actor = request.state.current_actor
    account_key = app_copy_account(actor) if getattr(actor, "account_id", None) is not None else ""
    copy_account = ""
    if app_copy_requested(request) and await run_in_threadpool(
        fits_app_copy, bootstrap_payload, [value for _name, value in query_args.multi_items()],
    ):
        copy_account = account_key
    template_started_at = time.perf_counter()
    request.state.index_template_submitted_at = template_started_at
    response = await run_in_threadpool(
        _template_response,
        request,
        {
            **appearance_context,
            "query": query_raw,
            "selected_artist": selected_artist,
            "effective_selected_artist": resolve_effective_selected_artist(
                bootstrap_payload.get("initial_view")
            ),
            "last_error": library_state.get("last_error"),
            "app_name": config.get("APP_NAME", "Album Haven"),
            "app_version": config.get("APP_VERSION", RELEASE_VERSION),
            "bootstrap_payload": bootstrap_payload,
            "startup_preview": startup_preview,
            "account_key": account_key,
            "app_copy_account": copy_account,
            "app_copy_enabled": app_copy_enabled(),
        },
    )
    template_elapsed_ms = round((time.perf_counter() - template_started_at) * 1000, 2)
    if copy_account:
        mark_app_copy(
            response,
            copy_account,
            request.app.state.runtime_asset_version,
            app_copy_expires(
                request.state.current_actor,
                request.app.state.auth_policy_config.get("session") or {},
                datetime.now(timezone.utc),
            ),
        )
    else:
        response.headers["Cache-Control"] = "no-store, max-age=0"
    claim_token = _claim_pending_cold_scan(request)
    if claim_token is not None:
        try:
            response.background = BackgroundTask(_start_claimed_cold_scan, request, claim_token)
        except Exception:
            _requeue_cold_scan_claim(request, claim_token)
            raise
        started_background_refresh = True
    total_elapsed_ms = round((time.perf_counter() - request_started_at) * 1000, 2)
    # Application log only: a history write would open a connection on the event loop.
    log_app_message(
        route_logger,
        "Index request completed",
        level="info",
        elapsed_ms=total_elapsed_ms,
        payload_elapsed_ms=payload_elapsed_ms,
        bootstrap_elapsed_ms=bootstrap_elapsed_ms,
        appearance_elapsed_ms=appearance_elapsed_ms,
        template_elapsed_ms=template_elapsed_ms,
        **getattr(request.state, "index_template_timing", {}),
        query=query_raw,
        selected_artist=selected_artist,
        album_count=int(initial_view.get("album_count") or 0),
        artist_count=int(initial_view.get("artist_count") or 0),
        scan_in_progress=bool(library_state.get("scan_in_progress")) or started_background_refresh,
        hydrate_in_progress=bool(library_state.get("hydrate_in_progress")),
        covers_in_progress=is_cover_refresh_busy(library_state),
        bootstrap_mode=startup_preview_mode
        if initial_view_partial or startup_preview_mode != "empty_shell"
        else "shell_only",
    )
    return response


@router.get("/albums", response_class=HTMLResponse)
async def albums_page(request: Request) -> Response:
    return await index(request)


@router.get("/loose-tracks", response_class=HTMLResponse)
async def loose_tracks_page(request: Request) -> Response:
    return await index(request)


def _build_news_page_payload(request: Request) -> dict[str, object]:
    """The News page over Home's Postgres payload, also while a scan runs; it is never
    built from the in-memory library (audit 2026-12-09 L20)."""
    query_args = request.query_params
    config = _app_config(request)
    repository = PostgresLibraryBrowseRepository(config)
    try:
        home_payload = repository.build_home_payload(query_params=query_args, library_state=_library_state(request))
    except GalleryProjectionPending:
        # A page cannot answer "retry": it renders the pending shell, never a read of the whole library
        # (audit 2026-12-09 H4).
        home_payload = _pending_root_view(config, query_args, active_surface="home")
    return apply_news_surface(home_payload, tab=query_args.get("tab"), source=query_args.get("source"))


@router.get("/news", response_class=HTMLResponse)
async def news_center(request: Request) -> Response:
    live_events_head = _live_events_head(request)
    config = _app_config(request)
    library_state = _library_state(request)
    payload = await run_in_threadpool(_build_news_page_payload, request)
    bootstrap_payload = {
        "bootstrap": {
            "appName": config.get("APP_NAME", "Album Haven"),
            "appVersion": config.get("APP_VERSION", RELEASE_VERSION),
            "requestSurface": "news",
            "resolvedSurface": "news",
            "liveEventsHead": live_events_head,
            "loadedFromCache": False,
            "initialPayloadTier": "full",
            "partialView": False,
            "startupPreview": {"mode": "news_page"},
            "payloadElapsedMs": 0.0,
            "renderElapsedMs": 0.0,
            "scanInProgress": bool(library_state.get("scan_in_progress")),
            "scanMode": str(library_state.get("scan_mode") or "idle"),
            "relationsInProgress": bool(library_state.get("relations_in_progress")),
            "coversInProgress": is_cover_refresh_busy(library_state),
            "coversCancelable": is_cover_refresh_cancelable(library_state),
            "refreshed": False,
            "statusApiUrl": "/status",
            "startupHydration": {
                "required": False,
                "trigger": "none",
                "endpoint": "",
                "followupEndpoint": "",
                "tier": "full",
                "reason": "discovery_center_page_bootstrap",
            },
        },
        "initial_view": payload,
    }
    startup_preview = {
        "mode": "news_page",
        "sidebar_html": "",
        "related_html": "",
        "related_expanded": False,
        "has_related": False,
        "initial_view_partial": False,
    }
    response = await run_in_threadpool(
        _template_response,
        request,
        {
            **await load_appearance_context(request),
            "query": "",
            "selected_artist": "",
            "effective_selected_artist": "",
            "last_error": library_state.get("last_error"),
            "app_name": config.get("APP_NAME", "Album Haven"),
            "app_version": config.get("APP_VERSION", RELEASE_VERSION),
            "bootstrap_payload": bootstrap_payload,
            "startup_preview": startup_preview,
        },
    )
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@router.get("/bootstrap-data")
async def bootstrap_data(request: Request) -> JSONResponse:
    request_started_epoch_ms = int(time.time() * 1000)
    query_args = request.query_params
    query_raw = query_args.get("q", "").strip()
    selected_artist = query_args.get("artist", "").strip()
    refreshed = query_args.get("refreshed") == "1"
    live_events_head = _live_events_head(request)
    bootstrap_payload, _payload_elapsed_ms, _startup_preview = await run_in_threadpool(
        _build_bootstrap_payload,
        query_args=query_args,
        config=_app_config(request),
        logger=_app_logger(request),
        library_state=_library_state(request),
        query_raw=query_raw,
        selected_artist=selected_artist,
        refreshed=refreshed,
        request_started_epoch_ms=request_started_epoch_ms,
    )
    bootstrap_payload["bootstrap"]["liveEventsHead"] = live_events_head
    return JSONResponse(bootstrap_payload)


@router.get("/app-copy/account")
async def app_copy_account_route(request: Request) -> JSONResponse:
    """The account the device copy must belong to; answered only while signed in."""
    return JSONResponse(
        {"account": app_copy_account(request.state.current_actor)},
        headers={"Cache-Control": "no-store, max-age=0"},
    )


_APP_COPY_WORKER = Path(__file__).resolve().parent.parent / "static" / "js" / "app-copy-worker.js"


@router.get("/app-copy-worker.js")
async def app_copy_worker() -> Response:
    # Served from the origin root, so its scope covers the app page; always revalidated.
    if not app_copy_enabled():
        return Response(RETIRED_WORKER, media_type="text/javascript", headers={"Cache-Control": "no-cache"})
    return FileResponse(
        _APP_COPY_WORKER,
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@router.post("/refresh-api")
async def refresh_api(request: Request) -> JSONResponse:
    payload = await _json_payload(request)
    route_logger = _app_logger(request)
    route_logger.warning(
        "refresh_api: payload keys=%s",
        list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__,
    )
    config = _app_config(request)
    library_state = _library_state(request)
    full_rescan = bool(payload.get("full_rescan"))
    # A user-requested scan retries cover searches for coverless and poor-art
    # albums now, instead of waiting for the negative search cache to expire.
    accepted_state_updates: dict[str, object] = {"user_requested_cover_retry": True}
    if full_rescan:
        accepted_state_updates = {
            "user_requested_cover_retry": True,
            "rescan_ignore_existing_cache": True,
            "scan_processed": 0,
            "scan_total": 0,
            "scan_started_at": 0.0,
            "scan_current_path": "",
            "scan_elapsed_seconds": 0.0,
            "scan_estimated_remaining_seconds": 0.0,
            "scan_files_per_second": 0.0,
            "scan_bytes_processed": 0,
            "scan_total_bytes": 0,
            "scan_album_folders_processed": 0,
            "scan_album_folders_total": 0,
            "scan_progress_samples": [],
        }
    # The library cache lock may be held across hydration or a relation save:
    # take it on a worker thread, never on the event loop.
    accepted = await run_in_threadpool(
        state_service.start_background_refresh_for_state,
        library_state,
        config,
        route_logger,
        # An explicit user request must bypass the cache-age early return. The
        # full-rescan flag separately controls whether the scanner may reuse
        # the existing file cache through rescan_ignore_existing_cache.
        force=True,
        scan_mode="manual_full_rescan" if full_rescan else "background",
        accepted_state_updates=accepted_state_updates,
    )
    if accepted is False:
        return JSONResponse(
            {
                "ok": False,
                "already_running": True,
                "error_code": "already_running",
                "error": "Library scan is already running.",
                "full_rescan": full_rescan,
            },
            status_code=409,
        )
    return JSONResponse({"ok": True, "full_rescan": full_rescan})


@router.post("/cancel-refresh-api")
async def cancel_refresh_api(request: Request) -> JSONResponse:
    cancelled = await run_in_threadpool(state_service.cancel_background_refresh_for_state, _library_state(request))
    return JSONResponse({"ok": True, "cancelled": bool(cancelled)})


@router.post("/library/relations/retry")
async def retry_relation_catch_up(request: Request) -> JSONResponse:
    """The owner's retry of the background relation catch-up named in its Log History entry."""
    owner = getattr(request.app.state, "relation_reconciliation", None)
    started = bool(owner is not None and await run_in_threadpool(owner.retry))
    return JSONResponse({"ok": True, "started": started})


@router.get("/track")
def track(request: Request, path: str = "") -> FileResponse:
    # Only track files of the actor's library: any other file under a root (a cover, a booklet)
    # is not a track (design: opaque track references).
    store = getattr(request.app.state, "track_reference_store", None)
    library_id = cover_library_id(getattr(request.state, "current_actor", None))
    if not path or store is None or library_id is None:
        return _not_found()
    if not store.is_track_file(library_id, path):
        # A page loaded before its track's file moved plays the file the track has now.
        path = store.moved_path(library_id, path)
        if path is None:
            return _not_found()
    resolved = resolve_configured_media_path(_app_config(request), path)
    if resolved is None:
        return _not_found()
    return _conditional_file_response(request, resolved)


@router.get("/loops/media/{loop_id}")
async def saved_loop_media(request: Request, loop_id: str) -> FileResponse:
    resolved = await run_in_threadpool(resolve_loop_media_path, _app_config(request), loop_id, **(await saved_loop_scope(request)))
    if resolved is None:
        return _not_found()
    return await run_in_threadpool(_conditional_file_response, request, resolved)


@router.get("/loops/pitch-preview/{preview_id}")
async def saved_loop_pitch_preview(request: Request, preview_id: str) -> FileResponse:
    resolved = await run_in_threadpool(resolve_loop_preview_path, _app_config(request), preview_id, **(await saved_loop_scope(request)))
    if resolved is None:
        return _not_found()
    return await run_in_threadpool(_conditional_file_response, request, resolved)


def _cached_cover_variant_response(
    request: Request,
    source_path: Path,
    cache_roots: tuple[Path, ...],
    *,
    max_size: int,
    max_age: int,
    revision: str = "",
) -> Response | None:
    for _attempt in range(2):
        retry = False
        for cache_root in cache_roots:
            cached_variant = find_existing_cover_display_variant(
                source_path,
                cache_root=cache_root,
                max_size=max_size,
                **({"revision": revision} if revision else {}),
            )
            if cached_variant is None:
                continue
            mark_request_step("cover_preview_ready")
            try:
                with cached_variant.open("rb") as handle:
                    stat_result = os.fstat(handle.fileno())
                    content = handle.read()
            except FileNotFoundError:
                retry = True
                break
            return _conditional_file_response(
                request,
                cached_variant,
                max_age=max_age,
                stat_result=stat_result,
                content=content,
            )
        if not retry:
            return None
    return None


def _cover_response(
    request: Request,
    path: str,
    size: str | None,
    revision: str = "",
) -> Response:
    config = _app_config(request)
    configured_roots = configured_library_root_paths_snapshot(config)
    requested_size = normalize_cover_variant_size(size)
    normalized_revision = normalize_cover_variant_revision(revision)

    cache_roots: tuple[Path, ...] = ()
    storage_policy = getattr(
        request.app.state, "generated_preview_storage_policy", None
    )
    inventory_recorder = getattr(
        request.app.state, "generated_preview_inventory_recorder", None
    )
    if requested_size > 0 and normalized_revision:
        candidate = resolve_configured_media_path(
            config,
            path,
            require_file=False,
            require_exists=False,
            configured_root_paths=configured_roots,
        )
        if candidate is None:
            return _not_found()
        mark_request_step("cover_source_found")
        cache_roots = display_cover_variant_cache_roots(
            candidate,
            data_dir=config.get("DATA_DIR"),
            storage_policy=storage_policy,
        )
        cached_response = _cached_cover_variant_response(
            request,
            candidate,
            cache_roots,
            max_size=requested_size,
            max_age=_IMMUTABLE_COVER_MAX_AGE,
            revision=normalized_revision,
        )
        if cached_response is not None:
            return cached_response

    resolved = resolve_configured_media_path(
        config,
        path,
        configured_root_paths=configured_roots,
    )
    if resolved is None:
        return _not_found()
    mark_request_step("cover_source_found")
    if requested_size > 0:
        if not cache_roots:
            cache_roots = display_cover_variant_cache_roots(
                resolved,
                data_dir=config.get("DATA_DIR"),
                storage_policy=storage_policy,
            )
            if storage_policy is None:
                cache_roots = tuple(dict.fromkeys((
                    *cache_roots,
                    *display_cover_variant_cache_roots(resolved),
                )))
        request_priority = normalize_cover_variant_priority(
            request.headers.get("x-album-haven-cover-priority")
        )
        revision_options = (
            {"revision": normalized_revision} if normalized_revision else {}
        )
        try:
            cached_response = _cached_cover_variant_response(
                request,
                resolved,
                cache_roots,
                max_size=requested_size,
                max_age=_IMMUTABLE_COVER_MAX_AGE if normalized_revision else 300,
                revision=normalized_revision,
            )
            if cached_response is not None:
                return cached_response
            if config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True:
                source_path = resolved
                generation_options = {}
                # Previews follow the storage setting (owner, 2026-11-22): under a storage policy every
                # preview is written to its root and joins the relocation inventory. Without one, an
                # unrevisioned preview stays in app data, outside it (0845e566c).
                if inventory_recorder is not None and (normalized_revision or storage_policy is not None):
                    generation_options["on_published"] = inventory_recorder
                resolved = resolve_cover_display_variant(
                    resolved,
                    cache_root=cache_roots[0],
                    max_size=requested_size,
                    priority=request_priority,
                    **revision_options,
                    **generation_options,
                )
                if resolved != source_path:
                    mark_request_step("cover_preview_ready")
                    try:
                        with resolved.open("rb") as handle:
                            stat_result = os.fstat(handle.fileno())
                            content = handle.read()
                    except FileNotFoundError:
                        resolved = source_path
                    else:
                        return _conditional_file_response(
                            request,
                            resolved,
                            max_age=_IMMUTABLE_COVER_MAX_AGE if normalized_revision else 300,
                            stat_result=stat_result,
                            content=content,
                        )
        except Exception:
            _app_logger(request).exception(
                "cover: failed to prepare display variant for %s", resolved
            )
    return _conditional_file_response(
        request,
        resolved,
        max_age=_IMMUTABLE_COVER_MAX_AGE if normalized_revision else 300,
    )


def _cover_reference_store(request: Request):
    return getattr(request.app.state, "cover_reference_store", None)


def _referenced_cover_path(request: Request, reference: str) -> str | None:
    """The file a reference names, if this actor may see it (design: opaque cover references)."""
    store = _cover_reference_store(request)
    library_id = cover_library_id(getattr(request.state, "current_actor", None))
    if store is None or library_id is None:
        return None
    named = store.resolve(library_id, reference)
    if named is not None and named[1] == CANDIDATE_COVER:
        if not allowed_actions_for_request(request, ("library.covers.lookup",)).as_payload().get("library.covers.lookup"):
            # Another process may have made this candidate the album's cover since it was cached.
            named = store.resolve(library_id, reference, refresh=True)
            if named is None or named[1] == CANDIDATE_COVER:
                return None
    return named[0] if named is not None else None


def _referenced_cover_response(request: Request, reference: str, size: str | None, revision: str) -> Response:
    mark_request_step("handler_started")
    path = _referenced_cover_path(request, reference)
    if path is None:
        return _not_found()
    if not allowed_actions_for_request(request, ("library.media.read",)).as_payload().get("library.media.read"):
        resolved = resolve_configured_media_path(_app_config(request), path)
        return _not_found() if resolved is None else render_browse_artwork(resolved)
    return _cover_response(request, path, size, revision)


def _legacy_cover_response(request: Request, path: str, size: str | None, revision: str) -> Response:
    mark_request_step("handler_started")
    # Logged so its retirement can wait until no page still asks for it.
    if not legacy_cover_path_is_named(_cover_reference_store(request), getattr(request.state, "current_actor", None), path):
        _app_logger(request).info("cover: refused an unnamed legacy path request")
        return _not_found()
    _app_logger(request).info("cover: served a legacy path request")
    return _cover_response(request, path, size, revision)


@router.get("/cover/{reference}")
async def cover_by_reference(
    request: Request,
    reference: str,
    size: str | None = None,
    v: str = "",
) -> Response:
    return await asyncio.get_running_loop().run_in_executor(
        _COVER_RESPONSE_EXECUTOR,
        contextvars.copy_context().run,  # the worker marks this request's own steps
        _referenced_cover_response,
        request,
        reference,
        size,
        v,
    )


@router.get("/cover")
async def cover(
    request: Request,
    path: str = "",
    size: str | None = None,
    loop_id: str = "",
    v: str = "",
) -> Response:
    respond = _legacy_cover_response
    if loop_id:
        item = await run_in_threadpool(
            get_loop,
            _app_config(request),
            loop_id,
            **(await saved_loop_scope(request)),
        )
        if item is None or not item.get("cover_path"):
            return _not_found()
        path = str(item["cover_path"])
        respond = _cover_response
    return await asyncio.get_running_loop().run_in_executor(
        _COVER_RESPONSE_EXECUTOR,
        contextvars.copy_context().run,
        respond,
        request,
        path,
        size,
        v,
    )


@router.post("/open-album-location")
async def open_album_location(request: Request) -> JSONResponse:
    payload = await _json_payload(request)
    route_logger = _app_logger(request)
    route_logger.warning(
        "open_album_location: payload keys=%s",
        list(payload.keys()) if isinstance(payload, dict) else type(payload).__name__,
    )
    album = payload.get("album") if isinstance(payload, dict) else None
    if not isinstance(album, dict):
        route_logger.warning("open_album_location: invalid album payload=%r", album)
        return JSONResponse({"ok": False, "error": "Invalid album payload"}, status_code=400)

    route_logger.warning(
        "open_album_location: album name=%r track_count=%s",
        album.get("name"),
        len(album.get("tracks") or []),
    )
    return await run_in_threadpool(_open_album_location_response, request, album, route_logger)


def _open_album_location_response(request: Request, album: dict[str, object], route_logger: logging.Logger) -> JSONResponse:
    paths = resolve_album_open_directories(_app_config(request), album)
    if not paths:
        route_logger.warning("open_album_location: no valid album paths found for album=%r", album.get("name"))
        return JSONResponse({"ok": False, "error": "No valid album paths found"}, status_code=404)

    try:
        route_logger.warning("open_album_location: opening resolved paths=%s", [str(path) for path in paths])
        open_in_system_file_explorer(paths)
    except Exception as exc:
        route_logger.exception("open_album_location: open_in_system_file_explorer failed: %s", exc)
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    route_logger.warning("open_album_location: success opened=%s", [str(path) for path in paths])
    return JSONResponse({"ok": True, "opened": [str(path) for path in paths]})
